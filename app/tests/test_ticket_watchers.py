from django.contrib.auth.models import User
from django.test import TestCase

from app.models import Task, TaskComment, TaskList, TicketWatcher, UserNotification
from app.services.data_export import _tasks
from app.services.notifications import materialize_task_comment_notification
from app.services.tasks import add_task_comment, set_task_status
from app.services.ticket_watchers import notify_watchers, watcher_ids


class TicketWatcherTests(TestCase):
    """LUNORA-97: watching tickets and bundled notifications."""

    def setUp(self):
        self.ada = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        self.bob = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        self.eve = User.objects.create_user("eve", "eve@example.com", "pw-123456789")
        self.project = TaskList.objects.create(owner=self.ada, name="Lunora", key="LUNORA")
        self.ticket = Task.objects.create(
            user=self.ada, title="Watcher", task_list=self.project, assignee=self.bob
        )
        self.client.force_login(self.ada)

    def _watch_rows(self, user):
        return UserNotification.objects.filter(recipient=user, kind=UserNotification.KIND_TICKET_WATCH)

    def test_owner_and_assignee_watch_and_own_changes_stay_quiet(self):
        self.assertEqual(watcher_ids(self.ticket), {self.ada.pk, self.bob.pk})
        set_task_status(self.bob, self.ticket.pk, Task.STATUS_IN_PROGRESS)
        row = self._watch_rows(self.ada).get()
        self.assertEqual(row.url, f"/browse/{self.ticket.key}/")
        self.assertIn("Status Offen → In Arbeit", row.body)
        self.assertFalse(self._watch_rows(self.bob).exists())

    def test_changes_are_bundled_until_read(self):
        set_task_status(self.bob, self.ticket.pk, Task.STATUS_IN_PROGRESS)
        set_task_status(self.bob, self.ticket.pk, Task.STATUS_IN_REVIEW)
        row = self._watch_rows(self.ada).get()
        self.assertTrue(row.body.split("\n")[0].endswith("Status In Arbeit → In Review"))
        self.assertIn("Offen → In Arbeit", row.body)
        row.read_at = row.created_at
        row.save()
        set_task_status(self.bob, self.ticket.pk, Task.STATUS_DONE)
        self.assertEqual(self._watch_rows(self.ada).count(), 2)

    def test_unwatch_sticks_even_after_commenting(self):
        response = self.client.post(
            "/tasks/", {"form_name": "ticket_watch", "task_id": self.ticket.pk, "watching": "0"}
        )
        self.assertEqual(response.status_code, 302)
        add_task_comment(self.ada, self.ticket.pk, "Noch was")
        self.assertNotIn(self.ada.pk, watcher_ids(self.ticket))
        set_task_status(self.bob, self.ticket.pk, Task.STATUS_IN_PROGRESS)
        self.assertFalse(self._watch_rows(self.ada).exists())

    def test_watch_only_visible_tickets_and_bulk(self):
        hidden = Task.objects.create(
            user=self.eve,
            title="Geheim",
            task_list=TaskList.objects.create(owner=self.eve, name="Eve", key="EVE"),
        )
        self.client.post("/tasks/", {"form_name": "ticket_watch", "task_id": hidden.pk, "watching": "1"})
        self.assertFalse(TicketWatcher.objects.filter(task=hidden).exists())
        self.client.post(
            "/tasks/",
            {"form_name": "task_bulk", "bulk_action": "unwatch", "task_ids": [self.ticket.pk, hidden.pk]},
        )
        self.assertEqual(
            list(TicketWatcher.objects.values_list("task_id", "is_watching")), [(self.ticket.pk, False)]
        )

    def test_comment_reaches_watchers_who_are_not_involved_once(self):
        # A former assignee keeps watching through their row even though they lost access... until
        # visibility is checked: invisible watchers get nothing.
        TicketWatcher.objects.create(task=self.ticket, user=self.eve)
        comment = TaskComment.objects.create(task=self.ticket, author=self.bob, body="Fertig?")
        materialize_task_comment_notification(comment)
        self.assertFalse(self._watch_rows(self.eve).exists())
        # Ada is involved and gets the normal comment notification, not a second watch row.
        self.assertTrue(UserNotification.objects.filter(recipient=self.ada, kind="task_comment").exists())
        self.assertFalse(self._watch_rows(self.ada).exists())

    def test_github_actor_and_page_and_export(self):
        notify_watchers(self.ticket, None, "Status Offen → In Review")
        self.assertTrue(self._watch_rows(self.ada).get().body.startswith("GitHub: "))
        page = self.client.get(f"/browse/{self.ticket.key}/")
        self.assertContains(page, "Nicht mehr beobachten")
        self.assertContains(page, "Beobachter")
        add_task_comment(self.ada, self.ticket.pk, "Hallo")
        self.assertEqual(
            _tasks(self.ada)["watching"], [{"key": self.ticket.key, "title": "Watcher", "watching": True}]
        )
