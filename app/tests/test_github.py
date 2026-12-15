import hashlib
import hmac
import io
import json
import zipfile

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from app.models import AuditLogEntry, ProjectRepository, Task, TaskList, TicketDevItem, TicketEvent
from app.services.data_export import write_user_export
from app.services.github_integration import save_repository, ticket_numbers
from app.services.trash import restore_item, trash_task


class GitHubIntegrationTests(TestCase):
    """LUNORA-102: commits, branches and pull requests from a signed GitHub webhook."""

    def setUp(self):
        self.owner = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        self.project = TaskList.objects.create(owner=self.owner, name="Lunora")
        self.ticket = Task.objects.create(user=self.owner, task_list=self.project, title="GitHub anbinden")
        self.other = Task.objects.create(user=self.owner, task_list=self.project, title="Board")
        self.repository, _ = save_repository(
            self.owner,
            self.project.pk,
            full_name="https://github.com/ada/lunora.git",
            auto_status=True,
            test_branch="develop",
            release_branch="main",
        )
        self.url = reverse("github_webhook", args=[self.repository.webhook_id])

    def deliver(self, event, payload, *, secret=None):
        body = json.dumps(payload).encode()
        key = (secret or self.repository.webhook_secret).encode()
        signature = "sha256=" + hmac.new(key, body, hashlib.sha256).hexdigest()
        return self.client.post(
            self.url,
            body,
            content_type="application/json",
            headers={"X-GitHub-Event": event, "X-Hub-Signature-256": signature},
        )

    def repo(self):
        return {"full_name": "ada/lunora", "html_url": "https://github.com/ada/lunora"}

    def push(self, branch, *messages, created=False):
        return {
            "ref": f"refs/heads/{branch}",
            "created": created,
            "deleted": False,
            "repository": self.repo(),
            "sender": {"login": "ada"},
            "commits": [
                {
                    "id": f"{index:040x}",
                    "message": message,
                    "url": f"https://github.com/ada/lunora/commit/{index:040x}",
                    "timestamp": "2026-12-15T10:00:00+01:00",
                    "author": {"name": "Ada", "username": "ada"},
                }
                for index, message in enumerate(messages, start=1)
            ],
        }

    def pull(self, action, *, merged=False, base="develop", title="Add webhook (LUNORA-1)", body=""):
        return {
            "action": action,
            "repository": self.repo(),
            "pull_request": {
                "number": 7,
                "title": title,
                "body": body,
                "state": "closed" if action == "closed" else "open",
                "merged": merged,
                "draft": False,
                "html_url": "https://github.com/ada/lunora/pull/7",
                "head": {"ref": "feature/x"},
                "base": {"ref": base},
                "user": {"login": "ada"},
                "updated_at": "2026-12-15T11:00:00Z",
                "merged_at": "2026-12-15T11:00:00Z" if merged else None,
            },
        }

    def test_the_repository_name_is_normalized_and_checked(self):
        self.assertEqual(self.repository.full_name, "ada/lunora")
        self.assertEqual(len(self.repository.webhook_secret), 64)
        with self.assertRaises(ValidationError):
            save_repository(self.owner, self.project.pk, full_name="nur-ein-name")

    def test_keys_are_found_in_any_case_and_inside_branch_names(self):
        self.assertEqual(
            ticket_numbers("LUNORA", "Fix lunora-12 and LUNORA-3", "feature/LUNORA-12-x"), [12, 3]
        )
        self.assertEqual(ticket_numbers("LUNORA", "XLUNORA-5 LUNORA-55a"), [])

    def test_a_delivery_without_the_right_signature_is_refused(self):
        response = self.deliver("push", self.push("feature", "LUNORA-1 work"), secret="wrong")
        self.assertEqual(response.status_code, 401)
        self.assertFalse(TicketDevItem.objects.exists())
        unsigned = self.client.post(self.url, b"{}", content_type="application/json")
        self.assertEqual(unsigned.status_code, 401)
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_ping_and_pushes_link_commits_to_the_named_tickets(self):
        self.assertEqual(self.deliver("ping", {"zen": "x"}).json(), {"status": "pong"})
        response = self.deliver("push", self.push("lunora-2-board", "Start LUNORA-1\n\nDetails", "Tidy up"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["linked"], 3)
        first = TicketDevItem.objects.get(task=self.ticket)
        self.assertEqual(
            (first.kind, first.title, first.branch, first.author),
            ("commit", "Start LUNORA-1", "lunora-2-board", "ada"),
        )
        # The branch name names LUNORA-2, so both commits are on it.
        self.assertEqual(TicketDevItem.objects.filter(task=self.other, kind="commit").count(), 2)
        # Delivering the same push again adds nothing.
        self.assertEqual(
            self.deliver("push", self.push("lunora-2-board", "Start LUNORA-1")).json()["linked"], 0
        )
        self.repository.refresh_from_db()
        self.assertEqual(self.repository.last_event, "push")

    def test_a_push_of_another_repository_is_ignored(self):
        payload = self.push("feature", "LUNORA-1")
        payload["repository"] = {"full_name": "eve/other"}
        self.assertEqual(self.deliver("push", payload).json(), {"status": "other_repository"})
        self.assertFalse(TicketDevItem.objects.exists())

    def test_branches_appear_and_are_marked_deleted(self):
        self.deliver("create", {"ref_type": "branch", "ref": "LUNORA-1-hook", "repository": self.repo()})
        branch = TicketDevItem.objects.get(task=self.ticket, kind="branch")
        self.assertEqual(branch.url, "https://github.com/ada/lunora/tree/LUNORA-1-hook")
        self.deliver("delete", {"ref_type": "branch", "ref": "LUNORA-1-hook", "repository": self.repo()})
        branch.refresh_from_db()
        self.assertEqual(branch.state, "deleted")

    def test_a_merged_pull_request_moves_its_tickets_forward_but_never_back(self):
        self.deliver("pull_request", self.pull("opened"))
        item = TicketDevItem.objects.get(task=self.ticket, kind="pull")
        self.assertEqual((item.ref, item.state, item.base_branch), ("7", "open", "develop"))
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.stage, "open")

        self.assertEqual(self.deliver("pull_request", self.pull("closed", merged=True)).json()["moved"], 1)
        item.refresh_from_db()
        self.ticket.refresh_from_db()
        self.assertEqual((item.state, self.ticket.stage), ("merged", "in_test"))
        event = TicketEvent.objects.get(task=self.ticket, field="status")
        self.assertEqual((event.via_github, event.actor, event.new_value), (True, None, "In Test"))

        release = self.pull(
            "closed", merged=True, base="main", title="Release", body="- LUNORA-1\n- LUNORA-2"
        )
        self.deliver("pull_request", release)
        self.ticket.refresh_from_db()
        self.other.refresh_from_db()
        self.assertTrue(self.ticket.is_done)
        self.assertEqual(self.other.stage, "done")
        # A later merge into develop doesn't take a done ticket back.
        self.deliver("pull_request", self.pull("closed", merged=True))
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.stage, "done")

    def test_direct_pushes_to_the_test_branch_move_tickets_only_with_auto_status(self):
        self.deliver("push", self.push("develop", "Fix LUNORA-1"))
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.stage, "in_test")
        self.repository.auto_status = False
        self.repository.save()
        self.deliver("push", self.push("main", "Fix LUNORA-2"))
        self.other.refresh_from_db()
        self.assertEqual(self.other.stage, "open")
        self.assertTrue(TicketDevItem.objects.filter(task=self.other).exists())

    def test_closed_unmerged_pull_requests_move_nothing(self):
        self.deliver("pull_request", self.pull("closed"))
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.stage, "open")
        self.assertEqual(TicketDevItem.objects.get(task=self.ticket).state, "closed")

    def test_the_ticket_page_shows_the_development_block(self):
        self.deliver("pull_request", self.pull("closed", merged=True))
        self.deliver("push", self.push("feature", "LUNORA-1 <script>x</script>"))
        self.client.force_login(self.owner)
        response = self.client.get(reverse("ticket_detail", args=["LUNORA-1"]))
        self.assertContains(response, "Entwicklung")
        self.assertContains(response, 'href="https://github.com/ada/lunora/pull/7"')
        self.assertContains(response, "Gemerged")
        self.assertContains(response, "1 Commit")
        self.assertContains(response, "&lt;script&gt;")
        self.assertNotContains(response, "<script>x</script>")
        history = self.client.get(reverse("ticket_detail", args=["LUNORA-1"]), {"activity": "history"})
        self.assertContains(history, "<strong>GitHub</strong>", html=False)

    def test_only_the_owner_manages_the_link_and_sees_the_secret(self):
        self.client.force_login(self.owner)
        overview = self.client.get(reverse("ticket_project", args=["LUNORA"]))
        self.assertContains(overview, self.repository.webhook_secret)
        self.assertContains(overview, self.url)
        old = self.repository.webhook_secret
        self.client.post(
            reverse("tasks"), {"form_name": "project_github_secret", "task_list_id": self.project.pk}
        )
        self.repository.refresh_from_db()
        self.assertNotEqual(self.repository.webhook_secret, old)
        self.assertTrue(AuditLogEntry.objects.filter(action=AuditLogEntry.ACTION_GITHUB_WEBHOOK).exists())
        self.assertFalse(
            AuditLogEntry.objects.filter(summary__contains=self.repository.webhook_secret).exists()
        )

        eve = User.objects.create_user("eve", "eve@example.com", "pw-123456789")
        self.client.force_login(eve)
        self.client.post(
            reverse("tasks"), {"form_name": "project_github_remove", "task_list_id": self.project.pk}
        )
        self.client.post(
            reverse("tasks"),
            {"form_name": "project_github_save", "task_list_id": self.project.pk, "full_name": "eve/evil"},
        )
        self.repository.refresh_from_db()
        self.assertEqual(self.repository.full_name, "ada/lunora")

        self.client.force_login(self.owner)
        self.client.post(
            reverse("tasks"), {"form_name": "project_github_remove", "task_list_id": self.project.pk}
        )
        self.assertFalse(ProjectRepository.objects.exists())
        self.assertEqual(self.client.post(self.url, b"{}", content_type="application/json").status_code, 404)

    def test_export_and_trash_keep_the_items_but_never_the_secret(self):
        self.deliver("push", self.push("feature", "LUNORA-1 work"))
        buffer = io.BytesIO()
        write_user_export(self.owner, buffer)
        with zipfile.ZipFile(buffer) as archive:
            export = "".join(
                archive.read(name).decode() for name in archive.namelist() if name.endswith(".json")
            )
        self.assertIn("ada/lunora", export)
        self.assertIn("LUNORA-1 work", export)
        self.assertNotIn(self.repository.webhook_secret, export)
        self.assertNotIn(str(self.repository.webhook_id), export)
        item = trash_task(self.owner, self.ticket.pk)
        self.assertFalse(TicketDevItem.objects.exists())
        restore_item(self.owner, item.pk)
        self.assertEqual(TicketDevItem.objects.count(), 1)

    def test_the_webhook_answers_disabled_when_tickets_are_off(self):
        from app.services.system_settings import get_system_settings

        settings = get_system_settings()
        settings.tasks_enabled = False
        settings.save()
        self.assertEqual(self.deliver("ping", {}).status_code, 503)
