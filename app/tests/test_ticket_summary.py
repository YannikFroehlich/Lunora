import io
import json
from unittest import mock
from urllib.error import HTTPError

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings

from app.models import Task, TaskComment, TaskList

AI = {"CLOUDFLARE_AI_ACCOUNT_ID": "acc", "CLOUDFLARE_AI_API_TOKEN": "token"}


def answer(payload):
    response = mock.MagicMock()
    response.__enter__.return_value.read.return_value = json.dumps(payload).encode()
    return response


class TicketSummaryTests(TestCase):
    """LUNORA-172: AI summary of a ticket as an assistant comment."""

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        self.client.force_login(self.user)
        project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        self.task = Task.objects.create(
            user=self.user, title="Login", task_list=project, description="Kaputt"
        )
        TaskComment.objects.create(task=self.task, author=self.user, body="Wir nehmen Variante B.")

    def summarize(self):
        return self.client.post("/tasks/", {"form_name": "ticket_summarize", "task_id": self.task.pk})

    def test_hidden_without_configuration(self):
        self.assertNotContains(self.client.get("/browse/LUNORA-1/"), "Mit KI zusammenfassen")
        self.summarize()
        self.assertEqual(self.task.comments.count(), 1)

    @override_settings(**AI)
    @mock.patch("app.services.ticket_summary.urlopen")
    def test_summary_becomes_an_assistant_comment(self, urlopen):
        urlopen.return_value = answer(
            {"result": {"response": "**Ziel**\n- Login reparieren"}, "success": True}
        )
        self.assertContains(self.client.get("/browse/LUNORA-1/"), "Mit KI zusammenfassen")
        self.summarize()
        comment = self.task.comments.latest("id")
        self.assertTrue(comment.via_assistant)
        self.assertEqual(comment.body, "**KI-Zusammenfassung**\n\n**Ziel**\n- Login reparieren")
        request = urlopen.call_args.args[0]
        self.assertIn("/accounts/acc/ai/run/@cf/", request.full_url)
        self.assertEqual(request.get_header("Authorization"), "Bearer token")
        prompt = json.loads(request.data)["messages"][1]["content"]
        self.assertIn("Ticket LUNORA-1: Login", prompt)
        self.assertIn("Wir nehmen Variante B.", prompt)

    @override_settings(**AI)
    @mock.patch("app.services.ticket_summary.urlopen")
    def test_throttle_errors_and_openai_style_answers(self, urlopen):
        urlopen.return_value = answer({"result": {"choices": [{"message": {"content": "Kurz"}}]}})
        self.summarize()
        self.summarize()  # within 30 seconds: refused, no second request
        self.assertEqual(urlopen.call_count, 1)
        self.assertTrue(self.task.comments.filter(body__endswith="Kurz").exists())
        cache.clear()
        urlopen.side_effect = HTTPError("url", 429, "Too Many Requests", {}, io.BytesIO())
        response = self.summarize()
        self.assertEqual(self.task.comments.count(), 2)
        self.assertEqual(response.status_code, 302)

    @override_settings(**AI)
    def test_only_visible_tickets(self):
        other = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        self.client.force_login(other)
        with mock.patch("app.services.ticket_summary.urlopen") as urlopen:
            self.summarize()
        urlopen.assert_not_called()
