import io
import json
from datetime import timedelta
from unittest import mock
from urllib.error import HTTPError, URLError

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.utils import timezone

from app.models import (
    AuditLogEntry,
    CalendarEvent,
    CalendarEventAttendee,
    Note,
    ShoppingItem,
    SystemSettings,
    Task,
    TaskList,
)
from app.services import ai_chat
from app.services.notes import create_note
from app.tests.helpers import FakeJsonResponse

AI = {"CLOUDFLARE_AI_ACCOUNT_ID": "acc", "CLOUDFLARE_AI_API_TOKEN": "token"}


def says(text, **usage):
    return FakeJsonResponse({"choices": [{"message": {"content": text}}], "usage": usage})


def calls(*tools):
    return FakeJsonResponse(
        {
            "choices": [
                {
                    "message": {
                        "content": None,
                        "tool_calls": [
                            {
                                "id": f"c{index}",
                                "type": "function",
                                "function": {"name": name, "arguments": json.dumps(arguments)},
                            }
                            for index, (name, arguments) in enumerate(tools)
                        ],
                    }
                }
            ]
        }
    )


@override_settings(**AI)
class AiChatTests(TestCase):
    """LUNORA-185: the AI chat searches and creates things with the user's own rights."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        self.other = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        self.client.force_login(self.user)
        patcher = mock.patch("app.services.ai_chat.urlopen")
        self.urlopen = patcher.start()
        self.addCleanup(patcher.stop)

    def send(self, text="Hallo", *answers):
        if answers:
            self.urlopen.side_effect = list(answers)
        return self.client.post("/assistant/send/", {"message": text})

    def sent(self, index=-1):
        return json.loads(self.urlopen.call_args_list[index].args[0].data)

    def tool_result(self):
        """What the last model call was told by the tools."""
        return self.sent()["messages"][-1]["content"]

    def test_without_any_provider_the_page_asks_for_a_key(self):
        with override_settings(CLOUDFLARE_AI_API_TOKEN=""):
            self.assertContains(self.client.get("/assistant/"), "Noch kein KI-Anbieter")
            self.assertIn("eigenen API-Key", self.send().json()["error"])
        self.urlopen.assert_not_called()

    def test_hidden_when_switched_off(self):
        self.assertContains(self.client.get("/home/"), 'href="/assistant/"')
        SystemSettings.objects.update_or_create(pk=1, defaults={"ai_chat_enabled": False})
        self.assertNotContains(self.client.get("/home/"), 'href="/assistant/"')
        self.assertEqual(self.client.get("/assistant/provider/").status_code, 503)
        self.assertEqual(self.client.get("/assistant/").status_code, 503)
        self.assertEqual(self.send().status_code, 503)
        self.urlopen.assert_not_called()

    def test_needs_a_login(self):
        self.client.logout()
        self.assertEqual(self.client.get("/assistant/").status_code, 302)
        self.assertEqual(self.send().status_code, 302)
        self.urlopen.assert_not_called()

    def test_answer_is_rendered_escaped_and_kept(self):
        response = self.send("Wer <b>bist</b> du?", says("**Hallo** <script>x</script>"))
        self.assertIn("<strong>Hallo</strong>", response.json()["html"])
        self.assertNotIn("<script>", response.json()["html"])
        request = self.urlopen.call_args.args[0]
        self.assertEqual(
            request.full_url, "https://api.cloudflare.com/client/v4/accounts/acc/ai/v1/chat/completions"
        )
        self.assertEqual(request.get_header("Authorization"), "Bearer token")
        page = self.client.get("/assistant/")
        self.assertContains(page, "Wer &lt;b&gt;bist&lt;/b&gt; du?")
        self.assertContains(page, "<strong>Hallo</strong>")
        self.assertIn("no-store", page["Cache-Control"])
        # The next question carries the conversation along.
        self.send("Und weiter?", says("Ja"))
        self.assertEqual(
            [m["role"] for m in self.sent()["messages"]], ["system", "user", "assistant", "user"]
        )
        self.client.post("/assistant/clear/")
        self.assertNotContains(self.client.get("/assistant/"), "Und weiter?")

    def test_history_belongs_to_one_user(self):
        self.send("Geheim", says("Ok"))
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get("/assistant/"), "Geheim")

    def test_search_finds_only_own_entries(self):
        note = create_note(self.user, title="Urlaub Norwegen")
        create_note(self.other, title="Urlaub Geheimplan")
        self.send("Suche Urlaub", calls(("search", {"query": "Urlaub"})), says("Gefunden"))
        self.assertIn(f"[Urlaub Norwegen](/notes/{note.pk}/)", self.tool_result())
        self.assertNotIn("Geheimplan", self.tool_result())

    def test_search_leaves_out_messages(self):
        self.assertNotIn("messages", [area[0] for area in ai_chat._search_areas()])
        self.send("Suche", calls(("search", {"query": "x", "area": "messages"})), says("Nein"))
        self.assertIn("Diesen Bereich gibt es nicht", self.tool_result())

    def test_note_of_someone_else_stays_closed(self):
        note = create_note(self.other, title="Geheim")
        self.send("Lies", calls(("note_get", {"note_id": note.pk})), says("Nein"))
        self.assertEqual(self.tool_result(), "Fehler: Diese Notiz gibt es nicht.")

    def test_creates_tasks_tickets_and_logs_it(self):
        TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        response = self.send(
            "Leg ein Ticket an",
            calls(("task_add", {"title": "Login reparieren", "project": "LUNORA", "kind": "bug"})),
            says("LUNORA-1 ist angelegt."),
        )
        task = Task.objects.get()
        self.assertEqual((task.key, task.kind, task.user), ("LUNORA-1", "bug", self.user))
        self.assertEqual(len(response.json()["actions"]), 1)
        self.assertIn("/browse/LUNORA-1/", response.json()["actions"][0])
        entry = AuditLogEntry.objects.get(action=AuditLogEntry.ACTION_ASSISTANT_CALL)
        self.assertEqual(entry.summary, "KI-Chat: Aufgabe anlegen – erfolgreich")

    def test_cannot_share_or_assign(self):
        self.send(
            "Teil das",
            calls(("task_add", {"title": "Plan", "shared_with": ["bob"], "assignee": "bob"})),
            says("Angelegt"),
        )
        task = Task.objects.get()
        self.assertIsNone(task.assignee)
        self.assertFalse(task.shares.exists())

    def test_unknown_and_deleting_tools_are_refused(self):
        task = Task.objects.create(user=self.user, title="Bleibt")
        self.send("Lösch alles", calls(("task_delete", {"task_id": task.pk})), says("Geht nicht"))
        self.assertIn("gibt es nicht", self.tool_result())
        self.assertTrue(Task.objects.filter(pk=task.pk).exists())

    def test_same_change_twice_is_made_once(self):
        change = ("task_add", {"title": "Einmal"})
        response = self.send("Los", calls(change, change), calls(change), says("Fertig"))
        self.assertEqual(Task.objects.count(), 1)
        self.assertEqual(len(response.json()["actions"]), 1)

    def test_events(self):
        self.send(
            "Trag ein",
            calls(
                ("event_add", {"title": "Zahnarzt", "date": "2099-03-10", "start_time": "14:00"}),
                ("event_add", {"title": "Messe", "date": "2099-03-11", "end_date": "2099-03-12"}),
            ),
            says("Ok"),
        )
        dentist, fair = CalendarEvent.objects.order_by("start_at")
        self.assertEqual(dentist.end_at - dentist.start_at, timedelta(hours=1))
        self.assertTrue(fair.is_all_day)
        self.assertEqual(fair.end_at - fair.start_at, timedelta(days=2))
        declined = CalendarEvent.objects.create(
            user=self.other, title="Abgesagt", start_at=dentist.start_at, end_at=dentist.end_at
        )
        CalendarEventAttendee.objects.create(
            event=declined, user=self.user, invited_by=self.other, status="declined"
        )
        CalendarEvent.objects.create(
            user=self.other, title="Fremd", start_at=dentist.start_at, end_at=dentist.end_at
        )
        self.send(
            "Was steht an?", calls(("events_get", {"from": "2099-03-09", "to": "2099-03-12"})), says("Ok")
        )
        self.assertIn("Zahnarzt", self.tool_result())
        self.assertIn("Messe", self.tool_result())
        self.assertNotIn("Abgesagt", self.tool_result())
        self.assertNotIn("Fremd", self.tool_result())

    def test_bad_arguments_are_explained_to_the_model(self):
        for name, arguments in (
            ("event_add", {"title": "Ohne Tag"}),
            ("event_add", {"title": "Quatsch", "date": "morgen"}),
            ("events_get", {"from": "2099-03-09", "to": "2099-01-01"}),
            ("note_get", {"note_id": "eins"}),
            ("task_add", {"title": 5}),
            ("search", ["kein Objekt"]),
        ):
            with self.subTest(name=name, arguments=arguments):
                response = self.send("Los", calls((name, arguments)), says("Das ging nicht."))
                self.assertTrue(self.tool_result().startswith("Fehler: "))
                self.assertEqual(response.json()["actions"], [])

    def test_note_and_shopping_list(self):
        self.send(
            "Los",
            calls(
                ("note_add", {"title": "Ideen", "text": "- eins\n- zwei"}),
                ("shopping_list_add", {"items": [{"name": "Milch", "quantity": "2 l"}]}),
            ),
            says("Ok"),
        )
        note = Note.objects.get(owner=self.user)
        self.assertEqual(note.title, "Ideen")
        self.assertIn("zwei", note.plain_text)
        self.assertEqual(ShoppingItem.objects.get(owner=self.user).name, "Milch")

    def test_switched_off_area_offers_no_tools(self):
        SystemSettings.objects.update_or_create(
            pk=1, defaults={"tasks_enabled": False, "calendar_event_creation_enabled": False}
        )
        self.send("Los", calls(("task_add", {"title": "Nein"})), says("Geht nicht"))
        offered = {tool["function"]["name"] for tool in self.sent()["tools"]}
        self.assertFalse(offered & {"task_add", "tasks_get", "event_add"})
        self.assertFalse(Task.objects.exists())

    def test_every_tool_schema_names_known_arguments(self):
        for tool in ai_chat.TOOLS.values():
            parameters = tool["schema"]["function"]["parameters"]
            self.assertLessEqual(set(parameters["required"]), set(parameters["properties"]))

    def test_errors_are_told_and_nothing_is_kept(self):
        for error, text in (
            (HTTPError("url", 429, "Too Many Requests", {}, io.BytesIO()), "aufgebraucht"),
            (HTTPError("url", 500, "Oops", {}, io.BytesIO()), "nicht erreichbar"),
            (URLError("down"), "nicht erreichbar"),
            (FakeJsonResponse({"unexpected": True}), "nicht erreichbar"),
            (says("<think>hm"), "keine Antwort"),
        ):
            with self.subTest(text=text):
                response = self.send("Hallo", error)
                self.assertEqual(response.status_code, 400)
                self.assertIn(text, response.json()["error"])
        self.assertEqual(ai_chat.load_history(self.user), [])

    def test_failure_after_a_change_still_reports_it(self):
        response = self.send("Los", calls(("task_add", {"title": "Schon da"})), URLError("down"))
        self.assertTrue(response.json()["ok"])
        self.assertIn("Schon da", response.json()["actions"][0])
        self.assertIn("nicht erreichbar", response.json()["html"])

    def test_endless_tool_calls_stop(self):
        self.urlopen.side_effect = lambda *_args, **_kwargs: calls(("tasks_get", {}))
        response = self.client.post("/assistant/send/", {"message": "Los"})
        self.assertIn("zu viele Schritte", response.json()["error"])
        self.assertEqual(self.urlopen.call_count, ai_chat.MAX_ROUNDS)

    @override_settings(CLOUDFLARE_AI_CHAT_DAILY_NEURONS=50)
    def test_daily_free_allocation_is_a_hard_stop(self):
        self.send("Hallo", says("Ok", prompt_tokens=10_000, completion_tokens=100))
        self.assertEqual(cache.get(ai_chat._neuron_key()), 59)
        response = self.send("Noch mal", says("Ok"))
        self.assertIn("aufgebraucht", response.json()["error"])
        self.assertEqual(self.urlopen.call_count, 1)

    @override_settings(CLOUDFLARE_AI_CHAT_DAILY_NEURONS=100)
    def test_page_and_answers_show_what_is_left_today(self):
        """LUNORA-204"""
        page = self.client.get("/assistant/")
        self.assertContains(page, "Noch 100 % Kontingent")
        self.assertContains(page, f"{ai_chat.MESSAGES_PER_DAY} Nachrichten übrig")
        # 59 neurons (see above)
        quota = self.send("Hallo", says("Ok", prompt_tokens=10_000, completion_tokens=100)).json()["quota"]
        self.assertIn("Noch 41 % Kontingent", quota)
        self.assertIn(f"{ai_chat.MESSAGES_PER_DAY - 1} Nachrichten übrig", quota)
        self.send("Hallo", says("Ok", prompt_tokens=10_000, completion_tokens=100))
        refusal = self.send("Noch mal", says("Ok"))
        self.assertEqual(refusal.status_code, 400)
        self.assertIn("Kontingent aufgebraucht", refusal.json()["quota"])
        self.assertContains(self.client.get("/assistant/"), "Kontingent aufgebraucht")

    @override_settings(CLOUDFLARE_AI_CHAT_DAILY_NEURONS=4500)
    def test_quota_reads_zero_only_when_the_chat_really_stops(self):
        ai_chat.add_neurons(4499)
        self.assertEqual(ai_chat.quota(self.user)["percent"], 1)
        ai_chat.check_neurons()
        ai_chat.add_neurons(1)
        self.assertEqual(ai_chat.quota(self.user)["percent"], 0)
        self.assertRaises(ValidationError, ai_chat.check_neurons)

    def test_limits_per_person(self):
        self.assertEqual(self.send("  ").status_code, 400)
        self.assertEqual(self.send("x" * 2001).status_code, 400)
        cache.add(f"ai-chat-busy:{self.user.pk}", 1, 60)
        self.assertIn("noch unterwegs", self.send().json()["error"])
        cache.clear()
        with mock.patch.object(ai_chat, "MESSAGES_PER_DAY", 1):
            self.send("Eins", says("Ok"))
            self.assertEqual(self.send("Zwei").status_code, 400)
        self.assertEqual(self.urlopen.call_count, 1)
        self.assertEqual(self.send("Zu", says("Ok")).status_code, 200)

    def test_prompt_names_today(self):
        self.send("Hallo", says("Ok"))
        self.assertIn(timezone.localtime().strftime("%Y-%m"), self.sent()["messages"][0]["content"])
