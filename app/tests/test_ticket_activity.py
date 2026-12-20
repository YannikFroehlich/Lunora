from django.contrib.auth.models import User
from django.test import TestCase

from app.models import Task, TaskComment, TaskList, TicketEvent


class TicketActivityTests(TestCase):
    """LUNORA-135: the "Alle" activity filter and quoting comments."""

    def setUp(self):
        self.ada = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        project = TaskList.objects.create(owner=self.ada, name="Lunora", key="LUNORA")
        self.ticket = Task.objects.create(user=self.ada, title="Filter", task_list=project)
        TicketEvent.objects.create(
            task=self.ticket, actor=self.ada, field="status", old_value="Offen", new_value="Erledigt"
        )
        TaskComment.objects.create(task=self.ticket, author=self.ada, body='Zeile 1\nZeile "2"')
        self.client.force_login(self.ada)

    def test_all_tab_shows_comments_and_history_in_order(self):
        response = self.client.get(f"/browse/{self.ticket.key}/?activity=all")
        self.assertEqual(response.context["activity"], "all")
        kinds = ["comment" if "comment" in entry else "event" for entry in response.context["activity_items"]]
        self.assertEqual(kinds, ["event", "comment"])
        html = response.content.decode()
        self.assertIn('data-activity-tab="all" aria-current="page"', html)
        self.assertIn("ticket-feed-old", html)
        self.assertIn('name="body"', html)
        self.assertIn(f'value="/browse/{self.ticket.key}/?activity=all#ticket-activity"', html)

    def test_tabs_keep_their_content(self):
        comments = self.client.get(f"/browse/{self.ticket.key}/?activity=comments").content.decode()
        self.assertNotIn("ticket-feed-old", comments)
        history = self.client.get(f"/browse/{self.ticket.key}/?activity=history").content.decode()
        self.assertNotIn("data-comment-quote", history)
        self.assertEqual(
            self.client.get(f"/browse/{self.ticket.key}/?activity=x").context["activity"], "comments"
        )

    def test_quote_button_carries_the_raw_comment(self):
        response = self.client.get(f"/browse/{self.ticket.key}/")
        self.assertContains(response, 'data-comment-quote="Zeile 1\nZeile &quot;2&quot;"')
        self.assertContains(response, "data-comment-new")
