"""Watching tickets (LUNORA-97): who follows a ticket, and one bundled inbox row per watcher.

The owner and the assignee watch without a row; commenting or being mentioned adds a row. A row
with ``is_watching=False`` is an unsubscribe, and automatic watching never undoes it.
"""

import uuid

from django.contrib.auth import get_user_model

from app.models import TicketWatcher, UserNotification

# Changes that reach watchers; the history ("Verlauf") still records every field.
WATCHED_FIELDS = {"status": "Status", "assignee": "Bearbeiter", "attachment": "Anhang"}


def auto_watch(task, user_ids):
    """Make these users watchers unless they unsubscribed before."""
    if not task.number:
        return
    for user_id in {user_id for user_id in user_ids if user_id}:
        TicketWatcher.objects.get_or_create(task=task, user_id=user_id)


def set_watching(user, task_id, watching):
    """Watch or stop watching a visible ticket. Returns the ticket, or None."""
    from app.services.tasks import visible_tasks

    task = (
        visible_tasks(user).filter(pk=task_id if str(task_id).isdigit() else 0, number__isnull=False).first()
    )
    if task is None:
        return None
    TicketWatcher.objects.update_or_create(task=task, user=user, defaults={"is_watching": bool(watching)})
    return task


def watcher_ids(task):
    """Everyone watching ``task`` who can still see it."""
    from app.services.tasks import visible_tasks

    rows = dict(TicketWatcher.objects.filter(task=task).values_list("user_id", "is_watching"))
    implicit = {task.user_id, task.assignee_id} - {None}
    ids = {user_id for user_id, watching in rows.items() if watching}
    ids |= {user_id for user_id in implicit if rows.get(user_id, True)}
    User = get_user_model()
    return {
        user.pk
        for user in User.objects.filter(pk__in=ids, is_active=True)
        if user.pk in implicit or visible_tasks(user).filter(pk=task.pk).exists()
    }


def is_watching(user, task):
    row = TicketWatcher.objects.filter(task=task, user=user).values_list("is_watching", flat=True).first()
    if row is not None:
        return row
    return user.pk in (task.user_id, task.assignee_id)


def watcher_people(task):
    User = get_user_model()
    return list(User.objects.filter(pk__in=watcher_ids(task)).select_related("profile").order_by("username"))


def notify_watchers(task, actor, line, *, exclude_user_ids=()):
    """Tell every watcher but ``actor`` about one change. Unread rows for the same ticket collect
    further changes instead of adding new rows, so a busy ticket doesn't flood the inbox."""
    if not task.number:
        return 0
    from app.services.notifications import _create_missing_user_notifications, _display_name

    actor_id = getattr(actor, "pk", None)
    recipients = watcher_ids(task) - {actor_id, *exclude_user_ids}
    who = _display_name(actor) if actor is not None else "GitHub"
    text = f"{who}: {line}"
    prefix = f"ticket-watch:{task.pk}:"
    pending = {
        row.recipient_id: row
        for row in UserNotification.objects.filter(
            recipient_id__in=recipients, source_key__startswith=prefix, read_at__isnull=True
        )
    }
    rows = []
    for recipient_id in sorted(recipients):
        row = pending.get(recipient_id)
        if row is not None:
            # Newest change first; the oldest lines fall off at the field's length.
            row.body = f"{text}\n{row.body}"[:500]
            row.title = f"Neues in {task.key}: {task.title}"[:300]
            row.actor_id = actor_id
            row.save(update_fields=["body", "title", "actor"])
            continue
        rows.append(
            {
                "recipient_id": recipient_id,
                "actor_id": actor_id,
                "kind": UserNotification.KIND_TICKET_WATCH,
                "title": f"Neues in {task.key}: {task.title}"[:300],
                "body": text[:500],
                "url": f"/browse/{task.key}/",
                "source_key": f"{prefix}{uuid.uuid4().hex}",
            }
        )
    return _create_missing_user_notifications(rows)


def notify_field_changes(task, actor, changes):
    """``changes``: (field, old, new) tuples from the history; only WATCHED_FIELDS go out."""
    lines = [
        f"{WATCHED_FIELDS[field]} {old or '–'} → {new or '–'}"
        for field, old, new in changes
        if field in WATCHED_FIELDS and field != "attachment"
    ]
    lines += [
        f"Anhang {'hinzugefügt' if new else 'entfernt'}: {new or old}"
        for field, old, new in changes
        if field == "attachment"
    ]
    if lines:
        notify_watchers(task, actor, "; ".join(lines))
