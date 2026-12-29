"""What the Android app (android/) needs besides the website it shows: the data behind its home
screen widgets, and a sign-in through the phone's browser (Google refuses to sign in inside apps)."""

import base64
import hashlib
import json
import re
import secrets

from django.contrib.auth import get_user_model, login
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from app.models import ShoppingItem
from app.services.calendar_service import event_when
from app.services.shopping import group_items
from app.services.shopping_lists import note_list_change
from app.services.system_settings import feature_enabled, user_can_login
from app.services.tasks import dashboard_open_tasks, toggle_task
from app.services.user_preferences import localtime_for_user
from app.services.user_sessions import SSO_SID_SESSION_KEY
from app.view_models import attended_events
from app.views.auth_views import _notify_login

APP_PACKAGES = ("de.yfserver.lunora", "de.yfserver.lunora.dev", "de.yfserver.lunora.debug")
CONNECT_SECONDS = 5 * 60
MAX_WIDGET_ROWS = 50
MAX_WIDGET_ACTIONS = 500


def _connect_key(code):
    return f"app-connect:{hashlib.sha256(code.encode()).hexdigest()}"


@never_cache
@login_required
@require_GET
def app_connect(request):
    """Opened by the app in the browser. The button hands a one-time code to the app; it is worth
    nothing without the secret behind `challenge` (as in PKCE), and the link names the app's package,
    so no other app can pick it up."""
    challenge = request.GET.get("challenge", "")
    package = request.GET.get("package", APP_PACKAGES[0])
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", challenge) or package not in APP_PACKAGES:
        return HttpResponseBadRequest("Ungültiger Link. Bitte die Anmeldung in der App neu starten.")
    code = secrets.token_urlsafe(32)
    cache.set(
        _connect_key(code),
        {
            "user_id": request.user.pk,
            "challenge": challenge,
            "sso_sid": request.session.get(SSO_SID_SESSION_KEY, ""),
        },
        CONNECT_SECONDS,
    )
    app_link = f"intent://login?code={code}#Intent;scheme=lunora;package={package};end"
    return render(request, "app/app_connect.html", {"app_link": app_link})


# No CSRF token: the caller has no session yet, and proves itself with code and verifier.
@csrf_exempt
@never_cache
@require_POST
def app_login(request):
    """Trades the one-time code for a session of the app's own."""
    key = _connect_key(request.POST.get("code", ""))
    pending = cache.get(key)
    # delete() is true for one caller only, so two requests can't both use the code.
    if not pending or not cache.delete(key):
        return JsonResponse({"ok": False}, status=403)
    digest = hashlib.sha256(request.POST.get("verifier", "").encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    user = get_user_model().objects.filter(pk=pending["user_id"], is_active=True).first()
    if not secrets.compare_digest(challenge, pending["challenge"]) or not user or not user_can_login(user):
        return JsonResponse({"ok": False}, status=403)
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    if pending["sso_sid"]:
        # So signing out of the yfserver account ends the app's session too.
        request.session[SSO_SID_SESSION_KEY] = pending["sso_sid"]
    return _notify_login(request, JsonResponse({"ok": True}), user)


def _apply_actions(user, actions):
    """Ticks made in the widgets, possibly hours ago without a connection. Each one names the state
    it wants, so sending it twice changes nothing; what is gone by now is skipped."""
    for action in actions:
        if action["kind"] == "shopping" and feature_enabled("tool_shopping"):
            if ShoppingItem.objects.filter(owner=user, pk=action["id"]).update(is_done=action["done"]):
                note_list_change(user.pk)
        elif action["kind"] == "task" and feature_enabled("tasks"):
            toggle_task(user, action["id"], action["done"])


def _posted_actions(request):
    """The posted actions, or None when they aren't what the app sends."""
    try:
        actions = json.loads(request.body)["actions"]
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(actions, list) or len(actions) > MAX_WIDGET_ACTIONS:
        return None
    for action in actions:
        if (
            not isinstance(action, dict)
            or action.get("kind") not in ("shopping", "task")
            or type(action.get("id")) is not int
            or not 0 < action["id"] < 2**63
            or type(action.get("done")) is not bool
        ):
            return None
    return actions


@never_cache
@ensure_csrf_cookie
@require_http_methods(["GET", "POST"])
def app_widgets(request):
    """The user's own shopping list, open tasks and next events; a POST applies ticks first. An area
    that is switched off is null. Answers 401 instead of redirecting, the app has no use for a login page."""
    if not request.user.is_authenticated:
        return JsonResponse({"error": "login"}, status=401)
    if request.method == "POST":
        actions = _posted_actions(request)
        if actions is None:
            return JsonResponse({"error": "actions"}, status=400)
        _apply_actions(request.user, actions)

    shopping = tasks = None
    if feature_enabled("tool_shopping"):
        groups, done = group_items(list(ShoppingItem.objects.filter(owner=request.user)))
        shopping = [
            {
                "id": item.pk,
                "title": item.name,
                "detail": item.quantity,
                "emoji": item.emoji,
                "done": item.is_done,
            }
            for item in [*(item for group in groups for item in group["items"]), *done]
        ]
    if feature_enabled("tasks"):
        now = localtime_for_user(timezone.now(), request.user)
        tasks = [
            {
                "id": task["id"],
                "title": task["title"],
                "detail": task["due_label"] if task["task"].due_at else task["status_name"],
                "overdue": task["due_state"] == "is-overdue",
                "done": False,
            }
            for task in dashboard_open_tasks(request.user, now, limit=MAX_WIDGET_ROWS)
        ]
    upcoming = attended_events(request.user).filter(end_at__gt=timezone.now()).order_by("start_at", "pk")
    events = [
        {"id": event.pk, "title": event.title, "detail": event_when(request.user, event), "done": False}
        for event in upcoming[:MAX_WIDGET_ROWS]
    ]
    return JsonResponse({"shopping": shopping, "tasks": tasks, "events": events})
