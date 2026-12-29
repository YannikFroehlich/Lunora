"""Trash for deleted tasks, calendar events and the entries of most tools.

Deleting stores a Django serializer snapshot of the rows in a TrashedItem and then deletes them as
before, so no query on the live tables needs a trash filter. Restoring re-inserts the rows with
their old primary keys (calendar feed UIDs and inbox source keys stay valid) after dropping
references to anything that disappeared meanwhile: lists, labels, a parent task, other people.
"""

import json

from django.contrib.auth import get_user_model
from django.core import serializers
from django.db import IntegrityError, transaction
from django.db.models import CASCADE, Q
from django.utils import timezone

from app.models import (
    Bookmark,
    CalendarEvent,
    CalendarEventAttendee,
    CalendarEventComment,
    Contact,
    Contract,
    DocPage,
    DocPageTicket,
    Habit,
    HabitCheck,
    Loan,
    MealPlanEntry,
    ProjectComponent,
    Recipe,
    Release,
    RetroBoard,
    RetroCardReaction,
    RetroVote,
    Sprint,
    Task,
    TaskComment,
    TaskLabel,
    TaskList,
    TaskShare,
    TaskTimeEntry,
    TicketAttachment,
    TicketDevItem,
    TicketEvent,
    TicketLink,
    TrashedItem,
    UmlDiagram,
    VocabularyCard,
    VocabularyList,
    VocabularyListShare,
    Whiteboard,
    WishList,
    WishListItemPricePoint,
    WishListReservation,
)
from app.services.calendar_service import sync_event_reminders
from app.services.notes import TRASH_RETENTION, readable_note_ids
from app.services.system_settings import feature_enabled
from app.services.ticket_files import keep_attachment_files
from app.services.user_preferences import format_user_date, format_user_datetime

KIND_ICONS = {
    TrashedItem.KIND_TASK: "fa-regular fa-square-check",
    TrashedItem.KIND_EVENT: "fa-regular fa-calendar",
    TrashedItem.KIND_HABIT: "fa-solid fa-seedling",
    TrashedItem.KIND_VOCABULARY: "fa-solid fa-language",
    TrashedItem.KIND_RECIPE: "fa-solid fa-utensils",
    TrashedItem.KIND_CONTRACT: "fa-solid fa-file-signature",
    TrashedItem.KIND_CONTACT: "fa-solid fa-address-book",
    TrashedItem.KIND_LOAN: "fa-solid fa-handshake",
    TrashedItem.KIND_BOOKMARK: "fa-solid fa-bookmark",
    TrashedItem.KIND_WISH_LIST: "fa-solid fa-gift",
    TrashedItem.KIND_RETRO: "fa-solid fa-clock-rotate-left",
    TrashedItem.KIND_UML: "fa-solid fa-diagram-project",
    TrashedItem.KIND_WHITEBOARD: "fa-solid fa-pen-ruler",
}
# Each kind is gated by the flag that gates deleting it.
KIND_FLAGS = {
    TrashedItem.KIND_TASK: "tasks",
    TrashedItem.KIND_EVENT: "calendar_event_creation",
    TrashedItem.KIND_HABIT: "tool_habits",
    TrashedItem.KIND_VOCABULARY: "tool_vocabulary",
    TrashedItem.KIND_RECIPE: "tool_recipes",
    TrashedItem.KIND_CONTRACT: "tool_contracts",
    TrashedItem.KIND_CONTACT: "tool_contacts",
    TrashedItem.KIND_LOAN: "tool_loans",
    TrashedItem.KIND_BOOKMARK: "tool_bookmarks",
    TrashedItem.KIND_WISH_LIST: "tool_wishlist",
    TrashedItem.KIND_RETRO: "tool_retro",
    TrashedItem.KIND_UML: "tool_uml",
    TrashedItem.KIND_WHITEBOARD: "tool_whiteboard",
}

# The deleted things themselves and the field holding their owner.
ROOT_OWNER = {
    Task: "user_id",
    CalendarEvent: "user_id",
    Habit: "owner_id",
    VocabularyList: "owner_id",
    Recipe: "owner_id",
}
# Rows hanging off a root: the field pointing at it, and the people who must still exist.
CHILDREN = {
    TaskShare: ("task_id", ("user_id",)),
    TaskComment: ("task_id", ("author_id",)),
    TaskTimeEntry: ("task_id", ("user_id",)),
    TicketEvent: ("task_id", ()),
    TicketAttachment: ("task_id", ()),
    TicketDevItem: ("task_id", ()),
    DocPageTicket: ("task_id", ()),
    CalendarEventAttendee: ("event_id", ("user_id",)),
    CalendarEventComment: ("event_id", ("author_id",)),
    HabitCheck: ("habit_id", ()),
    VocabularyCard: ("vocabulary_list_id", ()),
    VocabularyListShare: ("vocabulary_list_id", ("user_id",)),
    MealPlanEntry: ("recipe_id", ("owner_id",)),
}
# What trash_tool_item deletes: the model, and the rows going with it, parents before children. What a
# row points at is checked on restore by _cut_references, so a new child only needs adding here.
# A whiteboard's live-editing log (WhiteboardOp) stays out: open editors reload the whole board.
TOOL_KINDS = {
    TrashedItem.KIND_CONTRACT: (Contract, lambda contract: [contract.files.all()]),
    TrashedItem.KIND_CONTACT: (Contact, lambda contact: []),
    TrashedItem.KIND_LOAN: (Loan, lambda loan: []),
    TrashedItem.KIND_UML: (UmlDiagram, lambda diagram: []),
    TrashedItem.KIND_WISH_LIST: (
        WishList,
        lambda wish_list: [
            wish_list.items.all(),
            wish_list.shares.all(),
            WishListItemPricePoint.objects.filter(item__wish_list=wish_list),
            WishListReservation.objects.filter(item__wish_list=wish_list),
        ],
    ),
    TrashedItem.KIND_RETRO: (
        RetroBoard,
        lambda board: [
            board.cards.all(),
            board.columns.all(),
            board.participants.all(),
            RetroVote.objects.filter(card__board=board),
            RetroCardReaction.objects.filter(card__board=board),
            board.actions.all(),
        ],
    ),
    TrashedItem.KIND_WHITEBOARD: (
        Whiteboard,
        lambda board: [board.images.all(), board.shares.all(), board.comments.all()],
    ),
}
PERSON_FIELDS = (
    "user_id",
    "author_id",
    "owner_id",
    "assignee_id",
    "invited_by_id",
    "actor_id",
    "uploaded_by_id",
)


class RestoreError(Exception):
    pass


def enabled_kinds():
    return [kind for kind, flag in KIND_FLAGS.items() if feature_enabled(flag)]


def _store(user, kind, title, objects, count, *, now=None):
    return TrashedItem.objects.create(
        user=user,
        kind=kind,
        title=title,
        item_count=count,
        payload=json.loads(serializers.serialize("json", objects)),
        deleted_at=now or timezone.now(),
    )


@transaction.atomic
def trash_task(user, task_id):
    """Move the user's own task with its subtasks, shares, comments and tracked time to the trash."""
    task = Task.objects.select_for_update().filter(user=user, pk=task_id).first()
    if task is None:
        return None
    tasks = [task, *task.subtasks.all()]
    now = timezone.now()
    entries = list(TaskTimeEntry.objects.filter(task__in=tasks))
    for entry in entries:
        # A timer can't keep running in the trash; it comes back stopped at the deletion.
        entry.ended_at = entry.ended_at or now
    objects = [
        *tasks,
        *TaskShare.objects.filter(task__in=tasks),
        *TaskComment.objects.filter(task__in=tasks),
        *TicketEvent.objects.filter(task__in=tasks),
        *TicketLink.objects.filter(Q(from_task__in=tasks) | Q(to_task__in=tasks)),
        *TicketAttachment.objects.filter(task__in=tasks),
        *TicketDevItem.objects.filter(task__in=tasks),
        *DocPageTicket.objects.filter(task__in=tasks),
        *entries,
    ]
    item = _store(user, TrashedItem.KIND_TASK, task.title, objects, len(tasks), now=now)
    # The attachment files stay on disk while the ticket is in the trash (see ticket_files.py).
    with keep_attachment_files():
        task.delete()
    return item


@transaction.atomic
def trash_events(user, events):
    """Move the user's own events of the queryset (one, or part of a series) with their invitees and
    comments to the trash as one item. Events of subscribed calendars are never touched."""
    events = list(events.filter(user=user, subscription=None).select_for_update().order_by("start_at", "pk"))
    if not events:
        return None
    objects = [
        *events,
        *CalendarEventAttendee.objects.filter(event__in=events),
        *CalendarEventComment.objects.filter(event__in=events),
    ]
    item = _store(user, TrashedItem.KIND_EVENT, events[0].title, objects, len(events))
    CalendarEvent.objects.filter(pk__in=[event.pk for event in events]).delete()
    return item


@transaction.atomic
def trash_habit(user, habit_id):
    habit = Habit.objects.select_for_update().filter(owner=user, pk=habit_id).first()
    if habit is None:
        return None
    checks = list(habit.checks.all())
    item = _store(user, TrashedItem.KIND_HABIT, habit.title, [habit, *checks], len(checks))
    habit.delete()
    return item


@transaction.atomic
def trash_vocabulary_list(user, list_id):
    vocabulary_list = VocabularyList.objects.select_for_update().filter(owner=user, pk=list_id).first()
    if vocabulary_list is None:
        return None
    cards = list(vocabulary_list.cards.all())
    objects = [vocabulary_list, *cards, *vocabulary_list.shares.all()]
    item = _store(user, TrashedItem.KIND_VOCABULARY, vocabulary_list.title, objects, len(cards))
    vocabulary_list.delete()
    return item


@transaction.atomic
def trash_recipe(user, recipe):
    """Move the user's own recipe with its places in the meal plan to the trash."""
    objects = [recipe, *recipe.plan_entries.filter(owner=user)]
    item = _store(user, TrashedItem.KIND_RECIPE, recipe.title, objects, 1)
    recipe.delete()
    return item


@transaction.atomic
def trash_tool_item(user, kind, item_id):
    """Move the user's own contract, contact, loan, wish list, retro, diagram or whiteboard with
    everything on it to the trash. item_count is the size of the first group of rows (items, cards)."""
    model, related = TOOL_KINDS[kind]
    root = model.objects.select_for_update().filter(owner=user, pk=item_id).first()
    if root is None:
        return None
    groups = [list(rows) for rows in related(root)]
    objects = [root, *(row for rows in groups for row in rows)]
    item = _store(user, kind, str(root), objects, len(groups[0]) if groups else 1)
    # A contract's files and a whiteboard's pictures stay on disk until the trash item is gone (see
    # ticket_files.py).
    with keep_attachment_files():
        root.delete()
    return item


@transaction.atomic
def trash_bookmarks(user, bookmarks):
    """Move the user's own bookmarks of the queryset to the trash as one item."""
    bookmarks = list(bookmarks.filter(owner=user).select_for_update())
    if not bookmarks:
        return None
    item = _store(user, TrashedItem.KIND_BOOKMARK, bookmarks[0].title, bookmarks, len(bookmarks))
    Bookmark.objects.filter(pk__in=[bookmark.pk for bookmark in bookmarks]).delete()
    return item


def _cut_references(deserialized):
    """The rows that can go back. A reference to a row that is gone does what deleting that row would
    have done: it is cleared (SET_NULL) or takes its own row with it (CASCADE, e.g. a share)."""
    snapshot = {(type(entry.object), entry.object.pk) for entry in deserialized}
    existing = {}

    def exists(model, pk):
        if (model, pk) in snapshot:
            return True
        if (model, pk) not in existing:
            existing[model, pk] = model.objects.filter(pk=pk).exists()
        return existing[model, pk]

    remaining = deserialized
    while True:
        kept = []
        for entry in remaining:
            obj = entry.object
            for field in obj._meta.concrete_fields:
                pk = getattr(obj, field.attname) if field.is_relation else None
                if pk is None or exists(field.related_model, pk):
                    continue
                if field.remote_field.on_delete is CASCADE:
                    break
                setattr(obj, field.attname, None)
            else:
                kept.append(entry)
        if len(kept) == len(remaining):
            return kept
        # A dropped row may be what others point at, so look again without it.
        snapshot = {(type(entry.object), entry.object.pk) for entry in kept}
        existing.clear()
        remaining = kept


def _restorable(user, item, deserialized):
    """The snapshot objects that can go back, with references to vanished rows cut."""
    if item.kind == TrashedItem.KIND_BOOKMARK or item.kind in TOOL_KINDS:
        return _cut_references(deserialized)
    objects = [entry.object for entry in deserialized]
    person_ids = {getattr(obj, name) for obj in objects for name in PERSON_FIELDS if getattr(obj, name, None)}
    people = set(get_user_model().objects.filter(pk__in=person_ids).values_list("pk", flat=True))
    roots = {
        (type(obj), obj.pk)
        for obj in objects
        if type(obj) in ROOT_OWNER and getattr(obj, ROOT_OWNER[type(obj)]) == user.pk
    }
    root_ids = {pk for _model, pk in roots}
    lists = set(TaskList.objects.filter(owner=user).values_list("pk", flat=True))
    labels = set(TaskLabel.objects.filter(owner=user).values_list("pk", flat=True))
    task_ids = {pk for model, pk in roots if model is Task}
    parent_ids = {obj.parent_id for obj in objects if isinstance(obj, Task) and obj.parent_id}
    # Parents outside the snapshot must still be the user's own top-level tasks.
    parents = task_ids | set(
        Task.objects.filter(user=user, parent=None, pk__in=parent_ids - task_ids).values_list("pk", flat=True)
    )

    # A linked note may be gone or unshared since; such a link is dropped, not restored.
    notes = readable_note_ids(user, (getattr(entry.object, "note_id", None) for entry in deserialized))

    # Pictures shown under a comment that does not come back stay as plain attachments.
    comments = {
        entry.object.pk
        for entry in deserialized
        if isinstance(entry.object, TaskComment)
        and entry.object.task_id in root_ids
        and entry.object.author_id in people
    }

    kept = []
    for entry in deserialized:
        obj = entry.object
        model = type(obj)
        if model in ROOT_OWNER:
            if (model, obj.pk) not in roots:
                continue
        elif model is TicketLink:
            # A link has two ends; it comes back only when the other end still exists too.
            ends = {obj.from_task_id, obj.to_task_id}
            if not ends <= root_ids | set(Task.objects.filter(pk__in=ends).values_list("pk", flat=True)):
                continue
        elif model in CHILDREN:
            parent_field, person_fields = CHILDREN[model]
            # Every child model points at a different root model, so the id alone is unambiguous
            # within one snapshot (a snapshot holds a single kind).
            if getattr(obj, parent_field) not in root_ids:
                continue
            if any(getattr(obj, name) not in people for name in person_fields):
                continue
            if model is DocPageTicket and not DocPage.objects.filter(pk=obj.page_id).exists():
                continue
        else:
            continue

        if isinstance(obj, (Task, CalendarEvent)):
            obj.note_id = obj.note_id if obj.note_id in notes else None
        if isinstance(obj, Task):
            obj.task_list_id = obj.task_list_id if obj.task_list_id in lists else None
            obj.parent_id = obj.parent_id if obj.parent_id in parents else None
            obj.release_id = (
                obj.release_id
                if obj.task_list_id
                and Release.objects.filter(pk=obj.release_id, task_list_id=obj.task_list_id).exists()
                else None
            )
            obj.sprint_id = (
                obj.sprint_id
                if obj.task_list_id and Sprint.objects.filter(pk=obj.sprint_id, owner_id=user.pk).exists()
                else None
            )
            obj.component_id = (
                obj.component_id
                if obj.task_list_id
                and ProjectComponent.objects.filter(pk=obj.component_id, project_id=obj.task_list_id).exists()
                else None
            )
            obj.assignee_id = obj.assignee_id if obj.assignee_id in people and obj.parent_id is None else None
            entry.m2m_data = {"labels": [pk for pk in entry.m2m_data.get("labels", []) if pk in labels]}
        elif isinstance(obj, CalendarEvent):
            obj.subscription_id = None
        elif isinstance(obj, TaskTimeEntry):
            obj.ended_at = obj.ended_at or item.deleted_at
        elif isinstance(obj, TicketEvent):
            obj.actor_id = obj.actor_id if obj.actor_id in people else None
        elif isinstance(obj, TicketAttachment):
            obj.uploaded_by_id = obj.uploaded_by_id if obj.uploaded_by_id in people else None
            obj.comment_id = obj.comment_id if obj.comment_id in comments else None
        elif isinstance(obj, CalendarEventAttendee):
            obj.invited_by_id = obj.invited_by_id if obj.invited_by_id in people else None
        kept.append(entry)
    return kept


def restore_item(user, item_id):
    """Put a trashed item of the user back. Returns the item (now deleted), None when there is no
    such item, and raises RestoreError when its rows can't go back."""
    with transaction.atomic():
        item = TrashedItem.objects.select_for_update().filter(user=user, pk=item_id).first()
        if item is None or item.kind not in enabled_kinds():
            return None
        deserialized = list(serializers.deserialize("python", item.payload, ignorenonexistent=True))
        restored = _restorable(user, item, deserialized)
        try:
            with transaction.atomic():
                for entry in restored:
                    # force_insert: a raw save would otherwise overwrite a row that took the key.
                    entry.save(force_insert=True)
        except IntegrityError as error:
            raise RestoreError("Der Eintrag konnte nicht wiederhergestellt werden.") from error
        sync_event_reminders([entry.object for entry in restored if isinstance(entry.object, CalendarEvent)])
        item.delete()
    return item


def delete_item(user, item_id):
    return bool(TrashedItem.objects.filter(user=user, pk=item_id, kind__in=enabled_kinds()).delete()[0])


def empty_trash(user):
    return TrashedItem.objects.filter(user=user, kind__in=enabled_kinds()).delete()[0]


def purge_expired_trash(*, now=None):
    cutoff = (now or timezone.now()) - TRASH_RETENTION
    return TrashedItem.objects.filter(deleted_at__lte=cutoff).delete()[0]


def _plural(count, singular, plural):
    return f"{count} {singular if count == 1 else plural}"


def _detail(item):
    count = item.item_count
    if item.kind == TrashedItem.KIND_TASK and count > 1:
        return "Aufgabe", f"mit {_plural(count - 1, 'Unteraufgabe', 'Unteraufgaben')}"
    if item.kind == TrashedItem.KIND_EVENT and count > 1:
        return "Terminserie", f"mit {count} Terminen"
    if item.kind == TrashedItem.KIND_HABIT and count:
        return "Gewohnheit", f"mit {_plural(count, 'abgehaktem Tag', 'abgehakten Tagen')}"
    if item.kind == TrashedItem.KIND_VOCABULARY:
        return "Vokabelliste", f"mit {_plural(count, 'Karte', 'Karten')}"
    if item.kind == TrashedItem.KIND_BOOKMARK and count > 1:
        return "Lesezeichen", f"und {count - 1} weitere"
    if item.kind == TrashedItem.KIND_WISH_LIST:
        return "Wunschliste", f"mit {_plural(count, 'Artikel', 'Artikeln')}"
    if item.kind == TrashedItem.KIND_RETRO:
        return "Retro", f"mit {_plural(count, 'Karte', 'Karten')}"
    return item.get_kind_display(), ""


def trash_items(user):
    items = []
    for item in TrashedItem.objects.filter(user=user, kind__in=enabled_kinds()).defer("payload"):
        kind_label, detail = _detail(item)
        items.append(
            {
                "id": item.pk,
                "kind": item.kind,
                "kind_label": kind_label,
                "icon": KIND_ICONS[item.kind],
                "title": item.title,
                "detail": detail,
                "deleted_label": format_user_datetime(item.deleted_at, user),
                "expires_label": format_user_date(item.deleted_at + TRASH_RETENTION, user),
            }
        )
    return items
