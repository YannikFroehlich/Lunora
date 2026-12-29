import io
import json
import zipfile
from datetime import UTC, datetime
from unittest import mock
from urllib.error import HTTPError, URLError

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings

from app.models import AiProviderConnection, Task
from app.services import ai_chat, ai_providers
from app.services.data_export import write_user_export
from app.tests.helpers import FakeJsonResponse
from app.tests.test_ai_chat import AI, calls, says

KEY = "secret-key-12345"


def models(*names):
    return FakeJsonResponse({"data": [{"id": name} for name in names]})


def refused(code, text=""):
    return HTTPError("url", code, "No", {}, io.BytesIO(text.encode()))


@override_settings(**AI)
class AiProviderTests(TestCase):
    """LUNORA-186: the AI chat over the user's own provider and API key."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        self.client.force_login(self.user)
        self.list_request = self.patch("app.services.ai_providers.urlopen")
        self.chat_request = self.patch("app.services.ai_chat.urlopen")

    def patch(self, target):
        patcher = mock.patch(target)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def post(self, form_name, **data):
        return self.client.post(
            "/assistant/provider/", {"form_name": f"provider_{form_name}", **data}, follow=True
        )

    def connect(self, provider="gemini", *names):
        self.list_request.side_effect = [models(*(names or ("models/gemini-flash-latest",)))]
        return self.post("connect", provider=provider, api_key=f" {KEY} ")

    def send(self, *answers):
        self.chat_request.side_effect = list(answers)
        return self.client.post("/assistant/send/", {"message": "Hallo"})

    def test_key_is_checked_and_stored_encrypted(self):
        response = self.connect(
            "gemini",
            "models/gemini-2-pro",
            "models/gemini-9-flash",
            "models/gemini-10-flash",
            "models/embed-1",
        )
        self.assertContains(response, "läuft jetzt über Google Gemini")
        request = self.list_request.call_args.args[0]
        self.assertEqual(request.full_url, "https://generativelanguage.googleapis.com/v1beta/openai/models")
        self.assertEqual(request.get_header("Authorization"), f"Bearer {KEY}")
        connection = AiProviderConnection.objects.get(user=self.user)
        self.assertEqual(connection.model, "gemini-10-flash")
        self.assertNotIn(KEY, connection.api_key_encrypted)
        self.assertNotContains(response, KEY)
        self.assertNotContains(response, "embed-1")
        export = io.BytesIO()
        write_user_export(self.user, export)
        with zipfile.ZipFile(export) as archive:
            text = "".join(archive.read(name).decode("utf-8", "replace") for name in archive.namelist())
        self.assertIn("gemini-10-flash", text)
        self.assertNotIn(KEY, text)
        self.assertNotIn(connection.api_key_encrypted, text)

    def test_wrong_key_or_provider_is_refused(self):
        for provider, error, text in (
            ("openai", refused(401, f"Incorrect API key provided: {KEY}"), "nimmt deinen API-Key nicht an"),
            ("gemini", refused(400, "API key not valid"), "nimmt deinen API-Key nicht an"),
            ("mistral", URLError("down"), "nicht erreichbar"),
            ("groq", models("whisper-large"), "kein passendes Modell"),
            ("https://intern", None, "Wähl einen Anbieter"),
        ):
            with self.subTest(provider=provider):
                self.list_request.side_effect = [error]
                response = self.post("connect", provider=provider, api_key=KEY)
                self.assertContains(response, text)
                self.assertNotContains(response, KEY)
        self.list_request.reset_mock()
        self.assertContains(
            self.post("connect", provider="openai", api_key="a\nb"), "nicht nach einem API-Key"
        )
        self.list_request.assert_not_called()
        self.assertFalse(AiProviderConnection.objects.exists())

    def test_provider_specific_requests(self):
        self.connect("anthropic", "claude-haiku-9", "claude-opus-9")
        request = self.list_request.call_args.args[0]
        self.assertEqual(request.get_header("X-api-key"), KEY)
        self.assertEqual(AiProviderConnection.objects.get().model, "claude-haiku-9")
        # OpenRouter lists its models to everyone, so the key is checked at another address.
        self.list_request.side_effect = [refused(401)]
        self.assertContains(self.post("connect", provider="openrouter", api_key=KEY), "nicht an")
        self.assertEqual(self.list_request.call_args.args[0].full_url, "https://openrouter.ai/api/v1/key")
        self.connect("openai", "gpt-9-mini")
        self.send(says("Hi"))
        payload = json.loads(self.chat_request.call_args.args[0].data)
        self.assertIn("max_completion_tokens", payload)
        self.assertNotIn("max_tokens", payload)
        self.assertNotIn("temperature", payload)

    @override_settings(CLOUDFLARE_AI_CHAT_DAILY_NEURONS=0)
    def test_chat_uses_the_own_key_without_the_shared_limits(self):
        self.assertIn("aufgebraucht", self.send(says("Nein")).json()["error"])
        self.connect()
        with mock.patch.object(ai_chat, "MESSAGES_PER_DAY", 0):
            data = self.send(says("Hi", prompt_tokens=9_000_000)).json()
        self.assertTrue(data["ok"])
        self.assertNotIn("Kontingent", data["quota"])
        request = self.chat_request.call_args.args[0]
        self.assertEqual(
            request.full_url, "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
        )
        self.assertEqual(request.get_header("Authorization"), f"Bearer {KEY}")
        self.assertEqual(json.loads(request.data)["model"], "gemini-flash-latest")
        self.assertIsNone(cache.get(ai_chat._neuron_key()))
        self.assertContains(self.client.get("/assistant/"), "Google Gemini")

    def test_usage_is_counted_against_the_daily_limit(self):
        self.connect()
        self.assertContains(self.client.get("/assistant/"), "Heute 0 Anfragen")
        # Two requests: the model asked for a tool first.
        quota = self.send(calls(("tasks_get", {})), says("Hi", total_tokens=1234)).json()["quota"]
        self.assertIn("Heute 2 Anfragen", quota)
        self.assertIn("1.234 Tokens", quota)
        self.assertContains(self.post("model", model="gemini-flash-latest", daily_limit="0"), "ab 1 sein")
        self.post("model", model="gemini-flash-latest", daily_limit="10")
        self.assertContains(self.client.get("/assistant/"), "Noch 8 von 10 Anfragen")
        self.assertEqual(ai_chat.quota(self.user)["percent"], 80)
        # Another model has its own limit and its own count.
        self.post("model", model="gemini-9-pro", daily_limit="10")
        self.assertIsNone(AiProviderConnection.objects.get().daily_limit)
        self.assertContains(self.client.get("/assistant/"), "Heute 0 Anfragen")

    def test_daily_limit_is_learned_from_the_refusal(self):
        self.connect()

        def quota_error(quota_id, value):
            detail = {"violations": [{"quotaId": quota_id, "quotaValue": value}]}
            return refused(429, json.dumps([{"error": {"code": 429, "details": [detail]}}]))

        with self.assertLogs("app.services.ai_chat", "WARNING"):
            self.send(quota_error("GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "5"))
            self.assertIsNone(AiProviderConnection.objects.get().daily_limit)
            answer = self.send(quota_error("GenerateRequestsPerDayPerProjectPerModel-FreeTier", "20"))
        self.assertIn("Tageslimit von 20 Anfragen erreicht", answer.json()["quota"])
        self.assertEqual(AiProviderConnection.objects.get().daily_limit, 20)

    def test_day_of_gemini_starts_at_midnight_in_california(self):
        self.connect()
        with mock.patch("app.services.ai_providers.datetime", wraps=datetime) as clock:
            clock.now.side_effect = lambda zone: datetime(2026, 12, 29, 7, 30, tzinfo=UTC).astimezone(zone)
            self.assertEqual(ai_chat.quota(self.user)["resets_at"], "09:00")
            connection = ai_providers.connection_for(self.user)
            before = ai_providers._usage_day(connection)
            clock.now.side_effect = lambda zone: datetime(2026, 12, 29, 8, 30, tzinfo=UTC).astimezone(zone)
            self.assertNotEqual(before, ai_providers._usage_day(connection))

    def test_thought_signature_goes_back_with_the_call(self):
        self.connect()
        answer = calls(("task_add", {"title": "Neu"}))
        payload = json.loads(answer.payload)
        extra = {"google": {"thought_signature": "abc"}}
        payload["choices"][0]["message"]["tool_calls"][0]["extra_content"] = extra
        self.send(FakeJsonResponse(payload), says("Ok"))
        messages = json.loads(self.chat_request.call_args.args[0].data)["messages"]
        self.assertEqual(messages[-2]["tool_calls"][0]["extra_content"], extra)
        self.assertTrue(Task.objects.filter(title="Neu").exists())

    def test_failing_provider_is_explained_and_never_replaced(self):
        self.connect()
        for error, text in (
            (refused(401), "nimmt deinen API-Key nicht an"),
            (refused(402), "Guthaben"),
            (refused(429, "insufficient_quota"), "Guthaben"),
            (refused(429), "Limit"),
            (refused(404), "Modell"),
            (URLError("no route"), "nicht erreichbar"),
        ):
            with self.subTest(text=text), self.assertLogs("app.services.ai_chat", "WARNING") as logs:
                self.assertIn(text, self.send(error).json()["error"])
                self.assertNotIn(KEY, "".join(logs.output))
                self.assertNotIn("cloudflare", self.chat_request.call_args.args[0].full_url)
        self.chat_request.reset_mock()
        # As on the dev instance, whose copy of the data was encrypted with another secret.
        AiProviderConnection.objects.update(api_key_encrypted="unreadable")
        cache.clear()
        self.assertIn("nicht lesbar", self.send(says("Nein")).json()["error"])
        self.assertEqual(self.client.get("/assistant/provider/").status_code, 200)
        self.chat_request.assert_not_called()

    def asked_models(self):
        return [json.loads(call.args[0].data)["model"] for call in self.chat_request.call_args_list]

    def test_stand_in_answers_while_the_chosen_model_is_overloaded(self):
        chosen, stand_in = "gemini-flash-latest", "gemini-flash-lite-latest"
        for error in (TimeoutError(), refused(503)):
            with self.subTest(error=error), self.assertLogs("app.services.ai_chat", "WARNING"):
                cache.clear()
                self.connect()
                self.post("model", model=chosen, daily_limit="20")
                self.chat_request.reset_mock()
                data = self.send(error, calls(("tasks_get", {})), says("Hi", total_tokens=50)).json()
                self.assertTrue(data["ok"])
                # The second round goes to the stand-in at once.
                self.assertEqual(self.asked_models(), [chosen, stand_in, stand_in])
                first, second = (call.kwargs["timeout"] for call in self.chat_request.call_args_list[:2])
                self.assertEqual(first, 15)
                self.assertTrue(29 < second <= 30)
                self.assertIn(f"{chosen} ist überlastet, gerade antwortet {stand_in}", data["quota"])
                self.assertIn("50 Tokens", data["quota"])
                cache.delete(ai_providers._overloaded_key(ai_providers.connection_for(self.user)))
                self.assertContains(self.client.get("/assistant/"), "Noch 19 von 20 Anfragen")

    def test_overload_without_a_stand_in_is_explained(self):
        self.connect()
        with self.assertLogs("app.services.ai_chat", "WARNING"):
            self.assertIn("überlastet", self.send(TimeoutError(), TimeoutError()).json()["error"])
            self.post("model", model="gemini-flash-lite-latest")
            self.assertIn("überlastet", self.send(TimeoutError()).json()["error"])
            self.connect("groq", "gpt-oss-120b")
            self.assertIn("überlastet", self.send(TimeoutError()).json()["error"])
            # A wrong key is not the model's fault.
            self.connect()
            self.chat_request.reset_mock()
            self.assertIn("API-Key", self.send(refused(401)).json()["error"])
        self.assertEqual(self.chat_request.call_count, 1)

    def test_choose_a_model_and_disconnect(self):
        self.connect()
        self.post("model", model="gemini-9-pro")
        self.assertEqual(AiProviderConnection.objects.get().model, "gemini-9-pro")
        self.assertContains(self.post("model", model="<b>"), "gibt es nicht")
        self.assertContains(self.post("disconnect"), "Cloudflare (kostenlos)")
        self.assertFalse(AiProviderConnection.objects.exists())
        self.send(says("Hi"))
        self.assertIn("cloudflare", self.chat_request.call_args.args[0].full_url)

    def test_connection_belongs_to_one_user(self):
        self.connect()
        other = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        self.assertTrue(ai_providers.target_for(other).shared)
        self.client.force_login(other)
        self.post("disconnect")
        self.assertTrue(AiProviderConnection.objects.filter(user=self.user).exists())
