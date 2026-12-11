from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase

from app.models import Profile, Task, TaskList, suggest_project_key
from app.services.tasks import create_task_list, dashboard_open_tasks, find_ticket, set_task_status
from app.services.user_preferences import localtime_for_user


class ProjectKeyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")

    def test_keys_come_from_the_name_and_stay_unique(self):
        self.assertEqual(TaskList.objects.create(owner=self.user, name="Lunora").key, "LUNORA")
        self.assertEqual(TaskList.objects.create(owner=self.user, name="Lunora App").key, "LUNORA2")
        self.assertEqual(suggest_project_key("Gärten & Höfe"), "GAERTE")
        self.assertEqual(suggest_project_key("42"), "PX")

    def test_create_checks_a_given_key(self):
        project = create_task_list(self.user, name="RoundRush", key="rrush")
        self.assertEqual(project.key, "RRUSH")
        for key in ("R", "1ABC", "TOO-LONG", "ABCDEFGHIJK"):
            with self.assertRaises(ValidationError):
                create_task_list(self.user, name=f"Projekt {key}", key=key)
        with self.assertRaisesMessage(ValidationError, "Den Schlüssel RRUSH gibt es schon."):
            create_task_list(self.user, name="Anderes", key="RRUSH")


class TicketNumberTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        self.lunora = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        self.rush = TaskList.objects.create(owner=self.user, name="RoundRush", key="RRUSH")

    def test_tickets_are_numbered_per_project(self):
        first = Task.objects.create(user=self.user, title="Eins", task_list=self.lunora)
        second = Task.objects.create(user=self.user, title="Zwei", task_list=self.lunora)
        other = Task.objects.create(user=self.user, title="Drei", task_list=self.rush)
        inbox = Task.objects.create(user=self.user, title="Privat")
        self.assertEqual(
            [first.key, second.key, other.key, inbox.key], ["LUNORA-1", "LUNORA-2", "RRUSH-1", ""]
        )
        # Saving again keeps the number.
        first.title = "Eins!"
        first.save()
        first.refresh_from_db()
        self.assertEqual(first.number, 1)

    def test_moving_a_ticket_gives_it_a_new_key_and_takes_subtasks_along(self):
        ticket = Task.objects.create(user=self.user, title="Wandert", task_list=self.lunora)
        subtask = Task.objects.create(user=self.user, title="Teil", parent=ticket)
        self.assertEqual(subtask.key, "LUNORA-2")
        ticket = Task.objects.get(pk=ticket.pk)
        ticket.task_list = self.rush
        ticket.save(update_fields=["task_list"])
        subtask.refresh_from_db()
        self.assertEqual((ticket.key, subtask.key), ("RRUSH-1", "RRUSH-2"))
        ticket.task_list = None
        ticket.save()
        ticket.refresh_from_db()
        self.assertIsNone(ticket.number)
        # The project's counter never goes back, so old keys are never reused.
        self.assertEqual(
            Task.objects.create(user=self.user, title="Neu", task_list=self.lunora).key, "LUNORA-3"
        )

    def test_stage_and_flags_stay_in_step(self):
        ticket = Task.objects.create(user=self.user, title="Fluss", task_list=self.lunora)
        set_task_status(self.user, ticket.pk, Task.STATUS_IN_TEST)
        ticket.refresh_from_db()
        self.assertEqual((ticket.status, ticket.is_in_progress, ticket.is_done), ("in_test", True, False))
        set_task_status(self.user, ticket.pk, Task.STATUS_DONE)
        ticket.refresh_from_db()
        self.assertEqual((ticket.status, ticket.is_in_progress, ticket.is_done), ("done", False, True))
        self.assertIsNotNone(ticket.completed_at)
        # Writers that only know is_done still leave a fitting stage.
        legacy = Task.objects.create(user=self.user, title="Alt", is_done=True)
        self.assertEqual(legacy.status, Task.STATUS_DONE)

    def test_find_ticket_ignores_case_and_foreign_tickets(self):
        ticket = Task.objects.create(user=self.user, title="Suche", task_list=self.lunora)
        stranger = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        self.assertEqual(find_ticket(self.user, "lunora-1"), ticket)
        self.assertIsNone(find_ticket(stranger, "LUNORA-1"))
        self.assertIsNone(find_ticket(self.user, "LUNORA-9"))
        self.assertIsNone(find_ticket(self.user, "kein schlüssel"))


class TicketPageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        Profile.objects.create(user=self.user, display_name="Ada")
        self.client.force_login(self.user)
        self.project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        self.epic = Task.objects.create(
            user=self.user, title="Tickets", task_list=self.project, kind=Task.KIND_EPIC
        )

    def test_ticket_page_shows_details_and_epic_items(self):
        story = Task.objects.create(
            user=self.user, title="Schlüssel", task_list=self.project, kind=Task.KIND_STORY, epic=self.epic
        )
        Task.objects.create(user=self.user, title="Migration", parent=story)
        response = self.client.get("/browse/LUNORA-1/")
        self.assertContains(response, "Tickets in diesem Epic")
        self.assertContains(response, 'href="/browse/LUNORA-2/"')
        response = self.client.get("/browse/lunora-2/")
        self.assertRedirects(response, "/browse/LUNORA-2/")
        response = self.client.get("/browse/LUNORA-2/")
        self.assertContains(response, "Migration")
        self.assertContains(response, "LUNORA-3")
        self.assertEqual(self.client.get("/browse/LUNORA-99/").status_code, 404)

    def test_status_change_from_the_ticket_page_returns_there(self):
        response = self.client.post(
            "/tasks/",
            {
                "form_name": "task_status",
                "task_id": self.epic.pk,
                "status": "in_review",
                "return_to": "/browse/LUNORA-1/",
            },
        )
        self.assertRedirects(response, "/browse/LUNORA-1/", fetch_redirect_response=False)
        self.epic.refresh_from_db()
        self.assertEqual(self.epic.status, Task.STATUS_IN_REVIEW)

    def test_add_form_takes_kind_and_epic_of_the_same_project_only(self):
        other = TaskList.objects.create(owner=self.user, name="Haus", key="HAUS")
        self.client.post(
            "/tasks/",
            {
                "form_name": "task_add",
                "title": "Fehler",
                "task_list": self.project.pk,
                "kind": "bug",
                "epic": self.epic.pk,
            },
        )
        bug = Task.objects.get(title="Fehler")
        self.assertEqual((bug.key, bug.kind, bug.epic), ("LUNORA-2", "bug", self.epic))
        response = self.client.post(
            "/tasks/",
            {"form_name": "task_add", "title": "Falsch", "task_list": other.pk, "epic": self.epic.pk},
        )
        self.assertFalse(Task.objects.filter(title="Falsch").exists())
        self.assertContains(response, "Das Epic gehört zu einem anderen Projekt.")

    def test_edit_from_a_ticket_goes_back_to_it(self):
        response = self.client.post(
            "/tasks/",
            {
                "form_name": "task_edit",
                "task_id": self.epic.pk,
                "title": "Tickets wie Jira",
                "task_list": self.project.pk,
                "kind": "epic",
                "return_to": "/browse/LUNORA-1/",
            },
        )
        self.assertRedirects(response, "/browse/LUNORA-1/", fetch_redirect_response=False)
        self.epic.refresh_from_db()
        self.assertEqual(
            (self.epic.title, self.epic.kind, self.epic.key), ("Tickets wie Jira", "epic", "LUNORA-1")
        )


class TicketBoardTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        Profile.objects.create(user=self.user, display_name="Ada")
        self.client.force_login(self.user)

    def test_board_has_a_column_per_status_and_done_only_links_to_the_list(self):
        project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        Task.objects.create(user=self.user, title="Prüfen", task_list=project, stage=Task.STATUS_IN_TEST)
        response = self.client.get("/tasks/")
        columns = [column["key"] for column in response.context["task_board_columns"]]
        self.assertEqual(columns, ["open", "in_progress", "in_review", "in_test", "done"])
        self.assertContains(response, "data-task-show-done")
        self.assertContains(response, 'href="/browse/LUNORA-1/"')

    def test_old_kanban_links_land_on_the_tasks(self):
        self.assertRedirects(self.client.get("/tools/kanban/7/"), "/tasks/", status_code=301)

    def test_search_finds_a_ticket_by_its_key(self):
        project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        Task.objects.create(user=self.user, title="Suche", task_list=project)
        Task.objects.create(user=self.user, title="Andere", task_list=project)
        response = self.client.get("/search/", {"q": "lunora-2"})
        [row] = response.context["task_results"]
        self.assertEqual((row["title"], row["url"]), ("LUNORA-2 Andere", "/browse/LUNORA-2/"))

    def test_epics_show_their_progress_and_the_dashboard_puts_work_in_progress_first(self):
        project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        epic = Task.objects.create(user=self.user, title="Epic", task_list=project, kind=Task.KIND_EPIC)
        Task.objects.create(user=self.user, title="Fertig", task_list=project, epic=epic, is_done=True)
        Task.objects.create(
            user=self.user, title="Prüfen", task_list=project, epic=epic, stage=Task.STATUS_IN_TEST
        )
        response = self.client.get("/tasks/")
        [item] = [item for item in response.context["tasks"] if item["task"].pk == epic.pk]
        self.assertEqual((item["epic_done"], item["epic_total"]), (1, 2))
        self.assertContains(self.client.get("/browse/LUNORA-1/"), 'value="1" max="2"')

        rows = dashboard_open_tasks(self.user, localtime_for_user(profile_or_user=self.user))
        self.assertEqual((rows[0]["title"], rows[0]["status_name"]), ("Prüfen", "In Test"))
