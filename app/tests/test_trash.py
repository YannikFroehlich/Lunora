from datetime import timedelta
from tempfile import TemporaryDirectory

from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.test import TestCase
from django.utils import timezone

from app.models import (
    Bookmark,
    CalendarEvent,
    CalendarEventAttendee,
    CalendarEventComment,
    CalendarReminder,
    Contact,
    Contract,
    Habit,
    HabitCheck,
    Loan,
    MealPlanEntry,
    Note,
    Profile,
    Recipe,
    RetroAction,
    RetroBoard,
    RetroCard,
    RetroColumn,
    RetroParticipant,
    RetroVote,
    SystemSettings,
    Task,
    TaskComment,
    TaskLabel,
    TaskList,
    TaskShare,
    TaskTimeEntry,
    TrashedItem,
    UmlDiagram,
    VocabularyCard,
    VocabularyList,
    VocabularyListShare,
    Whiteboard,
    WhiteboardComment,
    WhiteboardImage,
    WhiteboardShare,
    WishList,
    WishListItem,
    WishListItemPricePoint,
    WishListReservation,
    WishListShare,
)
from app.services.data_export import _trash
from app.services.trash import purge_expired_trash, trash_bookmarks, trash_tool_item

STAMPS = ("created_at", "updated_at")


class TrashTests(TestCase):
    def setUp(self):
        self.user = self._user("mira@example.com", "Mira")
        self.other = self._user("noah@example.com", "Noah")
        self.client.login(username="mira@example.com", password="secret-12345")

    def _user(self, email, name):
        user = User.objects.create_user(username=email, email=email, password="secret-12345")
        Profile.objects.create(user=user, display_name=name, timezone_name="Europe/Berlin")
        return user

    def _delete_task(self, task):
        return self.client.post("/tasks/", {"form_name": "task_delete", "task_id": task.pk})

    def _restore(self, item):
        return self.client.post("/trash/", {"form_name": "trash_restore", "item_id": item.pk})

    def test_deleted_task_comes_back_with_subtasks_labels_comments_shares_and_time(self):
        task_list = TaskList.objects.create(owner=self.user, name="Projekt")
        label = TaskLabel.objects.create(owner=self.user, name="Wichtig")
        task = Task.objects.create(user=self.user, title="Umzug", task_list=task_list, assignee=self.other)
        task.labels.add(label)
        subtask = Task.objects.create(user=self.user, title="Kartons", parent=task)
        TaskShare.objects.create(task=task, user=self.other)
        TaskComment.objects.create(task=task, author=self.other, body="Mache ich")
        TaskTimeEntry.objects.create(
            task=subtask, user=self.user, started_at=timezone.now() - timedelta(hours=1)
        )

        response = self._delete_task(task)

        self.assertRedirects(response, "/tasks/")
        self.assertFalse(Task.objects.filter(pk__in=[task.pk, subtask.pk]).exists())
        item = TrashedItem.objects.get(user=self.user)
        self.assertEqual((item.kind, item.title, item.item_count), ("task", "Umzug", 2))
        self.assertContains(self.client.get("/trash/"), "Umzug")

        self.assertRedirects(self._restore(item), "/trash/")

        restored = Task.objects.get(pk=task.pk)
        self.assertEqual(restored.task_list, task_list)
        self.assertEqual(restored.assignee, self.other)
        self.assertEqual(list(restored.labels.all()), [label])
        self.assertEqual(Task.objects.get(pk=subtask.pk).parent_id, task.pk)
        self.assertTrue(TaskShare.objects.filter(task=task, user=self.other).exists())
        self.assertEqual(TaskComment.objects.get(task=task).body, "Mache ich")
        # The running timer was stopped when the task went to the trash.
        self.assertIsNotNone(TaskTimeEntry.objects.get(task_id=subtask.pk).ended_at)
        self.assertFalse(TrashedItem.objects.exists())

    def test_restore_drops_references_to_rows_that_are_gone(self):
        task_list = TaskList.objects.create(owner=self.user, name="Weg")
        label = TaskLabel.objects.create(owner=self.user, name="Weg")
        note = Note.objects.create(owner=self.user, title="Weg")
        parent = Task.objects.create(user=self.user, title="Eltern")
        subtask = Task.objects.create(
            user=self.user, title="Kind", parent=parent, task_list=task_list, note=note
        )
        subtask.labels.add(label)
        TaskComment.objects.create(task=subtask, author=self.other, body="Hallo")
        self._delete_task(subtask)
        task_list.delete()
        label.delete()
        parent.delete()
        note.delete()
        self.other.delete()

        self._restore(TrashedItem.objects.get())

        restored = Task.objects.get(pk=subtask.pk)
        self.assertIsNone(restored.parent_id)
        self.assertIsNone(restored.task_list_id)
        self.assertIsNone(restored.note_id)
        self.assertFalse(restored.labels.exists())
        self.assertFalse(TaskComment.objects.exists())

    def test_deleted_series_comes_back_with_invitees_comments_and_reminders(self):
        start = timezone.now() + timedelta(days=3)
        recurrence_id = "2b0f8f5e-7a8c-4c1e-9e57-0d3f5b9d6a11"
        events = [
            CalendarEvent.objects.create(
                user=self.user,
                title="Training",
                start_at=start + timedelta(weeks=week),
                end_at=start + timedelta(weeks=week, hours=1),
                recurrence_id=recurrence_id,
                reminder_minutes=15,
            )
            for week in range(2)
        ]
        CalendarEventAttendee.objects.create(
            event=events[0], user=self.other, status=CalendarEventAttendee.STATUS_ACCEPTED
        )
        CalendarEventComment.objects.create(event=events[0], author=self.other, body="Bin dabei")

        self.client.post(
            "/calendar/", {"form_name": "calendar_event_delete", "event_id": events[0].pk, "scope": "all"}
        )

        self.assertFalse(CalendarEvent.objects.exists())
        item = TrashedItem.objects.get()
        self.assertEqual((item.kind, item.item_count), ("event", 2))

        self._restore(item)

        self.assertEqual(
            set(CalendarEvent.objects.values_list("pk", flat=True)), {event.pk for event in events}
        )
        attendee = CalendarEventAttendee.objects.get()
        self.assertEqual((attendee.event_id, attendee.status), (events[0].pk, "accepted"))
        self.assertTrue(CalendarEventComment.objects.filter(event_id=events[0].pk).exists())
        # Owner on both events plus the accepted invitee on the first.
        self.assertEqual(CalendarReminder.objects.filter(event__isnull=False).count(), 3)

    def test_series_delete_button_trashes_the_whole_series(self):
        start = timezone.now() + timedelta(days=1)
        recurrence_id = "8d7b1a52-0c0e-4f3a-a3a4-3d0e3f7d2b10"
        for week in range(3):
            CalendarEvent.objects.create(
                user=self.user,
                title="Serie",
                start_at=start + timedelta(weeks=week),
                end_at=start + timedelta(weeks=week, hours=1),
                recurrence_id=recurrence_id,
            )

        self.client.post(
            "/calendar/", {"form_name": "calendar_event_delete_series", "recurrence_id": recurrence_id}
        )

        self.assertEqual(TrashedItem.objects.get().item_count, 3)
        self.assertFalse(CalendarEvent.objects.exists())

    def test_items_of_other_users_are_untouchable(self):
        task = Task.objects.create(user=self.other, title="Fremd")
        self.client.post("/tasks/", {"form_name": "task_delete", "task_id": task.pk})
        self.assertTrue(Task.objects.filter(pk=task.pk).exists())

        self.client.login(username="noah@example.com", password="secret-12345")
        self.client.post("/tasks/", {"form_name": "task_delete", "task_id": task.pk})
        item = TrashedItem.objects.get(user=self.other)
        self.client.login(username="mira@example.com", password="secret-12345")

        self.assertNotContains(self.client.get("/trash/"), "Fremd")
        self._restore(item)
        self.client.post("/trash/", {"form_name": "trash_delete", "item_id": item.pk})
        self.client.post("/trash/", {"form_name": "trash_empty"})

        self.assertTrue(TrashedItem.objects.filter(pk=item.pk).exists())
        self.assertFalse(Task.objects.filter(pk=task.pk).exists())

    def test_delete_and_empty_remove_items_for_good(self):
        for title in ["Eins", "Zwei", "Drei"]:
            self._delete_task(Task.objects.create(user=self.user, title=title))
        first = TrashedItem.objects.get(title="Eins")

        self.client.post("/trash/", {"form_name": "trash_delete", "item_id": first.pk})
        self.assertEqual(TrashedItem.objects.count(), 2)

        self.client.post("/trash/", {"form_name": "trash_empty"})
        self.assertFalse(TrashedItem.objects.exists())

    def test_purge_removes_items_older_than_the_retention(self):
        now = timezone.now()
        TrashedItem.objects.create(
            user=self.user, kind="task", title="Alt", deleted_at=now - timedelta(days=31)
        )
        TrashedItem.objects.create(
            user=self.user, kind="task", title="Neu", deleted_at=now - timedelta(days=29)
        )

        self.assertEqual(purge_expired_trash(now=now), 1)
        self.assertEqual(list(TrashedItem.objects.values_list("title", flat=True)), ["Neu"])

    def test_disabled_tasks_hide_task_items_and_refuse_restore(self):
        task = Task.objects.create(user=self.user, title="Versteckt")
        self._delete_task(task)
        SystemSettings.objects.update_or_create(pk=1, defaults={"tasks_enabled": False})

        self.assertNotContains(self.client.get("/trash/"), "Versteckt")
        self._restore(TrashedItem.objects.get())
        self.assertFalse(Task.objects.filter(pk=task.pk).exists())

        SystemSettings.objects.filter(pk=1).update(calendar_event_creation_enabled=False, tools_enabled=False)
        self.assertEqual(self.client.get("/trash/").status_code, 503)

    def test_export_lists_trashed_rows_without_other_peoples_ids(self):
        task = Task.objects.create(user=self.user, title="Export", assignee=self.other)
        self._delete_task(task)

        exported = _trash(self.user)

        self.assertEqual(exported[0]["kind"], "task")
        self.assertEqual(exported[0]["items"][0]["title"], "Export")
        self.assertNotIn("assignee", exported[0]["items"][0])

    def test_delete_message_offers_undo_that_returns_to_the_page(self):
        task = Task.objects.create(user=self.user, title="Zurückholen")

        response = self.client.post("/tasks/", {"form_name": "task_delete", "task_id": task.pk}, follow=True)

        item = TrashedItem.objects.get()
        self.assertContains(response, 'value="trash_restore"')
        self.assertContains(response, f'name="item_id" value="{item.pk}"')
        self.assertContains(response, 'name="return_to" value="/tasks/"')
        # The undo tag must not spoil the message's level class.
        self.assertContains(response, 'class="flash-message is-success"')

        response = self.client.post(
            "/trash/", {"form_name": "trash_restore", "item_id": item.pk, "return_to": "/tasks/"}
        )

        self.assertRedirects(response, "/tasks/")
        self.assertTrue(Task.objects.filter(pk=task.pk).exists())

    def test_deleted_habit_comes_back_with_its_ticked_days(self):
        habit = Habit.objects.create(owner=self.user, title="Lesen")
        HabitCheck.objects.create(habit=habit, date=timezone.localdate())

        self.client.post("/tools/habits/", {"form_name": "habit_delete", "habit_id": habit.pk})

        self.assertFalse(Habit.objects.exists())
        self.assertContains(self.client.get("/trash/"), "mit 1 abgehaktem Tag")
        self._restore(TrashedItem.objects.get(kind="habit"))
        self.assertEqual(HabitCheck.objects.get().habit_id, habit.pk)

    def test_deleted_vocabulary_list_comes_back_with_cards_and_remaining_shares(self):
        vocabulary_list = VocabularyList.objects.create(owner=self.user, title="Spanisch")
        card = VocabularyCard.objects.create(
            vocabulary_list=vocabulary_list, term="casa", translation="Haus", box=3
        )
        VocabularyListShare.objects.create(vocabulary_list=vocabulary_list, user=self.other)

        self.client.post(
            "/tools/vocabulary/", {"form_name": "vocab_list_delete", "list_id": vocabulary_list.pk}
        )
        self.other.delete()
        self._restore(TrashedItem.objects.get(kind="vocabulary"))

        self.assertEqual(VocabularyCard.objects.get(pk=card.pk).box, 3)
        self.assertFalse(VocabularyListShare.objects.exists())

    def test_deleted_recipe_comes_back_into_the_meal_plan(self):
        recipe = Recipe.objects.create(owner=self.user, title="Linseneintopf", servings=2)
        MealPlanEntry.objects.create(owner=self.user, recipe=recipe, date=timezone.localdate())

        response = self.client.post(f"/tools/recipes/{recipe.pk}/", {"form_name": "recipe_delete"})

        self.assertRedirects(response, "/tools/recipes/", fetch_redirect_response=False)
        self._restore(TrashedItem.objects.get(kind="recipe"))
        self.assertEqual(MealPlanEntry.objects.get().recipe_id, recipe.pk)

    def test_single_tool_entries_come_back_unchanged(self):
        today = timezone.localdate()
        entries = [
            (
                Contract.objects.create(
                    owner=self.user, name="Strom", amount="42.50", start_date=today, notice_days=14
                ),
                "/tools/contracts/",
                "contract_delete",
                "contract_id",
            ),
            (
                Contact.objects.create(owner=self.user, name="Ada", birth_day=10, birth_month=12),
                "/tools/contacts/",
                "contact_delete",
                "contact_id",
            ),
            (
                Loan.objects.create(owner=self.user, item="Bohrer", person="Ada", lent_on=today),
                "/tools/loans/",
                "loan_delete",
                "loan_id",
            ),
            (
                Bookmark.objects.create(owner=self.user, title="Django", url="https://example.com/"),
                "/tools/bookmarks/",
                "bookmark_delete",
                "bookmark_id",
            ),
            (
                UmlDiagram.objects.create(owner=self.user, title="Klassen"),
                "/tools/uml/",
                "uml_delete",
                "diagram_id",
            ),
        ]
        for entry, url, form_name, id_field in entries:
            model = type(entry)
            with self.subTest(model=model.__name__):
                # The snapshot keeps milliseconds only.
                stamps = [field.name for field in model._meta.fields if field.name in STAMPS]
                model.objects.update(**dict.fromkeys(stamps, timezone.now().replace(microsecond=0)))
                before = model.objects.values().get()
                response = self.client.post(url, {"form_name": form_name, id_field: entry.pk}, follow=True)

                self.assertContains(response, "in den Papierkorb gelegt")
                self.assertFalse(model.objects.exists())
                item = TrashedItem.objects.get()
                self.assertContains(self.client.get("/trash/"), item.title)
                self.assertTrue(_trash(self.user)[0]["items"][0])
                self._restore(item)
                self.assertEqual(model.objects.values().get(), before)
                self.assertFalse(TrashedItem.objects.exists())

    def test_other_peoples_tool_entries_cannot_be_trashed(self):
        contact = Contact.objects.create(owner=self.other, name="Ada")
        bookmark = Bookmark.objects.create(owner=self.other, title="Django", url="https://example.com/")

        self.assertIsNone(trash_tool_item(self.user, TrashedItem.KIND_CONTACT, contact.pk))
        self.assertIsNone(trash_bookmarks(self.user, Bookmark.objects.filter(pk=bookmark.pk)))
        self.assertTrue(Contact.objects.exists() and Bookmark.objects.exists())

    def test_broken_bookmarks_go_to_the_trash_as_one_item(self):
        for name in ("a", "b"):
            Bookmark.objects.create(
                owner=self.user,
                title=name,
                url=f"https://example.com/{name}",
                unreachable_since=timezone.now(),
            )
        Bookmark.objects.create(owner=self.user, title="c", url="https://example.com/c")

        self.client.post("/tools/bookmarks/", {"form_name": "bookmark_delete_broken"})

        self.assertEqual(Bookmark.objects.get().title, "c")
        self.assertContains(self.client.get("/trash/"), "und 1 weitere")
        self._restore(TrashedItem.objects.get())
        self.assertEqual(Bookmark.objects.count(), 3)

    def test_deleted_wish_list_comes_back_with_items_prices_and_remaining_members(self):
        third = self._user("ida@example.com", "Ida")
        wish_list = WishList.objects.create(owner=self.user, title="Geburtstag")
        item = WishListItem.objects.create(
            wish_list=wish_list, url="https://example.com/x", title="Buch", price="12.99"
        )
        WishListItemPricePoint.objects.create(item=item, price="12.99")
        WishListShare.objects.create(wish_list=wish_list, user=self.other)
        WishListShare.objects.create(wish_list=wish_list, user=third)
        WishListReservation.objects.create(item=item, user=self.other)

        self.client.post(f"/tools/wishlist/{wish_list.pk}/", {"form_name": "wish_list_delete"})
        self.other.delete()
        trash_page = self.client.get("/trash/")
        self.assertContains(trash_page, "mit 1 Artikel")
        self._restore(TrashedItem.objects.get())

        self.assertEqual(WishListItem.objects.get().price_points.count(), 1)
        self.assertEqual(WishListShare.objects.get().user, third)
        self.assertFalse(WishListReservation.objects.exists())

    def test_deleted_retro_comes_back_with_guests_cards_and_votes(self):
        board = RetroBoard.objects.create(owner=self.user, title="Sprint 3", join_token="token")
        column = RetroColumn.objects.create(board=board, title="Gut")
        guest = RetroParticipant.objects.create(board=board, guest_name="Gast")
        member = RetroParticipant.objects.create(board=board, user=self.other)
        top = RetroCard.objects.create(board=board, column=column, author=guest, text="oben")
        RetroCard.objects.create(board=board, column=column, author=member, text="unten", group=top)
        RetroVote.objects.create(card=top, participant=guest)
        RetroVote.objects.create(card=top, participant=member)
        RetroAction.objects.create(board=board, title="Aufräumen", assignee=member)
        board.presented_card = top
        board.save()

        self.client.post(f"/tools/retro/{board.pk}/", {"form_name": "retro_delete"})
        self.assertFalse(RetroBoard.objects.exists())
        self.other.delete()
        self.assertContains(self.client.get("/trash/"), "mit 2 Karten")
        self._restore(TrashedItem.objects.get())

        board.refresh_from_db()
        self.assertEqual((board.presented_card, board.join_token), (top, "token"))
        # The deleted account's votes are gone, its card stays without an author.
        self.assertEqual(RetroVote.objects.get().participant, guest)
        below = RetroCard.objects.get(text="unten")
        self.assertEqual((below.group, below.author), (top, None))
        self.assertIsNone(RetroAction.objects.get().assignee)

    def test_whiteboard_pictures_stay_until_the_trash_item_is_gone(self):
        with TemporaryDirectory() as folder, self.settings(PRIVATE_MEDIA_ROOT=folder):
            board = Whiteboard.objects.create(owner=self.user, title="Skizze", revision=7)
            WhiteboardShare.objects.create(board=board, user=self.other)
            comment = WhiteboardComment.objects.create(board=board, author=self.other, body="Hm")
            WhiteboardComment.objects.create(board=board, author=self.user, body="Ja", parent=comment)
            image = WhiteboardImage(board=board, uploaded_by=self.user, content_type="image/png", size=3)
            image.file.save("bild.png", ContentFile(b"png"))
            storage, name = image.file.storage, image.file.name
            delete = {"form_name": "whiteboard_delete", "board_id": board.pk}

            with self.captureOnCommitCallbacks(execute=True):
                self.client.post("/tools/whiteboard/", delete)
            self.assertFalse(Whiteboard.objects.exists())
            self.assertTrue(storage.exists(name))

            with self.captureOnCommitCallbacks(execute=True):
                self._restore(TrashedItem.objects.get())
            self.assertTrue(storage.exists(name))
            self.assertEqual(Whiteboard.objects.get().revision, 7)
            self.assertEqual(WhiteboardComment.objects.count(), 2)
            self.assertEqual(WhiteboardImage.objects.get().file_id, image.file_id)

            self.client.post("/tools/whiteboard/", delete)
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post("/trash/", {"form_name": "trash_empty"})
            self.assertFalse(storage.exists(name))
