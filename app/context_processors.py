from django.conf import settings as django_settings
from django.db import OperationalError, ProgrammingError

from app.models import Profile, UserNotification
from app.services.notification_preferences import CHANNEL_INBOX, enabled_notification_kinds
from app.services.system_settings import feature_flags, get_system_settings


def _appearance_from_profile(profile):
    softness = max(0, min(100, profile.background_softness))
    normalized = softness / 100
    return {
        "display_name": profile.display_name,
        "theme": profile.theme,
        "accent_color": profile.accent_color,
        "color_theme": profile.color_theme,
        "theme_strength_ratio": f"{max(0, min(100, profile.theme_strength)) / 100:.2f}",
        "background_softness": softness,
        "background_overlay_alpha": f"{0.14 + normalized * 0.34:.2f}",
        "background_highlight_alpha": f"{0.20 + normalized * 0.28:.2f}",
        "glass_blur": f"{18 + normalized * 18:.0f}px",
        "date_format": profile.date_format,
        "time_format": profile.time_format,
        "timezone_name": profile.timezone_name,
    }


def appearance_settings(request):
    default_profile = Profile(
        display_name="",
        theme="light",
        accent_color="#c2a276",
        color_theme="sand",
        theme_strength=0,
        background_softness=55,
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
        "web_push_enabled": django_settings.WEB_PUSH_ENABLED,
        "web_push_public_key": (
            django_settings.WEB_PUSH_VAPID_PUBLIC_KEY
            if request.user.is_authenticated and django_settings.WEB_PUSH_ENABLED
            else ""
        ),
    }
