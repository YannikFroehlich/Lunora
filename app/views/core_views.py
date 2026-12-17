import json
from urllib.parse import urlencode, urlparse, urlunparse

from django.contrib import messages as django_messages
from django.contrib.auth import logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.core.cache import cache
from django.db import transaction
from django.http import FileResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.safestring import mark_safe
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from app.forms import (
    AppearanceForm,
    AssistantPermissionsForm,
    BookmarkForm,
    CalendarSubscriptionForm,
    CountdownForm,
    DayPlanExceptionForm,
    LoginAlertsForm,
    NotificationCategoryPreferencesForm,
    NotificationPreferencesForm,
    ProfileForm,
    RegionPreferencesForm,
    WeatherPreferencesForm,
    WeekPlanForm,
)
from app.models import AuditLogEntry, Bookmark, Countdown, GoogleCalendarConnection, Profile
from app.services import assistant_access, assistant_clients, audit_log, passkeys, two_factor
from app.services.accounts import account_deletion_blocked_reason, delete_account
from app.services.bookmarks import add_bookmark
from app.services.calendar_service import disable_calendar_feed, reset_calendar_feed_token
from app.services.dashboard import normalize_dashboard_layout, validate_dashboard_layout
from app.services.data_export import export_filename, export_temp_file, write_user_export
from app.services.data_import import import_files
from app.services.google_calendar import (
    GoogleCalendarError,
    disconnect_google_calendar,
    sync_connection_calendars,
)
from app.services.google_calendar import (
    is_configured as google_calendar_configured,
)
from app.services.health import health_report
from app.services.notes import display_name
from app.services.notifications import send_weekly_summary_preview
from app.services.safe_fetch import FetchError
from app.services.school_holidays import refresh_if_due, school_holiday_status
from app.services.storage_quota import storage_summary
from app.services.system_settings import disabled_feature_response, feature_enabled
from app.services.trash import trash_bookmarks
from app.services.user_preferences import format_user_datetime, localtime_for_user
from app.services.user_sessions import (
    active_sessions,
    device_label,
    revoke_other_sessions,
    revoke_session,
    track_session,
)
from app.services.wrapped import available_years, year_in_review
from app.view_models import calendar_subscription_items, get_dashboard_context, get_settings_context
from app.views.calendar_views import handle_subscription_form
from app.views.trash_views import trashed_message


def get_safe_settings_return_url(request):
    """Return the page the user came from before opening settings."""
    fallback_url = reverse("home")
    settings_path = reverse("settings").rstrip("/")
    forbidden_paths = {
        reverse(name).rstrip("/")
        for name in (
            "login",
            "accounts_login",
            "logout",
            "register",
            "password_reset",
            "password_reset_done",
            "password_reset_complete",
        )
    }
    candidates = (
        request.POST.get("return_to"),
        request.GET.get("next"),
        request.META.get("HTTP_REFERER"),
    )

    for candidate in candidates:
        if not candidate:
            continue

        candidate = candidate.strip()
        if not url_has_allowed_host_and_scheme(
            candidate,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            continue

        parsed = urlparse(candidate)
        path = parsed.path or "/"
        normalized_path = path.rstrip("/") or "/"
        if (
            normalized_path == settings_path
            or normalized_path in forbidden_paths
            or normalized_path.startswith("/reset/")
        ):
            continue

        if parsed.netloc:
            candidate = urlunparse(("", "", path, "", parsed.query, parsed.fragment))

        if candidate.startswith("/"):
            return candidate

    return fallback_url


def _settings_section_url(section, return_to):
    allowed_sections = {"appearance", "profile", "calendar", "notifications", "weather", "security", "app"}
    if section not in allowed_sections:
        raise ValueError(f"Unknown settings section: {section}")
    query = urlencode({"next": return_to})
    return f"{reverse('settings')}?{query}#settings-{section}"


def get_or_create_profile(user):
    profile, _created = Profile.objects.get_or_create(
        user=user,
        defaults={"display_name": user.first_name or user.get_username()},
    )
    return profile


@login_required
def home(request):
    profile = get_or_create_profile(request.user)
    context = get_dashboard_context(request.user)
    if profile.dashboard_layout != context["dashboard_layout"]:
        profile.dashboard_layout = context["dashboard_layout"]
        profile.save(update_fields=["dashboard_layout"])
    return render(request, "app/home.html", context)


@login_required
@require_http_methods(["PATCH"])
def dashboard_layout_update(request):
    if not feature_enabled("dashboard_customization"):
        return disabled_feature_response(request, "dashboard_customization", json_response=True)

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse({"ok": False, "error": "Das Layout muss gültiges JSON sein."}, status=400)

    is_valid, error = validate_dashboard_layout(payload)
    if not is_valid:
        return JsonResponse({"ok": False, "error": error}, status=400)

    profile = get_or_create_profile(request.user)
    layout = normalize_dashboard_layout(payload)
    profile.dashboard_layout = layout
    profile.save(update_fields=["dashboard_layout"])
    return JsonResponse({"ok": True, "layout": layout})


@login_required
@require_POST
def dashboard_bookmarks(request):
    form_name = request.POST.get("form_name")
    if form_name == "bookmark_add":
        form = BookmarkForm(request.POST)
        if form.is_valid():
            bookmark, error = add_bookmark(request.user, form)
            if error:
                django_messages.error(request, error)
            else:
                django_messages.success(request, "Lesezeichen hinzugefügt.")
        else:
            django_messages.error(
                request, " ".join(error for errors in form.errors.values() for error in errors)
            )
    elif form_name == "bookmark_delete":
        item = trash_bookmarks(request.user, Bookmark.objects.filter(pk=request.POST.get("bookmark_id") or 0))
        if item is not None:
            trashed_message(request, item, "Lesezeichen in den Papierkorb gelegt.")
    return redirect("home")


MAX_COUNTDOWNS = 12


@login_required
@require_POST
def dashboard_countdowns(request):
    form_name = request.POST.get("form_name")
    if form_name == "countdown_add":
        form = CountdownForm(request.POST, today=localtime_for_user(timezone.now(), request.user).date())
        if Countdown.objects.filter(owner=request.user).count() >= MAX_COUNTDOWNS:
            django_messages.error(request, f"Du kannst höchstens {MAX_COUNTDOWNS} Countdowns anlegen.")
        elif form.is_valid():
            countdown = form.save(commit=False)
            countdown.owner = request.user
            countdown.save()
            django_messages.success(request, "Countdown hinzugefügt.")
        else:
            django_messages.error(
                request, " ".join(error for errors in form.errors.values() for error in errors)
            )
    elif form_name == "countdown_delete":
        Countdown.objects.filter(owner=request.user, pk=request.POST.get("countdown_id") or 0).delete()
    return redirect("home")


@login_required
def settings(request):
    profile = get_or_create_profile(request.user)
    return_to = get_safe_settings_return_url(request)
    form_name = request.POST.get("form_name") if request.method == "POST" else ""
    calendar_feed_enabled = feature_enabled("calendar_feed")
    subscriptions_enabled = feature_enabled("calendar_subscriptions")
    profile_form = ProfileForm(instance=profile)
    appearance_form = AppearanceForm(instance=profile)
    region_form = RegionPreferencesForm(instance=profile)
    notification_form = NotificationPreferencesForm(instance=profile)
    weather_form = WeatherPreferencesForm(instance=profile)
    login_alerts_form = LoginAlertsForm(instance=profile)
    assistant_available = assistant_access.is_configured() and feature_enabled("assistant_access")
    assistant_form = AssistantPermissionsForm(profile=profile)
    week_plan_form = WeekPlanForm(profile=profile)
    day_plan_exception_form = DayPlanExceptionForm(user=request.user)
    notification_preferences_form = NotificationCategoryPreferencesForm(user=request.user)

    if form_name == "profile":
        profile_form = ProfileForm(request.POST, request.FILES, instance=profile)
        if profile_form.is_valid():
            profile = profile_form.save()
            request.user.first_name = profile.display_name
            request.user.save(update_fields=["first_name"])
            django_messages.success(request, "Profil gespeichert.")
            return redirect(_settings_section_url("profile", return_to))
    elif form_name == "appearance":
        appearance_form = AppearanceForm(request.POST, instance=profile)
        if appearance_form.is_valid():
            appearance_form.save()
            django_messages.success(request, "Darstellung gespeichert.")
            return redirect(_settings_section_url("appearance", return_to))
    elif form_name == "region":
        region_form = RegionPreferencesForm(request.POST, instance=profile)
        if region_form.is_valid():
            region_form.save()
            django_messages.success(request, "Sprache & Region gespeichert.")
            return redirect(_settings_section_url("profile", return_to))
    elif form_name in {"calendar_feed_reset", "calendar_feed_disable"}:
        if not calendar_feed_enabled:
            return disabled_feature_response(request, "calendar_feed")
        if form_name == "calendar_feed_reset":
            had_link = bool(profile.calendar_feed_token)
            reset_calendar_feed_token(profile)
            audit_log.record(
                AuditLogEntry.ACTION_CALENDAR_FEED,
                request,
                summary="Abo-Link erneuert" if had_link else "Abo-Link erstellt",
            )
            django_messages.success(
                request,
                "Neuer Abo-Link erstellt. Der alte Link funktioniert nicht mehr."
                if had_link
                else "Abo-Link erstellt.",
            )
        else:
            disable_calendar_feed(profile)
            audit_log.record(AuditLogEntry.ACTION_CALENDAR_FEED, request, summary="Abo-Link deaktiviert")
            django_messages.success(request, "Abo-Link deaktiviert.")
        return redirect(_settings_section_url("calendar", return_to))
    elif form_name == "week_plan":
        week_plan_form = WeekPlanForm(request.POST, profile=profile)
        if week_plan_form.is_valid():
            profile = week_plan_form.save()
            django_messages.success(request, "Wochenplan gespeichert.")
            if profile.school_subdivision:
                try:
                    refresh_if_due(profile.school_subdivision)
                except FetchError as error:
                    django_messages.warning(
                        request,
                        f"Die Schulferien konnten nicht geladen werden: {error} Lunora versucht es später erneut.",
                    )
            return redirect(_settings_section_url("calendar", return_to))
    elif form_name == "day_plan_exception_add":
        day_plan_exception_form = DayPlanExceptionForm(request.POST, user=request.user)
        if day_plan_exception_form.is_valid():
            day_plan_exception_form.save()
            django_messages.success(request, "Ausnahme gespeichert.")
            return redirect(_settings_section_url("calendar", return_to))
    elif form_name == "day_plan_exception_delete":
        request.user.day_plan_exceptions.filter(pk=request.POST.get("exception_id") or 0).delete()
        django_messages.success(request, "Ausnahme gelöscht.")
        return redirect(_settings_section_url("calendar", return_to))
    elif form_name.startswith("calendar_subscription_"):
        if not subscriptions_enabled:
            return disabled_feature_response(request, "calendar_subscriptions")
        handle_subscription_form(request, form_name)
        return redirect(_settings_section_url("calendar", return_to))
    elif form_name == "google_calendar_refresh":
        connection = GoogleCalendarConnection.objects.filter(user=request.user).first()
        if connection is not None:
            try:
                sync_connection_calendars(connection)
            except GoogleCalendarError as error:
                django_messages.error(request, str(error))
            else:
                django_messages.success(
                    request,
                    f"Google-Kalenderliste aktualisiert ({len(connection.calendars or [])} Kalender).",
                )
        return redirect(_settings_section_url("calendar", return_to))
    elif form_name == "google_calendar_disconnect":
        if disconnect_google_calendar(request.user):
            django_messages.success(request, "Verbindung mit Google Kalender getrennt.")
        return redirect(_settings_section_url("calendar", return_to))
    elif form_name == "notifications":
        notification_form = NotificationPreferencesForm(request.POST, instance=profile)
        notification_preferences_form = NotificationCategoryPreferencesForm(
            request.POST,
            user=request.user,
        )
        if notification_form.is_valid() and notification_preferences_form.is_valid():
            with transaction.atomic():
                notification_form.save()
                notification_preferences_form.save()
            django_messages.success(request, "Benachrichtigungseinstellungen gespeichert.")
            return redirect(_settings_section_url("notifications", return_to))
    elif form_name == "weekly_summary_preview":
        error = send_weekly_summary_preview(request.user)
        if error:
            django_messages.error(request, error)
        else:
            django_messages.success(request, f"Die Wochenübersicht wurde an {request.user.email} gesendet.")
        return redirect(_settings_section_url("notifications", return_to))
    elif form_name == "weather":
        weather_form = WeatherPreferencesForm(request.POST, instance=profile)
        if weather_form.is_valid():
            weather_form.save()
            django_messages.success(request, "Wettereinstellungen gespeichert.")
            return redirect(_settings_section_url("weather", return_to))
    elif form_name == "login_alerts":
        login_alerts_form = LoginAlertsForm(request.POST, instance=profile)
        if login_alerts_form.is_valid():
            login_alerts_form.save()
            django_messages.success(request, "Anmelde-Benachrichtigung gespeichert.")
            return redirect(_settings_section_url("security", return_to))
    elif form_name == "assistant_permissions" and assistant_available:
        assistant_form = AssistantPermissionsForm(request.POST, profile=profile)
        if assistant_form.is_valid():
            assistant_form.save()
            django_messages.success(request, "Freigaben für KI-Assistenten gespeichert.")
            return redirect(_settings_section_url("security", return_to))
    elif form_name in ("assistant_client_revoke", "assistant_client_allow") and assistant_available:
        client_pk = request.POST.get("client_id", "")
        if client_pk.isdigit():
            if form_name == "assistant_client_revoke":
                if assistant_clients.revoke_client(request.user, int(client_pk), request):
                    django_messages.success(request, "Assistent getrennt.")
            elif assistant_clients.allow_client(request.user, int(client_pk), request):
                django_messages.success(request, "Assistent wieder zugelassen.")
        return redirect(_settings_section_url("security", return_to))
    elif form_name.startswith("two_factor_"):
        _handle_two_factor_form(request, profile, form_name)
        return redirect(_settings_section_url("security", return_to))
    elif form_name.startswith("passkey_"):
        _handle_passkey_form(request, profile, form_name)
        return redirect(_settings_section_url("security", return_to))
    elif form_name == "session_revoke":
        session_id = request.POST.get("session_id", "")
        if session_id.isdigit() and revoke_session(
            request.user, int(session_id), current_key=request.session.session_key
        ):
            audit_log.record(AuditLogEntry.ACTION_SESSIONS_REVOKED, request, summary="1 Gerät")
            django_messages.success(request, "Gerät abgemeldet.")
        return redirect(_settings_section_url("security", return_to))
    elif form_name == "password_change":
        password_form = PasswordChangeForm(request.user, request.POST)
        if password_form.is_valid():
            user = password_form.save()
            # The others lose their session, like after enabling 2FA; this device stays signed in under a
            # new key. Revoked first, so this device's old key isn't counted as another session.
            signed_out = revoke_other_sessions(user, current_key=request.session.session_key)
            update_session_auth_hash(request, user)
            audit_log.record(AuditLogEntry.ACTION_PASSWORD_CHANGED, request)
            message = "Passwort geändert."
            if signed_out:
                message += f" {signed_out} andere Sitzung(en) abgemeldet."
            django_messages.success(request, message)
        else:
            for errors in password_form.errors.values():
                for error in errors:
                    django_messages.error(request, error)
        return redirect(_settings_section_url("security", return_to))
    elif form_name == "session_revoke_others":
        count = revoke_other_sessions(request.user, current_key=request.session.session_key)
        audit_log.record(
            AuditLogEntry.ACTION_SESSIONS_REVOKED, request, summary=f"Alle anderen ({count} Sitzung(en))"
        )
        django_messages.success(request, f"{count} andere Sitzung(en) abgemeldet.")
        return redirect(_settings_section_url("security", return_to))
    elif form_name == "data_import":
        successes, errors = import_files(
            request.user,
            request.FILES.getlist("files"),
            notes_enabled=feature_enabled("notes"),
            calendar_enabled=feature_enabled("calendar_event_creation"),
        )
        if not successes and not errors:
            errors = ["Bitte wähle mindestens eine Datei aus."]
        for message in successes:
            django_messages.success(request, message)
        for message in errors:
            django_messages.error(request, message)
        return redirect(_settings_section_url("security", return_to))
    elif form_name == "account_delete":
        blocked_reason = account_deletion_blocked_reason(request.user)
        if blocked_reason:
            django_messages.error(request, blocked_reason)
        elif not request.user.check_password(request.POST.get("password", "")):
            django_messages.error(request, "Das Passwort ist falsch. Dein Konto wurde nicht gelöscht.")
        else:
            audit_log.record(AuditLogEntry.ACTION_ACCOUNT_DELETED, request, summary="Selbst gelöscht")
            delete_account(request.user)
            logout(request)
            django_messages.success(request, "Dein Konto und alle zugehörigen Daten wurden gelöscht.")
            return redirect("login")
        return redirect(_settings_section_url("security", return_to))

    setup_secret = request.session.get(TWO_FACTOR_SETUP_SESSION_KEY) if not profile.totp_enabled_at else None
    # Track before listing, so the current device shows up even on its first settings visit.
    track_session(request)
    current_key = request.session.session_key
    setup_uri = two_factor.provisioning_uri(request.user, setup_secret) if setup_secret else ""
    calendar_feed_url = (
        request.build_absolute_uri(reverse("calendar_feed", args=[profile.calendar_feed_token]))
        if profile.calendar_feed_token
        else ""
    )
    context = get_settings_context(notification_form, notification_preferences_form)
    context.update(
        {
            "profile": profile,
            "profile_form": profile_form,
            "appearance_form": appearance_form,
            "region_form": region_form,
            "calendar_feed_url": calendar_feed_url,
            "notification_form": notification_form,
            "notification_preferences_form": notification_preferences_form,
            "weather_form": weather_form,
            "login_alerts_form": login_alerts_form,
            "assistant_available": assistant_available,
            "assistant_form": assistant_form,
            "assistant_activity": assistant_clients.settings_context(request.user)
            if assistant_available
            else None,
            "assistant_mcp_url": request.build_absolute_uri(reverse("assistant_mcp"))
            if assistant_available
            else "",
            "return_to": return_to,
            "calendar_feed_enabled": calendar_feed_enabled,
            "calendar_subscriptions_enabled": subscriptions_enabled,
            "calendar_subscription_form": CalendarSubscriptionForm(user=request.user),
            "week_plan_form": week_plan_form,
            "school_holiday_status": school_holiday_status(
                profile.school_subdivision, localtime_for_user(profile_or_user=request.user).date()
            ),
            "day_plan_exception_form": day_plan_exception_form,
            "day_plan_exceptions": request.user.day_plan_exceptions.filter(
                end_date__gte=localtime_for_user(profile_or_user=request.user).date()
            ),
            "calendar_subscriptions": calendar_subscription_items(request.user)
            if subscriptions_enabled
            else [],
            "google_calendar_configured": google_calendar_configured(),
            "google_calendar_connection": GoogleCalendarConnection.objects.filter(user=request.user).first(),
            "two_factor_enabled": bool(profile.totp_enabled_at),
            "two_factor_recovery_remaining": len(profile.totp_recovery_codes),
            "two_factor_setup_secret": setup_secret,
            "two_factor_setup_uri": setup_uri,
            # The SVG is generated server-side from our own URI, never from user input.
            "two_factor_setup_qr": mark_safe(two_factor.qr_code_svg(setup_uri)) if setup_uri else "",
            "two_factor_new_codes": request.session.pop(TWO_FACTOR_NEW_CODES_SESSION_KEY, None),
            **_passkey_context(request, profile),
            "device_sessions": [
                {
                    "id": row.pk,
                    "label": device_label(row.user_agent),
                    "is_current": row.session_key == current_key,
                    "last_seen": format_user_datetime(row.last_seen_at, request.user),
                    "signed_in": format_user_datetime(row.created_at, request.user),
                }
                for row in active_sessions(request.user)
            ],
            "account_deletion_blocked_reason": account_deletion_blocked_reason(request.user),
            "storage": storage_summary(request.user),
        }
    )
    return render(request, "app/settings.html", context)


DATA_EXPORT_INTERVAL_SECONDS = 120
TWO_FACTOR_SETUP_SESSION_KEY = "two_factor_setup_secret"
TWO_FACTOR_NEW_CODES_SESSION_KEY = "two_factor_new_codes"
PASSKEY_CHALLENGE_SESSION_KEY = "passkey_challenge"


def _handle_two_factor_form(request, profile, form_name):
    session = request.session
    if form_name == "two_factor_setup" and not profile.totp_enabled_at:
        session[TWO_FACTOR_SETUP_SESSION_KEY] = two_factor.generate_secret()
    elif form_name == "two_factor_cancel":
        session.pop(TWO_FACTOR_SETUP_SESSION_KEY, None)
    elif form_name == "two_factor_enable" and session.get(TWO_FACTOR_SETUP_SESSION_KEY):
        codes = two_factor.enable(
            profile, session[TWO_FACTOR_SETUP_SESSION_KEY], request.POST.get("code", "")
        )
        if codes is None:
            django_messages.error(
                request, "Der Code stimmt nicht. Prüfe die Uhrzeit deines Handys und versuche es erneut."
            )
            return
        session.pop(TWO_FACTOR_SETUP_SESSION_KEY, None)
        session[TWO_FACTOR_NEW_CODES_SESSION_KEY] = codes
        audit_log.record(AuditLogEntry.ACTION_TWO_FACTOR_ENABLED, request)
        # Sessions signed in with the password alone would otherwise outlive the switch to 2FA.
        signed_out = revoke_other_sessions(request.user, current_key=session.session_key)
        message = "Zwei-Faktor-Anmeldung aktiviert."
        if signed_out:
            message += f" {signed_out} andere Sitzung(en) abgemeldet."
        django_messages.success(request, message)
    elif form_name in {"two_factor_disable", "two_factor_recovery_codes"} and profile.totp_enabled_at:
        # Re-entering the password keeps someone at an unlocked, signed-in device from switching 2FA off.
        if not request.user.check_password(request.POST.get("password", "")):
            django_messages.error(request, "Das Passwort ist falsch.")
        elif form_name == "two_factor_disable":
            two_factor.disable(profile)
            audit_log.record(AuditLogEntry.ACTION_TWO_FACTOR_DISABLED, request)
            django_messages.success(request, "Zwei-Faktor-Anmeldung deaktiviert.")
        else:
            session[TWO_FACTOR_NEW_CODES_SESSION_KEY] = two_factor.regenerate_recovery_codes(profile)
            audit_log.record(AuditLogEntry.ACTION_RECOVERY_CODES, request)
            django_messages.success(
                request, "Neue Wiederherstellungscodes erstellt. Die alten gelten nicht mehr."
            )


def _passkey_context(request, profile):
    """The user's passkeys plus, while another one fits, the options for creating it."""
    if not profile.totp_enabled_at:
        return {"passkeys": [], "passkey_options": None}
    rows = list(request.user.passkeys.all())
    options = None
    if len(rows) < passkeys.MAX_PASSKEYS:
        # One challenge per session until it is used, so opening settings twice doesn't void a tab.
        challenge = request.session.setdefault(PASSKEY_CHALLENGE_SESSION_KEY, passkeys.new_challenge())
        options = passkeys.registration_options(request.user, challenge, passkeys.relying_party(request)[0])
    return {
        "passkeys": [
            {
                "id": row.pk,
                "name": row.name,
                "created": format_user_datetime(row.created_at, request.user),
                "last_used": format_user_datetime(row.last_used_at, request.user) if row.last_used_at else "",
            }
            for row in rows
        ],
        "passkey_options": options,
    }


def _handle_passkey_form(request, profile, form_name):
    if form_name == "passkey_add" and profile.totp_enabled_at:
        # Popped before checking: every challenge is good for one attempt only.
        challenge = request.session.pop(PASSKEY_CHALLENGE_SESSION_KEY, None)
        if request.user.passkeys.count() >= passkeys.MAX_PASSKEYS:
            django_messages.error(request, f"Mehr als {passkeys.MAX_PASSKEYS} Passkeys sind nicht möglich.")
            return
        rp_id, origin = passkeys.relying_party(request)
        try:
            passkey = passkeys.add_passkey(
                request.user,
                request.POST.get("name") or device_label(request.headers.get("User-Agent", "")),
                request.POST.get("credential", ""),
                challenge=challenge,
                rp_id=rp_id,
                origin=origin,
            )
        except passkeys.PasskeyError:
            django_messages.error(
                request, "Der Passkey konnte nicht hinzugefügt werden. Bitte versuche es erneut."
            )
            return
        audit_log.record(AuditLogEntry.ACTION_PASSKEY_ADDED, request, summary=passkey.name)
        django_messages.success(request, f"Passkey „{passkey.name}“ hinzugefügt.")
    elif form_name == "passkey_delete":
        passkey_id = request.POST.get("passkey_id", "")
        passkey = request.user.passkeys.filter(pk=passkey_id).first() if passkey_id.isdigit() else None
        if passkey is not None:
            passkey.delete()
            audit_log.record(AuditLogEntry.ACTION_PASSKEY_REMOVED, request, summary=passkey.name)
            django_messages.success(request, f"Passkey „{passkey.name}“ entfernt.")
    elif form_name == "passkey_rename":
        passkey_id = request.POST.get("passkey_id", "")
        passkey = request.user.passkeys.filter(pk=passkey_id).first() if passkey_id.isdigit() else None
        name = passkeys.clean_name(request.POST.get("name"))
        if passkey is not None and name and name != passkey.name:
            passkey.name = name
            passkey.save(update_fields=["name"])
            django_messages.success(request, f"Passkey in „{name}“ umbenannt.")


@login_required
def data_export(request):
    # An export can be as large as the user's whole storage quota, so parallel ones would fill the disk.
    if not cache.add(f"data-export:{request.user.pk}", 1, DATA_EXPORT_INTERVAL_SECONDS):
        django_messages.error(
            request, "Ein Export läuft gerade oder ist eben erst fertig geworden. Bitte warte zwei Minuten."
        )
        return redirect("settings")
    archive = export_temp_file()
    write_user_export(request.user, archive)
    audit_log.record(AuditLogEntry.ACTION_DATA_EXPORT, request)
    archive.seek(0)
    response = FileResponse(
        archive, as_attachment=True, filename=export_filename(request.user), content_type="application/zip"
    )
    response["Cache-Control"] = "private, no-store"
    return response


@never_cache
@require_GET
def healthz(request):
    """Public health check: 200 when everything required is fine, 503 otherwise (status words only)."""
    healthy, checks = health_report()
    response = JsonResponse(
        {"status": "ok" if healthy else "error", "checks": checks}, status=200 if healthy else 503
    )
    response["X-Robots-Tag"] = "noindex"
    return response


@login_required
def wrapped(request):
    """Lunora Wrapped: the signed-in user's year in numbers (?year=, default the current year)."""
    current_year = localtime_for_user(profile_or_user=request.user).year
    years = available_years(request.user, current_year)
    try:
        year = int(request.GET.get("year", current_year))
    except ValueError:
        year = current_year
    if year not in years:
        year = current_year
    return render(
        request,
        "app/wrapped.html",
        {
            "active_page": "wrapped",
            "year": year,
            "years": years,
            "is_current_year": year == current_year,
            "slides": year_in_review(request.user, year),
            "display_name": display_name(request.user),
        },
    )
