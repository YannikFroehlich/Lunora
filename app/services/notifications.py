import logging
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models import Q, Sum
from django.utils import timezone

from app.models import (
    CalendarEventAttendee,
    CalendarReminder,
    Contact,
    Contract,
    ExpenseShare,
    Habit,
    HabitCheck,
    Loan,
    Note,
    NoteActivityNotification,
    NoteReminder,
    NoteShare,
    Profile,
    Task,
    TaskShare,
    UserNotification,
    VocabularyListShare,
    WeatherLocation,
    WeeklySummaryDelivery,
)
from app.services.contacts import age_on, days_label, next_birthday
from app.services.habits import is_done_now
from app.services.message_queries import unread_total_for_user
from app.services.notification_preferences import (
    CHANNEL_EMAIL,
    CHANNEL_INBOX,
    CHANNEL_WEB_PUSH,
    enabled_notification_kinds,
    filter_channel_items,
    notification_channel_enabled,
    notification_preference_map,
)
from app.services.system_settings import feature_enabled
from app.services.throttle import count_hit
from app.services.time_tracking import time_report
from app.services.user_preferences import format_user_date, format_user_datetime, localtime_for_user
from app.services.weather_service import get_weather_alert_for_location, weather_location_to_dict
from app.services.week_overview import week_summary_lines

logger = logging.getLogger(__name__)

WEATHER_ALERT_COOLDOWN = timedelta(hours=6)
# At most one "wrong second factor" warning per account in this window, however many codes are tried.
SECURITY_ALERT_WINDOW = timedelta(minutes=15)

NOTIFICATION_PRESENTATION = {
    UserNotification.KIND_CALENDAR_REMINDER: ("fa-calendar-check", "Kalender", "calendar"),
    UserNotification.KIND_TASK_DUE: ("fa-list-check", "Aufgabe", "task"),
    UserNotification.KIND_EVENT_INVITATION: ("fa-user-clock", "Einladung", "invitation"),
    UserNotification.KIND_NOTE_MENTION: ("fa-at", "Erwähnung", "note"),
    UserNotification.KIND_NOTE_COMMENT: ("fa-comment-dots", "Kommentar", "note"),
    UserNotification.KIND_NOTE_SHARE: ("fa-share-nodes", "Freigabe", "note"),
    UserNotification.KIND_WEATHER_ALERT: ("fa-cloud-bolt", "Wetter", "weather"),
    UserNotification.KIND_VOCABULARY_SHARE: ("fa-language", "Vokabeln", "tools"),
    UserNotification.KIND_TASK_ASSIGNMENT: ("fa-user-check", "Aufgabe", "task"),
    UserNotification.KIND_HABIT_REMINDER: ("fa-seedling", "Gewohnheit", "tools"),
    UserNotification.KIND_TASK_COMMENT: ("fa-comment", "Aufgabe", "task"),
    UserNotification.KIND_TASK_MENTION: ("fa-at", "Erwähnung", "task"),
    UserNotification.KIND_TASK_RETURNED: ("fa-rotate-left", "Aufgabe", "task"),
    UserNotification.KIND_TASK_SHARE: ("fa-user-group", "Aufgabe", "task"),
    UserNotification.KIND_TICKET_WATCH: ("fa-eye", "Ticket", "task"),
    UserNotification.KIND_CHAT_MENTION: ("fa-at", "Chat", "message"),
    UserNotification.KIND_EVENT_COMMENT: ("fa-comments", "Termin", "calendar"),
    UserNotification.KIND_SHOPPING_SHARE: ("fa-basket-shopping", "Einkauf", "tools"),
    UserNotification.KIND_EXPENSE_GROUP: ("fa-scale-balanced", "Ausgaben", "tools"),
    UserNotification.KIND_WHITEBOARD_SHARE: ("fa-pen-ruler", "Whiteboard", "tools"),
    UserNotification.KIND_WHITEBOARD_COMMENT: ("fa-comment", "Whiteboard", "tools"),
    UserNotification.KIND_NOTE_FOLDER_SHARE: ("fa-folder-open", "Freigabe", "note"),
    UserNotification.KIND_WISH_LIST_SHARE: ("fa-gift", "Wunschliste", "tools"),
    UserNotification.KIND_NOTE_REMINDER: ("fa-bell", "Erinnerung", "note"),
    UserNotification.KIND_CONTRACT_DEADLINE: ("fa-file-signature", "Vertrag", "tools"),
    UserNotification.KIND_WISH_PRICE_ALERT: ("fa-tag", "Preisalarm", "tools"),
    UserNotification.KIND_SECURITY_ALERT: ("fa-shield-halved", "Sicherheit", "security"),
    UserNotification.KIND_SAVED_SEARCH: ("fa-magnifying-glass", "Suche", "tools"),
    UserNotification.KIND_BIRTHDAY: ("fa-cake-candles", "Geburtstag", "tools"),
    UserNotification.KIND_LOAN_DUE: ("fa-handshake", "Verliehen & geliehen", "tools"),
}


def _tasks_due_for(user):
    """Due reminders go to whoever is responsible: the assignee if there is one, else the owner."""
    return Q(assignee=user) | Q(assignee__isnull=True, user=user)


def _task_recipient(task):
    return task.assignee or task.user


def notification_display_items(notifications, user):
    """Attach the shared icon/label/tone presentation to a list of UserNotification rows."""
    items = []
    for notification in notifications:
        icon, label, tone = NOTIFICATION_PRESENTATION.get(
            notification.kind, ("fa-bell", "Hinweis", "default")
        )
        items.append(
            {
                "notification": notification,
                "icon": icon,
                "label": label,
                "tone": tone,
                "created_label": format_user_datetime(notification.created_at, user),
            }
        )
    return items


def dashboard_latest_notifications(user, *, limit=5):
    """Latest unread inbox notifications for the dashboard notification widget."""
    visible_kinds = enabled_notification_kinds(user, CHANNEL_INBOX)
    notifications = (
        UserNotification.objects.filter(recipient=user, kind__in=visible_kinds, read_at__isnull=True)
        .select_related("actor")
        .order_by("-created_at", "-id")[:limit]
    )
    return notification_display_items(notifications, user)


def _create_missing_user_notifications(rows):
    if not rows:
        return 0

    created = 0
    for offset in range(0, len(rows), 400):
        batch = rows[offset : offset + 400]
        source_keys = [row["source_key"] for row in batch]
        recipient_ids = [row["recipient_id"] for row in batch]
        existing_sources = set(
            UserNotification.objects.filter(
                recipient_id__in=recipient_ids,
                source_key__in=source_keys,
            ).values_list("recipient_id", "source_key")
        )
        notifications = [
            UserNotification(**row)
            for row in batch
            if (row["recipient_id"], row["source_key"]) not in existing_sources
        ]
        if notifications:
            UserNotification.objects.bulk_create(notifications, ignore_conflicts=True)
            created += len(notifications)
            from app.services.realtime import is_realtime_enabled, publish_notification_update

            if is_realtime_enabled():
                for uid in {item.recipient_id for item in notifications}:
                    unread = UserNotification.objects.filter(recipient_id=uid, read_at__isnull=True).count()
                    publish_notification_update(uid, unread_count=unread)
    return created


def reminder_texts(reminder, user):
    """Title, body and link of a due reminder; an event's reminder speaks about the event."""
    event = reminder.event
    if event is None:
        return {
            "title": f"Erinnerung fällig: {reminder.title}",
            "body": f"Fällig am {format_user_datetime(reminder.due_at, user)}",
            "url": "/calendar/",
        }
    local_start = localtime_for_user(event.start_at, user)
    when = (
        f"Ganztägig am {format_user_date(event.start_at, user)}"
        if event.is_all_day
        else f"Beginnt {format_user_datetime(event.start_at, user)}"
    )
    if event.location:
        when = f"{when} · {event.location}"
    return {
        "title": f"Termin: {event.title}",
        "body": when,
        "url": f"/calendar/?view=day&date={local_start.date().isoformat()}",
    }


def materialize_due_user_notifications(
    *,
    user=None,
    now=None,
    include_reminders=True,
    include_tasks=True,
):
    """Persist due reminder/task events for the notification inbox."""
    current_time = now or timezone.now()
    rows = []

    if include_reminders:
        reminders = CalendarReminder.objects.filter(
            is_done=False,
            due_at__isnull=False,
            due_at__lte=current_time,
        ).select_related("user", "user__profile", "event")
        if user is not None:
            reminders = reminders.filter(user=user)
        for reminder in reminders:
            texts = reminder_texts(reminder, reminder.user)
            rows.append(
                {
                    "recipient_id": reminder.user_id,
                    "kind": UserNotification.KIND_CALENDAR_REMINDER,
                    "title": texts["title"],
                    "body": texts["body"],
                    "url": texts["url"],
                    "source_key": f"calendar-reminder:{reminder.pk}",
                }
            )

    if include_tasks:
        tasks = Task.objects.filter(
            is_done=False,
            due_at__isnull=False,
            due_at__lte=current_time,
        ).select_related("user", "user__profile", "assignee", "assignee__profile")
        if user is not None:
            tasks = tasks.filter(_tasks_due_for(user))
        for task in tasks:
            recipient = _task_recipient(task)
            rows.append(
                {
                    "recipient_id": recipient.pk,
                    "kind": UserNotification.KIND_TASK_DUE,
                    "title": f"Aufgabe fällig: {task.title}",
                    "body": f"Fällig am {format_user_datetime(task.due_at, recipient)}",
                    "url": "/tasks/",
                    "source_key": f"task:{task.pk}",
                }
            )

    return _create_missing_user_notifications(rows)


def materialize_event_invitation_notifications(invitations):
    rows = []
    for invitation in invitations:
        organizer_name = _display_name(invitation.invited_by) if invitation.invited_by else "Jemand"
        rows.append(
            {
                "recipient_id": invitation.user_id,
                "actor_id": invitation.invited_by_id,
                "kind": UserNotification.KIND_EVENT_INVITATION,
                "title": f"Einladung: {invitation.event.title}",
                "body": (
                    f"{organizer_name} · {format_user_datetime(invitation.event.start_at, invitation.user)}"
                ),
                "url": "/calendar/",
                "source_key": f"event-invitation:{invitation.pk}",
            }
        )
    return _create_missing_user_notifications(rows)


def materialize_note_activity_notifications(notifications):
    rows = []
    for notification in notifications:
        body_parts = [notification.note.title]
        if notification.excerpt:
            body_parts.append(notification.excerpt)
        rows.append(
            {
                "recipient_id": notification.recipient_id,
                "actor_id": notification.actor_id,
                "kind": (
                    UserNotification.KIND_NOTE_MENTION
                    if notification.kind == NoteActivityNotification.KIND_MENTION
                    else UserNotification.KIND_NOTE_COMMENT
                ),
                "title": _note_activity_title(notification),
                "body": " · ".join(body_parts)[:500],
                "url": f"/notes/{notification.note_id}/",
                "source_key": f"note-activity:{notification.pk}",
            }
        )
    return _create_missing_user_notifications(rows)


def materialize_note_share_notifications(shares):
    rows = []
    for share in shares:
        owner_name = _display_name(share.note.owner)
        rows.append(
            {
                "recipient_id": share.user_id,
                "actor_id": share.note.owner_id,
                "kind": UserNotification.KIND_NOTE_SHARE,
                "title": f"{owner_name} hat eine Notiz mit dir geteilt",
                "body": share.note.title,
                "url": f"/notes/{share.note_id}/",
                "source_key": f"note-share:{share.pk}",
            }
        )
    return _create_missing_user_notifications(rows)


def materialize_vocabulary_share_notifications(shares):
    rows = []
    for share in shares:
        vocabulary_list = share.vocabulary_list
        rows.append(
            {
                "recipient_id": share.user_id,
                "actor_id": vocabulary_list.owner_id,
                "kind": UserNotification.KIND_VOCABULARY_SHARE,
                "title": f"{_display_name(vocabulary_list.owner)} hat eine Vokabelliste mit dir geteilt",
                "body": vocabulary_list.title,
                # Recipients have no detail page; shared lists are copied from the overview.
                "url": "/tools/vocabulary/",
                "source_key": f"vocabulary-share:{share.pk}",
            }
        )
    return _create_missing_user_notifications(rows)


def materialize_shopping_share_notification(share):
    return _create_missing_user_notifications(
        [
            {
                "recipient_id": share.user_id,
                "actor_id": share.owner_id,
                "kind": UserNotification.KIND_SHOPPING_SHARE,
                "title": f"{_display_name(share.owner)} teilt den Einkaufszettel mit dir",
                "body": "Ihr könnt jetzt beide eintragen und abhaken.",
                "url": f"/tools/shopping/?list={share.owner_id}",
                "source_key": f"shopping-share:{share.pk}",
            }
        ]
    )


def materialize_whiteboard_share_notification(share):
    board = share.board
    return _create_missing_user_notifications(
        [
            {
                "recipient_id": share.user_id,
                "actor_id": board.owner_id,
                "kind": UserNotification.KIND_WHITEBOARD_SHARE,
                "title": f"{_display_name(board.owner)} teilt ein Whiteboard mit dir",
                "body": board.title,
                "url": f"/tools/whiteboard/{board.pk}/",
                "source_key": f"whiteboard-share:{share.pk}",
            }
        ]
    )


def materialize_wish_list_share_notification(share):
    wish_list = share.wish_list
    return _create_missing_user_notifications(
        [
            {
                "recipient_id": share.user_id,
                "actor_id": wish_list.owner_id,
                "kind": UserNotification.KIND_WISH_LIST_SHARE,
                "title": f"{_display_name(wish_list.owner)} teilt eine Wunschliste mit dir",
                "body": wish_list.title,
                "url": f"/tools/wishlist/{wish_list.pk}/",
                "source_key": f"wish-list-share:{share.pk}",
            }
        ]
    )


def materialize_wish_price_alert(item, point, *, price_label, target_label):
    """One alert per recorded price point that reached the item's target price."""
    return _create_missing_user_notifications(
        [
            {
                "recipient_id": item.wish_list.owner_id,
                "actor_id": None,
                "kind": UserNotification.KIND_WISH_PRICE_ALERT,
                "title": f"Preisalarm: {item.title}"[:300],
                "body": f"Jetzt {price_label} (dein Zielpreis: {target_label}) · {item.wish_list.title}"[
                    :500
                ],
                "url": f"/tools/wishlist/{item.wish_list_id}/#wish-{item.pk}",
                "source_key": f"wish-price:{point.pk}",
            }
        ]
    )


def materialize_saved_search_alert(saved, new_titles, *, url, now):
    """One inbox row per check of a saved search that found hits it hadn't seen."""
    count = len(new_titles)
    return _create_missing_user_notifications(
        [
            {
                "recipient_id": saved.owner_id,
                "actor_id": None,
                "kind": UserNotification.KIND_SAVED_SEARCH,
                "title": f"{count} neue{'r' if count == 1 else ''} Treffer für „{saved.query}“"[:300],
                "body": " · ".join(new_titles[:3])[:500],
                "url": url,
                "source_key": f"saved-search:{saved.pk}:{int(now.timestamp())}",
            }
        ]
    )


def materialize_note_folder_share_notification(folder_share):
    folder = folder_share.folder
    return _create_missing_user_notifications(
        [
            {
                "recipient_id": folder_share.user_id,
                "actor_id": folder.owner_id,
                "kind": UserNotification.KIND_NOTE_FOLDER_SHARE,
                "title": f"{_display_name(folder.owner)} teilt einen Notizordner mit dir",
                "body": folder.name,
                "url": "/notes/",
                "source_key": f"note-folder-share:{folder_share.pk}",
            }
        ]
    )


def materialize_whiteboard_comment_notification(comment, recipient_ids):
    """Tells the board's other members about a new comment; one inbox row per comment and person."""
    board = comment.board
    thread_id = comment.parent_id or comment.pk
    return _create_missing_user_notifications(
        [
            {
                "recipient_id": recipient_id,
                "actor_id": comment.author_id,
                "kind": UserNotification.KIND_WHITEBOARD_COMMENT,
                "title": f"{_display_name(comment.author)} kommentiert „{board.title}“",
                "body": comment.body[:200],
                "url": f"/tools/whiteboard/{board.pk}/?comment={thread_id}",
                "source_key": f"whiteboard-comment:{comment.pk}",
            }
            for recipient_id in recipient_ids
        ]
    )


def materialize_expense_group_notification(member, actor):
    """Tells `member` that `actor` added them to an expense group."""
    return _create_missing_user_notifications(
        [
            {
                "recipient_id": member.user_id,
                "actor_id": actor.pk,
                "kind": UserNotification.KIND_EXPENSE_GROUP,
                "title": f"{_display_name(actor)} hat dich zu „{member.group.name}“ hinzugefügt",
                "body": "Ihr könnt jetzt gemeinsame Ausgaben eintragen und ausgleichen.",
                "url": f"/tools/expenses/{member.group_id}/",
                "source_key": f"expense-group:{member.group_id}:{member.user_id}",
            }
        ]
    )


def materialize_failed_two_factor_notification(user, *, now=None):
    """Warn `user` that someone typed their password correctly but then a wrong two-factor code."""
    window = int((now or timezone.now()).timestamp() // SECURITY_ALERT_WINDOW.total_seconds())
    return _create_missing_user_notifications(
        [
            {
                "recipient_id": user.pk,
                "kind": UserNotification.KIND_SECURITY_ALERT,
                "title": "Anmeldeversuch mit falschem Bestätigungscode",
                "body": (
                    "Jemand hat dein Passwort richtig eingegeben, aber einen falschen Code aus der "
                    "Authenticator-App. Warst du das nicht, ändere bitte sofort dein Passwort."
                ),
                "url": "/settings/#settings-security",
                "source_key": f"two-factor-failed:{user.pk}:{window}",
            }
        ]
    )


def materialize_login_notification(user, *, device, ip_address, now=None):
    """Tell `user` about a successful sign-in. Mailed like every security alert (ignoring the e-mail
    master switch; `Profile.login_alerts` decides whether it is created at all), but created read:
    their own login shouldn't light up the inbox badge."""
    current_time = now or timezone.now()
    where = device + (f" (IP {ip_address})" if ip_address else "")
    return _create_missing_user_notifications(
        [
            {
                "recipient_id": user.pk,
                "kind": UserNotification.KIND_SECURITY_ALERT,
                "title": "Neue Anmeldung bei deinem Konto",
                "body": (
                    f"Am {format_user_datetime(current_time, user)} hat sich jemand mit {where} "
                    "bei Lunora angemeldet. Warst du das nicht, ändere bitte sofort dein Passwort und "
                    "melde unter Einstellungen → Sicherheit alle anderen Geräte ab."
                ),
                "url": "/settings/#settings-security",
                "source_key": f"login:{user.pk}:{current_time.timestamp()}",
                "read_at": current_time,
            }
        ]
    )


def materialize_task_assignment_notifications(tasks):
    rows = []
    for task in tasks:
        if task.assignee_id is None or task.assignee_id == task.user_id:
            continue
        rows.append(
            {
                "recipient_id": task.assignee_id,
                "actor_id": task.user_id,
                "kind": UserNotification.KIND_TASK_ASSIGNMENT,
                "title": f"{_display_name(task.user)} hat dir eine Aufgabe zugewiesen",
                "body": task.title,
                "url": "/tasks/",
                # Per assignee, so handing the task to someone else notifies them as well.
                "source_key": f"task-assignment:{task.pk}:{task.assignee_id}",
            }
        )
    return _create_missing_user_notifications(rows)


def materialize_task_share_notifications(shares):
    rows = []
    for share in shares:
        task = share.task
        rows.append(
            {
                "recipient_id": share.user_id,
                "actor_id": task.user_id,
                "kind": UserNotification.KIND_TASK_SHARE,
                "title": f"{_display_name(task.user)} hat eine Aufgabe mit dir geteilt",
                "body": task.title,
                "url": "/tasks/",
                # Per person; leaving or being removed deletes it, so a new share notifies again.
                "source_key": f"task-share:{task.pk}:{share.user_id}",
            }
        )
    return _create_missing_user_notifications(rows)


def materialize_task_comment_notification(comment, *, exclude_user_ids=None):
    """Tell everyone else involved in a task (owner, assignee, shares) about a new comment.

    Created when the comment is written, not backfilled, so a later assignee isn't flooded with the
    task's older conversation. All recipients share one source key, so editing or deleting the
    comment updates every copy.
    """
    from app.services.tasks import task_participants
    from app.services.ticket_watchers import notify_watchers

    task = comment.task
    excluded = {comment.author_id, *(exclude_user_ids or ())}
    recipients = sorted(task_participants(task) - excluded)
    # Watchers who aren't involved anyway get it bundled with the ticket's other changes.
    notify_watchers(
        task, comment.author, f"Kommentar: {comment.body[:200]}", exclude_user_ids={*excluded, *recipients}
    )
    return _create_missing_user_notifications(
        [
            {
                "recipient_id": recipient_id,
                "actor_id": comment.author_id,
                "kind": UserNotification.KIND_TASK_COMMENT,
                "title": f"{_display_name(comment.author)} hat „{task.title}“ kommentiert",
                "body": comment.body[:300],
                "url": f"/browse/{task.key}/#ticket-activity" if task.key else "/tasks/",
                "source_key": f"task-comment:{comment.pk}",
            }
            for recipient_id in recipients
        ]
    )


def sync_task_mention_notifications(task, actor, text, *, comment=None):
    """Notify active users who have access to ``task`` and are @mentioned in ``text``.

    Only users in ``task_participants(task)`` (excluding ``actor``) are notified. Editing a comment
    or description removes stale mentions, updates unread copies and notifies newly mentioned users.
    Returns the set of notified recipient user IDs.
    """
    from django.contrib.auth import get_user_model

    from app.services.tasks import task_participants
    from app.services.ticket_markdown import extract_mentioned_usernames

    source_key = (
        f"task-mention:comment:{comment.pk}" if comment is not None else f"task-mention:desc:{task.pk}"
    )
    usernames = extract_mentioned_usernames([text])
    participant_ids = task_participants(task) - {actor.pk}
    recipient_ids = set()
    if usernames and participant_ids:
        User = get_user_model()
        for user_id, username in User.objects.filter(pk__in=participant_ids, is_active=True).values_list(
            "pk", "username"
        ):
            if username.lower() in usernames:
                recipient_ids.add(user_id)

    from app.services.ticket_watchers import auto_watch

    auto_watch(task, recipient_ids)
    existing = UserNotification.objects.filter(kind=UserNotification.KIND_TASK_MENTION, source_key=source_key)
    if recipient_ids:
        existing.exclude(recipient_id__in=recipient_ids).delete()
        existing.filter(recipient_id__in=recipient_ids, read_at__isnull=True).update(body=(text or "")[:300])
    else:
        existing.delete()
        return set()

    if comment is not None:
        url = f"/browse/{task.key}/#ticket-activity" if task.key else "/tasks/"
    else:
        url = f"/browse/{task.key}/" if task.key else "/tasks/"

    _create_missing_user_notifications(
        [
            {
                "recipient_id": recipient_id,
                "actor_id": actor.pk,
                "kind": UserNotification.KIND_TASK_MENTION,
                "title": f"{_display_name(actor)} hat dich in „{task.title}“ erwähnt",
                "body": (text or "")[:300],
                "url": url,
                "source_key": source_key,
            }
            for recipient_id in sorted(recipient_ids)
        ]
    )
    return recipient_ids


def materialize_chat_mention_notifications(message):
    """Tell the users a chat message mentions about it, regardless of whether they muted the chat.

    Created when the message is sent (not backfilled). Members who blocked the conversation are
    skipped; all copies share one source key, so deleting the message removes every copy.
    """
    from django.urls import reverse

    from app.models import Conversation, ConversationMember
    from app.services.chat import mention_source_key

    recipient_ids = set(message.mentioned_users.values_list("pk", flat=True)) - {message.sender_id}
    if not recipient_ids:
        return 0
    conversation = Conversation.objects.prefetch_related("member_rows__user__profile").get(
        pk=message.conversation_id
    )
    recipients = [
        member.user
        for member in ConversationMember.objects.filter(
            conversation=conversation, user_id__in=recipient_ids, is_blocked=False, user__is_active=True
        ).select_related("user")
    ]
    detail_url = reverse("messages_detail", args=[conversation.pk])
    return _create_missing_user_notifications(
        [
            {
                "recipient_id": recipient.pk,
                "actor_id": message.sender_id,
                "kind": UserNotification.KIND_CHAT_MENTION,
                "title": (
                    f"{_display_name(message.sender)} hat dich in „{conversation.display_title_for(recipient)}“ "
                    "erwähnt"
                ),
                "body": message.body[:300],
                "url": f"{detail_url}?around={message.pk}#hit-{message.pk}",
                "source_key": mention_source_key(message),
            }
            for recipient in recipients
        ]
    )


def materialize_event_comment_notification(comment):
    """Tell the organizer and the invitees who haven't declined about a new comment on an event.

    Written when the comment is made (not backfilled); all copies share one source key, so deleting
    the comment removes every copy.
    """
    from django.urls import reverse

    from app.services.calendar_service import event_comment_recipient_ids

    event = comment.event
    recipients = sorted(event_comment_recipient_ids(event) - {comment.author_id})
    return _create_missing_user_notifications(
        [
            {
                "recipient_id": recipient_id,
                "actor_id": comment.author_id,
                "kind": UserNotification.KIND_EVENT_COMMENT,
                "title": f"{_display_name(comment.author)} hat „{event.title}“ kommentiert",
                "body": comment.body[:300],
                "url": f"{reverse('calendar_event_detail', args=[event.pk])}#comment-{comment.pk}",
                "source_key": f"event-comment:{comment.pk}",
            }
            for recipient_id in recipients
        ]
    )


def materialize_task_return_notification(task, former_assignee, reason=""):
    """Tell the owner that the assignee handed a task back (declined or returned it)."""
    return _create_missing_user_notifications(
        [
            {
                "recipient_id": task.user_id,
                "actor_id": former_assignee.pk,
                "kind": UserNotification.KIND_TASK_RETURNED,
                "title": f"{_display_name(former_assignee)} hat „{task.title}“ zurückgegeben",
                "body": reason[:300],
                "url": "/tasks/",
                # A task can be assigned and returned again, so every return gets its own row.
                "source_key": f"task-returned:{task.pk}:{former_assignee.pk}:{timezone.now().timestamp()}",
            }
        ]
    )


def materialize_due_habit_reminders(*, user=None, now=None):
    """One inbox row per habit and day once its reminder time has passed while it is still open:
    daily habits every day, weekly habits on Sunday if nothing was checked that week."""
    current_time = now or timezone.now()
    habits = Habit.objects.filter(reminder_time__isnull=False, owner__is_active=True).select_related(
        "owner", "owner__profile"
    )
    if user is not None:
        habits = habits.filter(owner=user)
    habits = list(habits)
    checked = {}
    for habit_id, day in HabitCheck.objects.filter(
        habit__in=habits, date__gte=current_time.date() - timedelta(days=8)
    ).values_list("habit_id", "date"):
        checked.setdefault(habit_id, set()).add(day)

    rows = []
    for habit in habits:
        local_now = localtime_for_user(current_time, habit.owner)
        today = local_now.date()
        if local_now.time() < habit.reminder_time:
            continue
        if habit.cadence == Habit.CADENCE_WEEKLY and today.weekday() != 6:
            continue
        if is_done_now(habit, checked.get(habit.pk, set()), today):
            continue
        rows.append(
            {
                "recipient_id": habit.owner_id,
                "kind": UserNotification.KIND_HABIT_REMINDER,
                "title": f"Gewohnheit offen: {habit.title}",
                "body": "Diese Woche noch nicht erledigt."
                if habit.cadence == Habit.CADENCE_WEEKLY
                else "Heute noch nicht erledigt.",
                "url": "/tools/habits/",
                "source_key": f"habit:{habit.pk}:{today.isoformat()}",
            }
        )
    return _create_missing_user_notifications(rows)


def materialize_due_note_reminders(*, user=None, now=None):
    """Turns due note reminders into inbox rows and deletes them. A reminder whose note went to the
    trash or is no longer shared with its person is dropped silently."""
    current_time = now or timezone.now()
    reminders = NoteReminder.objects.filter(remind_at__lte=current_time, user__is_active=True).select_related(
        "note"
    )
    if user is not None:
        reminders = reminders.filter(user=user)
    reminders = list(reminders)
    if not reminders:
        return 0
    shared = set(
        NoteShare.objects.filter(note_id__in={r.note_id for r in reminders}).values_list("note_id", "user_id")
    )
    rows = [
        {
            "recipient_id": reminder.user_id,
            "kind": UserNotification.KIND_NOTE_REMINDER,
            "title": f"Erinnerung: {reminder.note.title}"[:300],
            "body": reminder.note.plain_text[:200],
            "url": f"/notes/{reminder.note_id}/",
            "source_key": f"note-reminder:{reminder.pk}",
        }
        for reminder in reminders
        if reminder.note.deleted_at is None
        and (reminder.note.owner_id == reminder.user_id or (reminder.note_id, reminder.user_id) in shared)
    ]
    created = _create_missing_user_notifications(rows)
    NoteReminder.objects.filter(pk__in=[reminder.pk for reminder in reminders]).delete()
    return created


def materialize_due_contract_reminders(*, user=None, now=None):
    """One inbox row per contract and deadline once the deadline is `remind_days` away or closer.
    The source key carries the deadline, so the next term's deadline warns again."""
    # Imported here: contracts → expenses → notifications would be circular at module level.
    from app.services.contracts import add_months, next_deadline

    current_time = now or timezone.now()
    contracts = Contract.objects.filter(
        cancelled_on__isnull=True, term_months__isnull=False, owner__is_active=True
    ).select_related("owner", "owner__profile")
    if user is not None:
        contracts = contracts.filter(owner=user)
    rows = []
    for contract in contracts:
        today = localtime_for_user(current_time, contract.owner).date()
        deadline = next_deadline(contract, today)
        if deadline is None or (deadline.cancel_by - today).days > contract.remind_days:
            continue
        renewed = add_months(deadline.ends_on, max(1, contract.renewal_months))
        rows.append(
            {
                "recipient_id": contract.owner_id,
                "kind": UserNotification.KIND_CONTRACT_DEADLINE,
                "title": f"Kündigungsfrist: {contract.name}"[:300],
                "body": (
                    f"Noch bis {format_user_date(deadline.cancel_by, contract.owner)} kündbar, "
                    f"sonst verlängert sich der Vertrag bis {format_user_date(renewed, contract.owner)}."
                ),
                "url": f"/tools/contracts/#contract-{contract.pk}",
                "source_key": f"contract:{contract.pk}:{deadline.cancel_by.isoformat()}",
            }
        )
    return _create_missing_user_notifications(rows)


def materialize_due_birthday_reminders(*, user=None, now=None):
    """One inbox row per contact and year once the birthday is `remind_days` away or closer.
    Only contacts whose birthday falls in the next eight days (plus one for time zones) are read."""
    current_time = now or timezone.now()
    server_today = timezone.localdate(current_time)
    near = Q()
    for offset in range(-1, 9):
        day = server_today + timedelta(days=offset)
        near |= Q(birth_month=day.month, birth_day=day.day)
        if (day.month, day.day) == (2, 28):
            near |= Q(birth_month=2, birth_day=29)
    contacts = Contact.objects.filter(near, remind_days__isnull=False, owner__is_active=True).select_related(
        "owner", "owner__profile"
    )
    if user is not None:
        contacts = contacts.filter(owner=user)
    rows = []
    for contact in contacts:
        today = localtime_for_user(current_time, contact.owner).date()
        upcoming = next_birthday(contact, today)
        days = (upcoming - today).days
        if days > contact.remind_days:
            continue
        age = age_on(contact, upcoming)
        what = f"wird {contact.name} {age}" if age else f"hat {contact.name} Geburtstag"
        when = (
            "Heute" if days == 0 else f"Am {format_user_date(upcoming, contact.owner)} ({days_label(days)})"
        )
        rows.append(
            {
                "recipient_id": contact.owner_id,
                "kind": UserNotification.KIND_BIRTHDAY,
                "title": f"Geburtstag: {contact.name}"[:300],
                "body": f"{when} {what}.",
                "url": f"/tools/contacts/#contact-{contact.pk}",
                "source_key": f"birthday:{contact.pk}:{upcoming.year}",
            }
        )
    return _create_missing_user_notifications(rows)


def materialize_due_loan_reminders(*, user=None, now=None):
    """One inbox row per open loan and return date once that date is reached in the owner's zone.
    The source key carries the date, so a postponed return warns again."""
    current_time = now or timezone.now()
    # One day ahead of the server date covers owners in zones already past midnight.
    loans = Loan.objects.filter(
        returned_on__isnull=True,
        due_on__lte=timezone.localdate(current_time) + timedelta(days=1),
        owner__is_active=True,
    ).select_related("owner", "owner__profile")
    if user is not None:
        loans = loans.filter(owner=user)
    rows = []
    for loan in loans:
        if loan.due_on > localtime_for_user(current_time, loan.owner).date():
            continue
        due = format_user_date(loan.due_on, loan.owner)
        lent = loan.direction == Loan.DIRECTION_LENT
        rows.append(
            {
                "recipient_id": loan.owner_id,
                "kind": UserNotification.KIND_LOAN_DUE,
                "title": (f"Zurückholen: {loan.item}" if lent else f"Zurückgeben: {loan.item}")[:300],
                "body": (
                    f"{loan.person} sollte es bis {due} zurückgeben."
                    if lent
                    else f"Du wolltest es bis {due} an {loan.person} zurückgeben."
                )[:300],
                "url": f"/tools/loans/#loan-{loan.pk}",
                "source_key": f"loan:{loan.pk}:{loan.due_on.isoformat()}",
            }
        )
    return _create_missing_user_notifications(rows)


def materialize_user_notification_sources(
    user, *, now=None, include_reminders=True, include_tasks=True, include_habits=True
):
    """Backfill all inbox-capable sources for one user without duplicating entries."""
    created = materialize_due_user_notifications(
        user=user,
        now=now,
        include_reminders=include_reminders,
        include_tasks=include_tasks,
    )
    invitations = list(
        CalendarEventAttendee.objects.filter(user=user)
        .select_related("event", "user", "user__profile", "invited_by", "invited_by__profile")
        .order_by("created_at", "id")
    )
    note_activity = list(
        NoteActivityNotification.objects.filter(recipient=user)
        .select_related("note", "recipient", "recipient__profile", "actor", "actor__profile")
        .order_by("created_at", "id")
    )
    note_shares = list(
        NoteShare.objects.filter(user=user)
        .select_related("note", "note__owner", "note__owner__profile", "user", "user__profile")
        .order_by("created_at", "id")
    )
    created += materialize_event_invitation_notifications(invitations)
    created += materialize_note_activity_notifications(note_activity)
    vocabulary_shares = list(
        VocabularyListShare.objects.filter(user=user)
        .select_related("vocabulary_list", "vocabulary_list__owner", "vocabulary_list__owner__profile")
        .order_by("created_at", "id")
    )
    created += materialize_note_share_notifications(note_shares)
    created += materialize_vocabulary_share_notifications(vocabulary_shares)
    if include_tasks:
        created += materialize_task_assignment_notifications(
            Task.objects.filter(assignee=user).select_related("user", "user__profile")
        )
        created += materialize_task_share_notifications(
            TaskShare.objects.filter(user=user).select_related("task__user", "task__user__profile")
        )
    if include_habits:
        created += materialize_due_habit_reminders(user=user, now=now)
    created += materialize_due_note_reminders(user=user, now=now)
    if include_habits:
        created += materialize_due_contract_reminders(user=user, now=now)
        created += materialize_due_birthday_reminders(user=user, now=now)
        created += materialize_due_loan_reminders(user=user, now=now)
    return created


def claim_due_desktop_reminders(user, *, now=None, limit=5):
    """Atomically claim due reminders for one browser notification batch."""
    current_time = now or timezone.now()
    materialize_due_user_notifications(
        user=user,
        now=current_time,
        include_reminders=True,
        include_tasks=False,
    )
    try:
        _ = user.profile
    except Profile.DoesNotExist:
        return []

    if not notification_channel_enabled(
        user,
        UserNotification.KIND_CALENDAR_REMINDER,
        CHANNEL_WEB_PUSH,
    ):
        return []

    with transaction.atomic():
        reminders = list(
            CalendarReminder.objects.select_for_update()
            .filter(
                user=user,
                is_done=False,
                due_at__isnull=False,
                due_at__lte=current_time,
                desktop_notified_at__isnull=True,
            )
            .select_related("event")
            .order_by("due_at", "id")[:limit]
        )
        if reminders:
            CalendarReminder.objects.filter(pk__in=[item.pk for item in reminders]).update(
                desktop_notified_at=current_time
            )

    items = []
    for reminder in reminders:
        item = {
            "id": reminder.id,
            "title": reminder.title,
            "due_label": format_user_datetime(reminder.due_at, user),
        }
        if reminder.event_id:
            texts = reminder_texts(reminder, user)
            item.update({"title": texts["title"], "body": texts["body"], "url": texts["url"]})
        items.append(item)
    return items


def send_due_reminder_emails(*, now=None):
    """Send each due reminder email once and leave failed deliveries retryable."""
    current_time = now or timezone.now()
    materialize_due_user_notifications(
        now=current_time,
        include_reminders=True,
        include_tasks=False,
    )
    reminders = list(
        CalendarReminder.objects.filter(
            is_done=False,
            due_at__isnull=False,
            due_at__lte=current_time,
            email_notified_at__isnull=True,
            user__is_active=True,
            user__profile__notify_reminders=True,
            user__profile__notify_email=True,
        )
        .exclude(user__email="")
        .select_related("user", "user__profile", "event")
        .order_by("due_at", "id")
    )
    reminders = filter_channel_items(
        reminders,
        user_id_getter=lambda reminder: reminder.user_id,
        category="calendar",
        channel=CHANNEL_EMAIL,
    )

    sent = 0
    failed = 0
    for reminder in reminders:
        try:
            if reminder.event_id:
                texts = reminder_texts(reminder, reminder.user)
                subject = f"Lunora: {reminder.event.title}"
                message = f"{texts['title']}\n{texts['body']}\n\nÖffne Lunora, um den Termin anzusehen."
            else:
                subject = f"Lunora-Erinnerung: {reminder.title}"
                message = (
                    f"Deine Erinnerung „{reminder.title}“ ist fällig.\n\n"
                    f"Fällig am: {format_user_datetime(reminder.due_at, reminder.user)}\n"
                    "Öffne Lunora, um sie als erledigt zu markieren."
                )
            send_mail(
                subject=subject,
                message=message,
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[reminder.user.email],
            )
        except Exception:
            failed += 1
            logger.exception("Reminder email delivery failed for reminder %s", reminder.pk)
            continue

        updated = CalendarReminder.objects.filter(pk=reminder.pk, email_notified_at__isnull=True).update(
            email_notified_at=current_time
        )
        sent += int(bool(updated))

    return {"sent": sent, "failed": failed}


def claim_due_desktop_tasks(user, *, now=None, limit=5):
    """Atomically claim due tasks for one browser notification batch."""
    current_time = now or timezone.now()
    materialize_due_user_notifications(
        user=user,
        now=current_time,
        include_reminders=False,
        include_tasks=True,
    )
    try:
        _ = user.profile
    except Profile.DoesNotExist:
        return []

    if not notification_channel_enabled(
        user,
        UserNotification.KIND_TASK_DUE,
        CHANNEL_WEB_PUSH,
    ):
        return []

    with transaction.atomic():
        tasks = list(
            Task.objects.select_for_update()
            .filter(
                _tasks_due_for(user),
                is_done=False,
                due_at__isnull=False,
                due_at__lte=current_time,
                desktop_notified_at__isnull=True,
            )
            .order_by("due_at", "id")[:limit]
        )
        if tasks:
            Task.objects.filter(pk__in=[item.pk for item in tasks]).update(desktop_notified_at=current_time)

    return [
        {
            "id": task.id,
            "title": task.title,
            "due_label": format_user_datetime(task.due_at, user),
        }
        for task in tasks
    ]


def send_due_task_reminder_emails(*, now=None):
    """Send each due task email once and leave failed deliveries retryable."""
    current_time = now or timezone.now()
    materialize_due_user_notifications(
        now=current_time,
        include_reminders=False,
        include_tasks=True,
    )
    tasks = [
        task
        for task in Task.objects.filter(
            is_done=False,
            due_at__isnull=False,
            due_at__lte=current_time,
            email_notified_at__isnull=True,
        )
        .select_related("user", "user__profile", "assignee", "assignee__profile")
        .order_by("due_at", "id")
        if _task_reminder_email_wanted(_task_recipient(task))
    ]
    tasks = filter_channel_items(
        tasks,
        user_id_getter=lambda task: _task_recipient(task).pk,
        category="tasks",
        channel=CHANNEL_EMAIL,
    )

    sent = 0
    failed = 0
    for task in tasks:
        try:
            send_mail(
                subject=f"Lunora-Aufgabe: {task.title}",
                message=(
                    f"Deine Aufgabe „{task.title}“ ist fällig.\n\n"
                    f"Fällig am: {format_user_datetime(task.due_at, _task_recipient(task))}\n"
                    "Öffne Lunora, um sie als erledigt zu markieren."
                ),
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[_task_recipient(task).email],
            )
        except Exception:
            failed += 1
            logger.exception("Task reminder email delivery failed for task %s", task.pk)
            continue

        updated = Task.objects.filter(pk=task.pk, email_notified_at__isnull=True).update(
            email_notified_at=current_time
        )
        sent += int(bool(updated))

    return {"sent": sent, "failed": failed}


def _task_reminder_email_wanted(recipient):
    profile = getattr(recipient, "profile", None)
    return bool(
        recipient.is_active
        and recipient.email
        and profile is not None
        and profile.notify_reminders
        and profile.notify_email
    )


def send_weekly_summaries(*, now=None):
    """Send one Monday summary per opted-in user and ISO week."""
    current_time = now or timezone.now()
    summary_hour = max(0, min(23, getattr(settings, "LUNORA_WEEKLY_SUMMARY_HOUR", 8)))
    profiles = (
        Profile.objects.filter(
            weekly_summary=True,
            notify_email=True,
            user__is_active=True,
        )
        .exclude(user__email="")
        .select_related("user")
    )

    sent = 0
    failed = 0
    skipped = 0
    for profile in profiles:
        user = profile.user
        local_now = localtime_for_user(current_time, user)
        if local_now.weekday() == 0 and local_now.hour < summary_hour:
            skipped += 1
            continue

        week_start = local_now.date() - timedelta(days=local_now.weekday())
        if WeeklySummaryDelivery.objects.filter(user=user, week_start=week_start).exists():
            skipped += 1
            continue

        try:
            send_mail(
                subject="Deine Lunora-Wochenübersicht",
                message=_weekly_summary_text(user, current_time),
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[user.email],
            )
            WeeklySummaryDelivery.objects.create(user=user, week_start=week_start)
        except IntegrityError:
            skipped += 1
            continue
        except Exception:
            failed += 1
            logger.exception("Weekly summary delivery failed for user %s", user.pk)
            continue
        sent += 1

    return {"sent": sent, "failed": failed, "skipped": skipped}


WEEKLY_PREVIEWS_PER_HOUR = 3


def send_weekly_summary_preview(user, *, now=None):
    """Mails this week's summary to the user right away, outside the Monday schedule and without a
    WeeklySummaryDelivery row. Returns an error message, or "" when the mail went out."""
    if not user.email:
        return "Dein Konto hat keine E-Mail-Adresse."
    if count_hit(f"weekly-summary-preview:{user.pk}", 3600) > WEEKLY_PREVIEWS_PER_HOUR:
        return "Du hast die Vorschau gerade schon mehrmals angefordert. Versuche es später noch einmal."
    try:
        send_mail(
            subject="Deine Lunora-Wochenübersicht (Vorschau)",
            message=_weekly_summary_text(user, now or timezone.now()),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[user.email],
        )
    except Exception:
        logger.exception("Weekly summary preview failed for user %s", user.pk)
        return "Die E-Mail konnte nicht gesendet werden."
    return ""


def _display_name(user):
    profile_name = getattr(getattr(user, "profile", None), "display_name", "")
    return profile_name or user.get_full_name() or user.email or user.get_username()


def claim_due_note_activity(user, *, now=None, limit=5):
    """Atomically claim pending mention/comment notifications for one browser notification batch."""
    current_time = now or timezone.now()
    inbox_sources = list(
        NoteActivityNotification.objects.filter(recipient=user)
        .select_related("note", "recipient", "recipient__profile", "actor", "actor__profile")
        .order_by("created_at", "id")
    )
    materialize_note_activity_notifications(inbox_sources)
    try:
        _ = user.profile
    except Profile.DoesNotExist:
        return []

    if not notification_channel_enabled(
        user,
        UserNotification.KIND_NOTE_COMMENT,
        CHANNEL_WEB_PUSH,
    ):
        return []

    with transaction.atomic():
        notifications = list(
            NoteActivityNotification.objects.select_for_update(of=("self",))
            .filter(recipient=user, desktop_notified_at__isnull=True)
            .select_related("note", "actor")
            .order_by("created_at", "id")[:limit]
        )
        if notifications:
            NoteActivityNotification.objects.filter(pk__in=[item.pk for item in notifications]).update(
                desktop_notified_at=current_time
            )

    return [
        {
            "id": f"note-activity-{item.id}",
            "title": _note_activity_title(item),
            "body": item.note.title,
            "url": f"/notes/{item.note_id}/",
        }
        for item in notifications
    ]


def _note_activity_title(item):
    actor_name = _display_name(item.actor) if item.actor else "Jemand"
    if item.kind == NoteActivityNotification.KIND_MENTION:
        return f"{actor_name} hat dich erwähnt"
    return f"{actor_name} hat kommentiert"


def send_note_activity_emails(*, now=None):
    """Send each pending mention/comment email once and leave failed deliveries retryable."""
    current_time = now or timezone.now()
    notifications = list(
        NoteActivityNotification.objects.filter(
            email_notified_at__isnull=True,
            recipient__is_active=True,
            recipient__profile__notify_email=True,
        )
        .exclude(recipient__email="")
        .select_related("note", "recipient", "actor")
        .order_by("created_at", "id")
    )
    notifications = filter_channel_items(
        notifications,
        user_id_getter=lambda notification: notification.recipient_id,
        category="notes",
        channel=CHANNEL_EMAIL,
    )
    materialize_note_activity_notifications(notifications)

    sent = 0
    failed = 0
    for notification in notifications:
        try:
            send_mail(
                subject=f"Lunora: {_note_activity_title(notification)}",
                message=(
                    f"{_note_activity_title(notification)} in der Notiz „{notification.note.title}“.\n\n"
                    f"{notification.excerpt}\n\n"
                    "Öffne Lunora, um die Notiz anzusehen."
                ),
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[notification.recipient.email],
            )
        except Exception:
            failed += 1
            logger.exception("Note activity email delivery failed for notification %s", notification.pk)
            continue

        updated = NoteActivityNotification.objects.filter(
            pk=notification.pk, email_notified_at__isnull=True
        ).update(email_notified_at=current_time)
        sent += int(bool(updated))

    return {"sent": sent, "failed": failed}


def claim_due_event_invitations(user, *, now=None, limit=5):
    """Atomically claim pending calendar event invitations for one browser notification batch."""
    current_time = now or timezone.now()
    inbox_sources = list(
        CalendarEventAttendee.objects.filter(user=user)
        .select_related("event", "user", "user__profile", "invited_by", "invited_by__profile")
        .order_by("created_at", "id")
    )
    materialize_event_invitation_notifications(inbox_sources)
    try:
        _ = user.profile
    except Profile.DoesNotExist:
        return []

    if not notification_channel_enabled(
        user,
        UserNotification.KIND_EVENT_INVITATION,
        CHANNEL_WEB_PUSH,
    ):
        return []

    with transaction.atomic():
        invitations = list(
            CalendarEventAttendee.objects.select_for_update(of=("self",))
            .filter(user=user, desktop_notified_at__isnull=True)
            .select_related("event", "invited_by")
            .order_by("created_at", "id")[:limit]
        )
        if invitations:
            CalendarEventAttendee.objects.filter(pk__in=[item.pk for item in invitations]).update(
                desktop_notified_at=current_time
            )

    return [
        {
            "id": f"event-invite-{item.id}",
            "title": f"Einladung: {item.event.title}",
            "body": format_user_datetime(item.event.start_at, user),
        }
        for item in invitations
    ]


def send_new_invitation_emails(*, now=None):
    """Send each pending calendar invitation email once and leave failed deliveries retryable."""
    current_time = now or timezone.now()
    invitations = list(
        CalendarEventAttendee.objects.filter(
            email_notified_at__isnull=True,
            user__is_active=True,
            user__profile__notify_email=True,
        )
        .exclude(user__email="")
        .select_related("event", "user", "invited_by")
        .order_by("created_at", "id")
    )
    invitations = filter_channel_items(
        invitations,
        user_id_getter=lambda invitation: invitation.user_id,
        category="calendar",
        channel=CHANNEL_EMAIL,
    )
    materialize_event_invitation_notifications(invitations)

    sent = 0
    failed = 0
    for invitation in invitations:
        organizer_name = _display_name(invitation.invited_by) if invitation.invited_by else "Jemand"
        try:
            send_mail(
                subject=f"Lunora: Einladung zu „{invitation.event.title}“",
                message=(
                    f"{organizer_name} hat dich zum Termin „{invitation.event.title}“ eingeladen.\n\n"
                    f"Beginn: {format_user_datetime(invitation.event.start_at, invitation.user)}\n"
                    "Öffne Lunora, um die Einladung anzunehmen oder abzulehnen."
                ),
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[invitation.user.email],
            )
        except Exception:
            failed += 1
            logger.exception("Event invitation email delivery failed for attendee %s", invitation.pk)
            continue

        updated = CalendarEventAttendee.objects.filter(
            pk=invitation.pk, email_notified_at__isnull=True
        ).update(email_notified_at=current_time)
        sent += int(bool(updated))

    return {"sent": sent, "failed": failed}


def send_pending_user_notification_emails(
    *,
    now=None,
    include_note_shares=True,
    include_vocabulary_shares=True,
    include_shopping_shares=True,
    include_expense_groups=True,
    include_weather=True,
    include_task_assignments=True,
    include_habit_reminders=True,
    include_chat_mentions=True,
    include_event_comments=True,
):
    """Send inbox-backed e-mails for notification types without a source delivery column."""
    current_time = now or timezone.now()
    kinds = []
    if include_note_shares:
        kinds += [
            UserNotification.KIND_NOTE_SHARE,
            UserNotification.KIND_NOTE_FOLDER_SHARE,
            UserNotification.KIND_NOTE_REMINDER,
        ]
    if include_vocabulary_shares:
        kinds.append(UserNotification.KIND_VOCABULARY_SHARE)
    if include_shopping_shares:
        kinds += [
            UserNotification.KIND_SHOPPING_SHARE,
            UserNotification.KIND_WHITEBOARD_SHARE,
            UserNotification.KIND_WHITEBOARD_COMMENT,
            UserNotification.KIND_WISH_LIST_SHARE,
            UserNotification.KIND_WISH_PRICE_ALERT,
            UserNotification.KIND_CONTRACT_DEADLINE,
            UserNotification.KIND_BIRTHDAY,
            UserNotification.KIND_LOAN_DUE,
            UserNotification.KIND_SAVED_SEARCH,
        ]
    if include_expense_groups:
        kinds.append(UserNotification.KIND_EXPENSE_GROUP)
    if include_weather:
        kinds.append(UserNotification.KIND_WEATHER_ALERT)
    if include_task_assignments:
        kinds += [
            UserNotification.KIND_TASK_ASSIGNMENT,
            UserNotification.KIND_TASK_COMMENT,
            UserNotification.KIND_TASK_MENTION,
            UserNotification.KIND_TASK_RETURNED,
            UserNotification.KIND_TASK_SHARE,
        ]
    if include_habit_reminders:
        kinds.append(UserNotification.KIND_HABIT_REMINDER)
    if include_chat_mentions:
        kinds.append(UserNotification.KIND_CHAT_MENTION)
    if include_event_comments:
        kinds.append(UserNotification.KIND_EVENT_COMMENT)
    # Security warnings belong to no feature, so no flag can switch them off.
    kinds.append(UserNotification.KIND_SECURITY_ALERT)

    notifications = list(
        UserNotification.objects.filter(
            kind__in=kinds,
            email_notified_at__isnull=True,
            recipient__is_active=True,
        )
        .filter(Q(recipient__profile__notify_email=True) | Q(kind=UserNotification.KIND_SECURITY_ALERT))
        .exclude(recipient__email="")
        .select_related("recipient", "recipient__profile")
        .order_by("created_at", "id")
    )
    preferences = notification_preference_map(notification.recipient_id for notification in notifications)

    sent = 0
    failed = 0
    for notification in notifications:
        if not notification_channel_enabled(
            notification.recipient,
            notification.kind,
            CHANNEL_EMAIL,
            preference_map=preferences,
        ):
            continue
        try:
            send_mail(
                subject=f"Lunora: {notification.title}",
                message=(
                    f"{notification.title}\n\n{notification.body}\n\nÖffne Lunora, um den Hinweis anzusehen."
                ),
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[notification.recipient.email],
            )
        except Exception:
            failed += 1
            logger.exception("Inbox notification email failed for notification %s", notification.pk)
            continue

        updated = UserNotification.objects.filter(
            pk=notification.pk,
            email_notified_at__isnull=True,
        ).update(email_notified_at=current_time)
        sent += int(bool(updated))

    return {"sent": sent, "failed": failed}


def _weekly_summary_text(user, current_time):
    reminders = list(
        CalendarReminder.objects.filter(user=user, is_done=False, event__isnull=True).order_by(
            "due_at", "created_at"
        )[:5]
    )
    unread_messages = unread_total_for_user(user)
    new_note_shares = NoteShare.objects.filter(
        user=user,
        first_opened_at__isnull=True,
        note__deleted_at__isnull=True,
    ).count()

    lines = ["Hallo,", "", "hier ist dein Lunora-Überblick für die kommende Woche.", ""]
    lines.extend(week_summary_lines(user, current_time))

    lines.extend(["", "Offene Erinnerungen:"])
    if reminders:
        for reminder in reminders:
            due_label = format_user_datetime(reminder.due_at, user) if reminder.due_at else "ohne Fälligkeit"
            lines.append(f"- {reminder.title} ({due_label})")
    else:
        lines.append("- Keine offenen Erinnerungen")

    lines.extend(_last_week_lines(user, current_time))

    lines.extend(
        [
            "",
            f"Ungelesene Nachrichten: {unread_messages}",
            f"Neue Notizfreigaben: {new_note_shares}",
            "",
            "Einen ruhigen Start in die Woche wünscht dir Lunora.",
        ]
    )
    return "\n".join(lines)


def _last_week_lines(user, current_time):
    """The weekly summary's look back at the previous Monday-to-Sunday week in the user's timezone:
    tasks done, notes written, habit check-ins, shared expenses and tracked time."""
    from app.services.expenses import euro  # expenses imports this module

    local_now = localtime_for_user(current_time, user)
    this_monday = local_now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(
        days=local_now.weekday()
    )
    start, end = this_monday - timedelta(days=7), this_monday
    facts = []
    if feature_enabled("tasks"):
        done = Task.objects.filter(
            Q(user=user, assignee__isnull=True) | Q(assignee=user),
            completed_at__gte=start,
            completed_at__lt=end,
        ).count()
        if done:
            facts.append(f"- {done} Aufgabe{'n' if done != 1 else ''} erledigt")
    if feature_enabled("notes"):
        written = Note.objects.filter(
            owner=user, deleted_at__isnull=True, created_at__gte=start, created_at__lt=end
        ).count()
        if written:
            facts.append(f"- {written} Notiz{'en' if written != 1 else ''} geschrieben")
    if feature_enabled("tool_habits"):
        checks = HabitCheck.objects.filter(
            habit__owner=user, date__gte=start.date(), date__lt=end.date()
        ).count()
        if checks:
            facts.append(f"- {checks} Gewohnheit{'en' if checks != 1 else ''} abgehakt")
    if feature_enabled("tool_expenses"):
        spent = ExpenseShare.objects.filter(
            user=user,
            expense__is_settlement=False,
            expense__spent_on__gte=start.date(),
            expense__spent_on__lt=end.date(),
        ).aggregate(total=Sum("amount"))["total"]
        if spent:
            facts.append(f"- Dein Anteil an geteilten Ausgaben: {euro(spent)}")

    lines = []
    if facts:
        lines.extend(["", "Deine letzte Woche:", *facts])
    if feature_enabled("tasks"):
        report = time_report(user, "week", start.date(), now=current_time)
        if report["total_seconds"]:
            lines.extend(["", f"Erfasste Zeit letzte Woche: {report['total_label']}"])
            lines.extend(f"- {task['title']} ({task['label']})" for task in report["tasks"][:3])
    return lines


def materialize_due_weather_alerts(user, *, now=None, limit=5):
    """Detect severe weather and persist cooldown-gated notification events."""
    current_time = now or timezone.now()
    notifications = []
    locations = WeatherLocation.objects.filter(user=user).order_by("order", "id")[:limit]
    for location in locations:
        alert = get_weather_alert_for_location(weather_location_to_dict(location))

        if not alert:
            if location.last_alert_kind:
                WeatherLocation.objects.filter(pk=location.pk).update(last_alert_kind="")
            continue

        already_notified_recently = (
            location.last_alert_kind == alert["kind"]
            and location.last_alert_notified_at is not None
            and current_time - location.last_alert_notified_at < WEATHER_ALERT_COOLDOWN
        )
        if already_notified_recently:
            continue

        WeatherLocation.objects.filter(pk=location.pk).update(
            last_alert_kind=alert["kind"], last_alert_notified_at=current_time
        )
        _create_missing_user_notifications(
            [
                {
                    "recipient_id": user.id,
                    "kind": UserNotification.KIND_WEATHER_ALERT,
                    "title": alert["title"],
                    "body": location.label or location.name,
                    "url": "/weather/",
                    "source_key": (
                        f"weather-alert:{location.pk}:{alert['kind']}:"
                        f"{int(current_time.timestamp() // WEATHER_ALERT_COOLDOWN.total_seconds())}"
                    ),
                }
            ]
        )
        notifications.append(
            {
                "id": f"weather-alert-{location.pk}-{alert['kind']}",
                "title": alert["title"],
                "body": location.label or location.name,
                "url": "/weather/",
            }
        )

    return notifications


def materialize_scheduled_weather_alerts(*, now=None):
    profiles = list(
        Profile.objects.filter(
            user__is_active=True,
            user__weather_locations__isnull=False,
        )
        .select_related("user")
        .distinct()
        .order_by("user_id")
    )
    preferences = notification_preference_map(profile.user_id for profile in profiles)
    created = 0
    failed = 0
    for profile in profiles:
        inbox_enabled = notification_channel_enabled(
            profile.user,
            UserNotification.KIND_WEATHER_ALERT,
            CHANNEL_INBOX,
            preference_map=preferences,
        )
        email_enabled = notification_channel_enabled(
            profile.user,
            UserNotification.KIND_WEATHER_ALERT,
            CHANNEL_EMAIL,
            preference_map=preferences,
        )
        web_push_enabled = settings.WEB_PUSH_ENABLED and notification_channel_enabled(
            profile.user,
            UserNotification.KIND_WEATHER_ALERT,
            CHANNEL_WEB_PUSH,
            preference_map=preferences,
        )
        if not inbox_enabled and not email_enabled and not web_push_enabled:
            continue
        try:
            created += len(materialize_due_weather_alerts(profile.user, now=now))
        except Exception:
            failed += 1
            logger.exception("Scheduled weather alert check failed for user %s", profile.user_id)
    return {"created": created, "failed": failed}


def claim_due_weather_alerts(user, *, now=None, limit=5):
    """Claim detected severe-weather alerts for the browser fallback channel."""
    if not notification_channel_enabled(
        user,
        UserNotification.KIND_WEATHER_ALERT,
        CHANNEL_WEB_PUSH,
    ):
        return []
    return materialize_due_weather_alerts(user, now=now, limit=limit)
