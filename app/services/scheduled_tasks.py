import logging
import traceback

from django.utils import timezone

from app.services.audit_log import purge_old_entries
from app.services.bookmarks import check_due_links
from app.services.calendar_subscriptions import sync_due_subscriptions
from app.services.chat import send_due_scheduled_messages
from app.services.expenses import post_due_recurring_expenses
from app.services.global_search import check_saved_searches
from app.services.notifications import (
    materialize_due_birthday_reminders,
    materialize_due_contract_reminders,
    materialize_due_habit_reminders,
    materialize_due_loan_reminders,
    materialize_due_note_reminders,
    send_due_reminder_emails,
    send_due_task_reminder_emails,
    send_new_invitation_emails,
    send_note_activity_emails,
    send_pending_user_notification_emails,
    send_weekly_summaries,
)
from app.services.school_holidays import refresh_due_school_holidays
from app.services.system_settings import feature_enabled
from app.services.trash import purge_expired_trash
from app.services.web_push import (
    materialize_web_push_weather_alerts,
    send_pending_web_push_notifications,
)
from app.services.wishlist import refresh_due_prices

logger = logging.getLogger(__name__)


def _guarded(name, task, **kwargs):
    """Run one step of a pass, so that its failure doesn't cost the later steps their turn."""
    try:
        return task(**kwargs)
    except Exception as error:
        # Type and frames only: an exception text can hold a calendar URL or a push endpoint.
        frames = "".join(traceback.format_tb(error.__traceback__))
        logger.error("Scheduled task %s failed: %s\n%s", name, type(error).__name__, frames)
        return {"sent": 0, "failed": 0, "error": True}


def failed_steps(result):
    """The names of the steps of a run_scheduled_tasks result that raised."""
    return [name for name, step in result.items() if step.get("error")]


def run_scheduled_tasks(*, now=None):
    current_time = now or timezone.now()
    if feature_enabled("calendar_reminders"):
        reminder_result = _guarded("reminder_emails", send_due_reminder_emails, now=current_time)
    else:
        reminder_result = {"sent": 0, "failed": 0, "disabled": True}
    if feature_enabled("calendar_event_creation"):
        invitation_result = _guarded("event_invitation_emails", send_new_invitation_emails, now=current_time)
    else:
        invitation_result = {"sent": 0, "failed": 0, "disabled": True}
    if feature_enabled("notes"):
        note_activity_result = _guarded("note_activity_emails", send_note_activity_emails, now=current_time)
        note_reminder_result = _guarded(
            "note_reminders", lambda: {"created": materialize_due_note_reminders(now=current_time)}
        )
    else:
        note_activity_result = {"sent": 0, "failed": 0, "disabled": True}
        note_reminder_result = {"created": 0, "disabled": True}
    if feature_enabled("tasks"):
        task_reminder_result = _guarded(
            "task_reminder_emails", send_due_task_reminder_emails, now=current_time
        )
    else:
        task_reminder_result = {"sent": 0, "failed": 0, "disabled": True}
    weekly_result = _guarded("weekly_summaries", send_weekly_summaries, now=current_time)
    if feature_enabled("calendar_subscriptions"):
        subscription_result = _guarded("calendar_subscriptions", sync_due_subscriptions, now=current_time)
    else:
        subscription_result = {"synced": 0, "failed": 0, "disabled": True}
    if feature_enabled("weather"):
        weather_push_result = _guarded(
            "weather_push_alerts", materialize_web_push_weather_alerts, now=current_time
        )
    else:
        weather_push_result = {"created": 0, "failed": 0, "disabled": True}
    # Each job hangs on its own tool's switch ("tool_<id>", off whenever "tools" is off).
    habit_reminder_result = (
        _guarded("habit_reminders", lambda: {"created": materialize_due_habit_reminders(now=current_time)})
        if feature_enabled("tool_habits")
        else {"created": 0, "disabled": True}
    )
    recurring_expense_result = (
        _guarded(
            "recurring_expenses",
            lambda: {"created": post_due_recurring_expenses(today=timezone.localdate(current_time))},
        )
        if feature_enabled("tool_expenses")
        else {"created": 0, "disabled": True}
    )
    wish_price_result = (
        _guarded("wish_prices", refresh_due_prices, now=current_time)
        if feature_enabled("tool_wishlist")
        else {"checked": 0, "failed": 0, "disabled": True}
    )
    bookmark_link_result = (
        _guarded("bookmark_links", check_due_links, now=current_time)
        if feature_enabled("tool_bookmarks")
        else {"checked": 0, "unreachable": 0, "disabled": True}
    )
    contract_result = (
        _guarded(
            "contract_reminders", lambda: {"created": materialize_due_contract_reminders(now=current_time)}
        )
        if feature_enabled("tool_contracts")
        else {"created": 0, "disabled": True}
    )
    birthday_result = (
        _guarded(
            "birthday_reminders", lambda: {"created": materialize_due_birthday_reminders(now=current_time)}
        )
        if feature_enabled("tool_contacts")
        else {"created": 0, "disabled": True}
    )
    loan_result = (
        _guarded("loan_reminders", lambda: {"created": materialize_due_loan_reminders(now=current_time)})
        if feature_enabled("tool_loans")
        else {"created": 0, "disabled": True}
    )
    if feature_enabled("messages"):
        scheduled_message_result = _guarded(
            "scheduled_messages", send_due_scheduled_messages, now=current_time
        )
    else:
        scheduled_message_result = {"sent": 0, "skipped": 0, "disabled": True}
    # Before the e-mail and push steps, so a new alert goes out in the same pass.
    saved_search_result = _guarded("saved_searches", check_saved_searches, now=current_time)
    notification_email_result = _guarded(
        "notification_emails",
        send_pending_user_notification_emails,
        now=current_time,
        include_note_shares=feature_enabled("notes"),
        include_vocabulary_shares=feature_enabled("tool_vocabulary"),
        include_shopping_shares=feature_enabled("tool_shopping"),
        include_expense_groups=feature_enabled("tool_expenses"),
        include_weather=feature_enabled("weather"),
        include_task_assignments=feature_enabled("tasks"),
        include_habit_reminders=feature_enabled("tool_habits"),
        include_chat_mentions=feature_enabled("messages"),
        include_event_comments=feature_enabled("calendar_event_creation"),
    )
    web_push_result = _guarded("web_push", send_pending_web_push_notifications, now=current_time)
    audit_log_result = _guarded("audit_log", lambda: {"purged": purge_old_entries(now=current_time)})
    trash_result = _guarded("trash", lambda: {"purged": purge_expired_trash(now=current_time)})
    school_holiday_result = _guarded("school_holidays", refresh_due_school_holidays, now=current_time)
    return {
        "reminder_emails": reminder_result,
        "event_invitation_emails": invitation_result,
        "note_activity_emails": note_activity_result,
        "note_reminders": note_reminder_result,
        "task_reminder_emails": task_reminder_result,
        "weekly_summaries": weekly_result,
        "calendar_subscriptions": subscription_result,
        "weather_push_alerts": weather_push_result,
        "habit_reminders": habit_reminder_result,
        "recurring_expenses": recurring_expense_result,
        "wish_prices": wish_price_result,
        "bookmark_links": bookmark_link_result,
        "contract_reminders": contract_result,
        "birthday_reminders": birthday_result,
        "loan_reminders": loan_result,
        "saved_searches": saved_search_result,
        "scheduled_messages": scheduled_message_result,
        "notification_emails": notification_email_result,
        "web_push": web_push_result,
        "audit_log": audit_log_result,
        "trash": trash_result,
        "school_holidays": school_holiday_result,
    }
