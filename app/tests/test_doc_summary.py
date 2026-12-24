import json
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from app.models import AiProviderConnection, DocSpace, Note
from app.services import doc_summary, docs
from app.services.ai_providers import encrypt_token
from app.services.notes import share_note
from app.tests.helpers import FakeJsonResponse

AI = {"CLOUDFLARE_AI_ACCOUNT_ID": "acc", "CLOUDFLARE_AI_API_TOKEN": "token"}
BUTTON = "Mit KI zusammenfassen"


@override_settings(**AI)
class DocSummaryTests(TestCase):
    """LUNORA-188: AI summary of a documentation page."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.mira = User.objects.create_user("mira", "mira@example.com", "secret-12345")
        self.lukas = User.objects.create_user("lukas", "lukas@example.com", "secret-12345")
        self.space = DocSpace.objects.create(owner=self.mira, name="Serverraum")
        self.page = self.make_page("Backup", "## Ablauf\n\nJede Nacht um 03:00 läuft restic.")
        self.client.force_login(self.mira)
        patcher = mock.patch("app.services.ai_text.urlopen")
        self.addCleanup(patcher.stop)
        self.urlopen = patcher.start()
        self.urlopen.return_value = FakeJsonResponse(
            {"result": {"response": "Es geht um <b>Backups</b>.\n\n- **03:00** täglich"}}
        )

    def make_page(self, title, markdown):
        return docs.create_page(self.mira, title=title, location=f"space-{self.space.pk}", markdown=markdown)

    def post(self, form_name="page_summarize", page=None):
        page = page or self.page
        return self.client.post(
            reverse("docs_action"), {"form_name": form_name, "page_id": page.pk}, follow=True
        )

    def view(self):
        return self.client.get(reverse("doc_page", args=[self.page.pk]))

    def test_summary_stands_above_the_unchanged_text(self):
        self.assertContains(self.view(), BUTTON)
        document = self.page.note.document
        response = self.post()
        self.assertContains(response, "<strong>03:00</strong> täglich")
        self.assertNotContains(response, "<b>Backups</b>")
        self.assertContains(response, "über Cloudflare")
        self.assertNotContains(response, BUTTON)
        prompt = json.loads(self.urlopen.call_args.args[0].data)["messages"][1]["content"]
        self.assertIn("Backup", prompt)
        self.assertIn("Jede Nacht um 03:00 läuft restic.", prompt)
        self.page.note.refresh_from_db()
        self.assertEqual(self.page.note.document, document)
        self.assertContains(self.post("summary_discard"), BUTTON)

    def test_summary_disappears_when_the_text_changes(self):
        self.post()
        Note.objects.filter(pk=self.page.note_id).update(plain_text="Ganz anders")
        self.assertContains(self.view(), BUTTON)

    def test_readers_get_their_own_summary_and_strangers_none(self):
        self.post()
        self.client.force_login(self.lukas)
        self.urlopen.reset_mock()
        self.assertEqual(self.post().status_code, 404)
        self.urlopen.assert_not_called()
        share_note(self.mira, self.page.note_id, self.lukas.pk, "reader")
        self.assertContains(self.view(), BUTTON)
        self.assertContains(self.post(), "Zusammenfassung ausblenden")

    def test_own_provider_and_long_pages(self):
        AiProviderConnection.objects.create(
            user=self.mira, provider="openai", model="gpt-9", api_key_encrypted=encrypt_token("my-own-key")
        )
        self.urlopen.return_value = FakeJsonResponse({"choices": [{"message": {"content": "Kurz"}}]})
        with mock.patch.object(doc_summary, "OWN_MAX_CHARS", 20):
            response = self.post()
        self.assertContains(response, "über OpenAI")
        self.assertContains(response, "nur der Anfang")
        self.assertEqual(
            self.urlopen.call_args.args[0].full_url, "https://api.openai.com/v1/chat/completions"
        )

    def test_empty_page_missing_provider_and_errors(self):
        empty = self.make_page("Leer", "")
        self.assertContains(self.post(page=empty), "noch leer")
        self.urlopen.assert_not_called()
        self.urlopen.side_effect = TimeoutError
        self.assertContains(self.post(), "gerade nicht verfügbar")
        with override_settings(CLOUDFLARE_AI_API_TOKEN=""):
            self.assertNotContains(self.view(), BUTTON)
