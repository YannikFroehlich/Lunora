import calendar
import secrets
from datetime import UTC, datetime, time, timedelta
from urllib.parse import quote, urlparse

from django.db.models import Q
from django.utils import timezone

from app.models import (
    CalendarEvent,
    CalendarEventAttendee,
    CalendarEventComment,
    CalendarReminder,
    Contact,
    UserNotification,
    VacationPeriod,
)
from app.services.system_settings import feature_enabled
from app.services.user_preferences import (
    format_user_date,
    format_user_time,
    get_user_weekday_name,
    get_user_zoneinfo,
    localtime_for_user,
)

# Map search for an event's location; OpenStreetMap needs no API key and sets no tracking cookies.
LOCATION_MAP_SEARCH_URL = "https://www.openstreetmap.org/search?query={query}"
# Upper bound for one availability lookup, so the endpoint can't be used to scan whole calendars.
AVAILABILITY_MAX_SPAN = timedelta(days=31)
AVAILABILITY_MAX_USERS = 50
# "Freien Termin finden": weekdays, working hours in the organizer's time zone, two weeks ahead.
SLOT_COUNT = 3
SLOT_STEP = timedelta(minutes=30)
SLOT_DAY_HOURS = (8, 18)
SLOT_SEARCH_DAYS = 14
SLOT_MAX_DURATION = timedelta(hours=10)

# Subscribers only need recent history; everything ahead is always included.
FEED_LOOKBACK_DAYS = 180
ICS_LINE_LIMIT = 75


def _add_months(value, months):
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return value.replace(year=year, month=month, day=day)


MANUAL_RECURRENCE_MAX_INSTANCES = 366


def expand_manual_recurrence(start_at, frequency, until):
    """Step start_at forward by frequency (DAILY/WEEKLY/MONTHLY/YEARLY) through until.

    Capped at MANUAL_RECURRENCE_MAX_INSTANCES so a manually created series can't
    generate an unbounded number of CalendarEvent rows.
    """
    occurrences = [start_at]
    current = start_at
    while len(occurrences) < MANUAL_RECURRENCE_MAX_INSTANCES:
        if frequency == "DAILY":
            current += timedelta(days=1)
        elif frequency == "WEEKLY":
            current += timedelta(weeks=1)
        elif frequency == "MONTHLY":
            current = _add_months(current, 1)
        elif frequency == "YEARLY":
            current = _add_months(current, 12)
        else:
            break
        if current > until:
            break
        occurrences.append(current)
    return occurrences


EVENT_REMINDER_CHOICES = [
    ("", "Keine"),
    ("0", "Zum Beginn"),
    ("5", "5 Minuten vorher"),
    ("15", "15 Minuten vorher"),
    ("30", "30 Minuten vorher"),
    ("60", "1 Stunde vorher"),
    ("120", "2 Stunden vorher"),
    ("1440", "1 Tag vorher"),
    ("2880", "2 Tage vorher"),
    ("10080", "1 Woche vorher"),
]
EVENT_REMINDER_MINUTES = {int(value) for value, _label in EVENT_REMINDER_CHOICES if value}


def sync_event_reminders(events, *, now=None):
    """Keep one CalendarReminder per event and person (owner plus accepted invitees) at
    ``start - reminder_minutes``, so the existing reminder delivery (inbox, e-mail, Web Push,
    browser) handles events too.

    A reminder whose time moves is re-armed: its notified-at columns are cleared and its inbox row
    goes, so it fires again at the new time. Events that already started are left alone, so an edit
    after the fact doesn't take back a reminder that was delivered.
    """
    current_time = now or timezone.now()
    events = [event for event in events if event.pk and event.start_at > current_time]
    if not events:
        return
    event_ids = [event.pk for event in events]
    existing = {
        (reminder.event_id, reminder.user_id): reminder
        for reminder in CalendarReminder.objects.filter(event_id__in=event_ids)
    }
    accepted = {}
    for event_id, user_id in CalendarEventAttendee.objects.filter(
        event_id__in=event_ids, status=CalendarEventAttendee.STATUS_ACCEPTED
    ).values_list("event_id", "user_id"):
        accepted.setdefault(event_id, set()).add(user_id)

    wanted = {}
    for event in events:
        if event.reminder_minutes is None:
            continue
        due_at = event.start_at - timedelta(minutes=event.reminder_minutes)
        for user_id in {event.user_id, *accepted.get(event.pk, set())}:
            wanted[(event.pk, user_id)] = (event, due_at)

    stale = [reminder.pk for key, reminder in existing.items() if key not in wanted]
    rearmed = []
    for key, (event, due_at) in wanted.items():
        reminder = existing.get(key)
        if reminder is None:
            CalendarReminder.objects.create(
                user_id=key[1], event=event, title=event.title[:180], due_at=due_at
            )
            continue
        changed = []
        if reminder.title != event.title[:180]:
            reminder.title = event.title[:180]
            changed.append("title")
        if reminder.due_at != due_at:
            reminder.due_at = due_at
            reminder.is_done = False
            reminder.email_notified_at = None
            reminder.desktop_notified_at = None
            changed += ["due_at", "is_done", "email_notified_at", "desktop_notified_at"]
            rearmed.append(reminder.pk)
        if changed:
            reminder.save(update_fields=[*changed, "updated_at"])
    if stale or rearmed:
        UserNotification.objects.filter(
            source_key__in=[f"calendar-reminder:{pk}" for pk in [*stale, *rearmed]]
        ).delete()
    if stale:
        CalendarReminder.objects.filter(pk__in=stale).delete()


SERIES_SCOPE_THIS = "this"
SERIES_SCOPE_FOLLOWING = "following"
SERIES_SCOPE_ALL = "all"
SERIES_SCOPE_CHOICES = [
    (SERIES_SCOPE_THIS, "Nur dieser Termin"),
    (SERIES_SCOPE_FOLLOWING, "Dieser und alle folgenden"),
    (SERIES_SCOPE_ALL, "Alle Termine der Serie"),
]


def event_when(user, event):
    """Day and time in words. Never "heute" or "morgen": the app's widget shows it for hours."""
    first = localtime_for_user(event.start_at, user)
    when = f"{get_user_weekday_name(first)}, {format_user_date(first, user)}"
    if event.is_all_day:
        last = localtime_for_user(event.end_at - timedelta(seconds=1), user)
        until = f" bis {format_user_date(last, user)}" if last.date() > first.date() else ""
        return f"{when}{until}, ganztägig"
    return f"{when}, {format_user_time(event.start_at, user)}–{format_user_time(event.end_at, user)}"


def series_scope_events(event, scope):
    """The events an edit or delete of `event` applies to: the event alone, it and the later
    occurrences of its series, or the whole series. Events outside a series only ever cover themselves."""
    if not event.recurrence_id or scope not in {SERIES_SCOPE_FOLLOWING, SERIES_SCOPE_ALL}:
        return CalendarEvent.objects.filter(pk=event.pk)
    events = CalendarEvent.objects.filter(user_id=event.user_id, recurrence_id=event.recurrence_id)
    if scope == SERIES_SCOPE_FOLLOWING:
        events = events.filter(start_at__gte=event.start_at)
    return events


# An event stretched on the time grid keeps at least this length.
EVENT_MIN_DURATION = timedelta(minutes=15)


def move_calendar_event(user, event_id, *, target_date, start_minute=None, end_minute=None):
    """Move the user's own event by drag and drop, or stretch it.

    Dropped onto a day it moves there keeping its time of day and length; dropped onto the time grid
    (`start_minute` after midnight) it gets that start time too, except an all-day event, which only
    changes its day. With `end_minute` its end is set to that minute of `target_date` instead (its
    bottom edge dragged on the time grid). A series occurrence moves alone, like "Nur dieser Termin".
    Returns the event, or None when it isn't the user's or a stretched end wouldn't follow the start.
    """
    event = CalendarEvent.objects.filter(user=user, pk=event_id, subscription=None).first()
    if event is None:
        return None
    times = moved_event_times(event, user, target_date, start_minute=start_minute, end_minute=end_minute)
    if times is None:
        return None
    event.start_at, event.end_at = times
    event.save(update_fields=["start_at", "end_at", "updated_at"])
    sync_event_reminders([event])
    return event


def moved_event_times(event, user, target_date, *, start_minute=None, end_minute=None):
    """The (start_at, end_at) a drop or stretch gives the event (see move_calendar_event), or None."""
    user_timezone = get_user_zoneinfo(user)
    # Local wall-clock arithmetic keeps the time of day and length across daylight-saving changes.
    start = event.start_at.astimezone(user_timezone).replace(tzinfo=None)
    end = event.end_at.astimezone(user_timezone).replace(tzinfo=None)
    day_start = datetime.combine(target_date, time.min)

    if end_minute is not None:
        new_end = day_start + timedelta(minutes=end_minute)
        if event.is_all_day or new_end - start < EVENT_MIN_DURATION:
            return None
        return event.start_at, new_end.replace(tzinfo=user_timezone)
    if start_minute is None or event.is_all_day:
        new_start = datetime.combine(target_date, start.time())
    else:
        new_start = day_start + timedelta(minutes=start_minute)
    return new_start.replace(tzinfo=user_timezone), (new_start + (end - start)).replace(tzinfo=user_timezone)


def reset_calendar_feed_token(profile):
    """Create or rotate the secret subscription token; any previously shared link stops working."""
    profile.calendar_feed_token = secrets.token_urlsafe(32)
    profile.save(update_fields=["calendar_feed_token", "updated_at"])
    return profile.calendar_feed_token


def disable_calendar_feed(profile):
    profile.calendar_feed_token = None
    profile.save(update_fields=["calendar_feed_token", "updated_at"])


def calendar_feed_events(user, *, now=None):
    """Own events plus invitations the user accepted, from FEED_LOOKBACK_DAYS ago onwards. Events of
    subscribed calendars stay out: subscribing to both would show them twice, or loop."""
    current_time = now or timezone.now()
    accepted = Q(attendees__user=user, attendees__status=CalendarEventAttendee.STATUS_ACCEPTED)
    return (
        CalendarEvent.objects.filter(Q(user=user) | accepted)
        .filter(subscription=None)
        .filter(end_at__gte=current_time - timedelta(days=FEED_LOOKBACK_DAYS))
        .select_related("user", "user__profile")
        .distinct()
        .order_by("start_at", "id")
    )


def build_calendar_feed(user, *, calendar_name, now=None):
    """Render the user's events as an RFC 5545 iCalendar document (CRLF line endings, folded lines)."""
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Lunora//Kalender//DE",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_ics_escape(calendar_name)}",
        # Refresh hints; Apple Calendar and Outlook honour them, Google Calendar ignores them.
        "REFRESH-INTERVAL;VALUE=DURATION:PT1H",
        "X-PUBLISHED-TTL:PT1H",
    ]
    for event in calendar_feed_events(user, now=now):
        lines.extend(_ics_event_lines(event))
    if feature_enabled("vacation_planner"):
        current_date = localtime_for_user(now or timezone.now(), user).date()
        for period in VacationPeriod.objects.filter(
            user=user, end_date__gte=current_date - timedelta(days=FEED_LOOKBACK_DAYS)
        ).order_by("start_date", "id"):
            lines.extend(_ics_vacation_lines(period))
    if feature_enabled("tool_contacts"):
        birthdays = Contact.objects.filter(owner=user, birth_day__isnull=False, birth_month__isnull=False)
        for contact in birthdays.order_by("birth_month", "birth_day", "id"):
            lines.extend(_ics_birthday_lines(contact))
    lines.append("END:VCALENDAR")
    return "".join(f"{_ics_fold(line)}\r\n" for line in lines)


def build_event_ics(event):
    """One event as a standalone .ics file to import elsewhere or pass on (METHOD:PUBLISH, so mail
    programs don't treat it as an invitation to answer)."""
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Lunora//Kalender//DE",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        *_ics_event_lines(event),
        "END:VCALENDAR",
    ]
    return "".join(f"{_ics_fold(line)}\r\n" for line in lines)


def _ics_event_lines(event):
    category_label = event.get_category_display()
    summary = event.title
    # Plain appointments and "other" need no label; Google Calendar ignores CATEGORIES.
    if event.category not in (CalendarEvent.CATEGORY_APPOINTMENT, CalendarEvent.CATEGORY_OTHER):
        summary = f"[{category_label}] {summary}"
    lines = [
        "BEGIN:VEVENT",
        f"UID:lunora-event-{event.pk}",
        f"DTSTAMP:{_ics_utc(event.updated_at)}",
        f"LAST-MODIFIED:{_ics_utc(event.updated_at)}",
    ]
    if event.is_all_day:
        # All-day events are stored as local midnights of the creator; end_at is exclusive.
        start_date = localtime_for_user(event.start_at, event.user).date()
        end_date = localtime_for_user(event.end_at, event.user).date()
        if end_date <= start_date:
            end_date = start_date + timedelta(days=1)
        lines.append(f"DTSTART;VALUE=DATE:{start_date:%Y%m%d}")
        lines.append(f"DTEND;VALUE=DATE:{end_date:%Y%m%d}")
    else:
        lines.append(f"DTSTART:{_ics_utc(event.start_at)}")
        lines.append(f"DTEND:{_ics_utc(event.end_at)}")
    lines.append(f"SUMMARY:{_ics_escape(summary)}")
    lines.append(f"CATEGORIES:{_ics_escape(category_label)}")
    if event.location:
        lines.append(f"LOCATION:{_ics_escape(event.location)}")
    if event.description:
        lines.append(f"DESCRIPTION:{_ics_escape(event.description)}")
    lines.append("END:VEVENT")
    return lines


def _ics_vacation_lines(period):
    """A vacation-planner period as an all-day event; DTEND is exclusive, so it is the day after."""
    lines = [
        "BEGIN:VEVENT",
        f"UID:lunora-vacation-{period.pk}",
        f"DTSTAMP:{_ics_utc(period.updated_at)}",
        f"LAST-MODIFIED:{_ics_utc(period.updated_at)}",
        f"DTSTART;VALUE=DATE:{period.start_date:%Y%m%d}",
        f"DTEND;VALUE=DATE:{period.end_date + timedelta(days=1):%Y%m%d}",
        f"SUMMARY:{_ics_escape(period.get_name_display())}",
        "CATEGORIES:Urlaub",
    ]
    if period.notes:
        lines.append(f"DESCRIPTION:{_ics_escape(period.notes)}")
    lines.append("END:VEVENT")
    return lines


def _ics_birthday_lines(contact):
    """An address-book birthday as a yearly all-day event, starting in the birth year (2000, a leap
    year, when it is unknown). A 29 February birthday repeats on the last day of February."""
    start = datetime(contact.birth_year or 2000, contact.birth_month, contact.birth_day).date()
    rule = "RRULE:FREQ=YEARLY"
    if (contact.birth_month, contact.birth_day) == (2, 29):
        rule += ";BYMONTH=2;BYMONTHDAY=-1"
    return [
        "BEGIN:VEVENT",
        f"UID:lunora-birthday-{contact.pk}",
        f"DTSTAMP:{_ics_utc(contact.updated_at)}",
        f"LAST-MODIFIED:{_ics_utc(contact.updated_at)}",
        f"DTSTART;VALUE=DATE:{start:%Y%m%d}",
        f"DTEND;VALUE=DATE:{start + timedelta(days=1):%Y%m%d}",
        rule,
        f"SUMMARY:{_ics_escape(f'Geburtstag: {contact.name}')}",
        "CATEGORIES:Geburtstag",
        "TRANSP:TRANSPARENT",
        "END:VEVENT",
    ]


def _ics_utc(value):
    return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _ics_escape(value):
    value = value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    return value.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n")


def _ics_fold(line):
    """Split a content line into chunks of at most 75 UTF-8 octets without breaking a character."""
    if len(line.encode("utf-8")) <= ICS_LINE_LIMIT:
        return line
    chunks = []
    current = ""
    current_size = 0
    limit = ICS_LINE_LIMIT
    for char in line:
        char_size = len(char.encode("utf-8"))
        if current_size + char_size > limit:
            chunks.append(current)
            current = ""
            current_size = 0
            limit = ICS_LINE_LIMIT - 1  # continuation lines start with one space
        current += char
        current_size += char_size
    chunks.append(current)
    return "\r\n ".join(chunks)


EVENT_COMMENT_MAX_LENGTH = CalendarEventComment._meta.get_field("body").max_length


def can_view_event(event, user):
    """The organizer and everyone invited (whatever they answered) see an event's detail page."""
    return event.user_id == user.pk or event.attendees.filter(user=user).exists()


def event_comment_recipient_ids(event):
    """Who hears about a new comment: the organizer and invitees who haven't declined."""
    ids = set(
        event.attendees.exclude(status=CalendarEventAttendee.STATUS_DECLINED).values_list(
            "user_id", flat=True
        )
    )
    ids.add(event.user_id)
    return ids


def add_event_comment(event, user, body):
    """Comment on an event with invitees; raises ValueError with a German message otherwise."""
    from app.services.notifications import materialize_event_comment_notification

    body = (body or "").strip()
    if not can_view_event(event, user):
        raise ValueError("Diesen Termin gibt es nicht.")
    if not event.attendees.exists():
        raise ValueError("Kommentare gibt es nur bei Terminen mit Eingeladenen.")
    if not body:
        raise ValueError("Bitte schreibe einen Kommentar.")
    if len(body) > EVENT_COMMENT_MAX_LENGTH:
        raise ValueError(f"Ein Kommentar darf höchstens {EVENT_COMMENT_MAX_LENGTH} Zeichen lang sein.")
    comment = CalendarEventComment.objects.create(event=event, author=user, body=body)
    materialize_event_comment_notification(comment)
    return comment


def delete_event_comment(event, user, comment_id):
    """Authors delete their own comments, together with the notifications about them."""
    from app.models import UserNotification

    comment = event.comments.filter(pk=comment_id, author=user).first()
    if comment is None:
        return False
    UserNotification.objects.filter(
        kind=UserNotification.KIND_EVENT_COMMENT, source_key=f"event-comment:{comment.pk}"
    ).delete()
    comment.delete()
    return True


def location_link(location):
    """Where an event's location should link to: the meeting itself for a web address (video calls),
    otherwise a map search. ``None`` for an empty location."""
    location = (location or "").strip()
    if not location:
        return None
    parsed = urlparse(location)
    if parsed.scheme in {"http", "https"} and parsed.netloc and " " not in location:
        return {"url": location, "label": "Online-Termin öffnen", "icon": "fa-video", "is_online": True}
    return {
        "url": LOCATION_MAP_SEARCH_URL.format(query=quote(location, safe="")),
        "label": "Auf der Karte zeigen",
        "icon": "fa-map-location-dot",
        "is_online": False,
    }


def attendee_availability(users, start_at, end_at, *, exclude_event_id=None):
    """Free/busy of ``users`` between ``start_at`` and ``end_at``.

    Only a status per person comes back, never titles or times of their events: own events (those
    of subscribed calendars included, unless that feature is off) and accepted invitations count as
    busy, a booked vacation (when the planner is on) as away.
    ``exclude_event_id`` leaves out the event being edited, which would otherwise always collide.
    """
    users = list(users)
    user_ids = [user.pk for user in users]
    events = _availability_events(start_at, end_at, exclude_event_id)
    busy = set(events.filter(user_id__in=user_ids).values_list("user_id", flat=True))
    busy.update(
        CalendarEventAttendee.objects.filter(
            user_id__in=user_ids,
            status=CalendarEventAttendee.STATUS_ACCEPTED,
            event__in=events,
        ).values_list("user_id", flat=True)
    )
    away = set()
    if feature_enabled("vacation_planner"):
        for user in users:
            zone = get_user_zoneinfo(user)
            first_day = start_at.astimezone(zone).date()
            last_day = (end_at - timedelta(microseconds=1)).astimezone(zone).date()
            if VacationPeriod.objects.filter(
                user=user, start_date__lte=last_day, end_date__gte=first_day
            ).exists():
                away.add(user.pk)
    labels = {"away": "im Urlaub", "busy": "belegt", "free": "frei"}
    result = []
    for user in users:
        status = "away" if user.pk in away else "busy" if user.pk in busy else "free"
        result.append({"id": user.pk, "status": status, "label": labels[status]})
    return result


CONFLICT_LIMIT = 5


def own_conflicts(user, start_at, end_at, *, exclude_event_id=None):
    """The user's own timed events and accepted invitations overlapping a timed event planned between
    the two instants (at most CONFLICT_LIMIT), plus how many there are in all. All-day events stay out:
    a birthday or a holiday would otherwise collide with every appointment that day."""
    accepted = Q(attendees__user=user, attendees__status=CalendarEventAttendee.STATUS_ACCEPTED)
    events = (
        _availability_events(start_at, end_at, exclude_event_id)
        .filter(Q(user=user) | accepted)
        .filter(is_all_day=False)
        .distinct()
        .order_by("start_at", "id")
    )
    total = events.count()
    return list(events[:CONFLICT_LIMIT]), total


def _availability_events(start_at, end_at, exclude_event_id=None):
    """The events that make their owner (and accepted invitees) busy between the two instants."""
    events = CalendarEvent.objects.filter(start_at__lt=end_at, end_at__gt=start_at)
    if not feature_enabled("calendar_subscriptions"):
        events = events.filter(subscription=None)
    if exclude_event_id:
        events = events.exclude(pk=exclude_event_id)
    return events


def free_slots(organizer, users, duration, earliest, *, exclude_event_id=None):
    """The next SLOT_COUNT times, on different weekdays within SLOT_DAY_HOURS of the organizer's
    local time and SLOT_SEARCH_DAYS from `earliest`, at which the organizer and `users` are all free
    for `duration` (busy and away as in attendee_availability). Only start instants come back, never
    anything about the events in the way.
    """
    if duration <= timedelta(0) or duration > SLOT_MAX_DURATION:
        return []
    people = {user.pk: user for user in [organizer, *users]}
    horizon = earliest + timedelta(days=SLOT_SEARCH_DAYS)
    events = _availability_events(earliest, horizon, exclude_event_id)
    blocked = list(events.filter(user_id__in=people).values_list("start_at", "end_at"))
    blocked += CalendarEventAttendee.objects.filter(
        user_id__in=people, status=CalendarEventAttendee.STATUS_ACCEPTED, event__in=events
    ).values_list("event__start_at", "event__end_at")
    if feature_enabled("vacation_planner"):
        first_day = earliest.date() - timedelta(days=1)
        for period in VacationPeriod.objects.filter(
            user_id__in=people, end_date__gte=first_day, start_date__lte=horizon.date() + timedelta(days=1)
        ):
            zone = get_user_zoneinfo(people[period.user_id])
            blocked.append(
                (
                    datetime.combine(period.start_date, time.min, zone),
                    datetime.combine(period.end_date + timedelta(days=1), time.min, zone),
                )
            )

    zone = get_user_zoneinfo(organizer)
    day_start, day_end = SLOT_DAY_HOURS
    candidate = _round_up(earliest.astimezone(zone), SLOT_STEP)
    slots = []
    # ponytail: scans every blocked span per candidate (a few hundred at most in 14 days); sort and
    # bisect if calendars ever get that busy.
    while candidate < horizon and len(slots) < SLOT_COUNT:
        opening = candidate.replace(hour=day_start, minute=0, second=0, microsecond=0)
        closing = candidate.replace(hour=day_end, minute=0, second=0, microsecond=0)
        if candidate.weekday() >= 5 or candidate + duration > closing:
            candidate = _next_morning(candidate, day_start)
            continue
        if candidate < opening:
            candidate = opening
        end = candidate + duration
        clash = max((stop for begin, stop in blocked if begin < end and stop > candidate), default=None)
        if clash is not None:
            candidate = _round_up(clash.astimezone(zone), SLOT_STEP)
            continue
        slots.append((candidate, end))
        # Spread the suggestions over different days, so there is a real choice.
        candidate = _next_morning(candidate, day_start)
    return slots


def _round_up(value, step):
    """`value` (aware, local) moved up to the next multiple of `step` past midnight."""
    midnight = value.replace(hour=0, minute=0, second=0, microsecond=0)
    steps = -(-(value - midnight) // step)
    return midnight + steps * step


def _next_morning(value, hour):
    return (value + timedelta(days=1)).replace(hour=hour, minute=0, second=0, microsecond=0)
