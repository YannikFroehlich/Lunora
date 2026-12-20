import calendar
import re
from datetime import date, datetime, time, timedelta
from itertools import islice

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Case, Count, F, IntegerField, Max, Q, Value, When
from django.utils import timezone

from app.models import (
    PROJECT_KEY_PATTERN,
    TASK_COLOR_CHOICES,
    Sprint,
    Task,
    TaskComment,
    TaskLabel,
    TaskList,
    TaskShare,
    TaskTemplate,
    TaskTimeEntry,
    TicketEvent,
    TicketLink,
    UserNotification,
)
from app.services.image_uploads import validate_project_image_file
from app.services.note_content import document_plain_text
from app.services.notes import display_name, note_title, readable_note_ids
from app.services.user_preferences import (
    GERMAN_MONTH_NAMES,
    format_user_date,
    format_user_datetime,
    format_user_time,
    get_user_zoneinfo,
    localtime_for_user,
)

UPCOMING_WINDOW_DAYS = 7
MAX_TASK_TEMPLATES = 50
TASK_POSITION_STEP = 1000
# Time of day for a task that only gets a date: dropped onto a calendar day, or typed as "morgen".
DEFAULT_DUE_TIME = time(9)


def _add_months(value, months):
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return value.replace(year=year, month=month, day=day)


def _step_recurrence(due_at, rule, interval=1, weekdays=""):
    """The next due date of a recurring task, stepped in ``due_at``'s own (local) time zone so the
    time of day survives DST changes."""
    if rule == "DAILY":
        return due_at + timedelta(days=interval)
    if rule == "WEEKLY":
        days = sorted(int(day) for day in weekdays.split(",") if day)
        later = [day for day in days if day > due_at.weekday()]
        if later:
            return due_at + timedelta(days=later[0] - due_at.weekday())
        if days:
            # Past this week's last weekday: the first one of the week ``interval`` weeks on.
            return due_at + timedelta(days=7 * interval - due_at.weekday() + days[0])
        return due_at + timedelta(weeks=interval)
    if rule == "MONTHLY":
        return _add_months(due_at, interval)
    if rule == "YEARLY":
        return _add_months(due_at, 12 * interval)
    return due_at


def _shared_task_ids(user):
    return TaskShare.objects.filter(user=user).values("task_id")


def visible_tasks(user):
    """The user's own tasks plus top-level tasks assigned to or shared with them, with their subtasks.

    Shares are matched through a subquery rather than a join, so a task never shows up twice.
    """
    shared = _shared_task_ids(user)
    return Task.objects.filter(
        Q(user=user)
        | Q(assignee=user)
        | Q(parent__assignee=user)
        | Q(pk__in=shared)
        | Q(parent_id__in=shared)
    )


def task_participants(task):
    """Everyone who can see a task: owner, assignee, shares (plus parent's assignee and shares for subtasks)."""
    user_ids = {task.user_id, *task.shares.values_list("user_id", flat=True)}
    if task.assignee_id:
        user_ids.add(task.assignee_id)
    if task.parent_id:
        parent = task.parent
        user_ids.add(parent.user_id)
        if parent.assignee_id:
            user_ids.add(parent.assignee_id)
        user_ids.update(parent.shares.values_list("user_id", flat=True))
    return user_ids


def toggle_task(user, task_id, is_done, *, now=None):
    """Toggle a task done/open; completing a recurring task also spawns its next occurrence.

    The assignee and people the task is shared with may tick it off too; the next occurrence stays
    the owner's and keeps the assignee and shares.
    """
    return set_task_status(user, task_id, Task.STATUS_DONE if is_done else Task.STATUS_OPEN, now=now)


def set_task_resolution(user, task_id, resolution, *, now=None, via_assistant=False):
    """Mark a visible ticket done with a resolution (LUNORA-99): "Erledigt", "Duplikat", "Wird nicht
    gemacht" or "Nicht reproduzierbar". An open ticket is closed on the way."""
    if resolution not in dict(Task.RESOLUTION_CHOICES):
        return None
    task = visible_tasks(user).filter(pk=task_id).first()
    if not task:
        return None
    before = ticket_snapshot(task)
    if not task.is_done:
        _apply_task_status(task, Task.STATUS_DONE, now=now)
    stored = "" if resolution == Task.RESOLUTION_DONE else resolution
    if task.resolution != stored:
        task.resolution = stored
        task.save(update_fields=["resolution", "updated_at"])
    record_ticket_changes(task, before, user, via_assistant=via_assistant, fields=("status", "resolution"))
    return task


def set_task_status(user, task_id, status, *, now=None, via_assistant=False):
    """Move a visible task to one of Task.STATUS_CHOICES (the board's columns); the change goes
    into the ticket's history as the user's (or their assistant's)."""
    if status not in dict(Task.STATUS_CHOICES):
        return None
    task = visible_tasks(user).filter(pk=task_id).first()
    if not task:
        return None
    before = (
        {"status": dict(Task.STATUS_CHOICES)[task.stage]} if task.stage in dict(Task.STATUS_CHOICES) else {}
    )
    was_done = task.is_done
    _apply_task_status(task, status, now=now)
    # A duplicate closed without a resolution is closed as "Duplikat" (LUNORA-166).
    if (
        task.is_done
        and not was_done
        and not task.resolution
        and task.links_out.filter(kind=TicketLink.KIND_DUPLICATES).exists()
    ):
        before["resolution"] = ""
        task.resolution = Task.RESOLUTION_DUPLICATE
        task.save(update_fields=["resolution"])
    record_ticket_changes(task, before, user, via_assistant=via_assistant, fields=("status", "resolution"))
    return task


# What a ticket's history ("Verlauf") follows, with the names it shows.
TRACKED_FIELDS = {
    "title": "Titel",
    "status": "Status",
    "kind": "Typ",
    "priority": "Priorität",
    "story_points": "Story Points",
    "assignee": "Bearbeiter",
    "epic": "Epic",
    "component": "Komponente",
    "release": "Release",
    "sprint": "Sprint",
    "archive": "Archiv",
    "task_list": "Projekt",
    "start_date": "Start",
    "due_at": "Fällig",
    "description": "Beschreibung",
    "resolution": "Lösung",
}


def ticket_snapshot(task):
    """The tracked fields as text, to compare before and after a change (record_ticket_changes)."""
    return {
        "title": task.title,
        "status": dict(Task.STATUS_CHOICES).get(task.stage, task.stage),
        # Only a resolution someone picked; a plain "done" is the status line already.
        "resolution": dict(Task.RESOLUTION_CHOICES).get(task.resolution, "") if task.is_done else "",
        "kind": task.kind_label,
        "priority": task.get_priority_display() if task.priority not in ("", Task.PRIORITY_NONE) else "",
        "story_points": "" if task.story_points is None else str(task.story_points),
        "assignee": display_name(task.assignee) if task.assignee_id else "",
        "epic": f"{task.epic.key} {task.epic.title}".strip() if task.epic_id else "",
        "component": task.component.name if task.component_id else "",
        "release": task.release.name if task.release_id else "",
        "sprint": task.sprint.name if task.sprint_id else "Backlog",
        "archive": "Archiviert" if task.archived_at else "",
        "task_list": task.task_list.name if task.task_list_id else "",
        "start_date": format_user_date(task.start_date, task.user) if task.start_date else "",
        "due_at": format_user_datetime(task.due_at, task.user) if task.due_at else "",
        "description": task.description,
    }


def record_ticket_created(task, actor, *, via_assistant=False):
    TicketEvent.objects.create(task=task, actor=actor, via_assistant=via_assistant, field="created")


def record_ticket_changes(task, before, actor, *, via_assistant=False, fields=TRACKED_FIELDS):
    """One history line per tracked field that differs from ``before`` (a ticket_snapshot).

    A changed description is only noted, not copied: it can be 5000 characters long.
    """
    from app.services.ticket_watchers import notify_field_changes

    after = ticket_snapshot(task)
    changed = [field for field in fields if field in before and before[field] != after[field]]
    TicketEvent.objects.bulk_create(
        [
            TicketEvent(
                task=task,
                actor=actor,
                via_assistant=via_assistant,
                field=field,
                old_value="" if field == "description" else before[field][:200],
                new_value="" if field == "description" else after[field][:200],
            )
            for field in changed
        ]
    )
    notify_field_changes(task, actor, [(field, before[field], after[field]) for field in changed])


def _apply_task_status(task, status, *, now=None):
    was_done = task.is_done
    task.stage = status
    task.is_done = status == Task.STATUS_DONE
    task.is_in_progress = status in Task.WORKING_STAGES
    is_done = task.is_done and not was_done
    if is_done:
        task.completed_at = now or timezone.now()
    elif not task.is_done:
        task.completed_at = None
        task.archived_at = None
        task.resolution = ""
    task.save(
        update_fields=[
            "stage",
            "is_done",
            "is_in_progress",
            "completed_at",
            "archived_at",
            "resolution",
            "updated_at",
        ]
    )
    if is_done:
        # Finishing a task stops every timer still running on it.
        TaskTimeEntry.objects.filter(task=task, ended_at__isnull=True).update(ended_at=task.completed_at)

    # recurrence_count 1 means this was the last occurrence.
    if is_done and task.recurrence_rule != Task.RECURRENCE_NONE and task.recurrence_count != 1:
        current_time = now or timezone.now()
        zone = get_user_zoneinfo(task.user)
        base_due = (task.due_at or current_time).astimezone(zone)
        next_due = _step_recurrence(
            base_due, task.recurrence_rule, task.recurrence_interval, task.recurrence_weekdays
        )
        if task.recurrence_until and next_due.astimezone(zone).date() > task.recurrence_until:
            return task
        next_task = Task.objects.create(
            user=task.user,
            assignee=task.assignee,
            task_list=task.task_list,
            kind=task.kind,
            epic=task.epic,
            component=task.component,
            story_points=task.story_points,
            parent=task.parent,
            title=task.title,
            description=task.description,
            due_at=next_due,
            priority=task.priority,
            recurrence_rule=task.recurrence_rule,
            recurrence_interval=task.recurrence_interval,
            recurrence_weekdays=task.recurrence_weekdays,
            recurrence_until=task.recurrence_until,
            recurrence_count=task.recurrence_count - 1 if task.recurrence_count else None,
            note_id=task.note_id,
        )
        next_task.labels.set(task.labels.all())
        TaskShare.objects.bulk_create(
            [TaskShare(task=next_task, user_id=share.user_id) for share in task.shares.all()]
        )
    return task


@transaction.atomic
def update_task_shares(task, users):
    """Share a top-level task with exactly ``users``; returns the newly created share rows.

    People who lose access also lose the inbox row about the share, so sharing again notifies again.
    """
    wanted = {user.pk for user in users} - {task.user_id}
    existing = set(task.shares.values_list("user_id", flat=True))
    removed = existing - wanted
    if removed:
        task.shares.filter(user_id__in=removed).delete()
        UserNotification.objects.filter(
            source_key__in=[f"task-share:{task.pk}:{user_id}" for user_id in removed]
        ).delete()
    return TaskShare.objects.bulk_create(
        [TaskShare(task=task, user_id=user_id) for user_id in sorted(wanted - existing)]
    )


def leave_task_share(user, task_id):
    """Someone a task was shared with removes it from their own tasks; returns the task or None."""
    share = TaskShare.objects.filter(user=user, task_id=task_id).select_related("task__user").first()
    if share is None:
        return None
    share.delete()
    UserNotification.objects.filter(source_key=f"task-share:{task_id}:{user.pk}").delete()
    return share.task


def _clean_comment_body(body):
    clean_body = (body or "").strip()
    if not clean_body:
        raise ValidationError("Der Kommentar darf nicht leer sein.")
    if len(clean_body) > 2000:
        raise ValidationError("Der Kommentar ist zu lang (höchstens 2000 Zeichen).")
    return clean_body


def _own_task_comments(user):
    """Comments the user wrote on tasks they still own, are assigned to or share."""
    shared = _shared_task_ids(user)
    return TaskComment.objects.filter(author=user).filter(
        Q(task__user=user)
        | Q(task__assignee=user)
        | Q(task_id__in=shared)
        | Q(task__parent__assignee=user)
        | Q(task__parent_id__in=shared)
    )


def add_task_comment(user, task_id, body, *, via_assistant=False):
    """Comment on any visible ticket (including subtasks), or an assigned or shared task; None otherwise."""
    clean_body = _clean_comment_body(body)
    task = (
        visible_tasks(user)
        .filter(
            Q(assignee__isnull=False)
            | Q(shares__isnull=False)
            | Q(number__isnull=False)
            | Q(parent__assignee__isnull=False)
            | Q(parent__shares__isnull=False),
            pk=task_id,
        )
        .select_related("user", "parent")
        .first()
    )
    if task is None:
        return None
    from app.services.ticket_watchers import auto_watch

    auto_watch(task, [user.pk])
    return TaskComment.objects.create(task=task, author=user, body=clean_body, via_assistant=via_assistant)


def edit_task_comment(user, comment_id, body):
    """Change one of the user's own comments; the other side's unread notification follows along."""
    clean_body = _clean_comment_body(body)
    comment = _own_task_comments(user).filter(pk=comment_id).first()
    if comment is None:
        return None
    if comment.body != clean_body:
        comment.body = clean_body
        comment.edited_at = timezone.now()
        comment.save(update_fields=["body", "edited_at"])
        UserNotification.objects.filter(source_key=f"task-comment:{comment.pk}", read_at__isnull=True).update(
            body=clean_body[:300]
        )
    return comment


def delete_task_comment(user, comment_id):
    """Delete one of the user's own comments together with its notification; returns its task id."""
    comment = _own_task_comments(user).filter(pk=comment_id).first()
    if comment is None:
        return None
    UserNotification.objects.filter(
        source_key__in=[f"task-comment:{comment.pk}", f"task-mention:comment:{comment.pk}"]
    ).delete()
    comment.delete()
    return comment.task_id


def return_task(user, task_id):
    """The assignee declines or hands back an assigned task; it becomes the owner's alone again."""
    task = Task.objects.filter(assignee=user, pk=task_id).exclude(user=user).select_related("user").first()
    if task is None:
        return None
    task.assignee = None
    task.save(update_fields=["assignee", "updated_at"])
    # Assigning the same person again later should notify them again.
    UserNotification.objects.filter(source_key=f"task-assignment:{task.pk}:{user.pk}").delete()
    return task


def save_task_template(user, task_id):
    """Save an own top-level task with its subtasks (as a checklist) as a reusable template."""
    task = Task.objects.filter(user=user, pk=task_id, parent__isnull=True).first()
    if task is None:
        return None
    if TaskTemplate.objects.filter(owner=user).count() >= MAX_TASK_TEMPLATES:
        raise ValidationError(f"Du kannst höchstens {MAX_TASK_TEMPLATES} Vorlagen speichern.")
    template = TaskTemplate.objects.create(
        owner=user,
        title=task.title,
        priority=task.priority or Task.PRIORITY_NONE,
        task_list=task.task_list,
        subtask_titles=list(task.subtasks.order_by("created_at", "id").values_list("title", flat=True)),
    )
    template.labels.set(task.labels.all())
    return template


@transaction.atomic
def create_task_from_template(user, template_id, *, due_at=None, task_list_id=None):
    """Create a fresh open task (and its checklist of subtasks) from one of the user's templates."""
    template = TaskTemplate.objects.filter(owner=user, pk=template_id).first()
    if template is None:
        return None
    target_list = template.task_list
    if target_list is None and str(task_list_id or "").isdigit():
        target_list = TaskList.objects.filter(owner=user, pk=int(task_list_id)).first()
    task = Task.objects.create(
        user=user,
        title=template.title,
        priority=template.priority,
        task_list=target_list,
        due_at=due_at,
    )
    task.labels.set(template.labels.all())
    record_ticket_created(task, user)
    # One at a time, so each subtask gets its own created_at and the checklist keeps its order.
    for title in template.subtask_titles:
        subtask = Task.objects.create(user=user, parent=task, title=title)
        record_ticket_created(subtask, user)
    return task


@transaction.atomic
def duplicate_ticket(user, task_id, *, include_subtasks=True):
    """Clone an own ticket (title, description, priority, story points, kind, labels, component, dates
    and optionally subtasks) as a fresh open ticket."""
    original = (
        Task.objects.filter(user=user, pk=task_id if str(task_id or "").isdigit() else 0)
        .select_related("task_list", "epic", "component", "sprint", "release", "parent")
        .prefetch_related("labels", "subtasks")
        .first()
    )
    if original is None:
        return None
    suffix = " (Kopie)"
    title = f"{original.title[: 180 - len(suffix)].rstrip()}{suffix}"
    epic = original.epic if original.epic and original.epic.task_list_id == original.task_list_id else None
    sprint = (
        original.sprint
        if original.sprint
        and original.sprint.state in (Sprint.STATE_PLANNED, Sprint.STATE_ACTIVE)
        and original.parent_id is None
        and original.kind != Task.KIND_EPIC
        else None
    )
    release = (
        original.release
        if original.release
        and original.release.task_list_id == original.task_list_id
        and original.parent_id is None
        else None
    )
    clone = Task.objects.create(
        user=user,
        title=title,
        description=original.description,
        priority=original.priority,
        story_points=original.story_points,
        kind=original.kind,
        task_list=original.task_list,
        epic=epic,
        component=original.component
        if original.component and original.component.project_id == original.task_list_id
        else None,
        parent=original.parent,
        start_date=original.start_date,
        due_at=original.due_at,
        sprint=sprint,
        release=release,
        stage=Task.STATUS_OPEN,
    )
    clone.labels.set(original.labels.all())
    record_ticket_created(clone, user)
    if clone.number and original.number:
        TicketLink.objects.create(from_task=clone, to_task=original, kind=TicketLink.KIND_CLONES)
    if include_subtasks and original.parent_id is None:
        for sub in original.subtasks.order_by("created_at", "id"):
            sub_clone = Task.objects.create(
                user=user,
                parent=clone,
                task_list=clone.task_list,
                title=sub.title,
                description=sub.description,
                priority=sub.priority,
                stage=Task.STATUS_OPEN,
            )
            record_ticket_created(sub_clone, user)
    return clone


def delete_task_template(user, template_id):
    deleted, _details = TaskTemplate.objects.filter(owner=user, pk=template_id).delete()
    return bool(deleted)


def rearm_task_reminders(task, previous_due_at, *, now=None):
    """Let a task that was moved to a later due date remind again, at the new time.

    Clears the delivered-at columns and drops the inbox row of the old due date, so e-mail,
    desktop, Web Push and the inbox all notify once more when the new date arrives. Call it before
    saving the task with its new due_at.
    """
    current_time = now or timezone.now()
    if task.due_at == previous_due_at or task.due_at is None or task.due_at <= current_time:
        return
    task.email_notified_at = None
    task.desktop_notified_at = None
    if task.pk:
        # Owner or assignee may hold the row, depending on who was responsible back then.
        UserNotification.objects.filter(source_key=f"task:{task.pk}").delete()


def reschedule_task(user, task_id, *, due_date, due_time=None, now=None):
    """Move an open task to another day (e.g. dropped onto a calendar day), keeping its time of day
    unless a new time is given; a task without a due date gets DEFAULT_DUE_TIME."""
    task = Task.objects.filter(user=user, pk=task_id, is_done=False).first()
    if task is None:
        return None
    if due_time is None:
        due_time = localtime_for_user(task.due_at, user).time() if task.due_at else DEFAULT_DUE_TIME
    previous_due_at = task.due_at
    task.due_at = datetime.combine(due_date, due_time.replace(tzinfo=None), tzinfo=get_user_zoneinfo(user))
    rearm_task_reminders(task, previous_due_at, now=now)
    task.save(update_fields=["due_at", "email_notified_at", "desktop_notified_at", "updated_at"])
    return task


def _reindex_tasks(tasks):
    for index, task in enumerate(tasks, start=1):
        task.position = index * TASK_POSITION_STEP
    Task.objects.bulk_update(tasks, ["position"])


@transaction.atomic
def move_task(user, *, task_id, target_id, placement):
    """Reorder a task relative to a sibling. Only tasks at the same level (both
    top-level, or both subtasks of the same parent) can be reordered against
    each other — dragging across levels would silently change the hierarchy.
    """
    if placement not in {"before", "after"}:
        raise ValidationError("Das Verschiebeziel ist ungültig.")
    task = Task.objects.select_for_update().get(user=user, pk=task_id)
    target = Task.objects.select_for_update().get(user=user, pk=target_id)
    if task.parent_id != target.parent_id:
        raise ValidationError("Tickets können nur innerhalb derselben Ebene sortiert werden.")

    siblings = list(
        Task.objects.filter(user=user, parent_id=task.parent_id)
        .exclude(pk=task.id)
        .select_for_update()
        .order_by("position", "id")
    )
    target_index = next(index for index, sibling in enumerate(siblings) if sibling.id == target.id)
    insertion_index = target_index if placement == "before" else target_index + 1
    siblings.insert(insertion_index, task)
    _reindex_tasks(siblings)


def _reindex_task_lists(task_lists):
    for index, task_list in enumerate(task_lists, start=1):
        task_list.position = index * TASK_POSITION_STEP
    TaskList.objects.bulk_update(task_lists, ["position"])


@transaction.atomic
def move_task_list(user, *, task_list_id, target_id, placement):
    if placement not in {"before", "after"}:
        raise ValidationError("Das Verschiebeziel ist ungültig.")
    task_list = TaskList.objects.select_for_update().get(owner=user, pk=task_list_id)
    target = TaskList.objects.select_for_update().get(owner=user, pk=target_id)

    siblings = list(
        TaskList.objects.filter(owner=user)
        .exclude(pk=task_list.id)
        .select_for_update()
        .order_by("position", "id")
    )
    target_index = next(index for index, sibling in enumerate(siblings) if sibling.id == target.id)
    insertion_index = target_index if placement == "before" else target_index + 1
    siblings.insert(insertion_index, task_list)
    _reindex_task_lists(siblings)


def create_task_list(user, *, name, repository, color=None, key="", image=None):
    """A new project with its GitHub repository (``owner/name``, required since LUNORA-152); without
    a key one is made from the name (suggest_project_key)."""
    from app.services.github_integration import clean_repository_name, save_repository

    if image:
        validate_project_image_file(image)
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValidationError("Der Projektname darf nicht leer sein.")
    if TaskList.objects.filter(owner=user, name__iexact=clean_name).exists():
        raise ValidationError("Es gibt bereits ein Projekt mit diesem Namen.")
    clean_key = (key or "").strip().upper()
    if clean_key:
        if not PROJECT_KEY_PATTERN.match(clean_key):
            raise ValidationError(
                "Der Schlüssel braucht 2 bis 10 Großbuchstaben oder Ziffern und beginnt mit einem Buchstaben."
            )
        if TaskList.objects.filter(key=clean_key).exists():
            raise ValidationError(f"Den Schlüssel {clean_key} gibt es schon.")
    clean_repository = clean_repository_name(repository)
    next_position = (TaskList.objects.filter(owner=user).aggregate(Max("position"))["position__max"] or 0) + 1
    with transaction.atomic():
        project = TaskList.objects.create(
            owner=user,
            name=clean_name,
            key=clean_key,
            color=color or "blue",
            position=next_position,
            image=image or "",
        )
        save_repository(user, project.pk, full_name=clean_repository)
    return project


def rename_task_list(user, task_list_id, *, name, color=None, image=None, remove_image=False):
    """Rename a project and, when given, change its color or replace/remove its image."""
    task_list = TaskList.objects.get(owner=user, pk=task_list_id)
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValidationError("Der Projektname darf nicht leer sein.")
    if TaskList.objects.filter(owner=user, name__iexact=clean_name).exclude(pk=task_list.pk).exists():
        raise ValidationError("Es gibt bereits ein Projekt mit diesem Namen.")
    if color and color not in dict(TASK_COLOR_CHOICES):
        raise ValidationError("Unbekannte Farbe.")
    if image:
        validate_project_image_file(image)
    old_image = task_list.image.name if task_list.image else ""
    task_list.name = clean_name
    task_list.color = color or task_list.color
    if image:
        task_list.image = image
    elif remove_image:
        task_list.image = ""
    task_list.save()
    if old_image and old_image != task_list.image.name:
        _delete_file_on_commit(task_list.image.storage, old_image)
    return task_list


def _delete_file_on_commit(storage, name):
    transaction.on_commit(lambda: storage.delete(name))


def delete_task_list(user, task_list_id):
    task_list = TaskList.objects.get(owner=user, pk=task_list_id)
    image = task_list.image.name if task_list.image else ""
    task_list.delete()
    if image:
        _delete_file_on_commit(task_list.image.storage, image)


def create_task_label(user, *, name, color=None):
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValidationError("Der Labelname darf nicht leer sein.")
    if len(clean_name) > 40:
        raise ValidationError("Der Labelname ist zu lang.")
    if TaskLabel.objects.filter(owner=user, name__iexact=clean_name).exists():
        raise ValidationError("Es gibt bereits ein Label mit diesem Namen.")
    return TaskLabel.objects.create(owner=user, name=clean_name, color=color or "blue")


def delete_task_label(user, task_label_id):
    label = TaskLabel.objects.get(owner=user, pk=task_label_id)
    label.delete()


def _task_due_detail(task, now, user):
    if not task.due_at:
        return "Ohne Fälligkeitsdatum"

    due_at = localtime_for_user(task.due_at, user)
    if due_at.date() == now.date():
        return f"Heute {format_user_time(due_at, user)}"
    if due_at.date() == now.date() + timedelta(days=1):
        return f"Morgen {format_user_time(due_at, user)}"
    return format_user_datetime(due_at, user)


def _task_status_label(task, now, user):
    if task.is_done:
        return "Erledigt"
    if not task.due_at:
        return "Offen"

    due_at = localtime_for_user(task.due_at, user)
    if due_at < now:
        return "Überfällig"

    days_until_due = (due_at.date() - now.date()).days
    if days_until_due == 0:
        return "Heute"
    if days_until_due == 1:
        return "Morgen"
    if days_until_due <= 14:
        return f"In {days_until_due} Tagen"
    return "Geplant"


def _task_status_tone(task, now, user):
    if task.is_done:
        return "done"
    if not task.due_at:
        return "neutral"

    due_at = localtime_for_user(task.due_at, user)
    if due_at < now:
        return "danger"
    if due_at.date() == now.date():
        return "today"
    return "upcoming"


def _task_due_label(task, now, user):
    if task.is_done:
        return "Erledigt"
    if not task.due_at:
        return "Ohne Fälligkeitsdatum"

    due_at = localtime_for_user(task.due_at, user)
    today = now.date()
    if due_at < now:
        return f"Überfällig seit {format_user_datetime(due_at, user)}"
    if due_at.date() == today:
        return f"Heute {format_user_time(due_at, user)}"
    if due_at.date() == today + timedelta(days=1):
        return f"Morgen {format_user_time(due_at, user)}"
    return format_user_datetime(due_at, user)


def _task_due_state(task, now, user):
    if task.is_done:
        return "is-done"
    if not task.due_at:
        return ""
    due_at = localtime_for_user(task.due_at, user)
    if due_at < now:
        return "is-overdue"
    if due_at.date() == now.date():
        return "is-due-today"
    return ""


def _task_view_bucket(task, now, user):
    """'today' covers due-today and overdue-and-open; 'upcoming' covers the next 7 days."""
    if task.is_done or not task.due_at:
        return ""
    due_date = localtime_for_user(task.due_at, user).date()
    if due_date <= now.date():
        return "today"
    if due_date <= now.date() + timedelta(days=UPCOMING_WINDOW_DAYS):
        return "upcoming"
    return ""


def dashboard_open_tasks(user, now, limit=5):
    """Open tasks for the dashboard: tickets someone is working on first, then by due date."""
    tasks = (
        visible_tasks(user)
        .filter(is_done=False)
        .select_related("task_list")
        .annotate(
            working=Case(
                When(is_in_progress=True, then=Value(0)), default=Value(1), output_field=IntegerField()
            )
        )
        .order_by("working", F("due_at").asc(nulls_last=True), "-created_at")[:limit]
    )
    return [
        {
            "id": task.id,
            "task": task,
            "status_name": dict(Task.STATUS_CHOICES)[task.status] if task.is_in_progress else "",
            "title": task.title,
            "due_label": _task_due_label(task, now, user),
            "due_state": _task_due_state(task, now, user),
            "priority": task.priority,
        }
        for task in tasks
    ]


def dashboard_today_tasks(user, now, limit=5):
    """Open tasks due today or overdue, for the calendar sidebar."""
    candidates = (
        visible_tasks(user)
        .filter(is_done=False, due_at__isnull=False)
        .order_by(F("due_at").asc(nulls_last=True))
    )
    today_tasks = [task for task in candidates if _task_view_bucket(task, now, user) == "today"][:limit]
    return [
        {
            "id": task.id,
            "title": task.title,
            "due_label": _task_due_label(task, now, user),
            "due_state": _task_due_state(task, now, user),
            "priority": task.priority,
        }
        for task in today_tasks
    ]


def get_tasks_context(user, *, now=None, sort=None):
    now = now or localtime_for_user(profile_or_user=user)

    order_by = (
        ("is_done", "position", "id")
        if sort == "manual"
        else ("is_done", F("due_at").asc(nulls_last=True), "-created_at")
    )
    all_tasks = list(
        visible_tasks(user)
        .select_related("task_list", "user__profile", "assignee__profile", "parent", "note")
        .prefetch_related("labels", "comments__author__profile", "shares__user__profile", "parent__shares")
        .order_by(*order_by)
    )

    readable_notes = readable_note_ids(user, (task.note_id for task in all_tasks))
    top_level_ids = {task.id for task in all_tasks if task.parent_id is None}
    subtasks_by_parent = {}
    top_level_tasks = []
    for task in all_tasks:
        if task.parent_id and task.parent_id in top_level_ids:
            subtasks_by_parent.setdefault(task.parent_id, []).append(task)
        else:
            top_level_tasks.append(task)

    counts = {
        "all": 0,
        "open": 0,
        "done": 0,
        "overdue": 0,
        "today": 0,
        "upcoming": 0,
        "assigned": 0,
        "shared": 0,
        "in_progress": 0,
    }
    task_items = []
    # (done, total) per epic, over all its tickets (also ones shared away from this user).
    epic_progress = {
        row["epic_id"]: (row["done"], row["total"])
        for row in Task.objects.filter(
            epic__in=[task for task in top_level_tasks if task.kind == Task.KIND_EPIC]
        )
        .values("epic_id")
        .annotate(total=Count("id"), done=Count("id", filter=Q(is_done=True)))
    }

    def build_item(task, *, is_subtask, filter_view=None, filter_task_list_id=None):
        due_state = _task_due_state(task, now, user)
        # Assigned tasks (and their subtasks) belong to someone else: the assignee only ticks them
        # off, and the owner's lists and labels mean nothing to them.
        is_own = task.user_id == user.pk
        state = "done" if task.is_done else "overdue" if due_state == "is-overdue" else "open"
        counts["all"] += 1
        counts[state] += 1
        if state == "overdue":
            counts["open"] += 1
        view_bucket = _task_view_bucket(task, now, user)
        if view_bucket:
            counts[view_bucket] += 1
        if task.is_in_progress and not task.is_done:
            counts["in_progress"] += 1
        shares = list(task.shares.all())
        shared_with_me = any(share.user_id == user.pk for share in shares) or (
            task.parent is not None and any(share.user_id == user.pk for share in task.parent.shares.all())
        )

        return {
            "task": task,
            "title": task.title,
            "is_done": task.is_done,
            "status": task.status,
            "status_name": dict(Task.STATUS_CHOICES)[task.status],
            "due_label": _task_due_detail(task, now, user),
            "due_state": due_state,
            "state": state,
            "status_label": _task_status_label(task, now, user),
            "status_tone": _task_status_tone(task, now, user),
            "due_sort": task.due_at.isoformat() if task.due_at else "",
            "created_sort": task.created_at.isoformat(),
            "priority": task.priority,
            "task_list_id": task.task_list_id if is_own else None,
            "task_list_name": task.task_list.name if is_own and task.task_list else "",
            "task_list_color": task.task_list.color if is_own and task.task_list else "",
            "labels": [
                {"id": label.id, "name": label.name, "color": label.color} for label in task.labels.all()
            ]
            if is_own
            else [],
            "is_own": is_own,
            "assignee_id": task.assignee_id,
            "assignee_name": display_name(task.assignee) if task.assignee else "",
            "owner_name": "" if is_own else display_name(task.user),
            "assigned_to_me": task.assignee_id == user.pk
            or (task.parent is not None and task.parent.assignee_id == user.pk),
            "shared_with_me": shared_with_me,
            "shared_names": [display_name(share.user) for share in shares],
            "share_ids": ",".join(str(share.user_id) for share in shares),
            # Only a note the viewer may open is named.
            "note_id": task.note_id if task.note_id in readable_notes else None,
            "note_title": note_title(task.note) if task.note_id in readable_notes else "",
            # Only assigned or shared top-level tasks carry a conversation between the people involved.
            "comments": [
                {
                    "id": comment.pk,
                    "author_name": display_name(comment.author),
                    "is_own": comment.author_id == user.pk,
                    "time_label": format_user_datetime(comment.created_at, user),
                    "is_edited": comment.edited_at is not None,
                    "body": comment.body,
                }
                for comment in task.comments.all()
            ]
            if (task.assignee_id or shares) and not is_subtask
            else None,
            "is_subtask": is_subtask,
            "parent_id": task.parent_id,
            "view": view_bucket,
            # A subtask row filters (by sidebar view/list) as part of its parent, so it
            # never appears orphaned when its parent is filtered out; its own badge/status
            # above still reflects its own due date.
            "filter_view": view_bucket if filter_view is None else filter_view,
            "filter_task_list_id": (task.task_list_id if is_own else None)
            if filter_task_list_id is None
            else filter_task_list_id,
        }

    for task in top_level_tasks:
        children = subtasks_by_parent.get(task.id, [])
        item = build_item(task, is_subtask=False)
        item["subtasks"] = [
            build_item(
                child, is_subtask=True, filter_view=item["view"], filter_task_list_id=item["task_list_id"]
            )
            for child in children
        ]
        if task.kind == Task.KIND_EPIC:
            item["epic_done"], item["epic_total"] = epic_progress.get(task.pk, (0, 0))
        item["subtask_count"] = len(children)
        item["open_subtask_count"] = sum(1 for child in children if not child.is_done)
        if item["assigned_to_me"] and not task.is_done:
            counts["assigned"] += 1
        if item["shared_with_me"] and not task.is_done:
            counts["shared"] += 1
        task_items.append(item)

    task_lists = [
        {
            "id": task_list.id,
            "name": task_list.name,
            "key": task_list.key,
            "color": task_list.color,
            "open_count": sum(
                1 for item in task_items if item["task_list_id"] == task_list.id and not item["is_done"]
            ),
        }
        for task_list in TaskList.objects.filter(owner=user)
    ]
    inbox_open_count = sum(1 for item in task_items if item["task_list_id"] is None and not item["is_done"])

    return {
        "active_page": "tasks",
        "tasks": task_items,
        "task_status_choices": Task.STATUS_CHOICES,
        "task_counts": counts,
        "task_lists": task_lists,
        "inbox_open_count": inbox_open_count,
        "task_labels": list(TaskLabel.objects.filter(owner=user)),
        "task_templates": [
            {"id": template.pk, "title": template.title, "subtask_count": len(template.subtask_titles)}
            for template in TaskTemplate.objects.filter(owner=user)
        ],
    }


MAX_CHECKLIST_TASKS = 50


def _open_checklist_items(node):
    """(text, dueDate) of every unchecked checklist item in a note document, in document order; an
    item's text is its own paragraphs only, without nested items."""
    if not isinstance(node, dict):
        return
    if node.get("type") == "taskItem":
        attrs = node.get("attrs") or {}
        if attrs.get("checked") is not True:
            paragraphs = [child for child in node.get("content") or [] if isinstance(child, dict)]
            paragraphs = [child for child in paragraphs if child.get("type") == "paragraph"]
            text = " ".join(document_plain_text({"type": "doc", "content": paragraphs}).split())
            yield text, attrs.get("dueDate")
    for child in node.get("content") or []:
        yield from _open_checklist_items(child)


def create_tasks_from_checklist(user, note):
    """The open checklist items of `note` become the user's own Inbox tasks linked to it, a due date
    at DEFAULT_DUE_TIME in the user's zone. Items matching an open task's title are skipped, so
    running it twice adds nothing. Returns (created, skipped)."""
    open_titles = set(Task.objects.filter(user=user, is_done=False).values_list("title", flat=True))
    zone = localtime_for_user(profile_or_user=user).tzinfo
    created = skipped = 0
    for text, due in islice(_open_checklist_items(note.document), MAX_CHECKLIST_TASKS):
        title = text[:180]
        if not title or title in open_titles:
            skipped += 1
            continue
        try:
            due_at = datetime.combine(date.fromisoformat(due), DEFAULT_DUE_TIME, tzinfo=zone) if due else None
        except (TypeError, ValueError):
            due_at = None
        Task.objects.create(user=user, title=title, due_at=due_at, note=note)
        open_titles.add(title)
        created += 1
    return created, skipped


TICKET_KEY_PATTERN = re.compile(r"^([A-Za-z][A-Za-z0-9]{1,9})-(\d{1,9})$")


def find_ticket(user, key):
    """The ticket ``LUNORA-12`` (any case) if the user can see it, else None."""
    match = TICKET_KEY_PATTERN.match((key or "").strip())
    if not match:
        return None
    return (
        visible_tasks(user)
        .filter(task_list__key=match.group(1).upper(), number=int(match.group(2)))
        .select_related(
            "task_list", "epic__task_list", "parent__task_list", "user__profile", "assignee__profile"
        )
        .first()
    )


def _ticket_row(task):
    return {
        "task": task,
        "key": task.key,
        "title": task.title,
        "kind_label": task.kind_label,
        "status": task.status,
        "status_name": dict(Task.STATUS_CHOICES)[task.status],
        "is_done": task.is_done,
    }


def ticket_context(user, task):
    """What the ticket page shows: details, subtasks, an epic's items and the conversation."""
    zone_now = localtime_for_user(profile_or_user=user)
    subtasks = task.subtasks.select_related("task_list", "assignee__profile").order_by("created_at", "id")
    epic_items = (
        task.epic_items.select_related("task_list").order_by("is_done", "number")
        if task.kind == Task.KIND_EPIC
        else Task.objects.none()
    )
    epic_items = list(epic_items)
    return {
        "active_page": "tasks",
        "ticket": task,
        "project": task.task_list,
        "status_name": dict(Task.STATUS_CHOICES)[task.status],
        "status_choices": Task.STATUS_CHOICES,
        "can_edit": task.user_id == user.pk,
        "due_label": _task_due_detail(task, zone_now, user),
        "owner_name": display_name(task.user),
        "assignee_name": display_name(task.assignee) if task.assignee else "",
        "subtasks": [_ticket_row(subtask) for subtask in subtasks],
        "epic_items": [_ticket_row(item) for item in epic_items],
        "epic_done": sum(1 for item in epic_items if item.is_done),
        "comments": [
            {
                "id": comment.pk,
                "author_name": display_name(comment.author),
                "time_label": format_user_datetime(comment.created_at, user),
                "body": comment.body,
                "via_assistant": comment.via_assistant,
            }
            for comment in task.comments.select_related("author__profile")
        ],
        "created_label": format_user_datetime(task.created_at, user),
        "updated_label": format_user_datetime(task.updated_at, user),
    }


def find_project(user, key):
    """The project with this key (any case) if the user owns it or sees one of its tickets."""
    return (
        TaskList.objects.filter(key=(key or "").strip().upper())
        .filter(Q(owner=user) | Q(pk__in=visible_tasks(user).values("task_list_id")))
        .first()
    )


def _project_tickets(user, project):
    return visible_tasks(user).filter(task_list=project, number__isnull=False).select_related("task_list")


OVERVIEW_DAYS = 14


def project_overview(user, project):
    """The project summary page: status split, created vs. done per day, epics with progress, recent."""
    now = timezone.now()
    today = localtime_for_user(now, user).date()
    tickets = list(_project_tickets(user, project))
    names = dict(Task.STATUS_CHOICES)
    total = len(tickets)
    by_status = dict.fromkeys(names, 0)
    for ticket in tickets:
        by_status[ticket.status] += 1

    # The donut is a conic-gradient: each status gets a slice from where the previous one ended.
    slices, start = [], 0.0
    for value, count in by_status.items():
        share = count * 100 / total if total else 0
        slices.append(
            {
                "status": value,
                "name": names[value],
                "count": count,
                "percent": round(share),
                "from": round(start, 2),
                "to": round(start + share, 2),
            }
        )
        start += share
    gradient = ", ".join(
        f"var(--status-{row['status']}) {row['from']}% {row['to']}%" for row in slices if row["count"]
    )

    days = [today - timedelta(days=offset) for offset in range(OVERVIEW_DAYS - 1, -1, -1)]
    created = dict.fromkeys(days, 0)
    resolved = dict.fromkeys(days, 0)
    for ticket in tickets:
        created_day = localtime_for_user(ticket.created_at, user).date()
        if created_day in created:
            created[created_day] += 1
        if ticket.completed_at:
            done_day = localtime_for_user(ticket.completed_at, user).date()
            if done_day in resolved:
                resolved[done_day] += 1
    peak = max([*created.values(), *resolved.values(), 1])
    activity = [
        {
            "day": day,
            "created": created[day],
            "resolved": resolved[day],
            "created_height": round(created[day] * 100 / peak),
            "resolved_height": round(resolved[day] * 100 / peak),
        }
        for day in days
    ]

    epic_children = {}
    for ticket in tickets:
        if ticket.epic_id:
            epic_children.setdefault(ticket.epic_id, []).append(ticket)
    epics = []
    for epic in sorted((t for t in tickets if t.kind == Task.KIND_EPIC), key=lambda t: t.number):
        children = epic_children.get(epic.pk, [])
        done = sum(1 for child in children if child.is_done)
        epics.append(
            {
                **_ticket_row(epic),
                "done": done,
                "total": len(children),
                "percent": round(done * 100 / len(children)) if children else 0,
                "due_label": format_user_date(epic.due_at, user) if epic.due_at else "",
            }
        )

    open_tickets = [ticket for ticket in tickets if not ticket.is_done]
    return {
        "total": total,
        "done": by_status[Task.STATUS_DONE],
        "done_percent": round(by_status[Task.STATUS_DONE] * 100 / total) if total else 0,
        "working": sum(by_status[value] for value in Task.WORKING_STAGES),
        "open": by_status[Task.STATUS_OPEN],
        "overdue": sum(1 for ticket in open_tickets if ticket.due_at and ticket.due_at < now),
        "due_soon": sum(
            1 for ticket in open_tickets if ticket.due_at and now <= ticket.due_at < now + timedelta(days=7)
        ),
        "status_slices": slices,
        "status_gradient": gradient,
        "activity": activity,
        "activity_created": sum(created.values()),
        "activity_resolved": sum(resolved.values()),
        "epics": epics,
        "recent": [
            {**_ticket_row(ticket), "updated_label": format_user_datetime(ticket.updated_at, user)}
            for ticket in sorted(tickets, key=lambda t: t.updated_at, reverse=True)[:8]
        ],
    }


TIMELINE_MONTHS = 3


def _ticket_span(ticket, user):
    """(start, end) dates of a ticket's bar, or None: its start date (else its creation day) to its due day."""
    due = localtime_for_user(ticket.due_at, user).date() if ticket.due_at else None
    start = ticket.start_date or (localtime_for_user(ticket.created_at, user).date() if due else None)
    if start is None:
        return None
    end = max(due or start, start)
    return start, end


TIMELINE_SCALES = {"weeks": "Wochen", "months": "Monate", "quarters": "Quartale"}


def _timeline_window(scale, start, today):
    """(first day, exclusive end, columns, step back, step forward) of the timeline's window.

    weeks: 6 weeks from a Monday, one column per calendar week; months: TIMELINE_MONTHS months;
    quarters: 4 quarters. Without a start, weeks and months open one step before today's,
    quarters at today's quarter."""
    if scale == "weeks":
        base = start or today - timedelta(days=7)
        monday = base - timedelta(days=base.weekday())
        columns = []
        for index in range(6):
            day = monday + timedelta(weeks=index)
            columns.append(
                {"start": day, "end": day + timedelta(weeks=1), "label": f"KW {day.isocalendar()[1]}"}
            )
        return monday, columns[-1]["end"], columns, monday - timedelta(weeks=1), monday + timedelta(weeks=1)
    if scale == "quarters":
        base = start or today
        first = base.replace(day=1, month=(base.month - 1) // 3 * 3 + 1)
        columns = []
        for index in range(4):
            day = _add_months(first, index * 3)
            label = f"Q{(day.month - 1) // 3 + 1} {day.year}"
            columns.append({"start": day, "end": _add_months(day, 3), "label": label})
        return first, columns[-1]["end"], columns, _add_months(first, -3), _add_months(first, 3)
    first = (start or _add_months(today.replace(day=1), -1)).replace(day=1)
    columns = []
    for index in range(TIMELINE_MONTHS):
        day = _add_months(first, index)
        label = f"{GERMAN_MONTH_NAMES[day.month - 1]} {day.year}"
        columns.append({"start": day, "end": _add_months(day, 1), "label": label})
    return first, columns[-1]["end"], columns, _add_months(first, -1), _add_months(first, 1)


def project_timeline(user, projects, start=None, scale="months", *, ticket_qs=None, markers=None):
    """Jira's timeline over ``projects``: epics with their tickets as rows, each with a bar over the window.

    Epics without dates of their own span their tickets (shown as rolled up). scale is one of
    TIMELINE_SCALES; start ("2026-11" or "2026-11-30") picks where the window opens."""
    today = localtime_for_user(profile_or_user=user).date()
    scale = scale if scale in TIMELINE_SCALES else "months"
    parsed = None
    for pattern in ("%Y-%m-%d", "%Y-%m"):
        try:
            parsed = datetime.strptime(start or "", pattern).date()
            break
        except ValueError:
            continue
    first, window_end, columns, previous, following = _timeline_window(scale, parsed, today)
    current_first = _timeline_window(scale, None, today)[0]
    window_days = (window_end - first).days

    def position(day):
        return round((day - first).days * 100 / window_days, 3)

    for column in columns:
        column["width"] = round((column["end"] - column["start"]).days * 100 / window_days, 3)

    order = {project.pk: index for index, project in enumerate(projects)}
    base_qs = ticket_qs if ticket_qs is not None else visible_tasks(user).select_related("task_list")
    tickets = sorted(
        base_qs.filter(
            task_list__in=list(order),
            number__isnull=False,
            parent__isnull=True,
            archived_at__isnull=True,
        ),
        key=lambda t: (order[t.task_list_id], t.number),
    )
    spans = {ticket.pk: _ticket_span(ticket, user) for ticket in tickets}
    children = {}
    for ticket in tickets:
        if ticket.epic_id and ticket.kind != Task.KIND_EPIC:
            children.setdefault(ticket.epic_id, []).append(ticket)
    epic_ids = {ticket.pk for ticket in tickets if ticket.kind == Task.KIND_EPIC}

    def row(ticket, depth):
        span, rolled_up = spans[ticket.pk], False
        if span is None and ticket.pk in children:
            child_spans = [spans[child.pk] for child in children[ticket.pk] if spans[child.pk]]
            if child_spans:
                span = (min(s for s, _e in child_spans), max(e for _s, e in child_spans))
                rolled_up = True
        bar = None
        if span:
            start, end = span
            end_exclusive = end + timedelta(days=1)
            if end_exclusive <= first:
                bar = {"off": "before"}
            elif start >= window_end:
                bar = {"off": "after"}
            else:
                left = position(max(start, first))
                bar = {
                    "left": left,
                    "width": max(position(min(end_exclusive, window_end)) - left, 0.6),
                    "cut_start": start < first,
                    "cut_end": end_exclusive > window_end,
                }
        return {
            **_ticket_row(ticket),
            "depth": depth,
            "epic_id": ticket.epic_id,
            "is_epic": ticket.kind == Task.KIND_EPIC,
            "child_count": len(children.get(ticket.pk, [])),
            "start_label": format_user_date(span[0], user) if span else "",
            "end_label": format_user_date(span[1], user) if span else "",
            "rolled_up": rolled_up,
            "span": span,
            "bar": bar,
            "waits_for": [],
            # Own tickets with their own dates can be dragged (shift_ticket_dates).
            "movable": ticket.user_id == user.pk and not rolled_up and span is not None,
            "has_children": bool(children.get(ticket.pk)),
        }

    rows = []
    for ticket in tickets:
        if ticket.kind == Task.KIND_EPIC:
            rows.append(row(ticket, 0))
            rows.extend(row(child, 1) for child in children.get(ticket.pk, []))
    rows.extend(
        row(ticket, 0)
        for ticket in tickets
        if ticket.kind != Task.KIND_EPIC and ticket.epic_id not in epic_ids
    )

    # Arrows between blocking tickets, drawn by tickets.js from one bar to the other. A successor is in
    # conflict when it starts (without a start date: is due) before its open predecessor ends.
    by_id = {item["task"].pk: item for item in rows if item["bar"]}
    links = []
    for link in TicketLink.objects.filter(
        kind=TicketLink.KIND_BLOCKS, from_task__in=list(by_id), to_task__in=list(by_id)
    ).order_by("pk"):
        before, after = by_id[link.from_task_id], by_id[link.to_task_id]
        planned = after["span"][0] if after["task"].start_date or after["rolled_up"] else after["span"][1]
        conflict = not before["is_done"] and not after["is_done"] and planned < before["span"][1]
        links.append({"from": link.from_task_id, "to": link.to_task_id, "conflict": conflict})
        after["waits_for"].append({"key": before["key"], "conflict": conflict})

    positioned_markers = []
    for item in markers or ():
        day = item["date"]
        if first <= day < window_end:
            positioned_markers.append(
                {
                    "kind": item["kind"],
                    "label": item["label"],
                    "date": day,
                    "date_label": format_user_date(day, user),
                    "left": position(day),
                }
            )
    positioned_markers.sort(key=lambda item: (item["date"], item["kind"], item["label"]))

    return {
        "rows": rows,
        "links": links,
        "columns": columns,
        "markers": positioned_markers,
        "window_days": window_days,
        "scale": scale,
        "scales": TIMELINE_SCALES,
        "today_left": position(today) if first <= today < window_end else None,
        "window_label": f"{format_user_date(first, user)} – {format_user_date(window_end - timedelta(days=1), user)}",
        "previous": previous.isoformat(),
        "next": following.isoformat(),
        "is_current": first == current_first,
    }


def shift_ticket_dates(user, task_id, *, move_days=0, end_days=0):
    """Drag on the timeline: move the user's own ticket by move_days (start and due date) and/or
    stretch its end by end_days. Returns the ticket, or None when nothing changed or the end would
    land before the start."""
    task = (
        Task.objects.filter(user=user, pk=task_id if str(task_id).isdigit() else 0, number__isnull=False)
        .select_related("task_list", "epic__task_list", "release", "assignee")
        .first()
    )
    span = _ticket_span(task, user) if task else None
    if span is None or not (move_days or end_days):
        return None
    start, end = span
    new_start, new_end = start + timedelta(days=move_days), end + timedelta(days=move_days + end_days)
    if new_end < new_start:
        return None
    before = ticket_snapshot(task)
    previous_due_at = task.due_at
    task.start_date = new_start
    if task.due_at or end_days:
        due_time = localtime_for_user(task.due_at, user).time() if task.due_at else DEFAULT_DUE_TIME
        task.due_at = datetime.combine(new_end, due_time.replace(tzinfo=None), tzinfo=get_user_zoneinfo(user))
        rearm_task_reminders(task, previous_due_at)
    task.save(
        update_fields=["start_date", "due_at", "email_notified_at", "desktop_notified_at", "updated_at"]
    )
    record_ticket_changes(task, before, user, fields=("start_date", "due_at"))
    return task
