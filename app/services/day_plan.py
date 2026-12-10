"""Work, school and free days: the weekly plan on the profile plus dated exceptions.

The vacation planner charges vacation only on work days, and the calendar marks every day that
differs from the usual Monday-to-Friday week.
"""

from datetime import timedelta

from app.models import DayPlanException, SchoolHoliday

WORK = DayPlanException.KIND_WORK
SCHOOL = DayPlanException.KIND_SCHOOL
FREE = DayPlanException.KIND_FREE
SCHOOL_HOLIDAYS = DayPlanException.KIND_SCHOOL_HOLIDAYS
KIND_LABELS = dict(DayPlanException.KIND_CHOICES)
DEFAULT_WEEK_PLAN = "wwwwwff"


def _profile(user):
    return getattr(user, "profile", None)


def week_plan(user):
    profile = _profile(user)
    plan = profile.week_plan if profile else DEFAULT_WEEK_PLAN
    return plan if len(plan) == 7 and set(plan) <= {WORK, SCHOOL, FREE} else DEFAULT_WEEK_PLAN


def day_kinds(user, first_day, last_day):
    """{day: "w" | "s" | "f"} for every day from first_day to last_day."""
    return _resolve(user, first_day, last_day)[0]


def _resolve(user, first_day, last_day):
    """The day kinds plus the days on which school holidays turned school into work."""
    plan = week_plan(user)
    holidays = set()
    kinds = {}
    day = first_day
    while day <= last_day:
        kinds[day] = plan[day.weekday()]
        day += timedelta(days=1)
    # The state's school holidays first, so every exception the user entered still wins.
    profile = _profile(user)
    subdivision = profile.school_subdivision if profile else ""
    school_holidays = list(
        SchoolHoliday.objects.filter(
            subdivision=subdivision, start_date__lte=last_day, end_date__gte=first_day
        ).values_list("start_date", "end_date")
        if subdivision
        else []
    )
    for start, end in school_holidays:
        day = max(start, first_day)
        while day <= min(end, last_day):
            if kinds[day] == SCHOOL:
                kinds[day] = WORK
                holidays.add(day)
            day += timedelta(days=1)
    exceptions = DayPlanException.objects.filter(
        user=user, start_date__lte=last_day, end_date__gte=first_day
    ).order_by("created_at", "id")
    for exception in exceptions:  # newest last, so it wins
        day = max(exception.start_date, first_day)
        while day <= min(exception.end_date, last_day):
            if exception.kind != SCHOOL_HOLIDAYS:
                kinds[day] = exception.kind
                holidays.discard(day)
            elif kinds[day] == SCHOOL:
                kinds[day] = WORK
                holidays.add(day)
            day += timedelta(days=1)
    return kinds, holidays


def unusual_days(user, first_day, last_day):
    """{day: kind} for the days whose kind differs from a plain Monday-to-Friday work week, and "h"
    for school days that school holidays turned into work days."""
    kinds, holidays = _resolve(user, first_day, last_day)
    unusual = {day: kind for day, kind in kinds.items() if kind != DEFAULT_WEEK_PLAN[day.weekday()]}
    return unusual | dict.fromkeys(holidays, SCHOOL_HOLIDAYS)
