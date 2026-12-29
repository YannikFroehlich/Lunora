"""Google Calendar OAuth2 integration for writing events into connected Google calendars.

Hand-rolled on the stdlib HTTP client (urllib) like app/services/oidc.py, with tokens
encrypted at rest via Fernet (cryptography is already installed through pywebpush).
"""

import base64
import hashlib
import json
import secrets
from datetime import date, datetime, time, timedelta
from urllib import error as urlerror
from urllib import parse as urlparse
from urllib import request as urlrequest

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from app.models import CalendarEvent, CalendarSubscription, GoogleCalendarConnection
from app.services.system_settings import feature_enabled
from app.services.user_preferences import get_user_zoneinfo

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
GOOGLE_CALENDAR_API_BASE = "https://www.googleapis.com/calendar/v3"
GOOGLE_SCOPES = (
    "https://www.googleapis.com/auth/calendar.events "
    "https://www.googleapis.com/auth/calendar.calendarlist.readonly"
)
LUNORA_TARGET = "lunora"
GOOGLE_TARGET_PREFIX = "google:"
HTTP_TIMEOUT_SECONDS = 12


class GoogleCalendarError(Exception):
    pass


def is_configured():
    return bool(settings.GOOGLE_CALENDAR_CLIENT_ID and settings.GOOGLE_CALENDAR_CLIENT_SECRET)


def _fernet():
    digest = hashlib.sha256(f"lunora-google-calendar-v1:{settings.SECRET_KEY}".encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_token(token):
    if not token:
        return ""
    return _fernet().encrypt(token.encode("utf-8")).decode("ascii")


def decrypt_token(ciphertext):
    if not ciphertext:
        return ""
    try:
        return _fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except InvalidToken as error:
        raise GoogleCalendarError(
            "Die Google-Kalender-Verbindung ist ungültig. Bitte verbinde Google Kalender in den Einstellungen neu."
        ) from error


def _urlopen(req, timeout=HTTP_TIMEOUT_SECONDS):
    return urlrequest.urlopen(req, timeout=timeout)


def _json_request(url, *, method="GET", headers=None, data=None, error_message):
    request_headers = {"User-Agent": "Lunora", **(headers or {})}
    req = urlrequest.Request(url, data=data, headers=request_headers, method=method)
    try:
        with _urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as response:
            body = response.read().decode("utf-8")
            return json.loads(body) if body else {}
    except urlerror.HTTPError as error:
        body_text = ""
        try:
            body_text = error.read().decode("utf-8", errors="replace")
        except Exception:
            body_text = ""
        if error.code in {401, 403} or "invalid_grant" in body_text:
            raise GoogleCalendarError(
                "Der Zugriff auf Google Kalender ist abgelaufen oder wurde widerrufen. "
                "Bitte verbinde Google Kalender in den Einstellungen neu."
            ) from error
        raise GoogleCalendarError(error_message) from error
    except (urlerror.URLError, TimeoutError, ValueError) as error:
        raise GoogleCalendarError(error_message) from error


def redirect_uri(request):
    return request.build_absolute_uri(reverse("google_calendar_callback"))


def new_oauth_session():
    return {
        "state": secrets.token_urlsafe(32),
        "verifier": secrets.token_urlsafe(64),
    }


def authorization_url(request, oauth_session):
    digest = hashlib.sha256(oauth_session["verifier"].encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    query = urlparse.urlencode(
        {
            "client_id": settings.GOOGLE_CALENDAR_CLIENT_ID,
            "redirect_uri": redirect_uri(request),
            "response_type": "code",
            "scope": GOOGLE_SCOPES,
            "access_type": "offline",
            "prompt": "consent",
            "state": oauth_session["state"],
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    return f"{GOOGLE_AUTH_URL}?{query}"


def exchange_code(request, code, oauth_session):
    payload = urlparse.urlencode(
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri(request),
            "client_id": settings.GOOGLE_CALENDAR_CLIENT_ID,
            "client_secret": settings.GOOGLE_CALENDAR_CLIENT_SECRET,
            "code_verifier": oauth_session["verifier"],
        }
    ).encode("utf-8")
    token_data = _json_request(
        GOOGLE_TOKEN_URL,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=payload,
        error_message="Google Kalender konnte die Verbindung nicht abschließen.",
    )
    access_token = token_data.get("access_token") if isinstance(token_data, dict) else None
    if not isinstance(access_token, str) or not access_token:
        raise GoogleCalendarError("Google Kalender hat kein gültiges Zugriffstoken zurückgegeben.")
    return token_data


def refresh_access_token(connection):
    refresh_token = decrypt_token(connection.refresh_token_encrypted)
    if not refresh_token:
        raise GoogleCalendarError(
            "Kein Refresh-Token vorhanden. Bitte verbinde Google Kalender in den Einstellungen neu."
        )
    payload = urlparse.urlencode(
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": settings.GOOGLE_CALENDAR_CLIENT_ID,
            "client_secret": settings.GOOGLE_CALENDAR_CLIENT_SECRET,
        }
    ).encode("utf-8")
    token_data = _json_request(
        GOOGLE_TOKEN_URL,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=payload,
        error_message="Das Google-Kalender-Token konnte nicht erneuert werden.",
    )
    access_token = token_data.get("access_token") if isinstance(token_data, dict) else None
    if not isinstance(access_token, str) or not access_token:
        raise GoogleCalendarError("Google Kalender hat kein gültiges Zugriffstoken zurückgegeben.")
    expires_in = int(token_data.get("expires_in") or 3600)
    connection.access_token_encrypted = encrypt_token(access_token)
    connection.access_token_expires_at = timezone.now() + timedelta(seconds=max(60, expires_in - 60))
    connection.save(update_fields=["access_token_encrypted", "access_token_expires_at", "updated_at"])
    return access_token


def valid_access_token(connection):
    if (
        connection.access_token_encrypted
        and connection.access_token_expires_at
        and connection.access_token_expires_at > timezone.now() + timedelta(seconds=30)
    ):
        return decrypt_token(connection.access_token_encrypted)
    return refresh_access_token(connection)


def fetch_writable_calendars(access_token):
    url = f"{GOOGLE_CALENDAR_API_BASE}/users/me/calendarList?minAccessRole=writer"
    data = _json_request(
        url,
        headers={"Authorization": f"Bearer {access_token}"},
        error_message="Die Google-Kalenderliste konnte nicht abgerufen werden.",
    )
    items = data.get("items") if isinstance(data, dict) else []
    calendars = []
    account_email = ""
    for item in items or []:
        if not isinstance(item, dict):
            continue
        cal_id = str(item.get("id") or "").strip()
        if not cal_id:
            continue
        is_primary = bool(item.get("primary"))
        summary = str(item.get("summaryOverride") or item.get("summary") or cal_id).strip()
        if is_primary and "@" in cal_id:
            account_email = cal_id
        calendars.append({"id": cal_id, "summary": summary[:120], "primary": is_primary})
    calendars.sort(key=lambda cal: (not cal["primary"], cal["summary"].lower()))
    return account_email, calendars


def connect_google_calendar(request, user, code, oauth_session):
    token_data = exchange_code(request, code, oauth_session)
    access_token = token_data["access_token"]
    refresh_token = token_data.get("refresh_token") or ""
    expires_in = int(token_data.get("expires_in") or 3600)
    account_email, calendars = fetch_writable_calendars(access_token)

    existing = GoogleCalendarConnection.objects.filter(user=user).first()
    if not refresh_token:
        if existing and existing.refresh_token_encrypted:
            refresh_token_encrypted = existing.refresh_token_encrypted
        else:
            raise GoogleCalendarError(
                "Google hat keinen dauerhaften Zugriff (Refresh-Token) erteilt. "
                "Bitte versuche die Verbindung erneut."
            )
    else:
        refresh_token_encrypted = encrypt_token(refresh_token)

    connection, _created = GoogleCalendarConnection.objects.update_or_create(
        user=user,
        defaults={
            "account_email": account_email,
            "refresh_token_encrypted": refresh_token_encrypted,
            "access_token_encrypted": encrypt_token(access_token),
            "access_token_expires_at": timezone.now() + timedelta(seconds=max(60, expires_in - 60)),
            "calendars": calendars,
        },
    )
    ensure_mirrors(connection)
    return connection


def sync_connection_calendars(connection):
    access_token = valid_access_token(connection)
    account_email, calendars = fetch_writable_calendars(access_token)
    update_fields = ["calendars", "updated_at"]
    connection.calendars = calendars
    if account_email and account_email != connection.account_email:
        connection.account_email = account_email
        update_fields.append("account_email")
    connection.save(update_fields=update_fields)
    ensure_mirrors(connection)
    return connection


def disconnect_google_calendar(user):
    connection = GoogleCalendarConnection.objects.filter(user=user).first()
    if connection is None:
        return False
    try:
        token = decrypt_token(connection.refresh_token_encrypted)
        if token:
            payload = urlparse.urlencode({"token": token}).encode("utf-8")
            req = urlrequest.Request(
                GOOGLE_REVOKE_URL,
                data=payload,
                headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "Lunora"},
                method="POST",
            )
            with _urlopen(req, timeout=5):
                pass
    except Exception:
        pass
    connection.delete()
    return True


def _google_calendar_label(calendar_entry):
    summary = str(calendar_entry.get("summary") or "").strip()
    if calendar_entry.get("primary"):
        if summary and "@" not in summary and summary.lower() != "google kalender":
            return f"Google Kalender ({summary})"
        return "Google Kalender"
    return f"Google Kalender – {summary}" if summary else "Google Kalender"


def target_calendar_choices(user):
    choices = [(LUNORA_TARGET, "Lunora")]
    if not user or not getattr(user, "is_authenticated", False):
        return choices
    connection = GoogleCalendarConnection.objects.filter(user=user).first()
    if connection is None:
        return choices
    for entry in connection.calendars or []:
        if not isinstance(entry, dict) or not entry.get("id"):
            continue
        choices.append((f"{GOOGLE_TARGET_PREFIX}{entry['id']}", _google_calendar_label(entry)))
    return choices


def target_calendar_label(user, target_value):
    for value, label in target_calendar_choices(user):
        if value == target_value:
            return label
    return "Google Kalender"


def create_google_event(
    user,
    calendar_id,
    *,
    title,
    start_at,
    end_at,
    is_all_day,
    location="",
    description="",
    reminder_minutes=None,
    repeat="none",
    repeat_until=None,
):
    connection = GoogleCalendarConnection.objects.filter(user=user).first()
    if connection is None:
        raise GoogleCalendarError(
            "Google Kalender ist nicht verbunden. Bitte verbinde ihn zuerst in den Einstellungen."
        )
    allowed_ids = {entry.get("id") for entry in (connection.calendars or []) if isinstance(entry, dict)}
    if calendar_id not in allowed_ids:
        raise GoogleCalendarError("Der gewählte Google Kalender ist nicht mehr verfügbar.")

    user_tz = get_user_zoneinfo(user)
    local_start = start_at.astimezone(user_tz)
    local_end = end_at.astimezone(user_tz)

    event_body = {"summary": title}
    if location:
        event_body["location"] = location
    if description:
        event_body["description"] = description

    if is_all_day:
        event_body["start"] = {"date": local_start.date().isoformat()}
        event_body["end"] = {"date": local_end.date().isoformat()}
    else:
        tz_name = getattr(user_tz, "key", None) or "UTC"
        event_body["start"] = {"dateTime": local_start.isoformat(), "timeZone": tz_name}
        event_body["end"] = {"dateTime": local_end.isoformat(), "timeZone": tz_name}

    if repeat and repeat != "none" and repeat_until is not None:
        event_body["recurrence"] = [f"RRULE:FREQ={repeat};UNTIL={repeat_until.strftime('%Y%m%d')}T235959Z"]

    if reminder_minutes is not None:
        event_body["reminders"] = {
            "useDefault": False,
            "overrides": [{"method": "popup", "minutes": int(reminder_minutes)}],
        }

    access_token = valid_access_token(connection)
    encoded_id = urlparse.quote(calendar_id, safe="")
    url = f"{GOOGLE_CALENDAR_API_BASE}/calendars/{encoded_id}/events"
    return _json_request(
        url,
        method="POST",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        },
        data=json.dumps(event_body).encode("utf-8"),
        error_message="Der Termin konnte nicht im Google Kalender gespeichert werden.",
    )


# --- Mirrors of the connected Google calendars (LUNORA-31) ---------------------------------------
# Every writable calendar of the connection is mirrored as a CalendarSubscription (google_connection
# set, url empty). Its events are CalendarEvent rows whose import_uid is the Google event id and whose
# google_etag is Google's version of it. Unlike iCal subscriptions they can be edited and deleted
# from Lunora: the change goes to Google first (with If-Match, so a change made in Google meanwhile
# is never overwritten) and the mirror row follows.

EVENTS_PAGE_SIZE = 250
MAX_EVENT_PAGES = 20
UNTITLED_EVENT = "(Ohne Titel)"


class GoogleEventConflict(GoogleCalendarError):
    """The event was changed in Google since Lunora last read it."""


class GoogleEventGone(GoogleEventConflict):
    """The event was deleted in Google since Lunora last read it."""


def ensure_mirrors(connection):
    """Create a mirror subscription per calendar of the connection and drop those of calendars that
    are gone (their events with them). Returns the mirrors."""
    wanted = {
        entry["id"]: entry
        for entry in connection.calendars or []
        if isinstance(entry, dict) and entry.get("id")
    }
    existing = {mirror.google_calendar_id: mirror for mirror in connection.mirrors.all()}
    for calendar_id, mirror in existing.items():
        if calendar_id not in wanted:
            mirror.delete()
    mirrors = []
    for calendar_id, entry in wanted.items():
        mirror = existing.get(calendar_id)
        if mirror is None:
            mirror = CalendarSubscription.objects.create(
                user_id=connection.user_id,
                google_connection=connection,
                google_calendar_id=calendar_id,
                name=_google_calendar_label(entry)[:80],
                url="",
                icon="fa-calendar",
                color="blue",
            )
        mirrors.append(mirror)
    return mirrors


def _parse_google_time(value, user_tz):
    """(aware datetime, is_all_day) for a Google start/end object, or None."""
    if not isinstance(value, dict):
        return None
    if value.get("date"):
        try:
            day = date.fromisoformat(str(value["date"]))
        except ValueError:
            return None
        return datetime.combine(day, time.min, tzinfo=user_tz), True
    raw = str(value.get("dateTime") or "")
    try:
        moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=user_tz)
    return moment, False


def google_event_row(user, item, user_tz=None):
    """An unsaved CalendarEvent for a Google event resource, or None for a cancelled or broken one."""
    if not isinstance(item, dict) or item.get("status") == "cancelled" or not item.get("id"):
        return None
    user_tz = user_tz or get_user_zoneinfo(user)
    start = _parse_google_time(item.get("start"), user_tz)
    end = _parse_google_time(item.get("end"), user_tz)
    if start is None or end is None:
        return None
    start_at, is_all_day = start
    end_at = end[0]
    if end_at < start_at:
        end_at = start_at
    title = str(item.get("summary") or "").strip()[:255] or UNTITLED_EVENT
    return CalendarEvent(
        user=user,
        title=title,
        category=CalendarEvent.CATEGORY_OTHER,
        description=str(item.get("description") or "")[:10000],
        location=str(item.get("location") or "").strip()[:255],
        start_at=start_at,
        end_at=end_at,
        is_all_day=is_all_day,
        import_uid=str(item["id"])[:255],
        google_etag=str(item.get("etag") or "")[:255],
    )


def _events_url(calendar_id, event_id=None):
    url = f"{GOOGLE_CALENDAR_API_BASE}/calendars/{urlparse.quote(calendar_id, safe='')}/events"
    if event_id is not None:
        url = f"{url}/{urlparse.quote(event_id, safe='')}"
    return url


def fetch_google_events(access_token, calendar_id, time_min, time_max, *, limit):
    """The calendar's event resources between time_min and time_max, recurring ones expanded."""
    items = []
    page_token = ""
    for _page in range(MAX_EVENT_PAGES):
        query = {
            "singleEvents": "true",
            "orderBy": "startTime",
            "timeMin": time_min.isoformat(),
            "timeMax": time_max.isoformat(),
            "maxResults": EVENTS_PAGE_SIZE,
        }
        if page_token:
            query["pageToken"] = page_token
        data = _json_request(
            f"{_events_url(calendar_id)}?{urlparse.urlencode(query)}",
            headers={"Authorization": f"Bearer {access_token}"},
            error_message="Die Termine aus Google Kalender konnten nicht geladen werden.",
        )
        if not isinstance(data, dict):
            break
        items.extend(item for item in data.get("items") or [] if isinstance(item, dict))
        page_token = str(data.get("nextPageToken") or "")
        if not page_token or len(items) >= limit:
            break
    return items[:limit]


def sync_google_mirror(subscription, *, now):
    """Replace the mirror's events with the calendar's current ones (same window and cap as iCal
    subscriptions). Raises GoogleCalendarError; the caller stores it in last_error."""
    from app.services.calendar_subscriptions import MAX_EVENTS, WINDOW_FUTURE, WINDOW_PAST

    connection = subscription.google_connection
    access_token = valid_access_token(connection)
    items = fetch_google_events(
        access_token,
        subscription.google_calendar_id,
        now - WINDOW_PAST,
        now + WINDOW_FUTURE,
        limit=MAX_EVENTS,
    )
    user_tz = get_user_zoneinfo(subscription.user)
    rows = []
    for item in items:
        row = google_event_row(subscription.user, item, user_tz)
        if row is not None:
            row.subscription = subscription
            rows.append(row)
    return rows


def _event_body(user, *, title, start_at, end_at, is_all_day, location):
    user_tz = get_user_zoneinfo(user)
    local_start = start_at.astimezone(user_tz)
    local_end = end_at.astimezone(user_tz)
    body = {"summary": title, "location": location or ""}
    if is_all_day:
        body["start"] = {"date": local_start.date().isoformat(), "dateTime": None, "timeZone": None}
        body["end"] = {"date": local_end.date().isoformat(), "dateTime": None, "timeZone": None}
    else:
        tz_name = getattr(user_tz, "key", None) or "UTC"
        body["start"] = {"dateTime": local_start.isoformat(), "timeZone": tz_name, "date": None}
        body["end"] = {"dateTime": local_end.isoformat(), "timeZone": tz_name, "date": None}
    return body


def _event_write(event, *, method, body=None):
    """PATCH or DELETE the Google event behind a mirror row. Returns the response JSON."""
    subscription = event.subscription
    if subscription is None or subscription.google_connection_id is None:
        raise GoogleCalendarError("Dieser Termin gehört zu keinem verbundenen Google Kalender.")
    access_token = valid_access_token(subscription.google_connection)
    headers = {"Authorization": f"Bearer {access_token}"}
    if event.google_etag:
        headers["If-Match"] = event.google_etag
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = urlrequest.Request(
        _events_url(subscription.google_calendar_id, event.import_uid),
        data=data,
        headers={"User-Agent": "Lunora", **headers},
        method=method,
    )
    try:
        with _urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as response:
            text = response.read().decode("utf-8")
            return json.loads(text) if text else {}
    except urlerror.HTTPError as error:
        if error.code == 412:
            raise GoogleEventConflict(
                "Der Termin wurde inzwischen in Google Kalender geändert. "
                "Lunora hat den aktuellen Stand geladen – bitte prüfe ihn und versuche es erneut."
            ) from error
        if error.code in {404, 410}:
            raise GoogleEventGone("Der Termin wurde inzwischen in Google Kalender gelöscht.") from error
        if error.code in {401, 403}:
            raise GoogleCalendarError(
                "Der Zugriff auf Google Kalender ist abgelaufen oder wurde widerrufen. "
                "Bitte verbinde Google Kalender in den Einstellungen neu."
            ) from error
        raise GoogleCalendarError("Google Kalender hat die Änderung abgelehnt.") from error
    except (urlerror.URLError, TimeoutError, ValueError) as error:
        raise GoogleCalendarError("Google Kalender ist gerade nicht erreichbar.") from error


def _resync_after_conflict(event):
    from app.services.calendar_subscriptions import sync_subscription

    sync_subscription(event.subscription)


def own_google_event(user, event_id):
    """The user's event in a mirrored Google calendar, which is edited through Google (LUNORA-31)."""
    if not feature_enabled("calendar_subscriptions"):
        return None
    return (
        CalendarEvent.objects.filter(pk=event_id if str(event_id or "").isdigit() else 0, user=user)
        .exclude(subscription__google_connection=None)
        .select_related("subscription__google_connection", "user__profile")
        .first()
    )


def update_google_event(event, *, title, start_at, end_at, is_all_day, location):
    """Write the edit to Google, then to the mirror row. On a conflict the mirror is re-synced and
    GoogleEventConflict raised, so the user sees Google's current version."""
    body = _event_body(
        event.user, title=title, start_at=start_at, end_at=end_at, is_all_day=is_all_day, location=location
    )
    try:
        item = _event_write(event, method="PATCH", body=body)
    except GoogleEventConflict:
        _resync_after_conflict(event)
        raise
    fresh = google_event_row(event.user, item) if isinstance(item, dict) and item.get("id") else None
    if fresh is None:
        event.title, event.start_at, event.end_at = title, start_at, end_at
        event.is_all_day, event.location = is_all_day, location
    else:
        event.title, event.start_at, event.end_at = fresh.title, fresh.start_at, fresh.end_at
        event.is_all_day, event.location = fresh.is_all_day, fresh.location
        event.description, event.google_etag = fresh.description, fresh.google_etag
    event.save()
    return event


def delete_google_event(event):
    """Delete the event in Google and its mirror row. An event already gone in Google only loses
    its mirror row; any other conflict re-syncs and raises GoogleEventConflict."""
    try:
        _event_write(event, method="DELETE")
    except GoogleEventGone:
        pass
    except GoogleEventConflict:
        _resync_after_conflict(event)
        raise
    event.delete()


def mirror_created_event(user, calendar_id, item):
    """Put an event just created in Google into its mirror, so it shows before the next sync."""
    from app.services.calendar_subscriptions import sync_subscription

    mirror = (
        CalendarSubscription.objects.filter(user=user, google_calendar_id=calendar_id)
        .exclude(google_connection=None)
        .select_related("google_connection", "user__profile")
        .first()
    )
    if mirror is None or not isinstance(item, dict):
        return
    if item.get("recurrence"):
        # Google expands the series; a sync fetches its occurrences.
        sync_subscription(mirror)
        return
    row = google_event_row(user, item)
    if row is None:
        return
    row.subscription = mirror
    row.save()
    CalendarSubscription.objects.filter(pk=mirror.pk).update(event_count=F("event_count") + 1)
