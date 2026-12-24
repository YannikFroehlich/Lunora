from contextvars import ContextVar
from dataclasses import dataclass

from django.conf import settings
from django.contrib.sessions.models import Session
from django.db import OperationalError, ProgrammingError
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone

from app.models import SystemSettings
from app.services.tool_catalog import TOOLS

FEATURE_FIELDS = {
    "calendar_event_creation": "calendar_event_creation_enabled",
    "calendar_reminders": "calendar_reminders_enabled",
    "calendar_feed": "calendar_feed_enabled",
    "calendar_subscriptions": "calendar_subscriptions_enabled",
    "messages": "messages_enabled",
    "notes": "notes_enabled",
    "vacation_planner": "vacation_planner_enabled",
    "weather": "weather_enabled",
    "dashboard_customization": "dashboard_customization_enabled",
    "tasks": "tasks_enabled",
    "tools": "tools_enabled",
    "note_public_links": "note_public_links_enabled",
    "docs": "docs_enabled",
    "assistant_access": "assistant_access_enabled",
    "ai_chat": "ai_chat_enabled",
}


FEATURE_LABELS = {
    "calendar_event_creation": "Termin-Erstellung",
    "calendar_reminders": "Erinnerungen",
    "calendar_feed": "Kalender-Abo",
    "calendar_subscriptions": "Externe Kalender",
    "messages": "Nachrichten",
    "notes": "Notizen",
    "vacation_planner": "Urlaubsplaner",
    "weather": "Wetter",
    "dashboard_customization": "Dashboard-Personalisierung",
    "tasks": "Tickets",
    "tools": "Werkzeuge",
    "note_public_links": "Öffentliche Notiz-Links",
    "docs": "Doku",
    "assistant_access": "Zugriff für KI-Assistenten",
    "ai_chat": "KI-Chat",
}


@dataclass(frozen=True)
class DefaultSystemSettings:
    normal_login_enabled: bool = True
    calendar_event_creation_enabled: bool = True
    calendar_reminders_enabled: bool = True
    calendar_feed_enabled: bool = True
    calendar_subscriptions_enabled: bool = True
    messages_enabled: bool = True
    notes_enabled: bool = True
    vacation_planner_enabled: bool = True
    weather_enabled: bool = True
    dashboard_customization_enabled: bool = True
    tasks_enabled: bool = True
    tools_enabled: bool = True
    note_public_links_enabled: bool = True
    docs_enabled: bool = True
    assistant_access_enabled: bool = False
    ai_chat_enabled: bool = True
    disabled_tools: tuple = ()
    user_storage_limit_mb: int = 1024
    updated_by: object = None
    updated_at: object = None


# One request reads the flags a dozen times (views, context processors, partials). Inside a request
# scope (SystemSettingsScopeMiddleware) the row is loaded once; outside one, such as the automations
# loop, every call reads the database, so a switch flipped on /administration/ applies at once.
_request_scope = ContextVar("lunora_system_settings_scope", default=None)


TOOL_FLAG_PREFIX = "tool_"
TOOL_IDS = tuple(tool["id"] for tool in TOOLS)
TOOL_TITLES = {tool["id"]: tool["title"] for tool in TOOLS}


def _tool_for_path(path):
    """The tool a URL belongs to: /tools/<id>/... (ids are the URL segments), plus the retro guest link."""
    if path.startswith("/retro/join/"):
        return "retro"
    if path.startswith("/poker/join/"):
        return "poker"
    parts = path.split("/")
    if len(parts) > 3 and parts[1] == "tools" and parts[2] in TOOL_IDS:
        return parts[2]
    return None


def system_settings_scope(get_response):
    """Middleware: memoize the settings row for the duration of one request."""

    def middleware(request):
        token = _request_scope.set({})
        try:
            return get_response(request)
        finally:
            _request_scope.reset(token)

    return middleware


def tool_switch_gate(get_response):
    """Middleware (after auth, so the 503 page renders like any other): turns away requests to a tool
    switched off on /administration/, one gate instead of a check in every tool view. With the whole
    "tools" switch off the views answer themselves, as before."""

    def middleware(request):
        tool_id = _tool_for_path(request.path_info)
        if (
            tool_id
            and get_system_settings().tools_enabled
            and not feature_enabled(f"{TOOL_FLAG_PREFIX}{tool_id}")
        ):
            wants_json = "/api/" in request.path_info or "application/json" in request.headers.get(
                "Accept", ""
            )
            return disabled_feature_response(
                request, f"{TOOL_FLAG_PREFIX}{tool_id}", json_response=wants_json
            )
        return get_response(request)

    return middleware


def forget_cached_system_settings():
    scope = _request_scope.get()
    if scope is not None:
        scope.clear()


def get_system_settings():
    scope = _request_scope.get()
    if scope and "settings" in scope:
        return scope["settings"]
    try:
        settings_obj, _created = SystemSettings.objects.get_or_create(pk=1)
    except (OperationalError, ProgrammingError):
        return DefaultSystemSettings()
    if scope is not None:
        scope["settings"] = settings_obj
    return settings_obj


def normal_user_login_enabled():
    return get_system_settings().normal_login_enabled


def user_can_login(user):
    if getattr(user, "is_staff", False) or getattr(user, "is_superuser", False):
        return True
    return normal_user_login_enabled()


def _tool_flags(settings_obj):
    disabled = set(settings_obj.disabled_tools or ())
    return {
        f"{TOOL_FLAG_PREFIX}{tool_id}": settings_obj.tools_enabled and tool_id not in disabled
        for tool_id in TOOL_IDS
    }


def _feature_flag(settings_obj, feature_key):
    # A documentation page is a note, opened in the notes editor, so it can't work without that area.
    if feature_key == "docs" and not settings_obj.notes_enabled:
        return False
    # Without a provider there is nothing to talk to, so the chat hides itself everywhere.
    if feature_key == "ai_chat" and not (
        settings.CLOUDFLARE_AI_ACCOUNT_ID and settings.CLOUDFLARE_AI_API_TOKEN
    ):
        return False
    return getattr(settings_obj, FEATURE_FIELDS[feature_key])


def feature_enabled(feature_key):
    """A FEATURE_FIELDS key, or "tool_<id>" for one tool (off whenever "tools" is off)."""
    settings_obj = get_system_settings()
    if feature_key.startswith(TOOL_FLAG_PREFIX):
        return _tool_flags(settings_obj)[feature_key]
    return _feature_flag(settings_obj, feature_key)


def feature_flags():
    settings_obj = get_system_settings()
    return {
        **{feature_key: _feature_flag(settings_obj, feature_key) for feature_key in FEATURE_FIELDS},
        **_tool_flags(settings_obj),
    }


def disabled_feature_response(request, feature_key, *, json_response=False):
    if feature_key.startswith(TOOL_FLAG_PREFIX):
        label = TOOL_TITLES[feature_key.removeprefix(TOOL_FLAG_PREFIX)]
        feature_key = "tools"  # keeps the navigation on "Tools"
    else:
        label = FEATURE_LABELS.get(feature_key, "Diese Funktion")
    message = f"{label} ist vorübergehend deaktiviert."
    if json_response:
        return JsonResponse({"ok": False, "error": message}, status=503)
    return render(
        request,
        "app/feature_unavailable.html",
        {
            "active_page": feature_key,
            "feature_label": label,
            "feature_message": message,
        },
        status=503,
    )


def logout_other_authenticated_sessions(current_session_key):
    # The emergency logout deliberately decodes the whole session table instead of trusting the
    # UserSession index, so it also catches anything that index might have missed.
    active_sessions = Session.objects.filter(expire_date__gte=timezone.now())
    sessions_to_delete = []
    affected_user_ids = set()

    for session in active_sessions:
        if current_session_key and session.session_key == current_session_key:
            continue
        data = session.get_decoded()
        user_id = data.get("_auth_user_id")
        if user_id:
            sessions_to_delete.append(session.session_key)
            affected_user_ids.add(user_id)

    if sessions_to_delete:
        Session.objects.filter(session_key__in=sessions_to_delete).delete()

    return {
        "deleted_sessions": len(sessions_to_delete),
        "affected_users": len(affected_user_ids),
    }
