"""What the start page my.yfserver.de shows from Lunora: the signed-in user's next events, open
tickets and unread messages, plus the quick search (YFSRV-48).

The page calls from the browser with Lunora's own session cookie (both live on yfserver.de, so
SameSite=Lax lets it through). There is no shared secret, and nobody sees anyone else's data."""

from functools import wraps

from django.conf import settings
from django.http import JsonResponse
from django.urls import reverse
from django.utils.cache import patch_vary_headers
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from app.services.message_queries import unread_total_for_user
from app.services.system_settings import feature_enabled
from app.services.tasks import dashboard_open_tasks, visible_tasks
from app.services.user_preferences import localtime_for_user
from app.view_models import dashboard_upcoming_events

PORTAL_ROWS = 4


def readable_by_portal(view):
    """Lets the pages in LUNORA_PORTAL_ORIGINS read a GET answer with the user's cookie (CORS)."""

    @wraps(view)
    def wrapped(request, *args, **kwargs):
        response = view(request, *args, **kwargs)
        patch_vary_headers(response, ["Origin"])
        origin = request.headers.get("Origin")
        if request.method == "GET" and origin in settings.LUNORA_PORTAL_ORIGINS:
            response["Access-Control-Allow-Origin"] = origin
            response["Access-Control-Allow-Credentials"] = "true"
        return response

    return wrapped


@readable_by_portal
@never_cache
@require_GET
def portal_overview(request):
    """An area that is switched off is null. Answers 401 instead of redirecting to a login page."""
    user = request.user
    if not user.is_authenticated:
        return JsonResponse({"error": "login"}, status=401)
    now = localtime_for_user(profile_or_user=user)
    tasks = None
    if feature_enabled("tasks"):
        tasks = {
            "count": visible_tasks(user).filter(is_done=False).count(),
            "items": [
                {
                    "title": row["title"],
                    "key": row["task"].key,
                    "detail": row["due_label"] if row["task"].due_at else row["status_name"],
                    "overdue": row["due_state"] == "is-overdue",
                    "url": reverse("ticket_detail", args=[row["task"].key])
                    if row["task"].key
                    else reverse("tasks"),
                }
                for row in dashboard_open_tasks(user, now, limit=PORTAL_ROWS)
            ],
        }
    return JsonResponse(
        {
            "events": [
                {"title": event["title"], "date": event["date"], "time": event["time"]}
                for event in dashboard_upcoming_events(user, now)[:PORTAL_ROWS]
            ],
            "tasks": tasks,
            "unread": unread_total_for_user(user) if feature_enabled("messages") else None,
        }
    )
