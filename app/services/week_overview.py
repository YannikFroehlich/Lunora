"""One week at a glance: events, due tasks and tickets per day plus the habits' weekly progress.

Shared by the "Diese Woche" page (`week_overview` view) and the weekly summary e-mail, so both
always show the same thing. Weeks run Monday to Sunday in the user's timezone.
"""

import re
from datetime import date, datetime, time, timedelta

from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from app.models import CalendarEvent, CalendarEventAttendee, Habit, HabitCheck, Task
from app.services.system_settings import feature_enabled
from app.services.user_preferences import (
    format_user_date,
    format_user_time,
    get_user_zoneinfo,
    localtime_for_user,
)

WEEKDAY_NAMES = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
WEEKDAY_SHORT = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
MONTH_NAMES = (
    "Januar",
    "Februar",
    "März",
    "April",
    "Mai",
    "Juni",
    "Juli",
    "August",
    "September",
    "Oktober",
    "November",
    "Dezember",
)
WEEK_PATTERN = re.compile(r"^(\d{4})-W(\d{1,2})$")
# Open items from before the current week shown above it, at most.
OVERDUE_LIMIT = 10
# How far the page lets you page away from today, in weeks (a year either way).
MAX_WEEK_OFFSET = 53


def week_start_of(day):
    return day - timedelta(days=day.weekday())


def week_param(monday):
    year, week, _weekday = monday.isocalendar()
    return f"{year}-W{week:02d}"


def parse_week(value, today):
    """The Monday of ``?week=`` ("2026-W51" or any date in that week), else of today's week, kept
    within MAX_WEEK_OFFSET weeks of today."""
    current = week_start_of(today)
    value = (value or "").strip()
    monday = None
    match = WEEK_PATTERN.match(value)
    try:
        if match:
            monday = date.fromisocalendar(int(match.group(1)), int(match.group(2)), 1)
        elif value:
            monday = week_start_of(date.fromisoformat(value))
    except ValueError:
        monday = None
    if monday is None or abs((monday - current).days) > MAX_WEEK_OFFSET * 7:
        return current
    return monday


def week_title(monday):
    """The title for a week, such as "14.–20. Dezember 2026" or "28. Dezember 2026 – 3. Januar 2027"."""
    sunday = monday + timedelta(days=6)
    if monday.year != sunday.year:
        return (
            f"{monday.day}. {MONTH_NAMES[monday.month - 1]} {monday.year} – "
            f"{sunday.day}. {MONTH_NAMES[sunday.month - 1]} {sunday.year}"
        )
    if monday.month != sunday.month:
        return f"{monday.day}. {MONTH_NAMES[monday.month - 1]} – {sunday.day}. {MONTH_NAMES[sunday.month - 1]} {sunday.year}"
    return f"{monday.day}.–{sunday.day}. {MONTH_NAMES[sunday.month - 1]} {sunday.year}"


def _bounds(monday, user):
    zone = get_user_zoneinfo(user)
    start = timezone.make_aware(datetime.combine(monday, time.min), zone)
    end = timezone.make_aware(datetime.combine(monday + timedelta(days=7), time.min), zone)
    return start, end


def _week_events(user, start, end):
    events = CalendarEvent.objects.filter(
        Q(user=user)
        | Q(
            attendees__user=user,
            attendees__status__in=(
                CalendarEventAttendee.STATUS_INVITED,
                CalendarEventAttendee.STATUS_ACCEPTED,
            ),
        )
    ).filter(start_at__lt=end, end_at__gt=start)
    if not feature_enabled("calendar_subscriptions"):
        events = events.filter(subscription=None)
    return events.select_related("subscription").distinct().order_by("start_at", "title")


def _event_days(event, user, monday):
    """The week's days an event covers (an all-day event's end is exclusive, so is midnight)."""
    first = localtime_for_user(event.start_at, user).date()
    last_moment = event.end_at - timedelta(microseconds=1) if event.end_at > event.start_at else event.end_at
    last = localtime_for_user(last_moment, user).date()
    day = max(first, monday)
    while day <= min(last, monday + timedelta(days=6)):
        yield day, first, last
        day += timedelta(days=1)


def _event_time(event, user, day, first, last):
    if event.is_all_day:
        return "Ganztägig"
    if first == last:
        return f"{format_user_time(event.start_at, user)}–{format_user_time(event.end_at, user)}"
    if day == first:
        return f"ab {format_user_time(event.start_at, user)}"
    if day == last:
        return f"bis {format_user_time(event.end_at, user)}"
    return "Ganztägig"


def _event_item(event, user, day, first, last):
    if event.subscription_id:
        tone = event.subscription.color
    else:
        tone = CalendarEvent.CATEGORY_TONES.get(event.category, "sand")
    return {
        "title": event.title,
        "time": _event_time(event, user, day, first, last),
        "sort": (not event.is_all_day and day == first, event.start_at),
        "tone": tone,
        "location": event.location,
        "url": reverse("calendar_event_detail", args=[event.pk]),
    }


def _my_tasks(user):
    """Top-level tasks that are the user's to do: their own unassigned ones and those assigned to them."""
    return (
        Task.objects.filter(Q(user=user, assignee__isnull=True) | Q(assignee=user))
        .filter(parent__isnull=True, archived_at__isnull=True)
        .exclude(kind=Task.KIND_EPIC)
        .select_related("task_list")
    )


def _task_item(task, user, now):
    local_due = localtime_for_user(task.due_at, user)
    has_time = local_due.time() not in (time.min, time(23, 59))
    is_ticket = task.number is not None and task.task_list_id is not None
    return {
        "title": task.title,
        "key": task.key if is_ticket else "",
        "is_ticket": is_ticket,
        "is_done": task.is_done,
        "status": dict(Task.STATUS_CHOICES).get(task.stage, "") if is_ticket else "",
        "time": format_user_time(task.due_at, user) if has_time else "",
        "date": format_user_date(task.due_at, user),
        "is_overdue": not task.is_done and task.due_at < now,
        "url": reverse("ticket_detail", args=[task.key]) if is_ticket else reverse("tasks"),
    }


def _habit_rows(user, monday, today):
    habits = list(Habit.objects.filter(owner=user))
    days = [monday + timedelta(days=offset) for offset in range(7)]
    checked = {}
    for habit_id, day in HabitCheck.objects.filter(
        habit__owner=user, date__gte=monday, date__lte=days[-1]
    ).values_list("habit_id", "date"):
        checked.setdefault(habit_id, set()).add(day)
    rows = []
    for habit in habits:
        marks = checked.get(habit.pk, set())
        weekly = habit.cadence == Habit.CADENCE_WEEKLY
        target = 1 if weekly else 7
        done = min(len(marks), target)
        rows.append(
            {
                "title": habit.title,
                "color": habit.color,
                "cadence_label": habit.get_cadence_display(),
                "done": done,
                "target": target,
                "percent": round(done * 100 / target),
                "complete": done >= target,
                "label": ("erledigt" if done else "offen") if weekly else f"{done} von 7 Tagen",
                "days": [
                    {
                        "short": WEEKDAY_SHORT[day.weekday()],
                        "name": WEEKDAY_NAMES[day.weekday()],
                        "checked": day in marks,
                        "is_today": day == today,
                        "is_future": day > today,
                    }
                    for day in days
                ],
            }
        )
    return rows


def week_overview(user, monday, *, now=None):
    """Everything of the week starting ``monday`` for ``user``, grouped by day.

    Areas whose feature flag is off are left out (``show_*`` false). ``overdue`` holds open tasks and
    tickets due before the week, but only for the current week.
    """
    now = now or timezone.now()
    today = localtime_for_user(now, user).date()
    start, end = _bounds(monday, user)
    show_events = True  # the calendar has no feature switch
    show_tasks = feature_enabled("tasks")
    show_habits = feature_enabled("tool_habits")

    days = []
    for offset in range(7):
        day = monday + timedelta(days=offset)
        days.append(
            {
                "date": day,
                "iso": day.isoformat(),
                "name": WEEKDAY_NAMES[day.weekday()],
                "short": WEEKDAY_SHORT[day.weekday()],
                "label": format_user_date(day, user),
                "is_today": day == today,
                "is_past": day < today,
                "events": [],
                "tasks": [],
                "tickets": [],
            }
        )
    by_date = {item["date"]: item for item in days}

    event_count = 0
    if show_events:
        for event in _week_events(user, start, end):
            event_count += 1
            for day, first, last in _event_days(event, user, monday):
                by_date[day]["events"].append(_event_item(event, user, day, first, last))
        for item in days:
            item["events"].sort(key=lambda entry: entry["sort"])

    task_count = ticket_count = 0
    overdue = []
    if show_tasks:
        for task in (
            _my_tasks(user).filter(due_at__gte=start, due_at__lt=end).order_by("is_done", "due_at", "pk")
        ):
            item = _task_item(task, user, now)
            day = localtime_for_user(task.due_at, user).date()
            by_date[day]["tickets" if item["is_ticket"] else "tasks"].append(item)
            if item["is_ticket"]:
                ticket_count += 1
            else:
                task_count += 1
        if start <= now < end:
            overdue = [
                {**_task_item(task, user, now), "show_date": True}
                for task in _my_tasks(user)
                .filter(is_done=False, due_at__lt=start)
                .order_by("due_at", "pk")[:OVERDUE_LIMIT]
            ]

    habits = _habit_rows(user, monday, today) if show_habits else []
    current = week_start_of(today)
    year, week, _weekday = monday.isocalendar()
    return {
        "monday": monday,
        "sunday": monday + timedelta(days=6),
        "week_number": week,
        "year": year,
        "title": week_title(monday),
        "param": week_param(monday),
        "is_current": monday == current,
        "relative": _relative_week(monday, current),
        "previous": week_param(monday - timedelta(days=7)),
        "next": week_param(monday + timedelta(days=7)),
        "has_previous": (current - monday).days < MAX_WEEK_OFFSET * 7,
        "has_next": (monday - current).days < MAX_WEEK_OFFSET * 7,
        "current": week_param(current),
        "days": days,
        "overdue": overdue,
        "habits": habits,
        "show_events": show_events,
        "show_tasks": show_tasks,
        "show_habits": show_habits,
        "event_count": event_count,
        "task_count": task_count,
        "ticket_count": ticket_count,
        "habits_complete": sum(1 for habit in habits if habit["complete"]),
        "is_empty": not (event_count or task_count or ticket_count or overdue),
    }


def _relative_week(monday, current):
    weeks = (monday - current).days // 7
    if weeks == 0:
        return "Diese Woche"
    if weeks == 1:
        return "Nächste Woche"
    if weeks == -1:
        return "Letzte Woche"
    return f"In {weeks} Wochen" if weeks > 0 else f"Vor {-weeks} Wochen"


def week_summary_lines(user, now):
    """The weekly summary e-mail's part about the current week, from the same data as the page:
    the remaining days with their events and due tasks/tickets, overdue items and habits."""
    today = localtime_for_user(now, user).date()
    overview = week_overview(user, week_start_of(today), now=now)
    lines = [f"Diese Woche ({overview['title']}):"]
    listed = False
    for day in overview["days"]:
        if day["is_past"]:
            continue
        entries = [f"  {event['time']} – {event['title']}" for event in day["events"]]
        for item in day["tickets"] + day["tasks"]:
            if item["is_done"]:
                continue
            prefix = f"{item['key']} " if item["key"] else ""
            when = f" ({item['time']})" if item["time"] else ""
            entries.append(f"  Fällig: {prefix}{item['title']}{when}")
        if entries:
            listed = True
            lines.append(f"- {day['name']}, {day['label']}")
            lines.extend(entries)
    if not listed:
        lines.append("- Keine Termine und nichts fällig")
    if overview["overdue"]:
        lines.extend(["", "Überfällig:"])
        for item in overview["overdue"]:
            prefix = f"{item['key']} " if item["key"] else ""
            lines.append(f"- {prefix}{item['title']} (fällig {item['date']})")
    if overview["habits"]:
        lines.extend(["", "Gewohnheiten:"])
        lines.extend(f"- {habit['title']} ({habit['cadence_label'].lower()})" for habit in overview["habits"])
    return lines
