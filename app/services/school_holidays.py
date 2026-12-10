"""School holidays per federal state from the OpenHolidays API (openholidaysapi.org, open data).

Rows are shared per state in SchoolHoliday. run_automations refreshes every state someone picked
about once a week for this and next year; a failed fetch keeps the old rows and is retried after
RETRY_AFTER at the earliest, so an outage never hammers the API.
"""

import json
from datetime import date, timedelta
from urllib.parse import urlencode

from django.core.cache import cache
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from app.models import Profile, SchoolHoliday, VacationYear
from app.services import safe_fetch

API_URL = "https://openholidaysapi.org/SchoolHolidays"
USER_AGENT = "Lunora-Ferien/1.0"
MAX_RESPONSE_BYTES = 512 * 1024
REFRESH_AFTER = timedelta(days=7)
RETRY_AFTER = timedelta(hours=6)
SUBDIVISIONS = dict(VacationYear.SUBDIVISION_CHOICES)


def fetch_school_holidays(subdivision, first_day, last_day):
    """[(start, end, name)] of the state's school holidays overlapping first_day..last_day.
    Raises safe_fetch.FetchError with a German message on any failure."""
    query = urlencode(
        {
            "countryIsoCode": "DE",
            "subdivisionCode": f"DE-{subdivision}",
            "languageIsoCode": "DE",
            "validFrom": first_day.isoformat(),
            "validTo": last_day.isoformat(),
        }
    )
    body = safe_fetch.fetch(
        f"{API_URL}?{query}",
        lambda response: safe_fetch.read_capped(
            response, MAX_RESPONSE_BYTES, "Die Ferienliste ist unerwartet groß."
        ),
        user_agent=USER_AGENT,
        accept="application/json",
        server="Der Ferien-Server",
    )
    try:
        items = json.loads(body)
        holidays = []
        for item in items:
            start = date.fromisoformat(item["startDate"])
            end = date.fromisoformat(item["endDate"])
            names = {entry.get("language"): entry.get("text") for entry in item.get("name") or []}
            name = (names.get("DE") or next(iter(names.values()), None) or "Ferien").strip()[:160]
            if end >= start:
                holidays.append((start, end, name))
    except (ValueError, TypeError, KeyError, AttributeError):
        raise safe_fetch.FetchError("Der Ferien-Server hat unlesbare Daten geschickt.") from None
    return holidays


def refresh_subdivision(subdivision, *, now=None):
    """Replace the state's rows for this and next year; returns how many periods it has now."""
    now = now or timezone.now()
    first_day = date(timezone.localdate(now).year, 1, 1)
    last_day = date(first_day.year + 1, 12, 31)
    holidays = fetch_school_holidays(subdivision, first_day, last_day)
    with transaction.atomic():
        SchoolHoliday.objects.filter(subdivision=subdivision, end_date__gte=first_day).delete()
        SchoolHoliday.objects.bulk_create(
            SchoolHoliday(subdivision=subdivision, start_date=start, end_date=end, name=name, fetched_at=now)
            for start, end, name in holidays
        )
    return len(holidays)


def refresh_if_due(subdivision, *, now=None):
    """Fetch the state's holidays when they are missing or older than REFRESH_AFTER and no attempt
    was made in the last RETRY_AFTER. True after a fetch, False when nothing was due; FetchError
    propagates."""
    now = now or timezone.now()
    fetched = SchoolHoliday.objects.filter(subdivision=subdivision).aggregate(last=Max("fetched_at"))["last"]
    if fetched and now - fetched < REFRESH_AFTER:
        return False
    if not cache.add(f"school-holidays-attempt:{subdivision}", 1, int(RETRY_AFTER.total_seconds())):
        return False
    refresh_subdivision(subdivision, now=now)
    return True


def refresh_due_school_holidays(*, now=None):
    """The run_automations step: every state a profile picked."""
    refreshed = failed = 0
    subdivisions = Profile.objects.exclude(school_subdivision="").values_list("school_subdivision", flat=True)
    for subdivision in sorted(set(subdivisions) & set(SUBDIVISIONS)):
        try:
            refreshed += refresh_if_due(subdivision, now=now)
        except safe_fetch.FetchError:
            failed += 1
    return {"refreshed": refreshed, "failed": failed}


def school_holiday_status(subdivision, today):
    """What the settings show under the state: the next holidays and when they were loaded."""
    if not subdivision:
        return None
    rows = SchoolHoliday.objects.filter(subdivision=subdivision)
    upcoming = rows.filter(end_date__gte=today).order_by("start_date")[:3]
    return {
        "state": SUBDIVISIONS.get(subdivision, subdivision),
        "upcoming": list(upcoming),
        "fetched_at": rows.aggregate(last=Max("fetched_at"))["last"],
    }
