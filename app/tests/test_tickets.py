from datetime import UTC, date, datetime, timedelta

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from app.models import (
    TASK_COLOR_CHOICES,
    Note,
    Profile,
    ProjectComponent,
    Release,
    Sprint,
    Task,
    TaskComment,
    TaskLabel,
    TaskList,
    TaskShare,
    TaskTemplate,
    TicketEvent,
    TicketLink,
    TicketStar,
    suggest_project_key,
)
from app.services.linked_notes import linkable_notes
from app.services.tasks import (
    create_task_list,
    dashboard_open_tasks,
    find_ticket,
    project_overview,
    project_timeline,
    set_task_status,
)
from app.services.tickets import (
    BACKLOG_PAGE_SIZE,
    bulk_update_tickets,
    complete_sprint,
    project_releases,
    save_sprint,
    sprint_burndown,
    sprint_report,
    ticket_archive,
    ticket_backlog,
    ticket_board,
)
from app.services.trash import restore_item, trash_task
from app.services.user_preferences import localtime_for_user
from app.tests.helpers import PNG_1X1_BYTES


class ProjectKeyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")

    def test_keys_come_from_the_name_and_stay_unique(self):
        self.assertEqual(TaskList.objects.create(owner=self.user, name="Lunora").key, "LUNORA")
        self.assertEqual(TaskList.objects.create(owner=self.user, name="Lunora App").key, "LUNORA2")
        self.assertEqual(suggest_project_key("Gärten & Höfe"), "GAERTE")
        self.assertEqual(suggest_project_key("42"), "PX")

    def test_create_checks_a_given_key(self):
        project = create_task_list(self.user, name="RoundRush", key="rrush", repository="ada/rrush")
        self.assertEqual(project.key, "RRUSH")
        for key in ("R", "1ABC", "TOO-LONG", "ABCDEFGHIJK"):
            with self.assertRaises(ValidationError):
                create_task_list(self.user, name=f"Projekt {key}", key=key, repository="ada/x")
        with self.assertRaisesMessage(ValidationError, "Den Schlüssel RRUSH gibt es schon."):
            create_task_list(self.user, name="Anderes", key="RRUSH", repository="ada/x")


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

    def test_own_comments_can_be_edited_and_deleted_on_the_ticket_page(self):
        other = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        own = TaskComment.objects.create(task=self.epic, author=self.user, body="Erster Gedanke")
        TaskComment.objects.create(task=self.epic, author=other, body="Fremder Kommentar")
        page = self.client.get("/browse/LUNORA-1/")
        self.assertContains(page, 'value="task_comment_edit"', count=1)
        self.assertContains(page, f'name="comment_id" value="{own.pk}"')

        back = "/browse/LUNORA-1/#ticket-activity"
        response = self.client.post(
            "/tasks/",
            {
                "form_name": "task_comment_edit",
                "comment_id": own.pk,
                "body": "Zweiter Gedanke",
                "return_to": back,
            },
        )
        self.assertRedirects(response, back, fetch_redirect_response=False)
        own.refresh_from_db()
        self.assertEqual(own.body, "Zweiter Gedanke")

        response = self.client.post(
            "/tasks/", {"form_name": "task_comment_delete", "comment_id": own.pk, "return_to": back}
        )
        self.assertRedirects(response, back, fetch_redirect_response=False)
        self.assertFalse(TaskComment.objects.filter(pk=own.pk).exists())

    def test_details_show_the_linked_note_and_the_start_date_in_the_users_format(self):
        note = Note.objects.create(owner=self.user, title="Spezifikation")
        self.epic.note = note
        self.epic.start_date = date(2026, 12, 24)
        self.epic.save()
        self.user.profile.date_format = "iso"
        self.user.profile.save()
        page = self.client.get("/browse/LUNORA-1/")
        self.assertContains(page, f'href="/notes/{note.pk}/"')
        self.assertContains(page, "Spezifikation")
        self.assertContains(page, "2026-12-24")
        self.assertNotContains(page, "24.12.2026")

    def test_a_note_the_viewer_cannot_open_stays_hidden(self):
        other = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        self.epic.note = Note.objects.create(owner=other, title="Geheim")
        self.epic.save()
        self.assertNotContains(self.client.get("/browse/LUNORA-1/"), "Geheim")

    def test_avatars_show_the_profile_picture_and_fall_back_to_initials(self):
        page = self.client.get("/browse/LUNORA-1/")
        self.assertContains(page, 'class="ticket-avatar" title="Ada" aria-label="Ada" role="img">A')
        profile = self.user.profile
        profile.profile_image = SimpleUploadedFile("ada.png", PNG_1X1_BYTES, content_type="image/png")
        profile.save()
        page = self.client.get("/browse/LUNORA-1/")
        self.assertContains(
            page,
            'class="ticket-avatar is-image" title="Ada" aria-label="Ada" role="img">'
            f'<img src="{profile.profile_image.url}" alt=""',
        )
        self.assertNotContains(page, 'role="img">A</span>')

    def test_details_change_one_field_at_a_time_and_keep_the_rest(self):
        self.user.profile.timezone_name = "Europe/Berlin"
        self.user.profile.save()
        bob = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        other_project = TaskList.objects.create(owner=self.user, name="Haus", key="HAUS")
        other_epic = Task.objects.create(
            user=self.user, title="Fremd", task_list=other_project, kind=Task.KIND_EPIC
        )
        label = TaskLabel.objects.create(owner=self.user, name="Backend", color="green")
        due = timezone.make_aware(datetime(2026, 12, 24, 14, 30), timezone.get_fixed_timezone(60))
        ticket = Task.objects.create(
            user=self.user,
            title="Inline",
            description="Bleibt",
            task_list=self.project,
            kind=Task.KIND_STORY,
            due_at=due,
            recurrence_rule="WEEKLY",
            recurrence_weekdays="0,3",
        )
        TaskShare.objects.create(task=ticket, user=bob)

        def change(field, *values):
            return self.client.post(
                "/tasks/",
                {
                    "form_name": "ticket_field",
                    "task_id": ticket.pk,
                    "field": field,
                    field: list(values),
                    "return_to": f"/browse/{ticket.key}/",
                },
            )

        page = self.client.get(f"/browse/{ticket.key}/")
        self.assertContains(page, 'id="ticket-priority-form"')
        self.assertContains(
            page,
            'name="priority" data-icon-select="priority" class="yf-select" '
            'aria-label="Priorität" data-submit-on-change',
        )
        self.assertContains(page, 'value="2026-12-24T14:30"')
        inline_epics = page.content.decode().split('id="id_inline_epic"')[1].split("</select>")[0]
        self.assertIn(self.epic.title, inline_epics)
        self.assertNotIn(other_epic.title, inline_epics)

        self.assertRedirects(change("priority", "high"), f"/browse/{ticket.key}/")
        change("kind", "bug")
        change("epic", str(self.epic.pk))
        change("assignee", str(bob.pk))
        change("labels", str(label.pk))
        ticket.refresh_from_db()
        self.assertEqual(
            (ticket.priority, ticket.kind, ticket.epic, ticket.assignee, list(ticket.labels.all())),
            (Task.PRIORITY_HIGH, Task.KIND_BUG, self.epic, bob, [label]),
        )
        # Everything else is untouched.
        self.assertEqual((ticket.title, ticket.description, ticket.due_at), ("Inline", "Bleibt", due))
        self.assertEqual((ticket.recurrence_rule, ticket.recurrence_weekdays), ("WEEKLY", "0,3"))
        self.assertTrue(TaskShare.objects.filter(task=ticket, user=bob).exists())
        self.assertEqual(
            set(ticket.events.exclude(field="created").values_list("field", "new_value")),
            {
                ("priority", "Hoch"),
                ("kind", "Bug"),
                ("epic", f"{self.epic.key} Tickets"),
                ("assignee", "bob@example.com"),
                ("labels", "Backend"),
            },
        )

        change("due_at", "2026-12-31T09:00")
        ticket.refresh_from_db()
        self.assertEqual(timezone.localtime(ticket.due_at, timezone.get_fixed_timezone(60)).hour, 9)
        change("due_at", "")
        change("labels")
        ticket.refresh_from_db()
        self.assertEqual((ticket.due_at, list(ticket.labels.all())), (None, []))

        # Invalid values are refused with the form's message; unknown fields not at all.
        response = change("epic", str(other_epic.pk))
        self.assertIn("anderen Projekt", str(list(response.wsgi_request._messages)))
        ticket.refresh_from_db()
        self.assertEqual(ticket.epic, self.epic)
        change("task_list", str(other_project.pk))
        ticket.refresh_from_db()
        self.assertEqual(ticket.task_list, self.project)

    def test_only_the_owner_changes_details_inline(self):
        bob = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        ticket = Task.objects.create(user=self.user, title="Meins", task_list=self.project, assignee=bob)
        self.client.force_login(bob)
        self.assertNotContains(self.client.get(f"/browse/{ticket.key}/"), 'id="ticket-priority-form"')
        self.client.post(
            "/tasks/",
            {"form_name": "ticket_field", "task_id": ticket.pk, "field": "priority", "priority": "high"},
        )
        ticket.refresh_from_db()
        self.assertEqual(ticket.priority, Task.PRIORITY_NONE)

    def test_the_link_field_suggests_visible_tickets(self):
        ticket = Task.objects.create(user=self.user, title="Hier", task_list=self.project)
        linked = Task.objects.create(user=self.user, title="Schon da", task_list=self.project)
        other = Task.objects.create(user=self.user, title="Vorschlag", task_list=self.project)
        TicketLink.objects.create(from_task=ticket, to_task=linked, kind=TicketLink.KIND_RELATES)
        bob = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        hidden = TaskList.objects.create(owner=bob, name="Geheim", key="GEHEIM")
        Task.objects.create(user=bob, title="Geheimes", task_list=hidden)

        page = self.client.get(f"/browse/{ticket.key}/")
        self.assertContains(page, 'aria-controls="ticket-link-listbox"')
        # The options are fetched on first focus, not rendered with the page (LUNORA-162).
        self.assertNotContains(page, "data-link-option=")
        self.assertContains(page, f'data-link-source="/browse/{ticket.key}/link-candidates/"')
        page = self.client.get(f"/browse/{ticket.key}/link-candidates/")
        self.assertContains(page, f'data-link-option="{other.key}"')
        self.assertContains(page, "Vorschlag")
        self.assertNotContains(page, f'data-link-option="{ticket.key}"')
        self.assertNotContains(page, f'data-link-option="{linked.key}"')
        self.assertNotContains(page, "Geheimes")
        secret = Task.objects.get(title="Geheimes")
        self.assertEqual(self.client.get(f"/browse/{secret.key}/link-candidates/").status_code, 404)

    def test_note_choices_skip_note_contents(self):
        # The "Verknüpfte Notiz" select shows titles only; loading each document cost megabytes per page (LUNORA-162).
        Note.objects.create(owner=self.user, title="Spezifikation", document={"type": "doc", "content": []})
        page = self.client.get("/browse/LUNORA-1/")
        self.assertContains(page, "Spezifikation")
        note = linkable_notes(self.user).get()
        self.assertTrue({"document", "plain_text"} <= note.get_deferred_fields())

    def test_ticket_page_regions_update_in_place(self):
        page = self.client.get("/browse/LUNORA-1/")
        for region in ("ticket-head-region", "ticket-description", "ticket-details", "ticket-edit-fields"):
            self.assertContains(page, f'id="{region}" data-soft-region')


class TicketBoardTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        Profile.objects.create(user=self.user, display_name="Ada")
        self.client.force_login(self.user)

    def test_old_project_links_on_the_tasks_page_open_the_project(self):
        project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        Task.objects.create(user=self.user, title="Prüfen", task_list=project, stage=Task.STATUS_IN_TEST)
        self.assertRedirects(
            self.client.get(f"/tasks/?project={project.pk}&layout=board"), "/tickets/?project=LUNORA"
        )
        self.assertRedirects(
            self.client.get(f"/tasks/?project={project.pk}"), "/tickets/backlog/?project=LUNORA"
        )
        response = self.client.get("/tasks/")
        self.assertContains(response, 'href="/tickets/?project=LUNORA"')
        self.assertContains(response, 'href="/browse/LUNORA-1/"')

    def test_board_cards_carry_what_the_context_menu_needs(self):
        # LUNORA-90: tickets.js reads these attributes on right-click; owner-only actions are hidden
        # for someone else's ticket (data-ticket-own="0"), the menu posts task_bulk softly.
        project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        sprint = Sprint.objects.create(owner=self.user, name="S1", state=Sprint.STATE_ACTIVE)
        mine = Task.objects.create(
            user=self.user, title="Fertig", task_list=project, sprint=sprint, is_done=True
        )
        bob = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        other_project = TaskList.objects.create(owner=bob, name="Haus", key="HAUS")
        theirs = Task.objects.create(
            user=bob, title="Dach", task_list=other_project, sprint=sprint, assignee=self.user
        )

        response = self.client.get("/tickets/")
        self.assertContains(
            response,
            f'data-ticket-card="{mine.pk}" data-ticket-key="LUNORA-1" data-ticket-url="/browse/LUNORA-1/" '
            f'data-ticket-status="done" data-ticket-done="1" data-ticket-sprint="{sprint.pk}">',
        )
        self.assertContains(response, f'data-ticket-card="{theirs.pk}" data-ticket-key="HAUS-1"')
        self.assertContains(response, 'data-ticket-own="0"', count=1)
        self.assertContains(response, 'id="board-context-menu" role="menu"')
        self.assertContains(response, "hidden data-soft data-backlog-context-form")
        self.assertContains(response, 'data-context-action="delete" data-context-own')
        # LUNORA-91: the priorities in the menu use the dropdown's colored marks.
        self.assertContains(
            response,
            'data-context-value="high"><span class="ticket-priority is-high" aria-hidden="true">'
            '<i class="fa-solid fa-angles-up"></i></span>',
        )

        self.client.post(
            "/tasks/",
            {
                "form_name": "task_bulk",
                "bulk_action": "status",
                "bulk_status": Task.STATUS_IN_REVIEW,
                "task_ids": [theirs.pk],
                "return_to": "/tickets/",
            },
        )
        theirs.refresh_from_db()
        self.assertEqual(theirs.stage, Task.STATUS_IN_REVIEW)
        self.client.post(
            "/tasks/",
            {
                "form_name": "task_bulk",
                "bulk_action": "delete",
                "task_ids": [theirs.pk],
                "return_to": "/tickets/",
            },
        )
        self.assertTrue(Task.objects.filter(pk=theirs.pk).exists())

    def test_backlog_drawer_rows_carry_what_the_context_menu_needs(self):
        # LUNORA-113: the drawer's rows open the board's right-click menu, which offers "Ins Board"
        # with one entry per column and posts the board's pull form for it.
        project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        sprint = Sprint.objects.create(owner=self.user, name="S1", state=Sprint.STATE_ACTIVE)
        waiting = Task.objects.create(user=self.user, title="Später", task_list=project)

        response = self.client.get("/tickets/")
        row = (
            f'data-backlog-card="{waiting.pk}" data-ticket-key="LUNORA-1" data-ticket-url="/browse/LUNORA-1/" '
            f'data-ticket-status="open">'
        )
        self.assertContains(response, row)
        self.assertContains(response, "data-context-board-sub data-context-own hidden")
        self.assertContains(response, 'data-context-action="board" data-context-value="in_progress"')
        self.assertContains(response, "hidden data-board-pull-form")
        # Rows loaded later come from the drawer's own endpoint, with the same attributes.
        self.assertContains(self.client.get("/tickets/board/backlog/"), row)

        self.client.post(
            "/tasks/",
            {
                "form_name": "ticket_sprint",
                "task_id": waiting.pk,
                "sprint_id": sprint.pk,
                "stage": Task.STATUS_IN_PROGRESS,
                "return_to": "/tickets/",
            },
        )
        waiting.refresh_from_db()
        self.assertEqual(waiting.sprint_id, sprint.pk)
        self.assertEqual(waiting.stage, Task.STATUS_IN_PROGRESS)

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


class ProjectPageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        self.client.force_login(self.user)
        self.project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        self.epic = Task.objects.create(
            user=self.user, title="Jira", task_list=self.project, kind=Task.KIND_EPIC
        )

    def _ticket(self, title, **fields):
        return Task.objects.create(user=self.user, title=title, task_list=self.project, **fields)

    def test_every_ticket_page_is_one_soft_page_family(self):
        # softPageNavigate in base.js swaps #tickets-page between pages that load the same assets
        # (LUNORA-87); the inbox loads tasks.js too, so the asset check sends it through a full load.
        ticket = self._ticket("API")
        marker = (
            'id="tickets-page" data-soft-page data-soft-page-paths="/tickets/ /browse/" '
            'data-soft-page-skip="/browse/attachments/"'
        )
        for url in (
            "/tickets/",
            "/tickets/backlog/",
            "/tickets/timeline/",
            "/tickets/archive/",
            "/tickets/LUNORA/",
            "/tickets/LUNORA/releases/",
            f"/browse/{ticket.key}/",
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, marker, count=1)
                self.assertContains(response, 'class="tickets-main" data-soft-page-main')

    def test_overview_counts_status_and_epic_progress(self):
        self._ticket("Zeitachse", epic=self.epic, stage=Task.STATUS_IN_REVIEW)
        self._ticket("Donut", epic=self.epic, is_done=True, completed_at=timezone.now())
        self._ticket("Alt", due_at=timezone.now() - timedelta(days=1))
        overview = project_overview(self.user, self.project)
        self.assertEqual(
            (overview["total"], overview["done"], overview["working"], overview["overdue"]), (4, 1, 1, 1)
        )
        self.assertEqual(overview["activity_created"], 4)
        self.assertEqual(overview["activity_resolved"], 1)
        self.assertEqual(
            [(epic["key"], epic["done"], epic["total"]) for epic in overview["epics"]], [("LUNORA-1", 1, 2)]
        )
        response = self.client.get("/tickets/lunora/")
        self.assertRedirects(response, "/tickets/LUNORA/")
        response = self.client.get("/tickets/LUNORA/")
        self.assertContains(response, "25 % erledigt")
        self.assertContains(response, 'href="/tickets/LUNORA/releases/"')
        self.assertContains(response, "<h1>Lunora</h1>", html=True)

    def test_ticket_home_and_old_project_links(self):
        self._ticket("Fertig", is_done=True)
        response = self.client.get("/tickets/projects/")
        self.assertContains(response, 'href="/tickets/LUNORA/"')
        self.assertContains(response, "50 % erledigt")
        self.assertRedirects(
            self.client.get("/projects/LUNORA/timeline/"),
            "/tickets/LUNORA/timeline/",
            status_code=301,
            target_status_code=302,
        )
        self.assertRedirects(
            self.client.get("/tickets/LUNORA/backlog/?view=done"),
            "/tickets/backlog/?view=done&project=LUNORA",
        )
        self.assertEqual(self.client.get("/tickets/LUNORA/nope/").status_code, 404)

    def test_timeline_places_bars_and_rolls_epics_up(self):
        story = self._ticket(
            "Zeitachse",
            epic=self.epic,
            start_date=date(2026, 12, 1),
            due_at=timezone.make_aware(datetime(2026, 12, 10, 9)),
        )
        self._ticket("Später", start_date=date(2027, 6, 1))
        self._ticket("Ohne Daten")
        timeline = project_timeline(self.user, [self.project], "2026-11")
        rows = {row["key"]: row for row in timeline["rows"]}
        self.assertEqual([row["key"] for row in timeline["rows"]][:2], ["LUNORA-1", story.key])
        self.assertEqual(rows[story.key]["depth"], 1)
        # 30 days of November, then December 1-10: 92 days from November to January.
        self.assertEqual(rows[story.key]["bar"]["left"], round(30 * 100 / 92, 3))
        self.assertAlmostEqual(rows[story.key]["bar"]["width"], 10 * 100 / 92, places=2)
        self.assertTrue(rows["LUNORA-1"]["rolled_up"])
        self.assertEqual(rows["LUNORA-3"]["bar"], {"off": "after"})
        self.assertIsNone(rows["LUNORA-4"]["bar"])
        self.assertEqual(timeline["previous"], "2026-10-01")
        self.assertEqual([column["label"] for column in timeline["columns"]][0], "November 2026")
        response = self.client.get("/tickets/timeline/?project=LUNORA&start=2026-11")
        self.assertContains(response, "01.11.2026 – 31.01.2027")
        self.assertContains(response, 'class="timeline-bar is-open kind-task"')

    def test_timeline_scales(self):
        weeks = project_timeline(self.user, [self.project], "2026-12-09", "weeks")
        self.assertEqual(
            [column["label"] for column in weeks["columns"]],
            ["KW 50", "KW 51", "KW 52", "KW 53", "KW 1", "KW 2"],
        )
        self.assertEqual((weeks["previous"], weeks["next"]), ("2026-11-30", "2026-12-14"))
        quarters = project_timeline(self.user, [self.project], "2026-11", "quarters")
        self.assertEqual(
            [column["label"] for column in quarters["columns"]], ["Q4 2026", "Q1 2027", "Q2 2027", "Q3 2027"]
        )
        self.assertEqual(quarters["next"], "2027-01-01")
        self.assertEqual(project_timeline(self.user, [self.project], "2026-11", "decades")["scale"], "months")
        response = self.client.get("/tickets/timeline/?project=LUNORA&scale=quarters")
        self.assertContains(
            response,
            '<a href="?scale=quarters&amp;project=LUNORA" aria-current="page">Quartale</a>',
            html=True,
        )

    def test_strangers_do_not_see_the_project(self):
        other = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        self.client.force_login(other)
        self.assertEqual(self.client.get("/tickets/LUNORA/").status_code, 404)
        self.epic.assignee = other
        self.epic.save()
        self.assertEqual(self.client.get("/tickets/LUNORA/").status_code, 200)
        self.assertContains(self.client.get("/tickets/timeline/?project=LUNORA"), "LUNORA-1")

    def test_start_must_not_be_after_the_due_date(self):
        response = self.client.post(
            "/tasks/",
            {
                "form_name": "task_edit",
                "task_id": self.epic.pk,
                "title": "Jira",
                "task_list": self.project.pk,
                "kind": Task.KIND_EPIC,
                "due_at": "2026-12-10T09:00",
                "start_date": "2026-12-11",
            },
        )
        self.assertContains(response, "Der Start muss am oder vor der Fälligkeit liegen.")


class ProjectBoardTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        self.bob = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        self.client.force_login(self.user)
        self.project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        self.sprint = Sprint.objects.create(
            owner=self.user, name="Sprint 1", state=Sprint.STATE_ACTIVE, started_at=timezone.now()
        )
        self.epic = self._ticket("Jira", kind=Task.KIND_EPIC, sprint=None)

    def _ticket(self, title, **fields):
        fields.setdefault("sprint", self.sprint)
        return Task.objects.create(user=self.user, title=title, task_list=self.project, **fields)

    def test_columns_hold_open_tickets_and_done_ones_are_only_counted(self):
        low = self._ticket("Später", priority=Task.PRIORITY_LOW)
        high = self._ticket("Dringend", priority=Task.PRIORITY_HIGH, epic=self.epic)
        review = self._ticket("Prüfen", stage=Task.STATUS_IN_REVIEW, assignee=self.bob)
        self._ticket("Unteraufgabe", parent=high, sprint=None)
        done = self._ticket("Fertig", is_done=True, completed_at=timezone.now())
        self._ticket("Backlog-Idee", sprint=None)
        board = ticket_board(self.user, [self.project], {})
        columns = {
            column["status"]: [card["task"] for card in column["cards"]] for column in board["columns"]
        }
        self.assertEqual(columns["open"], [high, low])
        self.assertEqual(columns["in_review"], [review])
        self.assertEqual(columns["done"], [done])
        self.assertEqual((board["open_count"], board["done_count"], board["done_this_week"]), (3, 1, 1))
        self.assertEqual({person["id"] for person in board["filters"]["people"]}, {self.user.pk, self.bob.pk})

        response = self.client.get("/tickets/?project=LUNORA")
        self.assertContains(response, "<h1>Board</h1>", html=True)
        self.assertContains(response, f'data-ticket-card="{high.pk}"')
        self.assertNotContains(response, f'data-ticket-card="{self.epic.pk}"')

    def test_filters_narrow_the_board(self):
        mine = self._ticket("Meins", epic=self.epic)
        bobs = self._ticket("Bobs Bug", kind=Task.KIND_BUG, assignee=self.bob)

        def keys(**params):
            board = ticket_board(self.user, [self.project], params)
            return [card["task"] for column in board["columns"] for card in column["cards"]]

        self.assertEqual(keys(person=str(self.bob.pk)), [bobs])
        self.assertEqual(keys(person=str(self.user.pk)), [mine])
        self.assertEqual(keys(epic=str(self.epic.pk)), [mine])
        self.assertEqual(keys(kind="bug"), [bobs])
        self.assertEqual(keys(q="bobs"), [bobs])
        self.assertEqual(keys(q=mine.key.lower()), [mine])

    def test_more_filters_narrow_the_board(self):
        release = Release.objects.create(task_list=self.project, name="1.0")
        urgent = self._ticket("Dringend", priority=Task.PRIORITY_HIGH, release=release, epic=self.epic)
        claude = self._ticket("Im Test", stage=Task.STATUS_IN_TEST)
        blocker = self._ticket("Blocker", stage=Task.STATUS_IN_REVIEW, epic=self.epic)
        TicketLink.objects.create(from_task=blocker, to_task=claude, kind=TicketLink.KIND_BLOCKS)

        def keys(**params):
            board = ticket_board(self.user, [self.project], params)
            self.assertTrue(board["is_filtered"])
            return {card["task"] for column in board["columns"] for card in column["cards"]}

        self.assertEqual(keys(priority="high"), {urgent})
        self.assertEqual(keys(release=str(release.pk)), {urgent})
        self.assertEqual(keys(release="none"), {claude, blocker})
        self.assertEqual(keys(blocked="1"), {claude})
        self.assertEqual(keys(epic="none"), {claude})
        self.assertEqual(keys(status="in_review,in_test"), {claude, blocker})
        self.assertEqual(keys(status="open"), {urgent})
        # Unknown values are ignored rather than emptying the board.
        board = ticket_board(self.user, [self.project], {"priority": "x", "status": "x", "blocked": "x"})
        self.assertFalse(board["is_filtered"])

        blocker.is_done = True
        blocker.save()
        self.assertEqual(keys(blocked="1"), set())

        page = self.client.get("/tickets/?project=LUNORA&blocked=1")
        self.assertContains(page, 'name="blocked" value="1" checked')
        # The phone's folded filter bar says how many filters are on; the search stays visible there.
        self.assertContains(page, '<small>1<span class="visually-hidden"> aktiv</span></small>', html=True)
        board = ticket_board(self.user, [self.project], {"q": "x", "kind": "bug", "priority": "high"})
        self.assertEqual(board["filters"]["active_count"], 2)
        self.assertContains(page, f'<option value="{release.pk}" >1.0</option>', html=False)
        backlog = self.client.get("/tickets/backlog/?project=LUNORA&status=in_review%2Cin_test")
        self.assertContains(
            backlog,
            '<option value="in_review,in_test" data-icon-wrap="ticket-status-dot is-in_review" selected>'
            "Review &amp; Test</option>",
        )
        self.assertContains(backlog, claude.title)
        self.assertNotContains(backlog, urgent.title)

    def test_overview_tiles_link_to_their_status_filter(self):
        page = self.client.get("/tickets/LUNORA/")
        self.assertContains(page, 'href="/tickets/LUNORA/backlog/?status=open"')
        self.assertContains(
            page, 'href="/tickets/LUNORA/backlog/?status=in_review%2Cin_test&amp;sort=updated"'
        )

    def test_cards_show_labels_subtask_progress_and_comment_count(self):
        ticket = self._ticket("Mit allem")
        plain = self._ticket("Ohne alles")
        label = TaskLabel.objects.create(owner=self.user, name="Frontend", color="blue")
        ticket.labels.add(label)
        self._ticket("Eins", parent=ticket, sprint=None, is_done=True)
        self._ticket("Zwei", parent=ticket, sprint=None)
        for body in ("Erster", "Zweiter", "Dritter"):
            TaskComment.objects.create(task=ticket, author=self.user, body=body)

        with self.assertNumQueries(14):
            board = ticket_board(self.user, [self.project], {"label": str(label.pk)})
        card = board["columns"][0]["cards"][0]
        self.assertEqual(
            (card["subtask_done"], card["subtask_total"], card["comment_count"], card["labels"]),
            (1, 2, 3, [label]),
        )

        page = self.client.get("/tickets/?project=LUNORA")
        self.assertContains(page, '<span class="ticket-label tone-blue">Frontend</span>')
        self.assertContains(page, 'title="1 von 2 Unteraufgaben erledigt"')
        self.assertContains(page, 'title="3 Kommentare"')
        plain_card = page.content.decode().split(f'data-ticket-card="{plain.pk}"')[1].split("</li>")[0]
        self.assertNotIn("ticket-card-count", plain_card)

    def test_board_and_backlog_show_the_release_as_a_filter_link(self):
        planned = Release.objects.create(task_list=self.project, name="2.0")
        released = Release.objects.create(task_list=self.project, name="1.9", released_at=timezone.now())
        self._ticket("Geplant", release=planned)
        self._ticket("Fertig", release=released)
        plain = self._ticket("Ohne Release")

        for path in ("/tickets/", "/tickets/backlog/"):
            page = self.client.get(f"{path}?project=LUNORA&ticket=LUNORA-1")
            for css, release in (("ticket-release", planned), ("ticket-release is-released", released)):
                self.assertContains(
                    page, f'class="{css}" href="?project=LUNORA&amp;release={release.pk}"', count=1
                )
        page = self.client.get("/tickets/?project=LUNORA").content.decode()
        self.assertNotIn("ticket-release", page.split(f'data-ticket-card="{plain.pk}"')[1].split("</li>")[0])
        filtered = self.client.get(f"/tickets/?project=LUNORA&release={planned.pk}")
        self.assertContains(filtered, 'class="ticket-card"', count=1)

    def test_release_badges_cost_no_extra_queries(self):
        for number in range(3):
            release = Release.objects.create(task_list=self.project, name=f"1.{number}")
            self._ticket(f"Ticket {number}", release=release)
        board = ticket_board(self.user, [self.project], {})
        cards = [card for column in board["columns"] for card in column["cards"]]
        with self.assertNumQueries(0):
            self.assertEqual({card["task"].release.name for card in cards}, {"1.0", "1.1", "1.2"})

    def test_a_column_creates_its_ticket_in_that_stage(self):
        response = self.client.post(
            "/tasks/",
            {
                "form_name": "task_add",
                "title": "Neu im Review",
                "task_list": self.project.pk,
                "stage": Task.STATUS_IN_REVIEW,
                "return_to": "/tickets/?project=LUNORA",
            },
        )
        self.assertRedirects(response, "/tickets/?project=LUNORA")
        task = Task.objects.get(title="Neu im Review")
        self.assertEqual((task.stage, task.is_in_progress, task.key), ("in_review", True, "LUNORA-2"))
        # Done can't be picked that way: it would skip completed_at and recurrence.
        self.client.post(
            "/tasks/",
            {
                "form_name": "task_add",
                "title": "Gleich fertig",
                "task_list": self.project.pk,
                "stage": "done",
            },
        )
        self.assertEqual(Task.objects.get(title="Gleich fertig").stage, Task.STATUS_OPEN)


class TicketHistoryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        Profile.objects.create(user=self.user, display_name="Ada")
        self.client.force_login(self.user)
        self.project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")

    def test_page_changes_are_recorded_and_shown(self):
        self.client.post(
            "/tasks/",
            {"form_name": "task_add", "title": "Login", "task_list": self.project.pk, "kind": "bug"},
        )
        task = Task.objects.get(title="Login")
        self.client.post("/tasks/", {"form_name": "task_status", "task_id": task.pk, "status": "in_progress"})
        self.client.post(
            "/tasks/",
            {
                "form_name": "task_edit",
                "task_id": task.pk,
                "title": "Login reparieren",
                "task_list": self.project.pk,
                "kind": "bug",
                "priority": "high",
                "description": "Lang",
                "recurrence_rule": "none",
            },
        )
        fields = sorted(task.events.values_list("field", flat=True))
        self.assertEqual(fields, ["created", "description", "priority", "status", "title"])
        title = task.events.get(field="title")
        self.assertEqual(
            (title.old_value, title.new_value, title.actor, title.via_assistant),
            ("Login", "Login reparieren", self.user, False),
        )

        response = self.client.get(f"/browse/{task.key}/?activity=history")
        self.assertContains(response, "hat Titel geändert")
        self.assertContains(response, 'aria-pressed="true">', count=1)
        self.assertContains(response, 'id="ticket-edit"')

    def test_own_ticket_takes_comments_without_an_assignee(self):
        task = Task.objects.create(user=self.user, title="Notizen", task_list=self.project)
        response = self.client.post(
            "/tasks/",
            {
                "form_name": "task_comment",
                "task_id": task.pk,
                "body": "Merke",
                "return_to": f"/browse/{task.key}/",
            },
        )
        self.assertRedirects(response, f"/browse/{task.key}/", fetch_redirect_response=False)
        self.assertContains(self.client.get(f"/browse/{task.key}/"), "Merke")
        inbox = Task.objects.create(user=self.user, title="Privat")
        self.client.post("/tasks/", {"form_name": "task_comment", "task_id": inbox.pk, "body": "Nein"})
        self.assertFalse(inbox.comments.exists())

    def test_history_survives_the_trash(self):
        from app.services.trash import restore_item, trash_task

        task = Task.objects.create(user=self.user, title="Weg", task_list=self.project)
        self.client.post("/tasks/", {"form_name": "task_status", "task_id": task.pk, "status": "in_test"})
        item = trash_task(self.user, task.pk)
        restore_item(self.user, item.pk)
        self.assertEqual(
            list(Task.objects.get(pk=task.pk).events.values_list("field", flat=True)), ["status"]
        )

    def test_create_dialog_offers_the_next_key(self):
        response = self.client.get("/tickets/?project=LUNORA")
        self.assertContains(response, 'id="ticket-create"')
        self.assertEqual(response.context["ticket_form_data"]["next_keys"], {self.project.pk: "LUNORA-1"})


class BacklogTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        self.bob = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        self.client.force_login(self.user)
        self.project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        self.epic = self._ticket("Jira", kind=Task.KIND_EPIC)

    def _ticket(self, title, **fields):
        return Task.objects.create(user=self.user, title=title, task_list=self.project, **fields)

    def test_views_group_by_epic_and_count(self):
        late = self._ticket("Spät", epic=self.epic, due_at=timezone.now() - timedelta(days=1))
        bobs = self._ticket("Bobs", assignee=self.bob)
        self._ticket("Fertig", epic=self.epic, is_done=True)
        backlog = ticket_backlog(self.user, [self.project], {})
        self.assertEqual(
            {item["value"]: item["count"] for item in backlog["views"]},
            {"open": 2, "mine": 1, "overdue": 1, "done": 1},
        )
        self.assertEqual(
            [(group["epic"], [card["task"] for card in group["cards"]]) for group in backlog["groups"]],
            [(self.epic, [late]), (None, [bobs])],
        )
        self.assertEqual((backlog["groups"][0]["done"], backlog["groups"][0]["total"]), (1, 2))
        mine = ticket_backlog(self.user, [self.project], {"view": "mine"})
        self.assertEqual([card["task"] for group in mine["groups"] for card in group["cards"]], [late])

        response = self.client.get("/tickets/backlog/?view=overdue&project=LUNORA")
        self.assertContains(response, "<h1>Backlog</h1>", html=True)
        self.assertContains(response, late.title)
        self.assertNotContains(response, "Bobs")
        self.assertEqual(response.context["sidebar"]["active"], "overdue")

    def test_bulk_actions(self):
        first, second = self._ticket("Eins"), self._ticket("Zwei")
        foreign = Task.objects.create(
            user=self.bob, title="Fremd", assignee=self.user, task_list=self.project
        )
        ids = [first.pk, second.pk, foreign.pk]

        def post(action, **extra):
            return self.client.post(
                "/tasks/",
                {
                    "form_name": "task_bulk",
                    "task_ids": ids,
                    "bulk_action": action,
                    **extra,
                    "return_to": "/tickets/backlog/?project=LUNORA",
                },
            )

        self.assertRedirects(post("status", bulk_status="in_test"), "/tickets/backlog/?project=LUNORA")
        self.assertEqual(set(Task.objects.filter(pk__in=ids).values_list("stage", flat=True)), {"in_test"})
        post("epic", bulk_epic=self.epic.pk)
        self.assertEqual(
            dict(Task.objects.filter(pk__in=ids).values_list("title", "epic_id")),
            {"Eins": self.epic.pk, "Zwei": self.epic.pk, "Fremd": None},
        )
        self.assertTrue(first.events.filter(field="epic").exists())
        post("delete")
        self.assertEqual(list(Task.objects.filter(pk__in=ids).values_list("title", flat=True)), ["Fremd"])

    def test_bulk_labels_add_and_remove_with_history(self):
        first, second = self._ticket("Eins"), self._ticket("Zwei")
        foreign = Task.objects.create(
            user=self.bob, title="Fremd", assignee=self.user, task_list=self.project
        )
        bug = TaskLabel.objects.create(owner=self.user, name="Bug", color="red")
        ui = TaskLabel.objects.create(owner=self.user, name="UI")
        second.labels.add(ui)
        bobs_label = TaskLabel.objects.create(owner=self.bob, name="Bobs")
        ids = [first.pk, second.pk, foreign.pk]

        def post(action, label):
            return self.client.post(
                "/tasks/",
                {
                    "form_name": "task_bulk",
                    "task_ids": ids,
                    "bulk_action": action,
                    "bulk_label": label.pk,
                    "return_to": "/tickets/backlog/",
                },
                follow=True,
            )

        response = post("label_add", bug)
        self.assertContains(response, "2 Tickets geändert.")
        self.assertEqual(list(first.labels.all()), [bug])
        self.assertEqual(list(second.labels.all()), [bug, ui])
        self.assertFalse(foreign.labels.exists())
        event = second.events.get(field="labels")
        self.assertEqual((event.old_value, event.new_value), ("UI", "Bug, UI"))

        self.assertContains(post("label_add", bug), "Keine Tickets geändert.")
        post("label_remove", ui)
        self.assertEqual(list(second.labels.all()), [bug])
        post("label_add", bobs_label)
        self.assertFalse(first.labels.filter(pk=bobs_label.pk).exists())

        page = self.client.get(f"/browse/{second.key}/?activity=history")
        self.assertContains(page, "hat Labels geändert")

    def test_backlog_bulk_bar_offers_priority_and_labels(self):
        self._ticket("Eins")
        TaskLabel.objects.create(owner=self.user, name="Bug")
        page = self.client.get("/tickets/backlog/")
        self.assertContains(page, 'name="bulk_priority"')
        self.assertContains(page, 'value="label_add"')
        self.assertContains(page, 'data-context-action="label_remove"')
        self.assertContains(page, "data-bulk-clear")

    def test_manual_rank_orders_the_backlog_and_sprints(self):
        first, second, third = (self._ticket(title) for title in ("Eins", "Zwei", "Drei"))
        bobs_project = TaskList.objects.create(owner=self.bob, name="Bobs", key="BOB")
        bobs = Task.objects.create(user=self.bob, title="Bobs", task_list=bobs_project)
        TaskShare.objects.create(task=bobs, user=self.user)

        def order(**params):
            backlog = ticket_backlog(self.user, [self.project], {"sort": "rank", **params})
            return [card["task"] for group in backlog["groups"] for card in group["cards"]]

        response = self.client.post(
            "/tasks/",
            {
                "form_name": "ticket_rank",
                "task_id": third.pk,
                "target_id": first.pk,
                "placement": "before",
                "return_to": "/tickets/backlog/?sort=rank",
            },
        )
        self.assertRedirects(response, "/tickets/backlog/?sort=rank", fetch_redirect_response=False)
        self.assertEqual(order(), [third, first, second])
        self._post_rank(first, second, "after")
        self.assertEqual(order(), [third, second, first])

        # Only own tickets move, and only next to own ones.
        self._post_rank(bobs, third, "before")
        self._post_rank(third, bobs, "after")
        self.assertEqual(order(), [third, second, first])

        # The same order applies inside a sprint.
        sprint = Sprint.objects.create(owner=self.user, name="S1", state=Sprint.STATE_ACTIVE)
        Task.objects.filter(pk__in=[first.pk, second.pk, third.pk]).update(sprint=sprint)
        [section] = ticket_backlog(self.user, [self.project], {"sort": "rank"})["sprints"]
        self.assertEqual([card["task"] for card in section["cards"]], [third, second, first])

        page = self.client.get("/tickets/backlog/?sort=rank")
        self.assertContains(page, "data-rank-order")
        self.assertContains(page, 'id="backlog-rank-hint"')
        self.assertContains(page, "Sortieren: Manuell (Rang)")
        self.assertNotContains(self.client.get("/tickets/backlog/"), "data-rank-order")

    def _post_rank(self, task, target, placement):
        return self.client.post(
            "/tasks/",
            {"form_name": "ticket_rank", "task_id": task.pk, "target_id": target.pk, "placement": placement},
        )

    def test_ticket_pages_offer_the_keyboard_shortcut_overview(self):
        board = self.client.get("/tickets/")
        self.assertContains(board, 'id="ticket-shortcuts"')
        self.assertContains(board, 'commandfor="ticket-shortcuts"')
        self.assertContains(self.client.get("/tickets/backlog/"), 'id="ticket-shortcuts"')


class OneBoardTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        self.bob = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        self.client.force_login(self.user)
        self.lunora = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        self.haus = TaskList.objects.create(owner=self.user, name="Haus", key="HAUS")
        self.secret = TaskList.objects.create(owner=self.bob, name="Geheim", key="GEHEIM")
        self.sprint = Sprint.objects.create(
            owner=self.user, name="Sprint 1", state=Sprint.STATE_ACTIVE, started_at=timezone.now()
        )
        self.app = Task.objects.create(
            user=self.user, title="App bauen", task_list=self.lunora, sprint=self.sprint
        )
        self.roof = Task.objects.create(
            user=self.user,
            title="Dach prüfen",
            task_list=self.haus,
            stage=Task.STATUS_IN_PROGRESS,
            sprint=self.sprint,
        )
        Task.objects.create(user=self.bob, title="Bobs Sache", task_list=self.secret)

    def cards(self, response):
        return {card["task"] for column in response.context["board"]["columns"] for card in column["cards"]}

    def test_the_board_shows_every_project_and_chips_narrow_it(self):
        response = self.client.get("/tickets/")
        self.assertEqual(self.cards(response), {self.app, self.roof})
        self.assertContains(response, "Alle Projekte · 2 offene · 0 erledigt")
        self.assertContains(response, 'class="ticket-card-project"')
        self.assertContains(response, 'href="?project=LUNORA"')
        self.assertContains(response, '<select class="yf-select" name="task_list" required')
        # On phones the chips sit in a dropdown whose button names the pick (LUNORA-94).
        self.assertContains(response, 'aria-label="Projekte: Alle Projekte"')
        # Each column's card list has an id, so a soft swap keeps where it was scrolled (LUNORA-114).
        for stage in ("open", "in_progress", "in_review", "in_test", "done"):
            self.assertContains(response, f'<ol class="ticket-cards" id="board-cards-{stage}">', count=1)
        self.assertEqual(
            self.client.get("/tickets/?project=LUNORA&project=HAUS").context["scope_chips"]["label"],
            "Lunora +1",
        )
        self.assertEqual(self.client.get("/tickets/?project=HAUS").context["scope_chips"]["label"], "Haus")

        response = self.client.get("/tickets/?project=haus&project=GEHEIM")
        self.assertEqual(self.cards(response), {self.roof})
        self.assertEqual(response.context["sidebar"]["project"], self.haus)
        self.assertNotContains(response, 'class="ticket-card-project"')
        self.assertContains(response, 'href="?project=HAUS&amp;project=LUNORA"')
        self.assertContains(response, f'<input type="hidden" name="task_list" value="{self.haus.pk}">')
        self.assertContains(response, 'href="/tickets/HAUS/releases/"')

        response = self.client.get("/tickets/?project=LUNORA&project=HAUS&q=dach")
        self.assertEqual(self.cards(response), {self.roof})
        self.assertContains(response, '<input type="hidden" name="project" value="LUNORA">')

    def test_grouping_splits_the_board_into_project_lanes(self):
        response = self.client.get("/tickets/?group=project")
        self.assertContains(response, 'id="board-cards-HAUS-in_progress"', count=1)
        lanes = response.context["board"]["lanes"]
        self.assertEqual([lane["project"] for lane in lanes], [self.lunora, self.haus])
        self.assertEqual(
            [[len(cell["cards"]) for cell in lane["cells"]] for lane in lanes][1], [0, 1, 0, 0, 0]
        )
        self.assertContains(response, "Gruppierung aufheben")
        # One project shown: nothing to group.
        self.assertFalse(self.client.get("/tickets/?group=project&project=HAUS").context["grouped"])

    def test_grouped_lanes_offer_creating_and_archiving_per_project(self):
        Task.objects.create(
            user=self.user, title="Fertig", task_list=self.haus, sprint=self.sprint, is_done=True
        )
        response = self.client.get("/tickets/?group=project")
        lanes = response.context["board"]["lanes"]
        self.assertEqual([lane["own_done"] for lane in lanes], [0, 1])
        page = response.content.decode()
        # One add form per open stage and lane, each for the lane's own project.
        self.assertEqual(page.count('aria-label="Titel des neuen Tickets in Haus: Offen"'), 1)
        self.assertEqual(page.count(f'<input type="hidden" name="task_list" value="{self.haus.pk}">'), 4)
        self.assertEqual(page.count(f'<input type="hidden" name="task_list" value="{self.lunora.pk}">'), 4)
        self.assertContains(response, 'aria-label="Alle erledigten Tickets von Haus archivieren"')
        self.assertNotContains(response, 'aria-label="Alle erledigten Tickets von Lunora archivieren"')

        response = self.client.post(
            "/tasks/",
            {
                "form_name": "tickets_archive_done",
                "sprint_id": self.sprint.pk,
                "project": "HAUS",
                "return_to": "/tickets/?group=project",
            },
        )
        self.assertRedirects(response, "/tickets/?group=project")
        self.assertIsNotNone(Task.objects.get(title="Fertig").archived_at)

    def test_the_backlog_drawer_follows_the_filters_and_can_be_searched(self):
        for number in range(6):
            Task.objects.create(user=self.user, title=f"Idee {number}", task_list=self.lunora)
        bug = Task.objects.create(
            user=self.user, title="Backlog-Bug", task_list=self.haus, kind=Task.KIND_BUG
        )
        response = self.client.get("/tickets/")
        self.assertEqual(len(response.context["board"]["backlog_cards"]), 7)
        self.assertContains(response, 'id="board-backlog-search"')
        self.assertContains(response, 'id="board-backlog-list"')
        self.assertContains(response, 'data-backlog-url="/tickets/board/backlog/"')
        # The drawer's search asks the server (LUNORA-93): every word in the key or title.
        found = self.client.get("/tickets/board/backlog/?search=" + bug.key.lower())
        self.assertContains(found, f'data-backlog-card="{bug.pk}"')
        self.assertNotContains(found, "Idee")
        found = self.client.get("/tickets/board/backlog/?search=idee 3")
        self.assertContains(found, "Idee 3")
        self.assertNotContains(found, "Idee 2")

        response = self.client.get("/tickets/?kind=bug")
        self.assertEqual([card["task"] for card in response.context["board"]["backlog_cards"]], [bug])
        self.assertNotContains(response, 'id="board-backlog-search"')
        response = self.client.get("/tickets/?kind=epic&q=nichts")
        self.assertContains(response, "Kein Backlog-Ticket passt zu den Filtern.")

    def test_a_long_backlog_drawer_comes_in_pages(self):
        # LUNORA-93: the board renders the first page in board order, the rest is fetched by offset.
        for number in range(BACKLOG_PAGE_SIZE + 5):
            Task.objects.create(user=self.user, title=f"Ticket {number:02d}", task_list=self.lunora)
        urgent = Task.objects.create(
            user=self.user, title="Dringend", task_list=self.lunora, priority=Task.PRIORITY_HIGH
        )
        total = BACKLOG_PAGE_SIZE + 6
        response = self.client.get("/tickets/?project=LUNORA")
        board = response.context["board"]
        self.assertEqual(board["backlog_total"], total)
        self.assertEqual(len(board["backlog_cards"]), BACKLOG_PAGE_SIZE)
        self.assertEqual(board["backlog_cards"][0]["task"], urgent)
        self.assertContains(response, f'<span class="ticket-column-count">{total}</span>', html=True)
        self.assertContains(
            response,
            f'data-backlog-more="/tickets/board/backlog/?project=LUNORA&amp;offset={BACKLOG_PAGE_SIZE}"',
        )
        self.assertContains(response, "6 weitere laden")

        more = self.client.get(f"/tickets/board/backlog/?project=LUNORA&offset={BACKLOG_PAGE_SIZE}")
        self.assertEqual(more.status_code, 200)
        self.assertEqual(more["Cache-Control"], "private, no-store")
        self.assertEqual(more.content.decode().count("data-backlog-card="), 6)
        self.assertNotContains(more, "data-backlog-more=")
        # Its "Ins Board" forms return to the board, not to the fragment.
        self.assertContains(more, 'name="return_to" value="/tickets/?project=LUNORA"')
        self.assertContains(more, f'name="sprint_id" value="{self.sprint.pk}"')

        # After a swap tickets.js fetches back as many rows as were shown, in one request.
        everything = self.client.get(f"/tickets/board/backlog/?project=LUNORA&limit={total}")
        self.assertEqual(everything.content.decode().count("data-backlog-card="), total)
        self.assertEqual(self.client.post("/tickets/board/backlog/").status_code, 405)

    def test_backlog_and_timeline_span_projects_and_the_sidebar_counts_all(self):
        response = self.client.get("/tickets/backlog/")
        sprint_cards = {
            card["task"] for item in response.context["backlog"]["sprints"] for card in item["cards"]
        }
        self.assertEqual(sprint_cards, {self.app, self.roof})
        self.assertEqual(response.context["sidebar"]["active"], "backlog")
        self.assertEqual(
            {item.key: item.open_count for item in response.context["sidebar"]["projects"]},
            {"LUNORA": 1, "HAUS": 1},
        )
        timeline = self.client.get("/tickets/timeline/?project=HAUS").context["timeline"]
        self.assertEqual([row["task"] for row in timeline["rows"]], [self.roof])

    def test_the_dashboard_widget_opens_the_board_or_the_inbox(self):
        from app.services.dashboard import normalize_dashboard_layout

        def stored(value):
            return normalize_dashboard_layout(
                {"order": [], "hidden": [], "widgets": {"tasks": {"open": value}}}
            )

        self.assertEqual(stored("inbox")["widgets"]["tasks"]["open"], "inbox")
        self.assertEqual(stored("kanban")["widgets"]["tasks"]["open"], "board")
        self.assertContains(self.client.get("/home/"), 'aria-label="Board öffnen"')


class SprintBurndownTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        self.client.force_login(self.user)
        self.project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        local_now = localtime_for_user(timezone.now(), self.user)
        self.now = local_now.replace(hour=12, minute=0, second=0, microsecond=0)
        self.today = self.now.date()
        self.sprint = Sprint.objects.create(
            owner=self.user,
            name="Sprint 1",
            state=Sprint.STATE_ACTIVE,
            started_at=self.now - timedelta(days=3),
            start_date=self.today - timedelta(days=3),
            end_date=self.today + timedelta(days=3),
        )
        created = self.now - timedelta(days=5)
        self.done = self._ticket("Erledigt im Sprint", sprint=self.sprint, created_at=created)
        self.open = self._ticket("Noch offen", sprint=self.sprint, created_at=created)
        self.added = self._ticket("Später dazu", sprint=self.sprint, created_at=created)
        self.removed = self._ticket("Wieder raus", sprint=None, created_at=created)
        self._ticket("Epic", sprint=self.sprint, kind=Task.KIND_EPIC, created_at=created)
        self._event(self.done, "status", "In Arbeit", "Erledigt", days=2)
        self._event(self.added, "sprint", "Backlog", "Sprint 1", days=1)
        self._event(self.removed, "sprint", "Sprint 1", "Backlog", days=2)
        Task.objects.filter(pk=self.done.pk).update(stage=Task.STATUS_DONE, is_done=True)

    def _ticket(self, title, *, created_at, **fields):
        task = Task.objects.create(user=self.user, title=title, task_list=self.project, **fields)
        Task.objects.filter(pk=task.pk).update(created_at=created_at)  # auto_now_add ignores the kwarg
        task.refresh_from_db()
        return task

    def _event(self, task, field, old, new, *, days):
        TicketEvent.objects.create(
            task=task,
            actor=self.user,
            field=field,
            old_value=old,
            new_value=new,
            created_at=self.now - timedelta(days=days),
        )

    def test_burndown_can_count_story_points(self):
        # LUNORA-95: each ticket weighs its current estimate; unestimated ones (the removed one) count 0.
        Task.objects.filter(pk=self.done.pk).update(story_points=5)
        Task.objects.filter(pk=self.open.pk).update(story_points=3)
        Task.objects.filter(pk=self.added.pk).update(story_points=8)
        chart = sprint_burndown(self.user, self.sprint, [self.project], now=self.now, points=True)
        self.assertEqual([row["actual"] for row in chart["rows"]], [8, 3, 11, 11, None, None, None])
        self.assertEqual(chart["start_value"], 8)
        self.assertIn("Story Points offen", chart["summary"])
        self.assertTrue(chart["has_points"])
        self.assertTrue(sprint_burndown(self.user, self.sprint, [self.project], now=self.now)["has_points"])

        board = self.client.get("/tickets/?unit=points")
        self.assertContains(board, "Offene Story Points")
        self.assertContains(board, 'href="?unit=points" aria-current="true" data-soft-link>Story Points</a>')
        self.assertContains(board, "5/16 SP")

    def test_open_tickets_per_day_follow_status_and_sprint_history(self):
        chart = sprint_burndown(self.user, self.sprint, [self.project], now=self.now)
        self.assertEqual([row["actual"] for row in chart["rows"]], [3, 1, 2, 2, None, None, None])
        self.assertEqual([row["ideal"] for row in chart["rows"]], [3, 2.5, 2, 1.5, 1, 0.5, 0])
        self.assertEqual(chart["start_value"], 3)
        self.assertTrue(chart["has_ideal"])
        self.assertEqual(chart["current"]["day"], self.today)
        self.assertEqual(len(chart["actual_points"].split()), 4)

    def test_a_sprint_without_end_date_has_no_ideal_line(self):
        Sprint.objects.filter(pk=self.sprint.pk).update(is_infinite=True)
        self.sprint.refresh_from_db()
        chart = sprint_burndown(self.user, self.sprint, [self.project], now=self.now)
        self.assertFalse(chart["has_ideal"])
        self.assertEqual([row["actual"] for row in chart["rows"]], [3, 1, 2, 2])
        self.assertIsNone(chart["ideal_line"])

    def test_a_sprint_starting_later_has_no_chart_yet(self):
        Sprint.objects.filter(pk=self.sprint.pk).update(start_date=self.today + timedelta(days=1))
        self.sprint.refresh_from_db()
        self.assertIsNone(sprint_burndown(self.user, self.sprint, [self.project], now=self.now))

    def test_renaming_a_sprint_keeps_its_history(self):
        sprint, error = save_sprint(
            self.user,
            "Umbenannt",
            start_date=self.sprint.start_date,
            end_date=self.sprint.end_date,
            sprint_id=self.sprint.pk,
        )
        self.assertEqual((sprint.name, error), ("Umbenannt", ""))
        chart = sprint_burndown(self.user, sprint, [self.project], now=self.now)
        self.assertEqual([row["actual"] for row in chart["rows"]], [3, 1, 2, 2, None, None, None])
        self.assertEqual(
            list(self.added.events.values_list("old_value", "new_value")), [("Backlog", "Umbenannt")]
        )

    def test_a_completed_sprint_has_a_report(self):
        moved, done, error = complete_sprint(self.user, self.sprint.pk)
        self.assertEqual((moved, done, error), (2, 1, ""))
        self.sprint.refresh_from_db()
        earlier = Sprint.objects.create(
            owner=self.user,
            name="Sprint 0",
            state=Sprint.STATE_COMPLETED,
            completed_at=self.sprint.completed_at - timedelta(days=14),
        )
        self._ticket("Alt erledigt", sprint=earlier, is_done=True, created_at=self.now - timedelta(days=20))

        report = sprint_report(self.user, self.sprint)
        self.assertEqual([card["task"] for card in report["done"]], [self.done])
        self.assertEqual(
            {(card["task"], card["moved_to"]) for card in report["moved"]},
            {(self.open, "Backlog"), (self.added, "Backlog")},
        )
        self.assertEqual((report["committed"], report["not_done"], report["percent"]), (3, 2, 33))
        self.assertIsNotNone(report["burndown"])
        self.assertEqual(
            [(row["sprint"], row["done"], row["is_current"]) for row in report["velocity"]],
            [(earlier, 1, False), (self.sprint, 1, True)],
        )

        response = self.client.get(f"/tickets/sprints/{self.sprint.pk}/")
        self.assertContains(response, "<h1>Sprint 1</h1>", html=True)
        self.assertContains(response, "33 %")
        self.assertContains(response, "→ Backlog")
        self.assertContains(response, "Velocity")
        self.assertContains(response, f'id="sprint-burndown-{self.sprint.pk}" open')
        backlog = self.client.get("/tickets/backlog/")
        self.assertContains(backlog, f'href="/tickets/sprints/{self.sprint.pk}/"')

        bob = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        self.client.force_login(bob)
        self.assertEqual(self.client.get(f"/tickets/sprints/{self.sprint.pk}/").status_code, 404)

    def test_the_board_shows_the_burndown_with_a_table_view(self):
        response = self.client.get("/tickets/")
        self.assertIsNotNone(response.context["board"]["burndown"])
        self.assertContains(response, 'class="burndown-chart"')
        self.assertContains(response, f'id="sprint-burndown-{self.sprint.pk}"')
        self.assertContains(response, "Ideallinie")
        self.assertContains(response, "Als Tabelle")


class OverviewAndHomeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        self.bob = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        self.client.force_login(self.user)
        self.project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")

    def _ticket(self, title, **fields):
        return Task.objects.create(user=self.user, title=title, task_list=self.project, **fields)

    def test_overview_tiles_due_soon_and_activity(self):
        epic = self._ticket("Jira", kind=Task.KIND_EPIC, assignee=self.bob)
        soon = self._ticket("Bald", due_at=timezone.now() + timedelta(days=2), stage=Task.STATUS_IN_TEST)
        self._ticket("Später", due_at=timezone.now() + timedelta(days=30))
        self.client.post("/tasks/", {"form_name": "task_status", "task_id": soon.pk, "status": "in_review"})
        response = self.client.get("/tickets/LUNORA/")
        overview = response.context["overview"]
        self.assertEqual(overview["review_test"], 1)
        self.assertEqual([card["task"] for card in overview["due_soon_items"]], [soon])
        self.assertEqual(overview["due_soon_items"][0]["relative"], "in 2 Tagen")
        self.assertEqual(overview["epics"][0]["person"]["id"], self.bob.pk)
        [item] = overview["activity_items"]
        self.assertEqual((item["field"], item["status"]), ("status", "in_review"))
        self.assertContains(response, 'href="/tickets/backlog/?view=overdue"')
        self.assertContains(response, 'id="project-edit"')
        self.assertEqual(epic.key, "LUNORA-1")

    def test_home_lists_my_open_work_across_projects(self):
        other = TaskList.objects.create(owner=self.bob, name="Haus", key="HAUS")
        assigned = Task.objects.create(user=self.bob, title="Für Ada", task_list=other, assignee=self.user)
        mine = self._ticket("Meins", due_at=timezone.now() - timedelta(days=1))
        self._ticket("Bobs", assignee=self.bob)
        self._ticket("Fertig", is_done=True)
        response = self.client.get("/tickets/projects/")
        self.assertEqual([card["task"] for card in response.context["my_work"]], [mine, assigned])
        self.assertEqual(response.context["my_work"][0]["relative"], "seit 1 Tag")
        self.assertContains(response, 'href="/tickets/HAUS/"')

    def test_project_rename_returns_to_the_overview(self):
        response = self.client.post(
            "/tasks/",
            {
                "form_name": "task_list_rename",
                "task_list_id": self.project.pk,
                "name": "Lunora 2",
                "return_to": "/tickets/LUNORA/",
            },
        )
        self.assertRedirects(response, "/tickets/LUNORA/")
        self.project.refresh_from_db()
        self.assertEqual(self.project.name, "Lunora 2")


class TicketLinkTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        self.bob = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        self.client.force_login(self.user)
        self.project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        self.sprint = Sprint.objects.create(
            owner=self.user, name="Sprint 1", state=Sprint.STATE_ACTIVE, started_at=timezone.now()
        )
        self.first = Task.objects.create(
            user=self.user, title="API", task_list=self.project, sprint=self.sprint
        )
        self.second = Task.objects.create(
            user=self.user, title="UI", task_list=self.project, sprint=self.sprint
        )

    def _link(self, task, kind, key):
        return self.client.post(
            "/tasks/",
            {
                "form_name": "ticket_link_add",
                "task_id": task.pk,
                "link_kind": kind,
                "link_key": key,
                "return_to": "/browse/LUNORA-1/",
            },
        )

    def test_duplicate_and_cause_links_read_from_both_sides(self):
        """LUNORA-166: more link kinds, each with its own label on either ticket."""
        self._link(self.second, "duplicates", "LUNORA-1")
        third = Task.objects.create(user=self.user, title="Bug", task_list=self.project)
        self._link(third, "caused_by", "LUNORA-1")
        labels = [
            (item["label"], item["other"].key)
            for item in self.client.get("/browse/LUNORA-1/").context["links"]
        ]
        self.assertEqual(labels, [("hat Duplikat", "LUNORA-2"), ("verursacht", "LUNORA-3")])
        self.assertEqual(
            [item["label"] for item in self.client.get("/browse/LUNORA-2/").context["links"]],
            ["ist Duplikat von"],
        )

    def test_closing_a_duplicate_sets_the_resolution(self):
        self._link(self.second, "duplicates", "LUNORA-1")
        self.client.post("/tasks/", {"form_name": "task_status", "task_id": self.second.pk, "status": "done"})
        self.second.refresh_from_db()
        self.assertEqual(self.second.resolution, Task.RESOLUTION_DUPLICATE)
        self.assertTrue(self.second.events.filter(field="resolution").exists())
        self.client.post("/tasks/", {"form_name": "task_status", "task_id": self.first.pk, "status": "done"})
        self.first.refresh_from_db()
        self.assertEqual(self.first.resolution, "")

    def test_copy_links_the_clone_to_its_original(self):
        from app.services.tasks import duplicate_ticket

        clone = duplicate_ticket(self.user, self.first.pk)
        link = TicketLink.objects.get()
        self.assertEqual((link.from_task, link.to_task, link.kind), (clone, self.first, "clones"))
        labels = [item["label"] for item in self.client.get("/browse/LUNORA-1/").context["links"]]
        self.assertEqual(labels, ["wurde geklont als"])

    def test_blocked_by_link_shows_on_both_tickets_and_board(self):
        self.assertRedirects(self._link(self.second, "blocked_by", "lunora-1"), "/browse/LUNORA-1/")
        link = TicketLink.objects.get()
        self.assertEqual((link.from_task, link.to_task, link.kind), (self.first, self.second, "blocks"))
        page = self.client.get("/browse/LUNORA-2/")
        self.assertEqual(
            [(item["label"], item["blocks_this"]) for item in page.context["links"]],
            [("wird blockiert von", True)],
        )
        self.assertContains(self.client.get("/browse/LUNORA-1/"), "blockiert")
        board = ticket_board(self.user, [self.project], {})
        cards = {card["task"]: card for column in board["columns"] for card in column["cards"]}
        self.assertTrue(cards[self.second]["blocked"])
        self.assertFalse(cards[self.first]["blocked"])
        self.assertEqual(self.second.events.get(field="link").new_value, "wird blockiert von LUNORA-1")

        self._link(self.first, "relates", "LUNORA-2")
        self.assertEqual(TicketLink.objects.count(), 1)  # already linked

        self.client.post("/tasks/", {"form_name": "ticket_link_delete", "link_id": link.pk})
        self.assertFalse(TicketLink.objects.exists())

    def test_moving_a_blocked_ticket_to_in_progress_asks_first(self):
        question = 'data-confirm="LUNORA-2 wird noch von LUNORA-1 blockiert. Trotzdem verschieben?"'
        TicketLink.objects.create(from_task=self.first, to_task=self.second, kind=TicketLink.KIND_BLOCKS)
        for url in ("/tickets/", "/browse/LUNORA-2/"):
            self.assertContains(self.client.get(url), question, count=1)
        backlog = self.client.get("/tickets/backlog/")
        self.assertContains(backlog, 'data-blocked-by="LUNORA-1"', count=1)
        self.assertNotContains(self.client.get("/browse/LUNORA-1/"), "Trotzdem verschieben")

        self.client.post("/tasks/", {"form_name": "task_status", "task_id": self.first.pk, "status": "done"})
        self.assertNotContains(self.client.get("/tickets/"), "Trotzdem verschieben")

    def test_starting_a_sprint_names_blockers_left_in_the_backlog(self):
        planned = Sprint.objects.create(owner=self.user, name="Sprint 2", state=Sprint.STATE_PLANNED)
        waiting = Task.objects.create(user=self.user, title="C", task_list=self.project, sprint=planned)
        blocker = Task.objects.create(user=self.user, title="Im Backlog", task_list=self.project)
        for source in (blocker, self.first):
            TicketLink.objects.create(from_task=source, to_task=waiting, kind=TicketLink.KIND_BLOCKS)

        page = self.client.get("/tickets/backlog/")
        self.assertContains(page, "Von Tickets im Backlog blockiert", count=1)
        blockers = {item["sprint"]: item["blockers"] for item in page.context["backlog"]["sprints"]}
        self.assertEqual([link.from_task for link in blockers[planned]], [blocker])
        self.assertEqual(blockers[self.sprint], [])

    def test_timeline_links_blocking_tickets_and_marks_date_conflicts(self):
        self.first.start_date, self.first.due_at = date(2026, 11, 2), datetime(2026, 11, 10, 12, tzinfo=UTC)
        self.first.save()
        self.second.start_date, self.second.due_at = date(2026, 11, 5), datetime(2026, 11, 20, 12, tzinfo=UTC)
        self.second.save()
        TicketLink.objects.create(from_task=self.first, to_task=self.second, kind=TicketLink.KIND_BLOCKS)

        def link():
            return project_timeline(self.user, [self.project], "2026-11")["links"]

        self.assertEqual(link(), [{"from": self.first.pk, "to": self.second.pk, "conflict": True}])
        page = self.client.get("/tickets/timeline/?start=2026-11")
        self.assertContains(page, "wartet auf LUNORA-1 (Terminkonflikt)")
        self.assertContains(page, 'class="timeline-link is-conflict"')
        # Starting on the day the predecessor is due is fine, and so is a finished predecessor.
        Task.objects.filter(pk=self.second.pk).update(start_date=date(2026, 11, 10))
        self.assertFalse(link()[0]["conflict"])
        Task.objects.filter(pk=self.second.pk).update(start_date=date(2026, 11, 5))
        Task.objects.filter(pk=self.first.pk).update(is_done=True)
        self.assertFalse(link()[0]["conflict"])

    def test_link_rules(self):
        self._link(self.first, "blocks", "LUNORA-1")
        self._link(self.first, "blocks", "NOPE-9")
        foreign = Task.objects.create(user=self.bob, title="Fremd", task_list=self.project)
        self._link(foreign, "blocks", "LUNORA-1")
        self.assertFalse(TicketLink.objects.exists())
        TicketLink.objects.create(from_task=foreign, to_task=self.first)
        self.client.force_login(User.objects.create_user("eve", "eve@example.com", "pw-123456789"))
        self.client.post(
            "/tasks/", {"form_name": "ticket_link_delete", "link_id": TicketLink.objects.get().pk}
        )
        self.assertTrue(TicketLink.objects.exists())

    def test_link_survives_trash_when_the_other_end_exists(self):
        TicketLink.objects.create(from_task=self.first, to_task=self.second)
        item = trash_task(self.user, self.first.pk)
        self.assertFalse(TicketLink.objects.exists())
        restore_item(self.user, item.pk)
        self.assertTrue(TicketLink.objects.filter(from_task_id=self.first.pk, to_task=self.second).exists())


class ReleaseTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        self.bob = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        self.client.force_login(self.user)
        self.project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        self.other = TaskList.objects.create(owner=self.user, name="Haus", key="HAUS")

    def _post(self, **data):
        return self.client.post("/tasks/", {**data, "return_to": "/tickets/LUNORA/releases/"})

    def test_create_plan_release_and_page(self):
        self._post(
            form_name="release_save", task_list_id=self.project.pk, name="1.4", release_date="2026-12-01"
        )
        self._post(form_name="release_save", task_list_id=self.project.pk, name=" 1.4 ")
        release = Release.objects.get()
        ticket = Task.objects.create(user=self.user, title="API", task_list=self.project)
        done = Task.objects.create(user=self.user, title="UI", task_list=self.project, is_done=True)
        elsewhere = Task.objects.create(user=self.user, title="Dach", task_list=self.other)

        self._post(form_name="ticket_release", task_id=ticket.pk, release_id=release.pk)
        self._post(form_name="ticket_release", task_id=elsewhere.pk, release_id=release.pk)
        self._post(
            form_name="task_bulk",
            task_ids=[done.pk, elsewhere.pk],
            bulk_action="release",
            bulk_release=release.pk,
        )
        self.assertEqual(set(release.tickets.all()), {ticket, done})
        self.assertEqual(ticket.events.get(field="release").new_value, "1.4")

        [item] = project_releases(self.user, self.project)
        self.assertEqual((item["done"], item["total"], item["percent"]), (1, 2, 50))
        self.assertEqual(item["state"], "overdue")
        self._post(form_name="release_toggle", release_id=release.pk)
        response = self.client.get("/tickets/LUNORA/releases/")
        self.assertContains(response, "Veröffentlicht")
        self.assertContains(response, ticket.key)
        self.assertContains(response, 'id="releases-content" data-soft-region')
        self.assertContains(self.client.get(f"/browse/{ticket.key}/"), 'name="release_id"')

    def test_releases_list_newest_first_with_undated_ones_on_top(self):
        for name, day in (
            ("alt", "2026-12-01"),
            ("neu", "2026-12-15"),
            ("mitte", "2026-12-08"),
            ("geplant", None),
        ):
            Release.objects.create(task_list=self.project, name=name, release_date=day)
        ticket = Task.objects.create(user=self.user, title="API", task_list=self.project)

        names = [item["release"].name for item in project_releases(self.user, self.project)]
        self.assertEqual(names, ["geplant", "neu", "mitte", "alt"])
        response = self.client.get(f"/browse/{ticket.key}/")
        self.assertEqual([release.name for release in response.context["project_releases"]], names)

    def test_release_notes_group_done_tickets_by_type(self):
        release = Release.objects.create(task_list=self.project, name="1.4", release_date=date(2026, 12, 1))
        story = Task.objects.create(
            user=self.user,
            title="Neue *Suche*",
            task_list=self.project,
            kind=Task.KIND_STORY,
            release=release,
        )
        bug = Task.objects.create(
            user=self.user,
            title="Absturz\nbeim Start",
            task_list=self.project,
            kind=Task.KIND_BUG,
            release=release,
        )
        task = Task.objects.create(user=self.user, title="Aufräumen", task_list=self.project, release=release)
        Task.objects.filter(pk__in=[story.pk, bug.pk]).update(is_done=True, stage=Task.STATUS_DONE)

        [item] = project_releases(self.user, self.project)
        self.assertEqual(
            item["notes"],
            "## 1.4 (2026-12-01)\n\n"
            f"### Neue Funktionen\n\n- {story.key}: Neue \\*Suche\\*\n\n"
            f"### Bugfixes\n\n- {bug.key}: Absturz beim Start\n\n"
            f"### Noch offen\n\n- {task.key}: Aufräumen (Offen)\n",
        )

        page = self.client.get("/tickets/LUNORA/releases/")
        self.assertContains(page, f'data-copy-from="release-notes-{release.pk}"')
        self.assertContains(page, f'href="?notes={release.pk}" download')
        download = self.client.get(f"/tickets/LUNORA/releases/?notes={release.pk}")
        self.assertEqual(download["Content-Type"], "text/markdown; charset=utf-8")
        self.assertIn('filename="release-notes-14.md"', download["Content-Disposition"])
        self.assertEqual(download.content.decode(), item["notes"])
        self.assertEqual(self.client.get("/tickets/LUNORA/releases/?notes=999").status_code, 404)
        # Someone who sees no ticket of the project gets no notes either.
        self.client.force_login(self.bob)
        self.assertEqual(self.client.get(f"/tickets/LUNORA/releases/?notes={release.pk}").status_code, 404)

    def test_only_the_owner_manages_releases(self):
        release = Release.objects.create(task_list=self.project, name="1.0")
        self.client.force_login(self.bob)
        self._post(form_name="release_save", task_list_id=self.project.pk, name="2.0")
        self._post(form_name="release_delete", release_id=release.pk)
        self.assertEqual(list(Release.objects.values_list("name", flat=True)), ["1.0"])

    def test_release_comes_back_from_the_trash_only_if_it_still_exists(self):
        release = Release.objects.create(task_list=self.project, name="1.0")
        ticket = Task.objects.create(user=self.user, title="API", task_list=self.project, release=release)
        item = trash_task(self.user, ticket.pk)
        release.delete()
        restore_item(self.user, item.pk)
        self.assertIsNone(Task.objects.get(pk=ticket.pk).release)


class AssistantAndTimelineDragTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        self.client.force_login(self.user)
        self.project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")

    def test_historical_assistant_event_still_renders_without_button(self):
        ticket = Task.objects.create(user=self.user, title="API", task_list=self.project)
        TicketEvent.objects.create(
            task=ticket, actor=self.user, field="assistant", old_value="", new_value="Claude"
        )
        page = self.client.get("/browse/LUNORA-1/?activity=history")
        self.assertNotContains(page, "An Claude geben")
        self.assertNotContains(page, "ticket_assistant")
        self.assertContains(page, "KI-Bearbeiter")

    def test_drag_moves_and_stretches_ticket_dates(self):
        due = timezone.make_aware(datetime(2026, 12, 10, 14, 30))
        ticket = Task.objects.create(
            user=self.user, title="API", task_list=self.project, start_date=date(2026, 12, 1), due_at=due
        )

        def drag(**days):
            return self.client.post(
                "/tasks/",
                {
                    "form_name": "ticket_dates",
                    "task_id": ticket.pk,
                    **days,
                    "return_to": "/tickets/timeline/?project=LUNORA",
                },
            )

        self.assertRedirects(drag(move_days=7), "/tickets/timeline/?project=LUNORA")
        ticket.refresh_from_db()
        self.assertEqual(ticket.start_date, date(2026, 12, 8))
        self.assertEqual(
            localtime_for_user(ticket.due_at, self.user).replace(tzinfo=None), datetime(2026, 12, 17, 14, 30)
        )
        drag(end_days=-3)
        ticket.refresh_from_db()
        self.assertEqual(localtime_for_user(ticket.due_at, self.user).date(), date(2026, 12, 14))
        drag(end_days=-30)  # end before start: refused
        ticket.refresh_from_db()
        self.assertEqual(localtime_for_user(ticket.due_at, self.user).date(), date(2026, 12, 14))
        self.assertEqual(set(ticket.events.values_list("field", flat=True)), {"start_date", "due_at"})

        timeline = project_timeline(self.user, [self.project], "2026-12")
        self.assertTrue(timeline["rows"][0]["movable"])
        other = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        self.client.force_login(other)
        drag(move_days=1)
        ticket.refresh_from_db()
        self.assertEqual(ticket.start_date, date(2026, 12, 8))


class ProjectImageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="ada", password="pw")
        Profile.objects.create(user=self.user, display_name="Ada")
        self.client.force_login(self.user)

    def upload(self, data=PNG_1X1_BYTES, name="logo.png"):
        return SimpleUploadedFile(name, data, content_type="image/png")

    def test_create_with_image_shows_it_instead_of_the_color(self):
        self.client.post(
            "/tasks/",
            {
                "form_name": "task_list_add",
                "name": "Website",
                "key": "WEB",
                "repository": "ada/web",
                "color": "red",
                "image": self.upload(),
            },
        )
        project = TaskList.objects.get(key="WEB")
        self.assertTrue(project.image.name.startswith("projects/"))
        self.assertNotIn("logo", project.image.name)  # random name, not guessable
        page = self.client.get("/tickets/projects/").content.decode()
        self.assertIn(f'src="{project.image.url}"', page)
        self.assertIn("tickets-project-badge is-image", page)

    def test_edit_replaces_and_removes_the_image_and_deletes_old_files(self):
        project = TaskList.objects.create(owner=self.user, name="Web", key="WEB", image=self.upload())
        storage, first = project.image.storage, project.image.name
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                "/tasks/",
                {
                    "form_name": "task_list_rename",
                    "task_list_id": project.pk,
                    "name": "Web",
                    "color": "violet",
                    "image": self.upload(name="neu.png"),
                },
            )
        project.refresh_from_db()
        self.assertEqual(project.color, "violet")
        self.assertNotEqual(project.image.name, first)
        self.assertFalse(storage.exists(first))
        second = project.image.name
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                "/tasks/",
                {
                    "form_name": "task_list_rename",
                    "task_list_id": project.pk,
                    "name": "Web",
                    "remove_image": "1",
                },
            )
        project.refresh_from_db()
        self.assertFalse(project.image)
        self.assertFalse(storage.exists(second))

    def test_rejects_files_that_are_not_images(self):
        self.client.post(
            "/tasks/",
            {
                "form_name": "task_list_add",
                "name": "Web",
                "repository": "ada/web",
                "image": self.upload(data=b"<svg onload=alert(1)>"),
            },
        )
        self.assertFalse(TaskList.objects.filter(name="Web").exists())
        project = TaskList.objects.create(owner=self.user, name="Web", key="WEB")
        self.client.post(
            "/tasks/",
            {
                "form_name": "task_list_rename",
                "task_list_id": project.pk,
                "name": "Web",
                "image": self.upload(data=b"not an image"),
            },
        )
        project.refresh_from_db()
        self.assertFalse(project.image)

    def test_deleting_the_project_deletes_its_image(self):
        project = TaskList.objects.create(owner=self.user, name="Web", key="WEB", image=self.upload())
        storage, name = project.image.storage, project.image.name
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post("/tasks/", {"form_name": "task_list_delete", "task_list_id": project.pk})
        self.assertFalse(storage.exists(name))


class SprintAndArchiveTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        self.bob = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        self.client.force_login(self.user)
        self.project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")

    def _post(self, **data):
        return self.client.post("/tasks/", {**data, "return_to": data.get("return_to", "/tickets/backlog/")})

    def test_new_tickets_default_to_backlog_and_board_shows_active_sprint_only(self):
        self._post(form_name="task_add", title="Backlog-Ticket", task_list=self.project.pk)
        ticket = Task.objects.get(title="Backlog-Ticket")
        self.assertIsNone(ticket.sprint)

        # Without an active sprint, the board shows its empty state and lists backlog items.
        board_page = self.client.get("/tickets/")
        self.assertContains(board_page, "Kein aktiver Sprint")
        self.assertEqual([card["task"] for card in board_page.context["board"]["backlog_cards"]], [ticket])

        # Create a sprint with name, goal and timeframe, then start it.
        self._post(
            form_name="sprint_save",
            name="Sprint 1",
            goal="Release fertigstellen",
            start_date="2026-12-11",
            end_date="2026-12-25",
        )
        sprint = Sprint.objects.get(name="Sprint 1")
        self.assertEqual(
            (sprint.state, sprint.goal, sprint.is_infinite),
            (Sprint.STATE_PLANNED, "Release fertigstellen", False),
        )
        self._post(form_name="sprint_start", sprint_id=sprint.pk)
        sprint.refresh_from_db()
        self.assertEqual(sprint.state, Sprint.STATE_ACTIVE)

        # Still in backlog: not on the board yet, but available in the board's backlog drawer.
        board = ticket_board(self.user, [self.project], {})
        self.assertEqual(board["open_count"], 0)
        self.assertEqual([card["task"] for card in board["backlog_cards"]], [ticket])

        # Drag from backlog directly onto the Board's "in_progress" column.
        self._post(
            form_name="ticket_sprint",
            task_id=ticket.pk,
            sprint_id=sprint.pk,
            stage=Task.STATUS_IN_PROGRESS,
            return_to="/tickets/",
        )
        ticket.refresh_from_db()
        self.assertEqual((ticket.sprint_id, ticket.stage), (sprint.pk, Task.STATUS_IN_PROGRESS))
        self.assertEqual(ticket.events.get(field="sprint").new_value, "Sprint 1")

        board = ticket_board(self.user, [self.project], {})
        columns = {c["status"]: [card["task"] for card in c["cards"]] for c in board["columns"]}
        self.assertEqual(columns["in_progress"], [ticket])
        self.assertEqual(board["backlog_cards"], [])

        response = self.client.get("/tickets/")
        self.assertContains(response, "Sprint 1")
        self.assertContains(response, "Release fertigstellen")

    def test_infinite_sprint_and_ticket_archiving(self):
        self._post(
            form_name="sprint_save",
            name="Dauerlauf",
            goal="Laufende Verbesserungen",
            is_infinite="on",
            start_date="2026-12-11",
            end_date="2026-12-20",  # cleared when infinite
            start_now="on",
        )
        sprint = Sprint.objects.get(name="Dauerlauf")
        self.assertTrue(sprint.is_infinite)
        self.assertIsNone(sprint.end_date)
        self.assertEqual(sprint.state, Sprint.STATE_ACTIVE)

        first = Task.objects.create(
            user=self.user,
            title="Fertig 1",
            task_list=self.project,
            sprint=sprint,
            is_done=True,
            completed_at=timezone.now(),
        )
        second = Task.objects.create(
            user=self.user,
            title="Fertig 2",
            task_list=self.project,
            sprint=sprint,
            is_done=True,
            completed_at=timezone.now(),
        )
        open_ticket = Task.objects.create(
            user=self.user, title="Offen", task_list=self.project, sprint=sprint
        )

        # Board shows infinite pill and unarchived done cards in the Erledigt column.
        board_page = self.client.get("/tickets/")
        self.assertContains(board_page, "Unendlich")
        self.assertContains(board_page, "Fertig 1")
        self.assertContains(board_page, "Alle archivieren")

        # Archive one ticket: disappears from board, appears in /tickets/archive/.
        self._post(form_name="ticket_archive", task_id=first.pk, return_to="/tickets/")
        archive_page = self.client.get("/tickets/archive/")
        self.assertContains(
            archive_page, 'id="archive-bulk" method="post" action="/tasks/" data-ticket-bulk data-soft'
        )
        self.assertContains(archive_page, "data-bulk-clear")
        first.refresh_from_db()
        self.assertTrue(first.is_archived)
        self.assertEqual(first.events.get(field="archive").new_value, "Archiviert")

        board = ticket_board(self.user, [self.project], {})
        done_cards = [
            c["task"] for c in next(col for col in board["columns"] if col["status"] == "done")["cards"]
        ]
        self.assertEqual(done_cards, [second])
        self.assertEqual(board["archived_count"], 1)

        # Open tickets cannot be archived.
        self._post(form_name="ticket_archive", task_id=open_ticket.pk)
        open_ticket.refresh_from_db()
        self.assertFalse(open_ticket.is_archived)

        # Archive all remaining done tickets in the sprint at once.
        self._post(form_name="tickets_archive_done", sprint_id=sprint.pk, return_to="/tickets/")
        second.refresh_from_db()
        self.assertTrue(second.is_archived)
        self.assertEqual(
            {card["task"] for card in ticket_archive(self.user, [self.project], {})["cards"]},
            {first, second},
        )

        archive_page = self.client.get("/tickets/archive/")
        self.assertContains(archive_page, "<h1>Archiv</h1>", html=True)
        self.assertContains(archive_page, "Fertig 1")
        self.assertContains(archive_page, "Dauerlauf")

        # Unarchive one ticket: returns to the board's Erledigt column.
        self._post(form_name="ticket_unarchive", task_id=first.pk, return_to="/tickets/archive/")
        first.refresh_from_db()
        self.assertFalse(first.is_archived)
        self.assertEqual(
            [card["task"] for card in ticket_archive(self.user, [self.project], {})["cards"]],
            [second],
        )

        # Reopening an archived ticket clears archived_at automatically.
        self._post(form_name="task_status", task_id=second.pk, status=Task.STATUS_OPEN)
        second.refresh_from_db()
        self.assertFalse(second.is_archived)
        self.assertFalse(second.is_done)

    def test_complete_sprint_moves_open_tickets_and_validation(self):
        # End date before start date is rejected.
        self._post(
            form_name="sprint_save",
            name="Ungültig",
            start_date="2026-12-20",
            end_date="2026-12-10",
        )
        self.assertFalse(Sprint.objects.filter(name="Ungültig").exists())

        sprint1 = Sprint.objects.create(
            owner=self.user, name="Sprint 1", state=Sprint.STATE_ACTIVE, started_at=timezone.now()
        )
        sprint2 = Sprint.objects.create(owner=self.user, name="Sprint 2", state=Sprint.STATE_PLANNED)
        done_t = Task.objects.create(
            user=self.user, title="Erledigt", task_list=self.project, sprint=sprint1, is_done=True
        )
        open_t = Task.objects.create(
            user=self.user, title="Noch offen", task_list=self.project, sprint=sprint1
        )

        # Complete sprint1 and move open tickets into sprint2.
        self._post(form_name="sprint_complete", sprint_id=sprint1.pk, target_sprint_id=sprint2.pk)
        sprint1.refresh_from_db()
        done_t.refresh_from_db()
        open_t.refresh_from_db()
        self.assertEqual(sprint1.state, Sprint.STATE_COMPLETED)
        self.assertEqual(done_t.sprint_id, sprint1.pk)
        self.assertEqual(open_t.sprint_id, sprint2.pk)
        self.assertEqual(open_t.events.get(field="sprint").new_value, "Sprint 2")

        # Bulk sprint move back to backlog, bulk priority, and sprint delete returns tickets to backlog.
        self._post(form_name="task_bulk", task_ids=[open_t.pk], bulk_action="sprint", bulk_sprint="")
        open_t.refresh_from_db()
        self.assertIsNone(open_t.sprint)

        self._post(form_name="task_bulk", task_ids=[open_t.pk], bulk_action="priority", bulk_priority="high")
        open_t.refresh_from_db()
        self.assertEqual(open_t.priority, Task.PRIORITY_HIGH)
        self.assertEqual(open_t.events.get(field="priority").new_value, "Hoch")

        backlog_page = self.client.get("/tickets/backlog/")
        self.assertContains(backlog_page, "data-backlog-context-menu")
        self.assertContains(backlog_page, f'data-backlog-row="{open_t.pk}"')
        self.assertContains(backlog_page, 'data-context-action="sprint"')
        self.assertContains(backlog_page, 'data-context-action="priority"')

        # Only owner can manage their sprints.
        self.client.force_login(self.bob)
        self._post(form_name="sprint_delete", sprint_id=sprint2.pk)
        self.assertTrue(Sprint.objects.filter(pk=sprint2.pk).exists())

    def test_sprint_survives_trash_only_if_sprint_still_exists(self):
        sprint = Sprint.objects.create(owner=self.user, name="Sprint X", state=Sprint.STATE_ACTIVE)
        ticket = Task.objects.create(user=self.user, title="Weg", task_list=self.project, sprint=sprint)
        item = trash_task(self.user, ticket.pk)
        sprint.delete()
        restore_item(self.user, item.pk)
        self.assertIsNone(Task.objects.get(pk=ticket.pk).sprint)

    def test_timeline_hides_archived_filters_collapses_epics_and_shows_markers(self):
        today = timezone.localdate()
        epic = Task.objects.create(
            user=self.user, title="Plattform", task_list=self.project, kind=Task.KIND_EPIC
        )
        open_bug = Task.objects.create(
            user=self.user,
            title="Login kaputt",
            task_list=self.project,
            epic=epic,
            kind=Task.KIND_BUG,
            start_date=today,
            due_at=timezone.now() + timedelta(days=5),
        )
        done_task = Task.objects.create(
            user=self.user,
            title="Schon fertig",
            task_list=self.project,
            epic=epic,
            stage=Task.STATUS_DONE,
            is_done=True,
            due_at=timezone.now() + timedelta(days=2),
        )
        archived = Task.objects.create(
            user=self.user,
            title="Im Archiv",
            task_list=self.project,
            stage=Task.STATUS_DONE,
            is_done=True,
            archived_at=timezone.now(),
        )
        Release.objects.create(task_list=self.project, name="1.0", release_date=today + timedelta(days=3))
        Sprint.objects.create(
            owner=self.user,
            name="Sprint 1",
            state=Sprint.STATE_ACTIVE,
            start_date=today,
            end_date=today + timedelta(days=10),
        )

        response = self.client.get("/tickets/timeline/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, open_bug.key)
        self.assertContains(response, done_task.key)
        self.assertNotContains(response, archived.key)
        self.assertContains(response, f'data-timeline-epic-toggle="{epic.pk}"')
        self.assertContains(response, f'data-timeline-epic-child="{epic.pk}"')
        self.assertContains(response, "Release: 1.0")
        self.assertContains(response, "Sprint-Start: Sprint 1")

        # Hide done tickets via quick filter.
        filtered = self.client.get("/tickets/timeline/?hide_done=1")
        self.assertContains(filtered, open_bug.key)
        self.assertNotContains(filtered, done_task.key)

        # Filter by kind keeps the parent epic for grouping.
        by_kind = self.client.get("/tickets/timeline/?kind=bug")
        self.assertContains(by_kind, open_bug.key)
        self.assertContains(by_kind, epic.key)
        self.assertNotContains(by_kind, done_task.key)

        # Markers can be hidden.
        no_markers = self.client.get("/tickets/timeline/?markers=0")
        self.assertNotContains(no_markers, "timeline-marker-pin")

    def test_ticket_area_labels_templates_and_duplicate(self):
        # Labels can be added and deleted with return_to pointing back into /tickets/.
        add_res = self._post(
            form_name="task_label_add",
            name="Backend",
            color=TASK_COLOR_CHOICES[0][0],
            return_to="/tickets/backlog/",
        )
        self.assertRedirects(add_res, "/tickets/backlog/", fetch_redirect_response=False)
        label = TaskLabel.objects.get(owner=self.user, name="Backend")

        # Create ticket with label and subtask, save as template, use template, and duplicate.
        ticket = Task.objects.create(
            user=self.user,
            title="Release vorbereiten",
            description="Wichtige **Checkliste**",
            priority=Task.PRIORITY_HIGH,
            task_list=self.project,
        )
        ticket.labels.add(label)
        Task.objects.create(
            user=self.user, parent=ticket, task_list=self.project, title="Tests laufen lassen"
        )

        detail = self.client.get(f"/browse/{ticket.key}/")
        self.assertContains(detail, "ticket-labels-manage")
        self.assertContains(detail, "Duplizieren")
        self.assertContains(detail, "Als Vorlage")

        # Save as template with return_to back to ticket detail.
        tpl_save = self._post(
            form_name="task_template_save",
            task_id=ticket.pk,
            return_to=f"/browse/{ticket.key}/",
        )
        self.assertRedirects(tpl_save, f"/browse/{ticket.key}/", fetch_redirect_response=False)
        template = TaskTemplate.objects.get(owner=self.user, title="Release vorbereiten")

        # Use template from ticket area with open_ticket=1 redirects to the new ticket.
        tpl_use = self._post(
            form_name="task_template_use",
            template_id=template.pk,
            open_ticket="1",
            return_to="/tickets/",
        )
        created_from_tpl = (
            Task.objects.filter(user=self.user, title="Release vorbereiten").exclude(pk=ticket.pk).get()
        )
        self.assertRedirects(tpl_use, f"/browse/{created_from_tpl.key}/", fetch_redirect_response=False)
        self.assertEqual(created_from_tpl.subtasks.count(), 1)

        # Duplicate with subtasks.
        dup_with = self._post(form_name="ticket_duplicate", task_id=ticket.pk, include_subtasks="1")
        clone_with = Task.objects.get(user=self.user, title="Release vorbereiten (Kopie)")
        self.assertRedirects(dup_with, f"/browse/{clone_with.key}/", fetch_redirect_response=False)
        self.assertEqual(clone_with.description, "Wichtige **Checkliste**")
        self.assertEqual(clone_with.priority, Task.PRIORITY_HIGH)
        self.assertEqual(list(clone_with.labels.all()), [label])
        self.assertEqual(clone_with.subtasks.count(), 1)

        # Duplicate without subtasks.
        self._post(form_name="ticket_duplicate", task_id=ticket.pk, include_subtasks="0")
        clones = Task.objects.filter(user=self.user, title="Release vorbereiten (Kopie)").order_by("id")
        self.assertEqual(clones.last().subtasks.count(), 0)

        # Other user cannot duplicate someone else's ticket.
        self.client.force_login(self.bob)
        before_count = Task.objects.count()
        self._post(form_name="ticket_duplicate", task_id=ticket.pk)
        self.assertEqual(Task.objects.count(), before_count)

        # Delete label honors return_to.
        self.client.force_login(self.user)
        del_res = self._post(
            form_name="task_label_delete",
            task_label_id=label.pk,
            return_to="/tickets/",
        )
        self.assertRedirects(del_res, "/tickets/", fetch_redirect_response=False)
        self.assertFalse(TaskLabel.objects.filter(pk=label.pk).exists())

    def test_ticket_markdown_and_visible_ticket_key_autolinking(self):
        other_project = TaskList.objects.create(owner=self.bob, name="Geheim", key="SEC")
        secret_ticket = Task.objects.create(user=self.bob, title="Vertraulich", task_list=other_project)
        visible_other = Task.objects.create(user=self.user, title="Sichtbares Ziel", task_list=self.project)
        ticket = Task.objects.create(
            user=self.user,
            title="Markdown-Test",
            task_list=self.project,
            description=(
                "## Plan\n"
                "- [x] Erledigt mit **Fett** und *Kursiv*\n"
                "- [ ] Offen: siehe "
                f"{visible_other.key}, {secret_ticket.key} und `code {visible_other.key}`\n\n"
                "[Doku](https://example.com) und [XSS](javascript:alert(1))\n\n"
                "```python\n"
                f"x = '<script>alert(1)</script>' # {visible_other.key}\n"
                "```\n"
            ),
        )
        TaskComment.objects.create(
            task=ticket,
            author=self.user,
            body=f"Verweis auf {visible_other.key} und {secret_ticket.key} <script>bad()</script>",
        )

        response = self.client.get(f"/browse/{ticket.key}/")
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        # Markdown elements rendered cleanly.
        self.assertIn("<h4>Plan</h4>", html)
        self.assertIn("<strong>Fett</strong>", html)
        self.assertIn("<em>Kursiv</em>", html)
        self.assertIn('class="md-check is-checked"', html)
        self.assertIn(
            '<a href="https://example.com" target="_blank" rel="noopener noreferrer">Doku</a>', html
        )
        self.assertIn('<div class="md-code" data-lang="python">', html)
        # XSS escaped and javascript: links blocked.
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertNotIn("<script>bad()</script>", html)
        self.assertNotIn('href="javascript:', html)
        # Visible ticket key auto-linked, secret ticket key NOT linked, inline code NOT linked.
        self.assertIn(f'href="/browse/{visible_other.key}/"', html)
        self.assertNotIn(f'href="/browse/{secret_ticket.key}/"', html)
        self.assertIn(f"<code>code {visible_other.key}</code>", html)

    def test_board_viewport_class_and_backlog_below_board(self):
        Sprint.objects.create(owner=self.user, name="Sprint Aktiv", state=Sprint.STATE_ACTIVE)
        Task.objects.create(user=self.user, title="Backlog-Punkt", task_list=self.project)
        response = self.client.get("/tickets/")
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn("tickets-shell is-board-viewport", html)
        self.assertLess(html.index('class="ticket-board-scroll"'), html.index('id="board-backlog-region"'))

    def test_sidebar_collapsible_projects_and_starred_flyout(self):
        ticket = Task.objects.create(user=self.user, title="Wichtiges Ticket", task_list=self.project)
        other_project = TaskList.objects.create(owner=self.bob, name="Geheim", key="HID")
        secret_ticket = Task.objects.create(user=self.bob, title="Nicht sichtbar", task_list=other_project)

        # Star own project and ticket.
        res_proj = self._post(
            form_name="ticket_star_toggle", project_id=self.project.pk, return_to="/tickets/"
        )
        self.assertRedirects(res_proj, "/tickets/", fetch_redirect_response=False)
        self._post(form_name="ticket_star_toggle", task_id=ticket.pk, return_to=f"/browse/{ticket.key}/")
        # Starring invisible items is ignored.
        self._post(form_name="ticket_star_toggle", project_id=other_project.pk)
        self._post(form_name="ticket_star_toggle", task_id=secret_ticket.pk)
        self.assertEqual(TicketStar.objects.filter(user=self.user).count(), 2)

        board = self.client.get("/tickets/")
        self.assertContains(board, "sidebar-projects-disclosure")
        self.assertContains(board, "sidebar-starred-menu")
        self.assertContains(board, "Mit Stern markiert")
        self.assertContains(board, ticket.key)

        starred_page = self.client.get("/tickets/starred/")
        self.assertEqual(starred_page.status_code, 200)
        self.assertContains(starred_page, self.project.name)
        self.assertContains(starred_page, ticket.title)

        # Toggle off removes the star.
        self._post(form_name="ticket_star_toggle", task_id=ticket.pk, return_to="/tickets/starred/")
        self.assertEqual(TicketStar.objects.filter(user=self.user).count(), 1)

    def test_ticket_inline_edit_title_and_description(self):
        ticket = Task.objects.create(
            user=self.user, title="Alter Titel", description="Alt", task_list=self.project
        )
        detail = self.client.get(f"/browse/{ticket.key}/")
        self.assertContains(detail, 'data-inline-edit="title"')
        self.assertContains(detail, 'data-inline-edit="description"')

        self._post(
            form_name="ticket_field",
            field="title",
            task_id=ticket.pk,
            title="Neuer Titel",
            return_to=f"/browse/{ticket.key}/",
        )
        self._post(
            form_name="ticket_field",
            field="description",
            task_id=ticket.pk,
            description="Neue **Beschreibung**",
            return_to=f"/browse/{ticket.key}/",
        )
        ticket.refresh_from_db()
        self.assertEqual(ticket.title, "Neuer Titel")
        self.assertEqual(ticket.description, "Neue **Beschreibung**")
        self.assertTrue(ticket.events.filter(field="title", new_value="Neuer Titel").exists())
        self.assertTrue(ticket.events.filter(field="description").exists())

        # Empty title is rejected and keeps the existing title.
        self._post(form_name="ticket_field", field="title", task_id=ticket.pk, title="   ")
        ticket.refresh_from_db()
        self.assertEqual(ticket.title, "Neuer Titel")

        # Shared viewer does not get inline edit controls.
        TaskShare.objects.create(task=ticket, user=self.bob)
        self.client.force_login(self.bob)
        shared_view = self.client.get(f"/browse/{ticket.key}/")
        self.assertNotContains(shared_view, 'data-inline-edit="title"')
        self.assertNotContains(shared_view, 'data-inline-edit="description"')

    def test_type_priority_status_and_label_choices_are_icon_dropdowns(self):
        """LUNORA-82: these selects carry each option's mark for the icon dropdown in base.js."""
        sprint = Sprint.objects.create(
            owner=self.user, name="S1", state=Sprint.STATE_ACTIVE, is_infinite=True
        )
        label = TaskLabel.objects.create(owner=self.user, name="UI", color="violet")
        ticket = Task.objects.create(user=self.user, title="Mit Icons", task_list=self.project, sprint=sprint)
        ticket.labels.add(label)

        board = self.client.get("/tickets/").content.decode()
        self.assertIn('data-icon-select="kind"', board)
        self.assertIn('data-icon-wrap="ticket-kind-icon kind-bug" data-icon="fa-solid fa-bug"', board)
        self.assertIn('data-icon-wrap="ticket-priority is-high" data-icon="fa-solid fa-angles-up"', board)
        self.assertIn('data-icon-wrap="icon-select-swatch tone-violet"', board)
        # "Alle …" entries have no mark.
        self.assertIn('<option value="">Alle Typen</option>', board)

        backlog = self.client.get("/tickets/backlog/").content.decode()
        self.assertIn('data-icon-select="status"', backlog)
        self.assertIn('data-icon-wrap="ticket-status-dot is-in_review"', backlog)

        detail = self.client.get(f"/browse/{ticket.key}/").content.decode()
        self.assertIn('data-icon-select="priority"', detail)
        self.assertIn('data-icon-wrap="ticket-priority is-none" data-icon="fa-solid fa-minus"', detail)
        self.assertIn('data-icon-wrap="ticket-kind-icon kind-story"', detail)

    def test_ticket_lightbox_and_link_combobox(self):
        other_project = TaskList.objects.create(owner=self.user, name="Zweitprojekt", key="ZWEIT")
        other_proj_ticket = Task.objects.create(
            user=self.user, title="Anderes Projekt", task_list=other_project
        )
        same_proj_ticket = Task.objects.create(
            user=self.user, title="Gleiches Projekt", task_list=self.project
        )
        archived_ticket = Task.objects.create(
            user=self.user,
            title="Archiviert",
            task_list=self.project,
            archived_at=timezone.now(),
        )
        ticket = Task.objects.create(user=self.user, title="Hauptticket", task_list=self.project)

        detail = self.client.get(f"/browse/{ticket.key}/")
        self.assertEqual(detail.status_code, 200)
        html = detail.content.decode()
        # Lightbox dialog present (LUNORA-74).
        self.assertIn('id="lightbox"', html)
        # Zoom controls in the lightbox (LUNORA-81).
        for action in ("out", "in", "fit", "actual"):
            self.assertIn(f'data-lightbox-zoom="{action}"', html)
        self.assertIn("data-lightbox-zoom-level", html)
        # Custom ARIA combobox instead of native <datalist> (LUNORA-75).
        self.assertNotIn("<datalist", html)
        self.assertIn('role="combobox"', html)
        self.assertIn('id="ticket-link-listbox"', html)
        html = self.client.get(f"/browse/{ticket.key}/link-candidates/").content.decode()
        self.assertIn(f'data-link-option="{same_proj_ticket.key}"', html)
        self.assertIn(f'data-link-option="{other_proj_ticket.key}"', html)
        self.assertNotIn(f'data-link-option="{archived_ticket.key}"', html)
        # Same-project ticket appears before other-project ticket.
        self.assertLess(
            html.index(f'data-link-option="{same_proj_ticket.key}"'),
            html.index(f'data-link-option="{other_proj_ticket.key}"'),
        )

    def test_complete_sprint_creates_new_sprint_and_moves_open_tickets(self):
        sprint = Sprint.objects.create(
            owner=self.user, name="Sprint 1", state=Sprint.STATE_ACTIVE, started_at=timezone.now()
        )
        open_ticket = Task.objects.create(
            user=self.user, title="Offen", task_list=self.project, sprint=sprint
        )
        done_ticket = Task.objects.create(
            user=self.user,
            title="Erledigt",
            task_list=self.project,
            sprint=sprint,
            stage=Task.STATUS_DONE,
            is_done=True,
        )

        # Duplicate name aborts atomically without completing the old sprint.
        self._post(
            form_name="sprint_complete",
            sprint_id=sprint.pk,
            target_sprint_id="__new__",
            new_sprint_name="Sprint 1",
            new_sprint_start_now="on",
        )
        sprint.refresh_from_db()
        open_ticket.refresh_from_db()
        self.assertEqual(sprint.state, Sprint.STATE_ACTIVE)
        self.assertEqual(open_ticket.sprint_id, sprint.pk)

        # Valid new sprint completes the old one, starts the new one, and moves only open tickets.
        self._post(
            form_name="sprint_complete",
            sprint_id=sprint.pk,
            target_sprint_id="__new__",
            new_sprint_name="Sprint 2",
            new_sprint_goal="Nächstes Ziel",
            new_sprint_is_infinite="on",
            new_sprint_start_now="on",
        )
        sprint.refresh_from_db()
        open_ticket.refresh_from_db()
        done_ticket.refresh_from_db()
        new_sprint = Sprint.objects.get(owner=self.user, name="Sprint 2")
        self.assertEqual(sprint.state, Sprint.STATE_COMPLETED)
        self.assertEqual(new_sprint.state, Sprint.STATE_ACTIVE)
        self.assertTrue(new_sprint.is_infinite)
        self.assertEqual(new_sprint.goal, "Nächstes Ziel")
        self.assertEqual(open_ticket.sprint_id, new_sprint.pk)
        self.assertEqual(done_ticket.sprint_id, sprint.pk)

    def test_board_wip_limits_display_and_highlight(self):
        sprint = Sprint.objects.create(
            owner=self.user, name="WIP Sprint", state=Sprint.STATE_ACTIVE, started_at=timezone.now()
        )
        Task.objects.create(user=self.user, title="T1", task_list=self.project, sprint=sprint)
        Task.objects.create(user=self.user, title="T2", task_list=self.project, sprint=sprint)
        Task.objects.create(
            user=self.user,
            title="T3",
            task_list=self.project,
            sprint=sprint,
            stage=Task.STATUS_IN_PROGRESS,
            is_in_progress=True,
        )

        self._post(form_name="ticket_wip_limits", wip_open="1", wip_in_progress="3")
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.ticket_wip_limits, {"open": 1, "in_progress": 3})

        board = self.client.get("/tickets/")
        self.assertEqual(board.status_code, 200)
        html = board.content.decode()
        self.assertIn("2 / 1", html)
        self.assertIn("1 / 3", html)
        self.assertIn('class="ticket-column is-wip-exceeded"', html)

        # Clearing limits removes them.
        self._post(form_name="ticket_wip_limits", wip_open="", wip_in_progress="")
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.ticket_wip_limits, {})

    def test_person_select_renders_metadata_and_submits(self):
        Profile.objects.update_or_create(
            user=self.user, defaults={"display_name": "Alice Admin", "profile_image": "profiles/alice.png"}
        )
        Profile.objects.update_or_create(user=self.bob, defaults={"display_name": "Bob Beispiel"})
        ticket = Task.objects.create(user=self.user, title="Zuweisen", task_list=self.project)

        detail = self.client.get(f"/browse/{ticket.key}/")
        self.assertEqual(detail.status_code, 200)
        html = detail.content.decode()
        self.assertIn("data-person-select", html)
        self.assertIn("data-yf-native", html)
        self.assertIn(f'data-person-self="{self.user.pk}"', html)
        self.assertIn('data-person-name="Alice Admin"', html)
        self.assertIn('data-person-avatar="/media/profiles/alice.png"', html)
        self.assertIn('data-person-name="Bob Beispiel"', html)
        self.assertIn(f'data-person-subtitle="@{self.bob.username}"', html)

        # Assigning to oneself works without generating a self-notification.
        self._post(
            form_name="ticket_field",
            field="assignee",
            task_id=ticket.pk,
            assignee=self.user.pk,
            return_to=f"/browse/{ticket.key}/",
        )
        ticket.refresh_from_db()
        self.assertEqual(ticket.assignee_id, self.user.pk)

        self._post(
            form_name="ticket_field",
            field="assignee",
            task_id=ticket.pk,
            assignee=self.bob.pk,
            return_to=f"/browse/{ticket.key}/",
        )
        ticket.refresh_from_db()
        self.assertEqual(ticket.assignee_id, self.bob.pk)


class ResolutionTests(TestCase):
    """LUNORA-99: why a done ticket is done."""

    def setUp(self):
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        self.project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        self.sprint = Sprint.objects.create(owner=self.user, name="S1", state=Sprint.STATE_ACTIVE)
        self.ticket = Task.objects.create(
            user=self.user, task_list=self.project, title="Doppelt", sprint=self.sprint
        )
        self.real = Task.objects.create(
            user=self.user, task_list=self.project, title="Echt", sprint=self.sprint
        )
        self.client.force_login(self.user)

    def bulk(self, ids, value):
        return self.client.post(
            reverse("tasks"),
            {
                "form_name": "task_bulk",
                "bulk_action": "resolution",
                "bulk_resolution": value,
                "task_ids": ids,
            },
        )

    def test_a_resolution_closes_the_ticket_and_reopening_clears_it(self):
        self.bulk([self.ticket.pk], "duplicate")
        self.ticket.refresh_from_db()
        self.assertEqual((self.ticket.stage, self.ticket.resolution), ("done", "duplicate"))
        self.assertEqual(self.ticket.resolution_label, "Duplikat")
        fields = list(TicketEvent.objects.filter(task=self.ticket).values_list("field", "new_value"))
        self.assertIn(("status", "Erledigt"), fields)
        self.assertIn(("resolution", "Duplikat"), fields)
        set_task_status(self.user, self.ticket.pk, "open")
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.resolution, "")
        self.assertEqual(self.bulk([self.ticket.pk], "made_up").status_code, 302)
        self.ticket.refresh_from_db()
        self.assertFalse(self.ticket.is_done)

    def test_pages_show_it_and_the_backlog_filters_by_it(self):
        self.bulk([self.ticket.pk], "wont_do")
        set_task_status(self.user, self.real.pk, "done")
        page = self.client.get(reverse("ticket_detail", args=["LUNORA-1"]))
        self.assertContains(page, 'name="bulk_resolution"')
        self.assertContains(page, '<option value="wont_do" selected>Wird nicht gemacht</option>', html=True)
        board = self.client.get("/tickets/")
        self.assertContains(board, "Erledigt: Nicht reproduzierbar")
        self.assertContains(
            board, 'class="ticket-status-chip is-done is-undone">Wird nicht gemacht<', html=False
        )
        done = self.client.get("/tickets/backlog/", {"view": "done", "resolution": "wont_do"})
        self.assertContains(done, "Doppelt")
        self.assertNotContains(done, ">Echt<")
        plain = self.client.get("/tickets/backlog/", {"view": "done", "resolution": "done"})
        self.assertContains(plain, ">Echt<")
        self.assertNotContains(plain, "Doppelt")

    def test_velocity_and_release_notes_leave_out_undone_tickets(self):
        release = Release.objects.create(task_list=self.project, name="1.0")
        Task.objects.filter(pk__in=[self.ticket.pk, self.real.pk]).update(release=release)
        self.bulk([self.ticket.pk], "duplicate")
        set_task_status(self.user, self.real.pk, "done")
        complete_sprint(self.user, self.sprint.pk)
        self.sprint.refresh_from_db()
        report = sprint_report(self.user, self.sprint)
        self.assertEqual(report["velocity"][-1]["done"], 1)
        notes = self.client.get(
            reverse("ticket_project_tab", args=["LUNORA", "releases"]), {"notes": release.pk}
        )
        text = notes.content.decode()
        self.assertIn("- LUNORA-2: Echt", text)
        self.assertIn("### Nicht umgesetzt", text)
        self.assertIn("- LUNORA-1: Doppelt (Duplikat)", text)


class ComponentTests(TestCase):
    """LUNORA-100: components of a project."""

    def setUp(self):
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        Profile.objects.create(user=self.user)
        self.bob = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        self.project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        self.other = TaskList.objects.create(owner=self.user, name="Andere", key="AND")
        self.client.force_login(self.user)

    def save(self, name, assignee="", component_id="", project=None):
        return self.client.post(
            reverse("tasks"),
            {
                "form_name": "project_component_save",
                "task_list_id": (project or self.project).pk,
                "name": name,
                "default_assignee": assignee,
                "component_id": component_id,
            },
        )

    def test_owner_manages_components_and_new_tickets_get_the_default_assignee(self):
        self.save("  Frontend ", assignee=self.bob.pk)
        component = ProjectComponent.objects.get(project=self.project)
        self.assertEqual((component.name, component.default_assignee), ("Frontend", self.bob))
        self.save("frontend", project=self.project)
        self.assertEqual(ProjectComponent.objects.filter(project=self.project).count(), 1)

        self.client.post(
            reverse("tasks"),
            {
                "form_name": "task_add",
                "title": "Knopf",
                "task_list": self.project.pk,
                "component": component.pk,
            },
        )
        ticket = Task.objects.get(title="Knopf")
        self.assertEqual((ticket.component, ticket.assignee), (component, self.bob))
        # Someone picked explicitly wins over the default.
        self.client.post(
            reverse("tasks"),
            {
                "form_name": "task_add",
                "title": "Mein Knopf",
                "task_list": self.project.pk,
                "component": component.pk,
                "assignee": self.user.pk,
            },
        )
        self.assertEqual(Task.objects.get(title="Mein Knopf").assignee, self.user)
        # A component of another project is refused.
        self.client.post(
            reverse("tasks"),
            {
                "form_name": "task_add",
                "title": "Falsch",
                "task_list": self.other.pk,
                "component": component.pk,
            },
        )
        self.assertFalse(Task.objects.filter(title="Falsch").exists())

        page = self.client.get(reverse("ticket_project", args=[self.project.key]))
        self.assertContains(page, "Komponenten")
        self.assertContains(page, 'value="Frontend"')

        self.client.post(
            reverse("tasks"), {"form_name": "project_component_delete", "component_id": component.pk}
        )
        ticket.refresh_from_db()
        self.assertIsNone(ticket.component)
        self.assertTrue(
            TicketEvent.objects.filter(task=ticket, field="component", old_value="Frontend").exists()
        )

    def test_others_cannot_change_components(self):
        component = ProjectComponent.objects.create(project=self.project, name="API")
        self.client.force_login(self.bob)
        self.save("Gekapert", component_id=component.pk)
        self.client.post(
            reverse("tasks"), {"form_name": "project_component_delete", "component_id": component.pk}
        )
        component.refresh_from_db()
        self.assertEqual(component.name, "API")

    def test_bulk_inline_filter_and_grouping(self):
        api = ProjectComponent.objects.create(project=self.project, name="API")
        elsewhere = ProjectComponent.objects.create(project=self.other, name="Fremd")
        first = Task.objects.create(user=self.user, task_list=self.project, title="Eins")
        second = Task.objects.create(user=self.user, task_list=self.project, title="Zwei")
        self.client.post(
            reverse("tasks"),
            {
                "form_name": "task_bulk",
                "bulk_action": "component",
                "bulk_component": api.pk,
                "task_ids": [first.pk],
            },
        )
        first.refresh_from_db()
        self.assertEqual(first.component, api)
        self.assertTrue(TicketEvent.objects.filter(task=first, field="component", new_value="API").exists())
        # The inline field on the ticket page; a component of another project is refused.
        self.client.post(
            reverse("tasks"),
            {
                "form_name": "ticket_field",
                "field": "component",
                "task_id": second.pk,
                "component": elsewhere.pk,
            },
        )
        second.refresh_from_db()
        self.assertIsNone(second.component)
        self.client.post(
            reverse("tasks"),
            {"form_name": "ticket_field", "field": "component", "task_id": second.pk, "component": api.pk},
        )
        second.refresh_from_db()
        self.assertEqual(second.component, api)
        # Changing another field keeps the component.
        self.client.post(
            reverse("tasks"),
            {"form_name": "ticket_field", "field": "priority", "task_id": second.pk, "priority": "high"},
        )
        second.refresh_from_db()
        self.assertEqual((second.component, second.priority), (api, "high"))

        third = Task.objects.create(user=self.user, task_list=self.project, title="Drei")
        backlog = ticket_backlog(self.user, [self.project], {"component": str(api.pk)})
        titles = [card["title"] for group in backlog["groups"] for card in group["cards"]]
        self.assertEqual(sorted(titles), ["Eins", "Zwei"])
        backlog = ticket_backlog(self.user, [self.project], {"component": "none"})
        self.assertEqual([card["title"] for group in backlog["groups"] for card in group["cards"]], ["Drei"])
        backlog = ticket_backlog(self.user, [self.project], {"group": "component"})
        self.assertEqual(
            [(group["component"], len(group["cards"])) for group in backlog["groups"]], [(api, 2), (None, 1)]
        )
        page = self.client.get(
            reverse("tickets_backlog") + f"?project=LUNORA&group=component&component={api.pk}"
        )
        self.assertContains(page, "Gruppieren: Komponente")
        self.assertNotContains(page, third.title)

    def test_assistant_tools_and_export(self):
        from app.services.assistant_access import TOOL_HANDLERS, ToolError
        from app.services.data_export import _project_rows, _tasks

        ProjectComponent.objects.create(project=self.project, name="API", default_assignee=self.bob)
        TOOL_HANDLERS["task_add"](self.user, {"title": "Per KI", "project": "LUNORA", "component": "api"})
        ticket = Task.objects.get(title="Per KI")
        self.assertEqual((ticket.component.name, ticket.assignee), ("API", self.bob))
        with self.assertRaisesMessage(ToolError, "Komponenten: API"):
            TOOL_HANDLERS["task_update"](self.user, {"key": ticket.key, "component": "Gibtsnicht"})
        TOOL_HANDLERS["task_update"](self.user, {"key": ticket.key, "title": "Per KI 2"})
        ticket.refresh_from_db()
        self.assertEqual(ticket.component.name, "API")
        self.assertIn("Komponente: API", TOOL_HANDLERS["ticket_get"](self.user, {"key": ticket.key}))
        self.assertIn("- API (1 offen", TOOL_HANDLERS["projects_get"](self.user, {"project": "LUNORA"}))
        # Moving it to another project drops the old project's component.
        TOOL_HANDLERS["task_update"](self.user, {"key": ticket.key, "project": "AND"})
        ticket.refresh_from_db()
        self.assertIsNone(ticket.component)

        ticket.task_list = self.project
        ticket.component = ProjectComponent.objects.get(name="API")
        ticket.save()
        rows = {row["key"]: row for row in _project_rows(self.user, None)}
        self.assertEqual(rows["LUNORA"]["components"], [{"name": "API", "default_assignee": "bob"}])
        exported = {task["title"]: task for task in _tasks(self.user)["tasks"]}
        self.assertEqual(exported["Per KI 2"]["component"], "API")


class AssistantTicketToolTests(TestCase):
    """LUNORA-116: the MCP covers components, sprint reports, release notes, copies and stars."""

    def setUp(self):
        from app.services.assistant_access import TOOL_HANDLERS, ToolError

        self.tools, self.ToolError = TOOL_HANDLERS, ToolError
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        self.bob = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        self.project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")

    def call(self, tool, /, **arguments):
        return self.tools[tool](self.user, arguments)

    def test_components(self):
        self.assertIn("ohne Standard-Bearbeiter", self.call("component_save", project="LUNORA", name="API"))
        text = self.call(
            "component_save", project="LUNORA", name="api", rename_to="Backend", default_assignee="bob"
        )
        self.assertIn("„Backend“", text)
        component = ProjectComponent.objects.get(project=self.project)
        self.assertEqual((component.name, component.default_assignee), ("Backend", self.bob))
        # Left out, the default assignee stays; "me" is the user.
        self.call("component_save", project="LUNORA", name="Backend")
        component.refresh_from_db()
        self.assertEqual(component.default_assignee, self.bob)
        self.call("component_save", project="LUNORA", name="Backend", default_assignee="me")
        component.refresh_from_db()
        self.assertEqual(component.default_assignee, self.user)
        with self.assertRaisesMessage(self.ToolError, "gibt es in LUNORA schon"):
            self.call("component_save", project="LUNORA", name="Neu", rename_to="backend")

        ticket = Task.objects.create(
            user=self.user, task_list=self.project, title="Eins", component=component
        )
        Task.objects.create(user=self.user, task_list=self.project, title="Zwei")
        listed = self.call("tickets_list", component="Backend")
        self.assertIn("Eins", listed)
        self.assertIn("Komponente Backend", listed)
        self.assertNotIn("Zwei", listed)
        self.assertIn("Zwei", self.call("tickets_list", component="none"))
        self.assertIn("Eins", self.call("tickets_list", assignee="me"))

        other = TaskList.objects.create(owner=self.bob, name="Bobs", key="BOB")
        with self.assertRaises(self.ToolError):
            self.call("component_save", project=other.key, name="Fremd")
        self.assertIn("1 Tickets", self.call("component_delete", project="LUNORA", name="backend"))
        ticket.refresh_from_db()
        self.assertIsNone(ticket.component)

    def test_resolution_filter_report_notes_copy_and_star(self):
        sprint = Sprint.objects.create(
            owner=self.user, name="S1", state=Sprint.STATE_ACTIVE, goal="Fertig werden"
        )
        release = Release.objects.create(task_list=self.project, name="1.0")
        done = Task.objects.create(
            user=self.user, task_list=self.project, title="Geschafft", sprint=sprint, release=release
        )
        dup = Task.objects.create(
            user=self.user, task_list=self.project, title="Doppelt", sprint=sprint, release=release
        )
        Task.objects.create(user=self.user, task_list=self.project, title="Offen", sprint=sprint)
        set_task_status(self.user, done.pk, "done")
        self.call("task_set_status", key=dup.key, status="done", resolution="duplicate")

        listed = self.call("tickets_list", resolution="duplicate")
        self.assertIn("Doppelt", listed)
        self.assertIn("Erledigt: Duplikat", listed)
        self.assertNotIn("Geschafft", listed)
        self.assertIn("Geschafft", self.call("tickets_list", resolution="done"))

        report = self.call("sprint_report_get", sprint="active")
        self.assertIn("Ziel: Fertig werden", report)
        self.assertIn("Zugesagt 3, erledigt 2", report)
        self.assertIn("Noch offen im Sprint:", report)

        notes = self.call("release_notes_get", project="lunora", name="1.0")
        self.assertTrue(notes.startswith("## 1.0"))
        self.assertIn(f"- {done.key}: Geschafft", notes)
        self.assertIn("### Nicht umgesetzt", notes)

        component = ProjectComponent.objects.create(project=self.project, name="API")
        done.component = component
        done.save()
        Task.objects.create(user=self.user, parent=done, title="Teil")
        text = self.call("ticket_duplicate", key=done.key)
        self.assertIn("mit 1 Unteraufgaben", text)
        clone = Task.objects.get(title="Geschafft (Kopie)")
        self.assertEqual((clone.component, clone.is_done), (component, False))
        self.call("ticket_duplicate", key=done.key, include_subtasks=False)
        self.assertEqual(Task.objects.filter(title="Geschafft (Kopie)").count(), 2)

        self.assertIn("mit Stern", self.call("ticket_star", key=done.key))
        self.call("ticket_star", key=done.key)  # Setting it twice keeps it.
        self.assertTrue(TicketStar.objects.filter(user=self.user, task=done).exists())
        self.call("ticket_star", key=done.key, starred=False)
        self.assertFalse(TicketStar.objects.filter(user=self.user, task=done).exists())
        self.call("ticket_star", project="LUNORA")
        self.assertTrue(TicketStar.objects.filter(user=self.user, project=self.project).exists())
        with self.assertRaises(self.ToolError):
            self.call("ticket_star")


class StoryPointTests(TestCase):
    """LUNORA-95: an optional story point estimate on tickets."""

    def setUp(self):
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        Profile.objects.create(user=self.user)
        self.client.force_login(self.user)
        self.project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        self.sprint = Sprint.objects.create(owner=self.user, name="S1", state=Sprint.STATE_ACTIVE)

    def ticket(self, title, **fields):
        return Task.objects.create(user=self.user, title=title, task_list=self.project, **fields)

    def test_set_inline_with_history_and_kept_by_forms_without_the_field(self):
        ticket = self.ticket("Schätzen", sprint=self.sprint)
        page = self.client.get(f"/browse/{ticket.key}/")
        self.assertContains(page, 'id="ticket-story-points-form"')
        self.assertContains(page, 'name="story_points"')
        self.assertContains(page, 'placeholder="–"')
        self.assertContains(page, 'max="100"')

        self.client.post(
            "/tasks/",
            {"form_name": "ticket_field", "field": "story_points", "task_id": ticket.pk, "story_points": "8"},
        )
        ticket.refresh_from_db()
        self.assertEqual(ticket.story_points, 8)
        event = TicketEvent.objects.get(task=ticket, field="story_points")
        self.assertEqual((event.old_value, event.new_value), ("", "8"))

        # Another inline field leaves the estimate alone; any whole number up to 100 goes (LUNORA-117),
        # more or a negative one is refused.
        self.client.post(
            "/tasks/",
            {"form_name": "ticket_field", "field": "priority", "task_id": ticket.pk, "priority": "high"},
        )
        for refused in ("101", "-1", "2.5"):
            self.client.post(
                "/tasks/",
                {
                    "form_name": "ticket_field",
                    "field": "story_points",
                    "task_id": ticket.pk,
                    "story_points": refused,
                },
            )
        ticket.refresh_from_db()
        self.assertEqual((ticket.priority, ticket.story_points), ("high", 8))
        self.client.post(
            "/tasks/",
            {
                "form_name": "ticket_field",
                "field": "story_points",
                "task_id": ticket.pk,
                "story_points": "100",
            },
        )
        ticket.refresh_from_db()
        self.assertEqual(ticket.story_points, 100)
        self.client.post(
            "/tasks/",
            {"form_name": "ticket_field", "field": "story_points", "task_id": ticket.pk, "story_points": ""},
        )
        ticket.refresh_from_db()
        self.assertIsNone(ticket.story_points)

    def test_epics_carry_no_points(self):
        from app.forms import TaskForm

        form = TaskForm(
            {"title": "Großes Ding", "task_list": self.project.pk, "kind": "epic", "story_points": "5"},
            user=self.user,
        )
        self.assertTrue(form.is_valid(), form.errors)
        self.assertIsNone(form.save(commit=False).story_points)

    def test_cards_backlog_and_sprint_sums(self):
        self.ticket("Fertig", sprint=self.sprint, story_points=5, stage=Task.STATUS_DONE, is_done=True)
        self.ticket("Offen", sprint=self.sprint, story_points=3)
        self.ticket(
            "Doppelt",
            sprint=self.sprint,
            story_points=2,
            stage=Task.STATUS_DONE,
            is_done=True,
            resolution=Task.RESOLUTION_DUPLICATE,
        )
        self.ticket("Ohne", sprint=self.sprint)
        self.ticket("Wartet", story_points=13)

        board = self.client.get("/tickets/")
        self.assertContains(
            board, 'title="3 Story Points">3<span class="visually-hidden"> Story Points</span>'
        )
        # The duplicate isn't done work: 5 of 10 points.
        self.assertContains(board, "5/10 SP")
        self.assertContains(board, 'title="13 Story Points">13')  # the backlog drawer

        backlog = self.client.get("/tickets/backlog/")
        self.assertContains(backlog, "5/10 SP")
        self.assertContains(backlog, 'title="13 Story Points">13')
        self.assertContains(backlog, 'name="bulk_points"')

    def test_no_sum_without_estimates(self):
        self.ticket("Ohne", sprint=self.sprint)
        board = self.client.get("/tickets/")
        self.assertNotContains(board, " SP</span>")
        self.assertNotContains(board, "burndown-unit")

    def test_bulk_set_and_clear(self):
        one = self.ticket("Eins")
        two = self.ticket("Zwei")
        epic = self.ticket("Epic", kind=Task.KIND_EPIC)
        data = {
            "form_name": "task_bulk",
            "bulk_action": "points",
            "bulk_points": "3",
            "task_ids": [one.pk, two.pk, epic.pk],
            "return_to": "/tickets/backlog/",
        }
        self.client.post("/tasks/", data)
        self.assertEqual(
            list(
                Task.objects.filter(pk__in=[one.pk, two.pk, epic.pk])
                .order_by("pk")
                .values_list("story_points", flat=True)
            ),
            [3, 3, None],
        )
        self.assertEqual(TicketEvent.objects.filter(field="story_points").count(), 2)
        self.assertEqual(bulk_update_tickets(self.user, [one.pk], "points", "101"), 0)
        self.assertEqual(bulk_update_tickets(self.user, [one.pk], "points", "x"), 0)
        self.assertEqual(bulk_update_tickets(self.user, [one.pk], "points", "100"), 1)
        self.assertEqual(bulk_update_tickets(self.user, [one.pk, two.pk], "points", ""), 2)
        self.assertFalse(Task.objects.filter(story_points__isnull=False).exists())

    def test_sprint_report_velocity_in_points(self):
        done_sprint = Sprint.objects.create(
            owner=self.user, name="Alt", state=Sprint.STATE_COMPLETED, completed_at=timezone.now()
        )
        self.ticket("A", sprint=done_sprint, story_points=8, stage=Task.STATUS_DONE, is_done=True)
        self.ticket("B", sprint=done_sprint, story_points=5, stage=Task.STATUS_DONE, is_done=True)
        report = sprint_report(self.user, done_sprint, points=True)
        self.assertEqual([row["done"] for row in report["velocity"]], [13])
        self.assertEqual((report["points_done"], report["points_total"]), (13, 13))
        self.assertEqual([row["done"] for row in sprint_report(self.user, done_sprint)["velocity"]], [2])
        page = self.client.get(f"/tickets/sprints/{done_sprint.pk}/?unit=points")
        self.assertContains(page, "Story Points erledigt")

    def test_copy_csv_export_and_import_keep_points(self):
        from app.services.tasks import duplicate_ticket
        from app.services.ticket_csv import export_tickets, preview_import

        ticket = self.ticket("Kopieren", story_points=5)
        self.assertEqual(duplicate_ticket(self.user, ticket.pk).story_points, 5)
        csv_text = export_tickets(self.user, [self.project], {})
        self.assertIn("Story Points", csv_text.splitlines()[0])
        self.assertIn(";5;", csv_text)

        preview = preview_import(
            self.user,
            self.project,
            ["Titel", "Story Points"],
            [["Neu", "8.0"], ["Frei", "40"], ["Falsch", "150"]],
            ["title", "points"],
        )
        self.assertEqual(preview[0]["form"].cleaned_data["story_points"], 8)
        self.assertEqual(preview[1]["form"].cleaned_data["story_points"], 40)
        self.assertIn("Story Points „150“ gehen nicht", preview[2]["errors"][0])

    def test_assistant_tools(self):
        from app.services.assistant_access import TOOL_HANDLERS, ToolError

        added = TOOL_HANDLERS["task_add"](
            self.user, {"title": "Per KI", "project": "LUNORA", "story_points": 3}
        )
        ticket = Task.objects.get(title="Per KI")
        self.assertEqual(ticket.story_points, 3, added)
        TOOL_HANDLERS["task_update"](self.user, {"key": ticket.key, "story_points": 13})
        ticket.refresh_from_db()
        self.assertEqual(ticket.story_points, 13)
        self.assertIn("Story Points: 13", TOOL_HANDLERS["ticket_get"](self.user, {"key": ticket.key}))
        self.assertIn("13 SP", TOOL_HANDLERS["tickets_list"](self.user, {"project": "LUNORA"}))
        # Another change keeps the estimate; null removes it, any whole number up to 100 goes.
        TOOL_HANDLERS["task_update"](self.user, {"key": ticket.key, "story_points": 40})
        ticket.refresh_from_db()
        self.assertEqual(ticket.story_points, 40)
        TOOL_HANDLERS["task_update"](self.user, {"key": ticket.key, "priority": "high"})
        ticket.refresh_from_db()
        self.assertEqual(ticket.story_points, 40)
        for refused in (101, -1, 2.5, True):
            with self.assertRaises(ToolError):
                TOOL_HANDLERS["task_update"](self.user, {"key": ticket.key, "story_points": refused})
        TOOL_HANDLERS["task_update"](self.user, {"key": ticket.key, "story_points": None})
        ticket.refresh_from_db()
        self.assertIsNone(ticket.story_points)

    def test_data_export_has_points(self):
        from app.services.data_export import _tasks

        self.ticket("Export", story_points=2)
        self.assertEqual(_tasks(self.user)["tasks"][0]["story_points"], 2)


class TicketMarkdownTests(TestCase):
    """LUNORA-112: code blocks with a language, tables, the editor's preview and the release notes."""

    def render(self, text, **kwargs):
        from app.services.ticket_markdown import render_ticket_markdown

        return str(render_ticket_markdown(text, **kwargs))

    def test_code_block_names_and_highlights_its_language(self):
        html = self.render('```python\ndef f():  # Hinweis\n    return "<b>" if True else 42\n```')
        self.assertIn('<div class="md-code" data-lang="python">', html)
        self.assertIn('<span class="md-code-lang">Python</span>', html)
        self.assertIn('<code class="language-python"><span class="md-tok-keyword">def</span> f():', html)
        self.assertIn('<span class="md-tok-comment"># Hinweis</span>', html)
        self.assertIn('<span class="md-tok-string">&quot;&lt;b&gt;&quot;</span>', html)
        self.assertIn('<span class="md-tok-literal">True</span>', html)
        self.assertIn('<span class="md-tok-number">42</span>', html)
        # Ticket keys and Markdown inside code stay text.
        html = self.render(
            "```js\nconst key = 'LUNORA-1'; // **nicht fett**\n```",
            ticket_map={"LUNORA-1": {"title": "x", "url": "/browse/LUNORA-1/"}},
        )
        self.assertIn('<span class="md-tok-comment">// **nicht fett**</span>', html)
        self.assertNotIn("ticket-key-link", html)
        self.assertIn("JavaScript", html)

    def test_every_language_and_unknown_ones(self):
        from app.services.code_highlight import highlight_code, language_label

        samples = {
            "bash": ("echo $HOME --force # x", "md-tok-variable"),
            "json": ('{"a": true, "b": 1}', "md-tok-property"),
            "sql": ("SELECT * FROM t WHERE id = 1 -- x", "md-tok-keyword"),
            "css": (".a { color: #fff; margin: 2px; }", "md-tok-literal"),
            "html": ('<a href="/x">y</a>', "md-tok-attr"),
            "ts": ("let x: number = 1", "md-tok-keyword"),
        }
        for lang, (code, token) in samples.items():
            with self.subTest(lang=lang):
                self.assertIn(f'class="{token}"', highlight_code(code, lang))
        self.assertEqual(language_label("ts"), "TypeScript")
        self.assertEqual(language_label("rust"), "rust")
        self.assertEqual(highlight_code("<x> & y", "rust"), "&lt;x&gt; &amp; y")
        html = self.render("```\nplain\n```")
        self.assertIn('<div class="md-code"><div class="md-code-head"></div>', html)

    def test_code_and_tables_never_let_html_through(self):
        attack = "<img src=x onerror=alert(1)>"
        for lang in ("python", "html", "js", "unknown", ""):
            with self.subTest(lang=lang):
                html = self.render(f'```{lang}\n{attack}\n"</span><script>x()</script>\n```')
                self.assertNotIn("<img", html)
                self.assertNotIn("<script>", html)
                self.assertNotIn("</span><script", html)
        html = self.render("| a | b |\n| --- | --- |\n| <script>x()</script> | [k](javascript:alert(1)) |")
        self.assertNotIn("<script>", html)
        self.assertNotIn('href="javascript:', html)
        # A fence with an odd language word is no fence: its line stays escaped text.
        html = self.render('```a"><b\nx\n```')
        self.assertNotIn('"><b', html)
        self.assertIn("&quot;&gt;&lt;b", html)

    def test_tables_with_alignment(self):
        html = self.render(
            "Vorher\n| Name | Menge | Preis |\n|:--|:-:|--:|\n| **Äpfel** | 3 | 1,20 € |\n| a \\| b |\n\nDanach"
        )
        self.assertIn("<p>Vorher</p>", html)
        self.assertIn('<div class="md-table-wrap" tabindex="0" role="region" aria-label="Tabelle">', html)
        self.assertIn(
            '<thead><tr><th scope="col">Name</th><th scope="col" class="is-center">Menge</th>'
            '<th scope="col" class="is-right">Preis</th></tr></thead>',
            html,
        )
        self.assertIn('<td><strong>Äpfel</strong></td><td class="is-center">3</td>', html)
        # A short row is filled up; an escaped pipe stays in its cell.
        self.assertIn('<tr><td>a | b</td><td class="is-center"></td><td class="is-right"></td></tr>', html)
        self.assertIn("<p>Danach</p>", html)
        # Not a table: a pipe over a plain rule, or a separator with another number of cells.
        self.assertNotIn("<table>", self.render("a | b\n---"))
        self.assertNotIn("<table>", self.render("| a | b |\n| --- |"))

    def test_preview_endpoint(self):
        user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        other = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        mine = TaskList.objects.create(owner=user, name="Lunora", key="LUNORA")
        secret = TaskList.objects.create(owner=other, name="Geheim", key="GEHEIM")
        Task.objects.create(user=user, title="Sichtbar", task_list=mine)
        Task.objects.create(user=other, title="Versteckt", task_list=secret)
        url = reverse("ticket_markdown_preview")

        self.assertEqual(self.client.post(url, {"text": "x"}).status_code, 302)
        self.client.force_login(user)
        self.assertEqual(self.client.get(url).status_code, 405)
        response = self.client.post(url, {"text": "**fett** LUNORA-1 GEHEIM-1 <script>x</script>"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "no-store")
        html = response.json()["html"]
        self.assertIn("<strong>fett</strong>", html)
        self.assertIn('href="/browse/LUNORA-1/"', html)
        self.assertNotIn("/browse/GEHEIM-1/", html)
        self.assertNotIn("Versteckt", html)
        self.assertNotIn("<script>", html)

        from app.models import SystemSettings

        settings = SystemSettings.objects.get_or_create(pk=1)[0]
        settings.tasks_enabled = False
        settings.save()
        self.assertEqual(self.client.post(url, {"text": "x"}).status_code, 503)

    def test_ticket_page_offers_the_editor_and_release_notes_render(self):
        user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        self.client.force_login(user)
        project = TaskList.objects.create(owner=user, name="Lunora", key="LUNORA")
        release = Release.objects.create(task_list=project, name="1.0")
        ticket = Task.objects.create(
            user=user,
            title="Mit Code",
            task_list=project,
            release=release,
            description="```sql\nSELECT 1\n```",
        )
        TaskComment.objects.create(task=ticket, author=user, body="| a |\n| - |\n| 1 |")
        page = self.client.get(f"/browse/{ticket.key}/")
        # Description, new comment, comment edit, and the ticket dialogs' description fields.
        self.assertContains(
            page, 'data-markdown-field data-preview-url="/tickets/markdown/preview/"', count=5
        )
        self.assertContains(page, '<span class="md-tok-keyword">SELECT</span>')
        self.assertContains(page, "<table>")

        set_task_status(user, ticket.pk, Task.STATUS_DONE)
        releases = self.client.get(f"/tickets/{project.key}/releases/")
        self.assertContains(releases, "Release-Notes ansehen")
        self.assertContains(releases, f'href="/browse/{ticket.key}/"')


class TicketMentionTests(TestCase):
    """@mentions in ticket descriptions and comments (LUNORA-96)."""

    def setUp(self):
        self.owner = User.objects.create_user(
            username="alice", email="alice@example.com", password="secret-12345"
        )
        self.colleague = User.objects.create_user(
            username="bob", email="bob@example.com", password="secret-12345"
        )
        self.outsider = User.objects.create_user(
            username="eve", email="eve@example.com", password="secret-12345"
        )
        Profile.objects.update_or_create(user=self.owner, defaults={"display_name": "Alice"})
        Profile.objects.update_or_create(
            user=self.colleague, defaults={"display_name": "Bob", "notify_email": True}
        )
        Profile.objects.update_or_create(
            user=self.outsider, defaults={"display_name": "Eve", "notify_email": True}
        )
        self.project = TaskList.objects.create(owner=self.owner, name="Lunora", key="LUN")
        self.ticket = Task.objects.create(
            user=self.owner,
            assignee=self.colleague,
            task_list=self.project,
            title="Login prüfen",
            description="Bitte `@bob` ignorieren, aber @bob und @eve schauen mal.",
        )
        self.client.login(username="alice", password="secret-12345")

    def test_markdown_renders_mentions_only_for_visible_participants(self):
        response = self.client.get(f"/browse/{self.ticket.key}/")
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn(f'href="/tickets/?person={self.colleague.pk}"', html)
        self.assertIn('class="ticket-mention"', html)
        self.assertIn("<code>@bob</code>", html)
        # Outsider has no access, so @eve stays plain text and isn't in autocomplete candidates.
        self.assertNotIn(f'href="/tickets/?person={self.outsider.pk}"', html)
        self.assertIn("ticket-mention-candidates", html)
        self.assertNotIn('"username": "eve"', html)

    def test_comment_mention_notifies_only_participants_and_syncs_on_edit_and_delete(self):
        from app.models import TaskComment, UserNotification
        from app.services.notifications import send_pending_user_notification_emails

        self.client.post(
            "/tasks/",
            {
                "form_name": "task_comment",
                "task_id": self.ticket.pk,
                "body": "Hey @bob und @eve und @alice, bitte prüfen!",
                "return_to": f"/browse/{self.ticket.key}/",
            },
        )
        comment = TaskComment.objects.get(task=self.ticket)
        # Bob gets a task_mention (not a duplicate task_comment); Eve and Alice (self) get none.
        self.assertEqual(
            list(
                UserNotification.objects.filter(kind=UserNotification.KIND_TASK_MENTION).values_list(
                    "recipient_id", flat=True
                )
            ),
            [self.colleague.pk],
        )
        self.assertFalse(
            UserNotification.objects.filter(
                kind=UserNotification.KIND_TASK_COMMENT, recipient=self.colleague
            ).exists()
        )

        # E-mail delivery sends the mention notification.
        from django.core import mail

        mail.outbox.clear()
        send_pending_user_notification_emails()
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["bob@example.com"])

        # Editing the comment to remove @bob removes the mention notification.
        self.client.post(
            "/tasks/",
            {
                "form_name": "task_comment_edit",
                "comment_id": comment.pk,
                "body": "Erledigt ohne Erwähnung.",
                "return_to": f"/browse/{self.ticket.key}/",
            },
        )
        self.assertFalse(UserNotification.objects.filter(kind=UserNotification.KIND_TASK_MENTION).exists())

    def test_description_inline_edit_notifies_mentioned_participant(self):
        from app.models import UserNotification

        self.client.post(
            "/tasks/",
            {
                "form_name": "ticket_field",
                "field": "description",
                "task_id": self.ticket.pk,
                "description": "Siehe @bob für Details.",
                "return_to": f"/browse/{self.ticket.key}/",
            },
        )
        self.assertTrue(
            UserNotification.objects.filter(
                kind=UserNotification.KIND_TASK_MENTION,
                recipient=self.colleague,
                source_key=f"task-mention:desc:{self.ticket.pk}",
            ).exists()
        )


class SubtaskFullTicketTests(TestCase):
    """Subtasks as full tickets on /browse/<key>/ and MCP (LUNORA-111)."""

    def setUp(self):
        self.owner = User.objects.create_user(
            username="alice", email="alice@example.com", password="secret-12345"
        )
        self.bob = User.objects.create_user(username="bob", email="bob@example.com", password="secret-12345")
        self.carol = User.objects.create_user(
            username="carol", email="carol@example.com", password="secret-12345"
        )
        Profile.objects.update_or_create(user=self.owner, defaults={"display_name": "Alice"})
        Profile.objects.update_or_create(user=self.bob, defaults={"display_name": "Bob"})
        Profile.objects.update_or_create(user=self.carol, defaults={"display_name": "Carol"})
        self.project = TaskList.objects.create(owner=self.owner, name="Lunora", key="LUN")
        self.sprint = Sprint.objects.create(
            owner=self.owner, name="Sprint 1", state=Sprint.STATE_ACTIVE, started_at=timezone.now()
        )
        self.release = Release.objects.create(task_list=self.project, name="v1.0")
        self.parent = Task.objects.create(
            user=self.owner,
            assignee=self.bob,
            task_list=self.project,
            sprint=self.sprint,
            release=self.release,
            title="Hauptticket",
        )
        self.client.login(username="alice", password="secret-12345")

    def test_subtask_defaults_assignee_to_parent_and_allows_override_and_comments(self):
        from app.models import TaskComment, UserNotification

        # Quick-add without assignee inherits parent's assignee (Bob).
        self.client.post(
            "/tasks/",
            {
                "form_name": "task_add",
                "title": "Schnelle Unteraufgabe",
                "parent": self.parent.pk,
                "return_to": f"/browse/{self.parent.key}/",
            },
        )
        quick = Task.objects.get(title="Schnelle Unteraufgabe")
        self.assertEqual(quick.assignee, self.bob)

        # Detail dialog creates subtask with explicit assignee (Carol), description and priority.
        self.client.post(
            "/tasks/",
            {
                "form_name": "task_add",
                "title": "Detail-Unteraufgabe",
                "description": "Siehe LUN-1 und @carol",
                "parent": self.parent.pk,
                "assignee": self.carol.pk,
                "priority": Task.PRIORITY_HIGH,
                "return_to": f"/browse/{self.parent.key}/",
            },
        )
        sub = Task.objects.get(title="Detail-Unteraufgabe")
        self.assertEqual(sub.assignee, self.carol)
        self.assertEqual(sub.priority, Task.PRIORITY_HIGH)
        self.assertTrue(
            UserNotification.objects.filter(
                kind=UserNotification.KIND_TASK_ASSIGNMENT, recipient=self.carol
            ).exists()
        )

        # Parent page shows priority icon, assignee avatar and "Mit Details" dialog.
        parent_page = self.client.get(f"/browse/{self.parent.key}/")
        self.assertContains(parent_page, "ticket-subtask-create")
        self.assertContains(parent_page, "Detail-Unteraufgabe")
        self.assertContains(parent_page, "Priorität Hoch")

        # Subtask page shows inline assignee, parent's sprint/release read-only, and comment form.
        sub_page = self.client.get(f"/browse/{sub.key}/")
        self.assertContains(sub_page, 'id="ticket-assignee-form"')
        self.assertContains(sub_page, "Sprint 1")
        self.assertContains(sub_page, "v1.0")
        self.assertContains(sub_page, 'name="form_name" value="task_comment"')

        # Carol (assignee of subtask only) sees it in "Mir zugewiesen" (/tasks/) and "Meine Tickets",
        # and can comment on it.
        self.client.login(username="carol", password="secret-12345")
        tasks_page = self.client.get("/tasks/")
        self.assertContains(tasks_page, "Detail-Unteraufgabe")
        self.assertEqual(tasks_page.context["task_counts"]["assigned"], 1)

        mine_backlog = self.client.get("/tickets/backlog/?view=mine")
        self.assertContains(mine_backlog, "Detail-Unteraufgabe")

        self.client.post(
            "/tasks/",
            {
                "form_name": "task_comment",
                "task_id": sub.pk,
                "body": "Ich übernehme das!",
                "return_to": f"/browse/{sub.key}/",
            },
        )
        self.assertTrue(TaskComment.objects.filter(task=sub, author=self.carol).exists())

    def test_mcp_task_add_and_update_on_subtask(self):
        from app.services.assistant_access import ToolError, _task_add, _task_update

        result = _task_add(
            self.owner,
            {
                "title": "MCP Subtask",
                "parent": self.parent.key,
                "description": "Per MCP angelegt",
                "priority": "medium",
            },
        )
        self.assertIn("MCP Subtask", result)
        sub = Task.objects.get(title="MCP Subtask")
        # Defaulted to parent's assignee (Bob).
        self.assertEqual(sub.assignee, self.bob)
        self.assertEqual(sub.priority, Task.PRIORITY_MEDIUM)

        _task_update(self.owner, {"key": sub.key, "assignee": "carol", "priority": "high"})
        sub.refresh_from_db()
        self.assertEqual(sub.assignee, self.carol)
        self.assertEqual(sub.priority, Task.PRIORITY_HIGH)

        # Nesting remains capped at one level.
        with self.assertRaises(ToolError):
            _task_add(self.owner, {"title": "Too deep", "parent": sub.key})


class SavedTicketFilterTests(TestCase):
    """Saved filters for board, backlog and timeline (LUNORA-98)."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="alice", email="alice@example.com", password="secret-12345"
        )
        Profile.objects.update_or_create(user=self.user, defaults={"display_name": "Alice"})
        self.project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUN")
        self.other = TaskList.objects.create(owner=self.user, name="Paint", key="PNT")
        self.sprint = Sprint.objects.create(
            owner=self.user, name="Sprint 1", state=Sprint.STATE_ACTIVE, started_at=timezone.now()
        )
        Task.objects.create(
            user=self.user,
            task_list=self.project,
            sprint=self.sprint,
            title="Dringender Bug",
            kind=Task.KIND_BUG,
            priority=Task.PRIORITY_HIGH,
        )
        self.client.login(username="alice", password="secret-12345")

    def test_save_rename_default_redirect_export_and_delete(self):
        from app.models import SavedTicketFilter
        from app.services.data_export import _tasks

        # Save current filter combination from return_to query string.
        self.client.post(
            "/tasks/",
            {
                "form_name": "ticket_filter_save",
                "name": "Wichtige Bugs",
                "is_default": "1",
                "return_to": "/tickets/?project=LUN&kind=bug&priority=high",
            },
        )
        saved = SavedTicketFilter.objects.get(user=self.user, name="Wichtige Bugs")
        self.assertTrue(saved.is_default)
        self.assertEqual(saved.params, {"projects": ["LUN"], "kind": "bug", "priority": "high"})

        # Opening /tickets/ without query params redirects to the default saved filter.
        board_redirect = self.client.get("/tickets/")
        self.assertEqual(board_redirect.status_code, 302)
        self.assertEqual(board_redirect["Location"], "/tickets/?project=LUN&kind=bug&priority=high")

        # Explicitly resetting (?all=1) opens the unfiltered board without redirecting.
        unfiltered = self.client.get("/tickets/?all=1")
        self.assertEqual(unfiltered.status_code, 200)
        self.assertContains(unfiltered, "Wichtige Bugs")

        # Active filter appears in sidebar and filter bar on board, backlog and timeline with soft-link.
        for path in ("/tickets/", "/tickets/backlog/", "/tickets/timeline/"):
            resp = self.client.get(f"{path}?project=LUN&kind=bug&priority=high")
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, "Wichtige Bugs")
            self.assertContains(resp, "data-soft-link")

        # Included in data export.
        exported = _tasks(self.user)["saved_filters"]
        self.assertEqual(len(exported), 1)
        self.assertEqual(exported[0]["name"], "Wichtige Bugs")

        # Rename and unset default.
        self.client.post(
            "/tasks/",
            {
                "form_name": "ticket_filter_rename",
                "filter_id": saved.pk,
                "name": "Kritische Bugs",
                "return_to": "/tickets/?all=1",
            },
        )
        saved.refresh_from_db()
        self.assertEqual(saved.name, "Kritische Bugs")
        self.assertFalse(saved.is_default)

        # Toggle default back on, then delete.
        self.client.post(
            "/tasks/",
            {
                "form_name": "ticket_filter_default",
                "filter_id": saved.pk,
                "return_to": "/tickets/?all=1",
            },
        )
        saved.refresh_from_db()
        self.assertTrue(saved.is_default)

        self.client.post(
            "/tasks/",
            {
                "form_name": "ticket_filter_delete",
                "filter_id": saved.pk,
                "return_to": "/tickets/?all=1",
            },
        )
        self.assertFalse(SavedTicketFilter.objects.filter(pk=saved.pk).exists())


class TicketChecklistTests(TestCase):
    """Interactive Markdown checklists in ticket descriptions & card progress (LUNORA-133)."""

    def setUp(self):
        self.owner = User.objects.create_user(
            username="chk_owner", email="chk_owner@example.com", password="secret-12345"
        )
        self.viewer = User.objects.create_user(
            username="chk_viewer", email="chk_viewer@example.com", password="secret-12345"
        )
        self.outsider = User.objects.create_user(
            username="chk_outsider", email="chk_outsider@example.com", password="secret-12345"
        )
        self.project = TaskList.objects.create(owner=self.owner, name="Check", key="CHK")
        self.sprint = Sprint.objects.create(owner=self.owner, name="Sprint 1", state=Sprint.STATE_ACTIVE)
        self.ticket = Task.objects.create(
            user=self.owner,
            assignee=self.viewer,
            task_list=self.project,
            sprint=self.sprint,
            title="Mit Checkliste",
            description=(
                "Vorwort\n\n"
                "```markdown\n- [ ] Kein echtes Item\n```\n\n"
                "- [x] Lunora\n"
                "- [ ] Nexora\n"
                "* [ ] YFStart"
            ),
        )

    def test_checklist_helpers_skip_fenced_code_and_toggle(self):
        from app.services.ticket_markdown import checklist_progress, toggle_checklist_item

        self.assertEqual(checklist_progress(self.ticket.description), (1, 3))
        new_text, checked, done, total = toggle_checklist_item(self.ticket.description, 1)
        self.assertTrue(checked)
        self.assertEqual((done, total), (2, 3))
        self.assertIn("- [ ] Kein echtes Item", new_text)
        self.assertIn("- [x] Nexora", new_text)
        self.assertIn("* [ ] YFStart", new_text)
        with self.assertRaises(IndexError):
            toggle_checklist_item(self.ticket.description, 3)

    def test_detail_renders_interactive_buttons_for_owner_and_static_for_viewer(self):
        self.client.force_login(self.owner)
        page = self.client.get(f"/browse/{self.ticket.key}/")
        self.assertContains(page, f'data-checklist-url="/browse/{self.ticket.key}/checklist/"')
        self.assertContains(page, 'class="md-checkbox md-checkbox-btn is-checked" data-check-index="0"')
        self.assertContains(page, 'class="md-checkbox md-checkbox-btn" data-check-index="1"')
        self.assertContains(page, "1 von 3")

        self.client.force_login(self.viewer)
        viewer_page = self.client.get(f"/browse/{self.ticket.key}/")
        self.assertNotContains(viewer_page, "data-checklist-url=")
        self.assertNotContains(viewer_page, "md-checkbox-btn")

    def test_toggle_endpoint_persists_and_enforces_permissions(self):
        url = reverse("ticket_checklist_toggle", args=[self.ticket.key])

        # Shared viewer cannot edit
        self.client.force_login(self.viewer)
        res = self.client.post(url, {"index": 1}, content_type="application/json")
        self.assertEqual(res.status_code, 403)

        # Outsider gets 404
        self.client.force_login(self.outsider)
        res = self.client.post(url, {"index": 1}, content_type="application/json")
        self.assertEqual(res.status_code, 404)

        # Owner toggles item 1 on, then off
        self.client.force_login(self.owner)
        res = self.client.post(url, {"index": 1, "checked": True}, content_type="application/json")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["checked"])
        self.assertEqual((data["done"], data["total"]), (2, 3))
        self.ticket.refresh_from_db()
        self.assertIn("- [x] Nexora", self.ticket.description)

        # Out of range index returns 404
        bad = self.client.post(url, {"index": 99}, content_type="application/json")
        self.assertEqual(bad.status_code, 404)

    def test_board_card_shows_checklist_progress(self):
        self.client.force_login(self.owner)
        board = self.client.get(f"/tickets/?project={self.project.key}")
        self.assertContains(board, "1/3")
        self.assertContains(board, "Checklisten-Punkte erledigt")


class TicketCommentReactionTests(TestCase):
    """Emoji reactions on ticket comments (LUNORA-118) and static minification (LUNORA-124)."""

    def setUp(self):
        self.owner = User.objects.create_user(username="rx_owner", password="pw")
        self.viewer = User.objects.create_user(username="rx_viewer", password="pw")
        self.outsider = User.objects.create_user(username="rx_outsider", password="pw")
        self.project = TaskList.objects.create(owner=self.owner, name="Rx", key="RX")
        self.ticket = Task.objects.create(
            user=self.owner,
            task_list=self.project,
            number=1,
            title="Reaktionen testen",
        )
        TaskShare.objects.create(task=self.ticket, user=self.viewer)
        self.comment = TaskComment.objects.create(task=self.ticket, author=self.owner, body="Sieht gut aus!")

    def test_toggle_reaction_json_and_permissions(self):
        url = reverse("ticket_comment_reaction", args=[self.ticket.key, self.comment.pk])

        # Outsider gets 404
        self.client.force_login(self.outsider)
        res = self.client.post(url, {"emoji": "👍"}, headers={"X-Requested-With": "fetch"})
        self.assertEqual(res.status_code, 404)

        # Invalid emoji returns 400
        self.client.force_login(self.owner)
        bad = self.client.post(url, {"emoji": "INVALID"}, headers={"X-Requested-With": "fetch"})
        self.assertEqual(bad.status_code, 400)

        # Owner adds 👍 and 🚀
        add1 = self.client.post(url, {"emoji": "👍"}, headers={"X-Requested-With": "fetch"})
        self.assertEqual(add1.status_code, 200)
        self.assertTrue(add1.json()["reacted"])
        self.assertEqual(add1.json()["reactions"][0]["count"], 1)

        add2 = self.client.post(url, {"emoji": "🚀"}, headers={"X-Requested-With": "fetch"})
        self.assertEqual(add2.status_code, 200)
        self.assertEqual(len(add2.json()["reactions"]), 2)

        # Shared viewer can react too
        self.client.force_login(self.viewer)
        v_add = self.client.post(url, {"emoji": "👍"}, headers={"X-Requested-With": "fetch"})
        self.assertEqual(v_add.status_code, 200)
        thumbs = next(item for item in v_add.json()["reactions"] if item["emoji"] == "👍")
        self.assertEqual(thumbs["count"], 2)
        self.assertTrue(thumbs["reacted"])

        # Ticket page renders chips
        page = self.client.get(reverse("ticket_detail", args=[self.ticket.key]))
        self.assertContains(page, "ticket-reaction-chip")
        self.assertContains(page, "👍")

        # Toggle off removes viewer's reaction
        v_off = self.client.post(url, {"emoji": "👍"}, headers={"X-Requested-With": "fetch"})
        self.assertFalse(v_off.json()["reacted"])
        thumbs = next(item for item in v_off.json()["reactions"] if item["emoji"] == "👍")
        self.assertEqual(thumbs["count"], 1)

    def test_versioned_static_serves_minified_assets_in_production(self):
        from django.test import override_settings

        from app.templatetags.static_versioning import versioned_static

        with override_settings(DEBUG=True):
            dev_url = versioned_static("css/tickets.css")
            self.assertIn("css/tickets.css?v=", dev_url)
            self.assertNotIn("dist/css/tickets.min.css", dev_url)

        with override_settings(DEBUG=False):
            prod_url = versioned_static("css/tickets.css")
            self.assertIn("dist/css/tickets.min.css?v=", prod_url)
            sw = self.client.get(reverse("service_worker"))
            self.assertEqual(sw.status_code, 200)
            self.assertContains(sw, "dist/css/base.min.css?v=")
            self.assertContains(sw, "dist/js/base.min.js?v=")


class TicketDrawerTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="drawer_owner", password="secret")
        self.viewer = User.objects.create_user(username="drawer_viewer", password="secret")
        self.stranger = User.objects.create_user(username="drawer_stranger", password="secret")
        self.project = TaskList.objects.create(owner=self.owner, name="Drawer", key="DRW", next_number=2)
        self.label = TaskLabel.objects.create(owner=self.owner, name="UI", color="blue")
        self.ticket = Task.objects.create(
            user=self.owner,
            task_list=self.project,
            number=1,
            title="Slide-Over prüfen",
            description="Erste Beschreibung",
            priority=Task.PRIORITY_MEDIUM,
            stage=Task.STATUS_OPEN,
        )
        TaskShare.objects.create(task=self.ticket, user=self.viewer)

    def test_owner_loads_drawer_with_edit_forms_and_safe_return_to(self):
        self.client.force_login(self.owner)
        res = self.client.get(
            reverse("ticket_drawer", args=[self.ticket.key]), {"return_to": "/tickets/backlog/"}
        )
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, self.ticket.key)
        self.assertContains(res, "Slide-Over prüfen")
        self.assertContains(res, "Vollbild öffnen")
        self.assertContains(res, 'value="/tickets/backlog/"')
        self.assertContains(res, 'name="field" value="priority"')
        self.assertContains(res, 'name="field" value="assignee"')
        self.assertContains(res, 'name="field" value="labels"')
        self.assertContains(res, 'name="form_name" value="task_comment"')

        # External return_to falls back to tickets_home
        evil = self.client.get(
            reverse("ticket_drawer", args=[self.ticket.key]),
            {"return_to": "https://evil.example/phish"},
        )
        self.assertEqual(evil.status_code, 200)
        self.assertNotContains(evil, "evil.example")
        self.assertContains(evil, f'value="{reverse("tickets_home")}"')

    def test_permissions_viewer_readonly_and_stranger_404(self):
        self.client.force_login(self.viewer)
        res = self.client.get(reverse("ticket_drawer", args=[self.ticket.key]))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Slide-Over prüfen")
        self.assertNotContains(res, 'name="field" value="priority"')
        self.assertContains(res, 'name="form_name" value="task_comment"')

        self.client.force_login(self.stranger)
        denied = self.client.get(reverse("ticket_drawer", args=[self.ticket.key]))
        self.assertEqual(denied.status_code, 404)

    def test_drawer_post_updates_ticket_and_returns_to_board(self):
        self.client.force_login(self.owner)
        res = self.client.post(
            reverse("tasks"),
            {
                "form_name": "task_status",
                "task_id": self.ticket.pk,
                "status": Task.STATUS_IN_PROGRESS,
                "return_to": reverse("tickets_home"),
            },
        )
        self.assertRedirects(res, reverse("tickets_home"))
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Task.STATUS_IN_PROGRESS)

    def test_board_and_backlog_render_drawer_shell(self):
        self.client.force_login(self.owner)
        for name in ("tickets_home", "tickets_backlog"):
            page = self.client.get(reverse(name))
            self.assertEqual(page.status_code, 200)
            self.assertContains(page, "data-ticket-drawer")
            self.assertContains(page, 'id="lightbox"')

    def test_drawer_shows_attachments_lightbox_triggers_and_ai_badge(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        from app.models import TaskComment
        from app.services.ticket_files import add_ticket_attachments
        from app.tests.helpers import PNG_1X1_BYTES

        img = SimpleUploadedFile("screen.png", PNG_1X1_BYTES, content_type="image/png")
        log = SimpleUploadedFile("trace.log", b"error\n", content_type="text/plain")
        ai_img = SimpleUploadedFile("mcp-shot.png", PNG_1X1_BYTES, content_type="image/png")
        comment = TaskComment.objects.create(task=self.ticket, author=self.owner, body="Screenshot anbei")
        comment_img = SimpleUploadedFile("comment.png", PNG_1X1_BYTES, content_type="image/png")

        add_ticket_attachments(self.owner, self.ticket.pk, [img, log])
        add_ticket_attachments(self.owner, self.ticket.pk, [ai_img], via_assistant=True)
        add_ticket_attachments(self.owner, self.ticket.pk, [comment_img], via_assistant=True, comment=comment)

        self.client.force_login(self.owner)
        res = self.client.get(reverse("ticket_drawer", args=[self.ticket.key]))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode()
        self.assertIn("data-ticket-attachments", html)
        self.assertIn("data-lightbox-trigger", html)
        self.assertIn('alt="screen.png"', html)
        self.assertIn('alt="mcp-shot.png"', html)
        self.assertIn('alt="comment.png"', html)
        self.assertIn("trace.log", html)
        self.assertIn("ticket-attachment-icon", html)
        self.assertIn("über KI-Assistent", html)
        self.assertIn('name="form_name" value="ticket_attachment_add"', html)
        self.assertIn('name="form_name" value="ticket_attachment_delete"', html)
        self.assertIn("data-submit-on-change", html)

        # Shared viewer sees attachments and lightbox triggers, but cannot delete owner's uploads.
        self.client.force_login(self.viewer)
        viewer_res = self.client.get(reverse("ticket_drawer", args=[self.ticket.key]))
        self.assertEqual(viewer_res.status_code, 200)
        viewer_html = viewer_res.content.decode()
        self.assertIn('alt="screen.png"', viewer_html)
        self.assertIn("trace.log", viewer_html)
        self.assertIn("über KI-Assistent", viewer_html)
        self.assertNotIn('name="form_name" value="ticket_attachment_delete"', viewer_html)

    def test_drawer_respects_tasks_feature_flag(self):
        from app.services.system_settings import get_system_settings

        self.client.force_login(self.owner)
        settings_row = get_system_settings()
        settings_row.tasks_enabled = False
        settings_row.save()
        res = self.client.get(reverse("ticket_drawer", args=[self.ticket.key]))
        self.assertEqual(res.status_code, 503)


class TicketCreationUxTests(TestCase):
    """Sprint option, taller description, created toast with link, and drawer details card (LUNORA-156..159)."""

    def setUp(self):
        self.owner = User.objects.create_user(
            username="creator", email="creator@example.com", password="secret-12345"
        )
        self.project = TaskList.objects.create(owner=self.owner, name="Lunora", key="LUN")
        self.active_sprint = Sprint.objects.create(
            owner=self.owner, name="Sprint 3", state=Sprint.STATE_ACTIVE, started_at=timezone.now()
        )
        self.planned_sprint = Sprint.objects.create(
            owner=self.owner, name="Sprint 4", state=Sprint.STATE_PLANNED
        )
        self.done_sprint = Sprint.objects.create(
            owner=self.owner, name="Sprint 1", state=Sprint.STATE_COMPLETED
        )
        self.client.force_login(self.owner)

    def test_create_dialog_offers_assignable_sprints_and_taller_description(self):
        res = self.client.get(reverse("tickets_home"))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'name="sprint_id"')
        self.assertContains(res, "Sprint 3 (Aktiv)")
        self.assertContains(res, "Sprint 4 (Geplant)")
        self.assertNotContains(res, "Sprint 1 (Abgeschlossen)")
        self.assertContains(res, 'rows="10"')

    def test_create_dialog_offers_to_add_another_ticket(self):
        res = self.client.get(reverse("tickets_home"))
        self.assertContains(res, "data-create-another")
        self.assertContains(res, "Weiteres Ticket anlegen")

    def test_backlog_has_an_add_form_per_own_sprint_epic_and_for_the_rest(self):
        epic = Task.objects.create(user=self.owner, title="Epos", task_list=self.project, kind=Task.KIND_EPIC)
        Task.objects.create(user=self.owner, title="Im Epos", task_list=self.project, epic=epic)
        res = self.client.get(reverse("tickets_backlog"))
        self.assertContains(res, f'id="add-sprint-{self.planned_sprint.pk}"', count=1)
        self.assertNotContains(res, f'id="add-sprint-{self.done_sprint.pk}"')
        self.assertContains(res, f'id="add-epic-{epic.key}"', count=1)
        self.assertContains(res, f'<input type="hidden" name="epic" value="{epic.pk}">', html=True)
        self.assertContains(res, 'id="add-backlog"', count=1)

        self.client.post(
            reverse("tasks"),
            {"form_name": "task_add", "task_list": self.project.pk, "epic": epic.pk, "title": "Schnell"},
        )
        ticket = Task.objects.get(title="Schnell")
        self.assertEqual((ticket.epic_id, ticket.sprint_id, ticket.kind), (epic.pk, None, Task.KIND_TASK))

    def test_backlog_component_group_has_an_add_form(self):
        component = ProjectComponent.objects.create(project=self.project, name="Editor")
        Task.objects.create(user=self.owner, title="Teil", task_list=self.project, component=component)
        res = self.client.get(reverse("tickets_backlog"), {"group": "component"})
        self.assertContains(res, f'id="add-component-{component.pk}"', count=1)
        self.assertContains(res, f'<input type="hidden" name="component" value="{component.pk}">', html=True)

    def test_backlog_offers_no_add_form_for_other_peoples_epics(self):
        other = User.objects.create_user("fremd", "fremd@example.com", "pw-123456789")
        project = TaskList.objects.create(owner=other, name="Fremd", key="FREMD")
        epic = Task.objects.create(
            user=other, title="Ihrs", task_list=project, kind=Task.KIND_EPIC, assignee=self.owner
        )
        Task.objects.create(user=other, title="Für mich", task_list=project, epic=epic, assignee=self.owner)
        res = self.client.get(reverse("tickets_backlog"))
        self.assertContains(res, "Für mich")
        self.assertContains(res, epic.key)
        self.assertNotContains(res, 'id="add-epic-')

    def test_creating_ticket_with_sprint_assigns_it_and_shows_open_link_toast(self):
        res = self.client.post(
            reverse("tasks"),
            {
                "form_name": "task_add",
                "task_list": self.project.pk,
                "kind": Task.KIND_TASK,
                "title": "Direkt im Sprint landen",
                "sprint_id": self.planned_sprint.pk,
                "return_to": reverse("tickets_home"),
            },
            follow=True,
        )
        self.assertEqual(res.status_code, 200)
        ticket = Task.objects.get(title="Direkt im Sprint landen")
        self.assertEqual(ticket.sprint_id, self.planned_sprint.pk)
        self.assertContains(res, f"Ticket {ticket.key} erstellt.")
        self.assertContains(res, f'href="{reverse("ticket_detail", args=[ticket.key])}"')
        self.assertContains(res, "Ticket öffnen")

    def test_drawer_renders_styled_details_card(self):
        ticket = Task.objects.create(user=self.owner, task_list=self.project, title="Drawer Details")
        res = self.client.get(reverse("ticket_drawer", args=[ticket.key]))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "ticket-drawer-details-card")
        self.assertContains(res, 'class="ticket-drawer-details"')


class DescriptionTemplateTests(TestCase):
    """LUNORA-163: description templates per project and ticket kind."""

    def setUp(self):
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        self.bob = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        self.project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        self.client.force_login(self.user)

    def form_templates(self):
        response = self.client.get("/tickets/?project=LUNORA")
        return response.context["ticket_form_data"]["description_templates"]

    def test_defaults_for_bug_and_story_and_none_for_tasks(self):
        templates = self.form_templates()
        self.assertIn("**Schritte zum Reproduzieren**", templates[self.project.pk]["bug"])
        self.assertIn("**Akzeptanzkriterien**", templates[self.project.pk]["story"])
        self.assertEqual(templates[self.project.pk]["task"], "")
        self.assertIn("**Erwartet**", templates[""]["bug"])

    def test_owner_saves_templates_with_placeholders_and_can_switch_one_off(self):
        response = self.client.post(
            "/tasks/",
            {
                "form_name": "project_templates_save",
                "task_list_id": self.project.pk,
                "template_task": "Woche {{kw}}/{{jahr}}\r\n",
                "template_bug": "",
                "template_story": "Story",
                "template_epic": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.project.refresh_from_db()
        self.assertEqual(self.project.description_templates["task"], "Woche {{kw}}/{{jahr}}\n")
        templates = self.form_templates()[self.project.pk]
        now = timezone.localtime()
        self.assertEqual(templates["task"], f"Woche {now.isocalendar().week}/{now.year}\n")
        self.assertEqual(templates["bug"], "")
        self.assertEqual(templates["story"], "Story\n")
        self.assertContains(self.client.get("/tickets/LUNORA/"), "Beschreibungsvorlagen")

    def test_others_cannot_change_a_project_and_long_templates_are_refused(self):
        self.client.force_login(self.bob)
        self.client.post(
            "/tasks/",
            {"form_name": "project_templates_save", "task_list_id": self.project.pk, "template_bug": "x"},
        )
        self.project.refresh_from_db()
        self.assertEqual(self.project.description_templates, {})
        self.client.force_login(self.user)
        self.client.post(
            "/tasks/",
            {
                "form_name": "project_templates_save",
                "task_list_id": self.project.pk,
                "template_bug": "x" * 5001,
            },
        )
        self.project.refresh_from_db()
        self.assertEqual(self.project.description_templates, {})
