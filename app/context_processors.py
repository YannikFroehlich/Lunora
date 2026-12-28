from django.conf import settings as django_settings
from django.db import OperationalError, ProgrammingError

from app.models import Profile, UserNotification
from app.services.area_nav import area_bar
from app.services.notification_preferences import CHANNEL_INBOX, enabled_notification_kinds
from app.services.realtime import is_realtime_enabled
from app.services.system_settings import feature_flags, get_system_settings


def _profile_image_url(profile):
    profile_image = getattr(profile, "profile_image", None)
    if not profile_image:
        return ""
    try:
        return profile_image.url
    except ValueError:
        return ""


def _appearance_from_profile(profile):
    return {
        "display_name": profile.display_name,
        "avatar_url": _profile_image_url(profile),
        "theme": profile.theme,
        "date_format": profile.date_format,
        "time_format": profile.time_format,
        "timezone_name": profile.timezone_name,
    }


def appearance_settings(request):
    default_profile = Profile(
        display_name="",
        theme="light",
        date_format="de_numeric",
        time_format="24h",
        timezone_name="Europe/Berlin",
    )

    profile = default_profile
    if request.user.is_authenticated:
        try:
            profile = request.user.profile
        except Profile.DoesNotExist:
            pass

    return {"appearance": _appearance_from_profile(profile)}


def _unread_notification_count(request):
    # Live-update views render several partials with the request, and each render runs this
    # processor; count once per request (views mark things read before they render).
    if not hasattr(request, "_lunora_unread_notifications"):
        try:
            count = UserNotification.objects.filter(
                recipient=request.user,
                kind__in=enabled_notification_kinds(request.user, CHANNEL_INBOX),
                read_at__isnull=True,
            ).count()
        except (OperationalError, ProgrammingError):
            # Keep pages usable while a deployment is between code update and migration.
            count = 0
        request._lunora_unread_notifications = count
    return request._lunora_unread_notifications


def system_settings(request):
    flags = feature_flags()
    unread_notification_count = _unread_notification_count(request) if request.user.is_authenticated else 0

    return {
        "system_settings": get_system_settings(),
        "feature_flags": flags,
        "unread_notification_count": unread_notification_count,
        "title_suffix": django_settings.LUNORA_TITLE_SUFFIX,
        "app_name": django_settings.LUNORA_APP_NAME,
        "sse_enabled": is_realtime_enabled(),
        "web_push_enabled": django_settings.WEB_PUSH_ENABLED,
        "web_push_public_key": (
            django_settings.WEB_PUSH_VAPID_PUBLIC_KEY
            if request.user.is_authenticated and django_settings.WEB_PUSH_ENABLED
            else ""
        ),
    }


def area_navigation(request):
    """`area_bar` for partials/app_tabbar.html: the tabs of the area a page belongs to, if it has any."""
    match = request.resolver_match
    if not match or not request.user.is_authenticated:
        return {}
    return {"area_bar": area_bar(match.url_name, feature_flags())}


# Google's script can read the whole page, so it stays off pages with passwords, codes or secrets.
_NO_ANALYTICS = (
    "login",
    "accounts_login",
    "register",
    "contact_form",
    "password_reset",
    "settings",
    "administration",
)


def analytics(request):
    """Google Analytics for base.html. `analytics_page` is all Google learns about the page: the URL
    name, never the address or title (they can hold names, note titles and ticket keys)."""
    match = request.resolver_match
    if not match or not match.url_name or match.url_name.startswith(_NO_ANALYTICS) or "token" in match.kwargs:
        return {}
    return {"analytics_id": django_settings.GOOGLE_ANALYTICS_ID, "analytics_page": f"/{match.url_name}"}
