from django.contrib.auth.decorators import login_required
from django.shortcuts import render

from app.services.user_preferences import localtime_for_user
from app.services.week_overview import parse_week, week_overview


@login_required
def week_view(request):
    """The "Diese Woche" page: events, due tasks and tickets per day, habits' progress (?week=2026-W51)."""
    today = localtime_for_user(profile_or_user=request.user).date()
    monday = parse_week(request.GET.get("week"), today)
    return render(
        request,
        "app/week.html",
        {"active_page": "week", "week": week_overview(request.user, monday)},
    )
