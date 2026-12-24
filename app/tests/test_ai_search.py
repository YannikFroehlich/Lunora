import json
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings

from app.models import DocSpace, SystemSettings, Task, TaskComment, TaskList
from app.services import ai_search, docs
from app.tests.helpers import FakeJsonResponse
from app.tests.test_ai_chat import AI

QUESTION = "Was war nochmal mit dem Login-Bug?"
BUTTON = "Als Frage an die KI"


def says(text):
    return FakeJsonResponse({"result": {"response": text}})


@override_settings(**AI)
class AiSearchTests(TestCase):
    """LUNORA-190: the AI answers questions from tickets and documentation pages."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        self.other = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        self.ticket = self.make_ticket(
            self.user, "LUN", "Anmeldung kaputt", "Der Login-Bug trat mit Safari auf."
        )
        TaskComment.objects.create(task=self.ticket, author=self.user, body="Lag am SameSite-Cookie.")
        self.make_ticket(self.other, "GEHEIM", "Login-Bug bei Bob", "Streng geheim")
        space = DocSpace.objects.create(owner=self.user, name="Technik")
        self.page = docs.create_page(
            self.user, title="Cookies", location=f"space-{space.pk}", markdown="SameSite steht auf Lax."
        )
        self.client.force_login(self.user)
        patcher = mock.patch("app.services.ai_text.urlopen")
        self.addCleanup(patcher.stop)
        self.urlopen = patcher.start()

    def make_ticket(self, user, key, title, description):
        project = TaskList.objects.create(owner=user, name=key, key=key)
        return Task.objects.create(user=user, task_list=project, title=title, description=description)

    def ask(self, *answers, question=QUESTION, **data):
        self.urlopen.side_effect = list(answers)
        return self.client.post("/search/ask/", {"q": question, **data}, follow=True)

    def prompt(self):
        return json.loads(self.urlopen.call_args.args[0].data)["messages"][1]["content"]

    def test_answer_with_linked_sources(self):
        page = self.client.get("/search/", {"q": QUESTION})
        self.assertContains(page, BUTTON)
        self.urlopen.assert_not_called()
        response = self.ask(
            says("Login\nCookie"), says("Es lag am **Cookie** [1]. Mehr dazu [2, 1]. Unklar [9].")
        )
        self.assertContains(response, "<strong>Cookie</strong>")
        self.assertContains(response, 'class="search-answer-ref" href="/browse/LUN-1/"', count=2)
        self.assertContains(
            response, f'class="search-answer-ref" href="/docs/pages/{self.page.pk}/"', count=1
        )
        self.assertContains(response, "Unklar [9]")
        self.assertContains(response, "Quellen")
        prompt = self.prompt()
        self.assertIn(QUESTION, prompt)
        self.assertIn("Lag am SameSite-Cookie.", prompt)
        self.assertIn("SameSite steht auf Lax.", prompt)
        self.assertNotIn("geheim", prompt.lower())
        # Only for the person who asked, and gone when put away.
        self.assertContains(self.ask(form_name="answer_discard"), BUTTON)

    def test_only_cited_sources_are_listed(self):
        response = self.ask(says("Cookie"), says("Safari [1]."))
        self.assertEqual([source["number"] for source in response.context["answer"]["sources"]], [1])

    def test_answers_stay_private(self):
        self.ask(says("Login"), says("Safari [1]."))
        self.client.force_login(self.other)
        self.assertContains(self.client.get("/search/", {"q": QUESTION}), BUTTON)

    def test_own_words_do_when_the_first_request_fails(self):
        self.assertContains(self.ask(TimeoutError(), says("Safari [1].")), "Safari")

    def test_named_ticket_comes_first(self):
        self.ask(says("Status"), says("Offen [1]."), question="Wie steht es um LUN-1 und die Cookies?")
        self.assertIn("[1] Status: Offen\nTicket LUN-1", self.prompt())

    def test_nothing_found_asks_only_once(self):
        response = self.ask(says("Quantenphysik"), question="Wieso Quantenphysik?")
        self.assertContains(response, "nichts gefunden")
        self.assertEqual(self.urlopen.call_count, 1)

    def test_errors_and_throttle(self):
        self.assertContains(self.ask(TimeoutError(), TimeoutError()), "gerade nicht verfügbar")
        self.assertContains(self.ask(), "Bitte warte einen Moment")
        self.assertEqual(self.urlopen.call_count, 2)

    def test_markup_and_ticket_titles_stay_harmless(self):
        self.ticket.title = 'A [1] " onmouseover="x'
        self.ticket.save()
        response = self.ask(says("Login"), says("<img src=x> Siehe LUN-1 [1]"))
        self.assertNotContains(response, "<img src=x>")
        self.assertNotContains(response, '" onmouseover="x')

    def test_hidden_without_provider_or_areas(self):
        with override_settings(CLOUDFLARE_AI_API_TOKEN=""):
            self.assertNotContains(self.client.get("/search/", {"q": QUESTION}), BUTTON)
            self.ask()
        SystemSettings.objects.update_or_create(pk=1, defaults={"docs_enabled": False})
        self.assertContains(self.client.get("/search/", {"q": QUESTION}), BUTTON)
        self.ask(says("Cookie"), says("Safari [1]."))
        self.assertNotIn("Doku-Seite", self.prompt())

    def test_long_texts_keep_the_passages_with_the_terms(self):
        text = "Anfang " + "x" * 5000 + " wichtiger Cookie " + "y" * 5000
        excerpt = ai_search._excerpt(text, ["cookie"], 1500)
        self.assertLess(len(excerpt), 1600)
        self.assertIn("Anfang", excerpt)
        self.assertIn("Cookie", excerpt)
