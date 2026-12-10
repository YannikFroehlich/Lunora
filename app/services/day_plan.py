"""Work, school and free days: the weekly plan on the profile plus dated exceptions.

The vacation planner charges vacation only on work days, and the calendar marks every day that
differs from the usual Monday-to-Friday week.
"""

from datetime import timedelta

from app.models import DayPlanException

WORK = DayPlanException.KIND_WORK
SCHOOL = DayPlanException.KIND_SCHOOL
FREE = DayPlanException.KIND_FREE
KIND_LABELS = dict(DayPlanException.KIND_CHOICES)
DEFAULT_WEEK_PLAN = "wwwwwff"


def week_plan(user):
    profile = getattr(user, "profile", None)
    plan = profile.week_plan if profile else DEFAULT_WEEK_PLAN
    return plan if len(plan) == 7 and set(plan) <= set(KIND_LABELS) else DEFAULT_WEEK_PLAN


def day_kinds(user, first_day, last_day):
    """{day: "w" | "s" | "f"} for every day from first_day to last_day."""
    plan = week_plan(user)
    kinds = {}
    day = first_day
    while day <= last_day:
        kinds[day] = plan[day.weekday()]
        day += timedelta(days=1)
    exceptions = DayPlanException.objects.filter(
        user=user, start_date__lte=last_day, end_date__gte=first_day
    ).order_by("created_at", "id")
    for exception in exceptions:  # newest last, so it wins
        day = max(exception.start_date, first_day)
        while day <= min(exception.end_date, last_day):
            kinds[day] = exception.kind
            day += timedelta(days=1)
    return kinds


def unusual_days(user, first_day, last_day):
    """{day: kind} for the days whose kind differs from a plain Monday-to-Friday work week."""
    return {
        day: kind
        for day, kind in day_kinds(user, first_day, last_day).items()
        if kind != DEFAULT_WEEK_PLAN[day.weekday()]
    }
