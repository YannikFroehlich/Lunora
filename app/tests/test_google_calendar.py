import io
import json
from datetime import datetime, timedelta
from unittest.mock import patch
from urllib import error as urlerror
from urllib import parse as urlparse
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from app.forms import CalendarSubscriptionForm
from app.models import CalendarEvent, CalendarSubscription, GoogleCalendarConnection, Profile, TrashedItem
from app.services import ai_chat, google_calendar
from app.services.calendar_subscriptions import sync_subscription
from app.tests.helpers import FakeJsonResponse

User = get_user_model()


@override_settings(
    GOOGLE_CALENDAR_CLIENT_ID="test-client-id",
    GOOGLE_CALENDAR_CLIENT_SECRET="test-client-secret",
)
class GoogleCalendarTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="gcal@example.com",
            email="gcal@example.com",
            password="secret-12345",
        )
        Profile.objects.create(user=self.user, display_name="GCal", timezone_name="Europe/Berlin")
        self.client.login(username="gcal@example.com", password="secret-12345")

    def test_connect_redirects_to_google_oauth_with_pkce_and_state(self):
        response = self.client.get(reverse("google_calendar_connect"))

        self.assertEqual(response.status_code, 302)
        location = response["Location"]
        self.assertTrue(location.startswith(google_calendar.GOOGLE_AUTH_URL))
        query = urlparse.parse_qs(urlparse.urlparse(location).query)
        self.assertEqual(query["client_id"], ["test-client-id"])
        self.assertEqual(query["access_type"], ["offline"])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        oauth_session = self.client.session["google_calendar_oauth"]
        self.assertEqual(query["state"], [oauth_session["state"]])

    def test_callback_stores_encrypted_tokens_and_writable_calendars(self):
        self.client.get(reverse("google_calendar_connect"))
        state = self.client.session["google_calendar_oauth"]["state"]

        responses = [
            FakeJsonResponse(
                {
                    "access_token": "ya29.access",
                    "refresh_token": "1//refresh-secret",
                    "expires_in": 3600,
                }
            ),
            FakeJsonResponse(
                {
                    "items": [
                        {"id": "work@group.calendar.google.com", "summary": "Arbeit", "primary": False},
                        {"id": "alice@gmail.com", "summary": "alice@gmail.com", "primary": True},
                    ]
                }
            ),
        ]

        with patch("app.services.google_calendar._urlopen", side_effect=responses):
            response = self.client.get(
                reverse("google_calendar_callback"), {"state": state, "code": "auth-code-123"}
            )

        self.assertRedirects(response, "/settings/#settings-calendar", fetch_redirect_response=False)
        connection = GoogleCalendarConnection.objects.get(user=self.user)
        self.assertEqual(connection.account_email, "alice@gmail.com")
        self.assertNotIn("1//refresh-secret", connection.refresh_token_encrypted)
        self.assertEqual(
            google_calendar.decrypt_token(connection.refresh_token_encrypted), "1//refresh-secret"
        )
        self.assertEqual(
            [cal["id"] for cal in connection.calendars],
            ["alice@gmail.com", "work@group.calendar.google.com"],
        )

    def test_callback_rejects_mismatched_state(self):
        self.client.get(reverse("google_calendar_connect"))

        response = self.client.get(
            reverse("google_calendar_callback"), {"state": "wrong-state", "code": "auth-code-123"}
        )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].endswith("#settings-calendar"))
        self.assertFalse(GoogleCalendarConnection.objects.filter(user=self.user).exists())

    def test_calendar_page_shows_target_selector_when_connected_and_creates_google_event(self):
        GoogleCalendarConnection.objects.create(
            user=self.user,
            account_email="alice@gmail.com",
            refresh_token_encrypted=google_calendar.encrypt_token("1//refresh-secret"),
            access_token_encrypted=google_calendar.encrypt_token("ya29.valid"),
            access_token_expires_at=timezone.now() + timedelta(hours=1),
            calendars=[
                {"id": "alice@gmail.com", "summary": "alice@gmail.com", "primary": True},
                {"id": "work@group.calendar.google.com", "summary": "Arbeit", "primary": False},
            ],
        )

        page = self.client.get(reverse("calendar"))
        self.assertContains(page, 'name="target_calendar"')
        self.assertContains(page, "Google Kalender")
        self.assertContains(page, "Google Kalender – Arbeit")

        captured = {}

        def fake_urlopen(req, timeout=12):
            captured["url"] = req.full_url
            captured["method"] = req.get_method()
            captured["auth"] = req.headers.get("Authorization")
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return FakeJsonResponse({"id": "evt-1", "summary": "Zahnarzt"})

        with patch("app.services.google_calendar._urlopen", side_effect=fake_urlopen):
            response = self.client.post(
                reverse("calendar"),
                {
                    "form_name": "calendar_event_add",
                    "title": "Zahnarzt",
                    "target_calendar": "google:work@group.calendar.google.com",
                    "event_date": "2026-12-20",
                    "start_time": "10:00",
                    "end_time": "11:00",
                    "category": CalendarEvent.CATEGORY_APPOINTMENT,
                    "location": "Praxis",
                    "repeat": "none",
                },
            )

        self.assertRedirects(response, reverse("calendar"), fetch_redirect_response=False)
        self.assertEqual(CalendarEvent.objects.filter(user=self.user).count(), 0)
        self.assertIn("work%40group.calendar.google.com/events", captured["url"])
        self.assertEqual(captured["method"], "POST")
        self.assertEqual(captured["auth"], "Bearer ya29.valid")
        self.assertEqual(captured["body"]["summary"], "Zahnarzt")
        self.assertEqual(captured["body"]["location"], "Praxis")
        self.assertEqual(captured["body"]["start"]["timeZone"], "Europe/Berlin")

    def test_disconnect_removes_connection(self):
        GoogleCalendarConnection.objects.create(
            user=self.user,
            account_email="alice@gmail.com",
            refresh_token_encrypted=google_calendar.encrypt_token("1//refresh-secret"),
            calendars=[{"id": "alice@gmail.com", "summary": "alice@gmail.com", "primary": True}],
        )

        with patch("app.services.google_calendar._urlopen", return_value=FakeJsonResponse({})):
            response = self.client.post(
                reverse("settings"),
                {"form_name": "google_calendar_disconnect"},
            )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].endswith("#settings-calendar"))
        self.assertFalse(GoogleCalendarConnection.objects.filter(user=self.user).exists())


class FakeHttpError(urlerror.HTTPError):
    def __init__(self, url, code):
        super().__init__(url, code, "error", {}, io.BytesIO(b"{}"))


@override_settings(
    GOOGLE_CALENDAR_CLIENT_ID="test-client-id",
    GOOGLE_CALENDAR_CLIENT_SECRET="test-client-secret",
)
class GoogleCalendarMirrorTests(TestCase):
    """LUNORA-31: connected Google calendars are mirrored, and their events edited through Google."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="mirror@example.com", email="mirror@example.com", password="secret-12345"
        )
        Profile.objects.create(user=self.user, display_name="Mirror", timezone_name="Europe/Berlin")
        self.client.login(username="mirror@example.com", password="secret-12345")
        self.connection = GoogleCalendarConnection.objects.create(
            user=self.user,
            account_email="alice@gmail.com",
            refresh_token_encrypted=google_calendar.encrypt_token("1//refresh-secret"),
            access_token_encrypted=google_calendar.encrypt_token("ya29.valid"),
            access_token_expires_at=timezone.now() + timedelta(hours=1),
            calendars=[
                {"id": "alice@gmail.com", "summary": "alice@gmail.com", "primary": True},
                {"id": "work@group.calendar.google.com", "summary": "Arbeit", "primary": False},
            ],
        )
        self.mirrors = google_calendar.ensure_mirrors(self.connection)
        self.mirror = CalendarSubscription.objects.get(google_calendar_id="alice@gmail.com")
        self.zone = ZoneInfo("Europe/Berlin")

    def _google_item(self, event_id="evt-1", **changes):
        item = {
            "id": event_id,
            "etag": '"etag-1"',
            "status": "confirmed",
            "summary": "Zahnarzt",
            "location": "Praxis",
            "description": "Karte mitbringen",
            "start": {"dateTime": "2026-12-20T10:00:00+01:00", "timeZone": "Europe/Berlin"},
            "end": {"dateTime": "2026-12-20T11:00:00+01:00", "timeZone": "Europe/Berlin"},
        }
        item.update(changes)
        return item

    def _mirror_event(self, **changes):
        fields = {
            "user": self.user,
            "subscription": self.mirror,
            "title": "Zahnarzt",
            "location": "Praxis",
            "start_at": datetime(2026, 12, 20, 10, tzinfo=self.zone),
            "end_at": datetime(2026, 12, 20, 11, tzinfo=self.zone),
            "import_uid": "evt-1",
            "google_etag": '"etag-1"',
            **changes,
        }
        return CalendarEvent.objects.create(**fields)

    def test_mirrors_follow_the_connections_calendars(self):
        self.assertEqual(
            sorted(mirror.name for mirror in self.mirrors), ["Google Kalender", "Google Kalender – Arbeit"]
        )
        self.assertTrue(all(mirror.url == "" for mirror in self.mirrors))

        self.connection.calendars = [{"id": "alice@gmail.com", "summary": "alice@gmail.com", "primary": True}]
        self.connection.save()
        google_calendar.ensure_mirrors(self.connection)

        self.assertEqual(
            list(self.connection.mirrors.values_list("google_calendar_id", flat=True)), ["alice@gmail.com"]
        )

    def test_mirrors_do_not_count_against_the_subscription_limit(self):
        for number in range(9):
            CalendarSubscription.objects.create(
                user=self.user, name=f"Abo {number}", url=f"https://example.com/{number}.ics"
            )
        form = CalendarSubscriptionForm(
            {"name": "Feiertage", "url": "https://example.com/cal.ics"}, user=self.user
        )
        form.is_valid()
        self.assertNotIn("höchstens", str(form.errors))

    def test_sync_upserts_events_by_google_id_and_drops_cancelled_ones(self):
        existing = self._mirror_event(title="Alt", google_etag='"etag-0"')
        gone = self._mirror_event(import_uid="evt-gone", title="Abgesagt")
        payload = {
            "items": [
                self._google_item(),
                self._google_item(
                    "evt-2",
                    summary="",
                    start={"date": "2026-12-24"},
                    end={"date": "2026-12-25"},
                ),
                self._google_item("evt-3", status="cancelled"),
            ]
        }
        captured = {}

        def fake_urlopen(req, timeout=12):
            captured["url"] = req.full_url
            return FakeJsonResponse(payload)

        with patch("app.services.google_calendar._urlopen", side_effect=fake_urlopen):
            self.assertTrue(sync_subscription(self.mirror))

        self.assertIn("singleEvents=true", captured["url"])
        existing.refresh_from_db()
        self.assertEqual(existing.title, "Zahnarzt")
        self.assertEqual(existing.description, "Karte mitbringen")
        self.assertEqual(existing.google_etag, '"etag-1"')
        self.assertFalse(CalendarEvent.objects.filter(pk=gone.pk).exists())
        all_day = CalendarEvent.objects.get(import_uid="evt-2")
        self.assertTrue(all_day.is_all_day)
        self.assertEqual(all_day.title, "(Ohne Titel)")
        self.assertEqual(all_day.start_at, datetime(2026, 12, 24, tzinfo=self.zone))
        self.assertEqual(all_day.end_at, datetime(2026, 12, 25, tzinfo=self.zone))
        self.assertFalse(CalendarEvent.objects.filter(import_uid="evt-3").exists())
        self.mirror.refresh_from_db()
        self.assertEqual(self.mirror.event_count, 2)
        self.assertEqual(self.mirror.last_error, "")

    def test_sync_failure_keeps_events_and_stores_the_message(self):
        event = self._mirror_event()

        with patch(
            "app.services.google_calendar._urlopen",
            side_effect=FakeHttpError("https://www.googleapis.com/x", 401),
        ):
            self.assertFalse(sync_subscription(self.mirror))

        self.assertTrue(CalendarEvent.objects.filter(pk=event.pk).exists())
        self.mirror.refresh_from_db()
        self.assertIn("neu", self.mirror.last_error)

    def test_editing_a_google_event_patches_google_with_if_match(self):
        event = self._mirror_event()
        captured = {}

        def fake_urlopen(req, timeout=12):
            captured["url"] = req.full_url
            captured["method"] = req.get_method()
            captured["if_match"] = req.headers.get("If-match")
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return FakeJsonResponse(
                self._google_item(
                    summary="Zahnarzt (verschoben)",
                    etag='"etag-2"',
                    start={"dateTime": "2026-12-21T14:00:00+01:00"},
                    end={"dateTime": "2026-12-21T15:00:00+01:00"},
                )
            )

        with patch("app.services.google_calendar._urlopen", side_effect=fake_urlopen):
            response = self.client.post(
                reverse("calendar"),
                {
                    "form_name": "calendar_event_edit",
                    "event_id": event.pk,
                    "title": "Zahnarzt (verschoben)",
                    "event_date": "2026-12-21",
                    "start_time": "14:00",
                    "end_time": "15:00",
                    "category": CalendarEvent.CATEGORY_OTHER,
                    "location": "Praxis",
                },
            )

        self.assertRedirects(response, reverse("calendar"), fetch_redirect_response=False)
        self.assertEqual(captured["method"], "PATCH")
        self.assertTrue(captured["url"].endswith("/calendars/alice%40gmail.com/events/evt-1"))
        self.assertEqual(captured["if_match"], '"etag-1"')
        self.assertEqual(captured["body"]["summary"], "Zahnarzt (verschoben)")
        self.assertEqual(captured["body"]["start"]["dateTime"], "2026-12-21T14:00:00+01:00")
        event.refresh_from_db()
        self.assertEqual(event.title, "Zahnarzt (verschoben)")
        self.assertEqual(event.start_at, datetime(2026, 12, 21, 14, tzinfo=self.zone))
        self.assertEqual(event.google_etag, '"etag-2"')
        self.assertEqual(event.subscription, self.mirror)

    def test_a_change_made_in_google_meanwhile_is_not_overwritten(self):
        event = self._mirror_event()
        calls = []

        def fake_urlopen(req, timeout=12):
            calls.append(req.get_method())
            if req.get_method() == "PATCH":
                raise FakeHttpError(req.full_url, 412)
            return FakeJsonResponse({"items": [self._google_item(summary="In Google geändert", etag='"e9"')]})

        with patch("app.services.google_calendar._urlopen", side_effect=fake_urlopen):
            response = self.client.post(
                reverse("calendar"),
                {
                    "form_name": "calendar_event_move",
                    "event_id": event.pk,
                    "date": "2026-12-22",
                },
                follow=True,
            )

        self.assertEqual(calls, ["PATCH", "GET"])
        self.assertContains(response, "inzwischen in Google Kalender geändert")
        event.refresh_from_db()
        self.assertEqual(event.title, "In Google geändert")
        self.assertEqual(event.start_at, datetime(2026, 12, 20, 10, tzinfo=self.zone))

    def test_moving_a_google_event_sends_the_new_times(self):
        event = self._mirror_event()
        captured = {}

        def fake_urlopen(req, timeout=12):
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return FakeJsonResponse({})

        with patch("app.services.google_calendar._urlopen", side_effect=fake_urlopen):
            self.client.post(
                reverse("calendar"),
                {
                    "form_name": "calendar_event_move",
                    "event_id": event.pk,
                    "date": "2026-12-22",
                    "start_minute": 540,
                },
            )

        self.assertEqual(captured["body"]["start"]["dateTime"], "2026-12-22T09:00:00+01:00")
        self.assertEqual(captured["body"]["end"]["dateTime"], "2026-12-22T10:00:00+01:00")
        event.refresh_from_db()
        self.assertEqual(event.start_at, datetime(2026, 12, 22, 9, tzinfo=self.zone))

    def test_deleting_a_google_event_deletes_it_in_google(self):
        event = self._mirror_event()
        captured = {}

        def fake_urlopen(req, timeout=12):
            captured["method"] = req.get_method()
            captured["if_match"] = req.headers.get("If-match")
            return FakeJsonResponse({})

        with patch("app.services.google_calendar._urlopen", side_effect=fake_urlopen):
            self.client.post(
                reverse("calendar"), {"form_name": "calendar_event_delete", "event_id": event.pk}
            )

        self.assertEqual(captured, {"method": "DELETE", "if_match": '"etag-1"'})
        self.assertFalse(CalendarEvent.objects.filter(pk=event.pk).exists())
        self.assertFalse(TrashedItem.objects.exists())

    def test_deleting_an_event_already_gone_in_google_drops_the_mirror_row(self):
        event = self._mirror_event()

        with patch("app.services.google_calendar._urlopen", side_effect=FakeHttpError("https://x", 410)):
            self.client.post(
                reverse("calendar"), {"form_name": "calendar_event_delete", "event_id": event.pk}
            )

        self.assertFalse(CalendarEvent.objects.filter(pk=event.pk).exists())

    def test_ical_subscription_events_stay_read_only(self):
        subscription = CalendarSubscription.objects.create(
            user=self.user, name="Feiertage", url="https://example.com/cal.ics"
        )
        event = self._mirror_event(subscription=subscription)

        with patch("app.services.google_calendar._urlopen") as urlopen:
            self.client.post(
                reverse("calendar"), {"form_name": "calendar_event_delete", "event_id": event.pk}
            )

        urlopen.assert_not_called()
        self.assertTrue(CalendarEvent.objects.filter(pk=event.pk).exists())

    def test_google_mirror_cannot_be_unsubscribed_on_its_own(self):
        self.client.post(
            reverse("calendar"),
            {"form_name": "calendar_subscription_delete", "subscription_id": self.mirror.pk},
        )
        self.assertTrue(CalendarSubscription.objects.filter(pk=self.mirror.pk).exists())

    def test_created_google_event_shows_in_its_mirror_at_once(self):
        with patch(
            "app.services.google_calendar._urlopen",
            return_value=FakeJsonResponse(self._google_item("evt-new", summary="Neu")),
        ):
            self.client.post(
                reverse("calendar"),
                {
                    "form_name": "calendar_event_add",
                    "title": "Neu",
                    "target_calendar": "google:alice@gmail.com",
                    "event_date": "2026-12-20",
                    "start_time": "10:00",
                    "end_time": "11:00",
                    "category": CalendarEvent.CATEGORY_APPOINTMENT,
                    "repeat": "none",
                },
            )

        event = CalendarEvent.objects.get(import_uid="evt-new")
        self.assertEqual(event.subscription, self.mirror)
        self.assertEqual(event.title, "Neu")

    def test_the_ai_chat_moves_a_google_event_through_google(self):
        event = self._mirror_event()
        answer = self._google_item(
            start={"dateTime": "2026-12-21T10:00:00+01:00"}, end={"dateTime": "2026-12-21T11:00:00+01:00"}
        )
        with patch("app.services.google_calendar._urlopen", return_value=FakeJsonResponse(answer)) as urlopen:
            arguments = {"event_id": event.pk, "date": "2026-12-21"}
            text, changed = ai_chat.run_tool(self.user, "event_update", arguments)
        self.assertTrue(changed, text)
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_method(), "PATCH")
        self.assertIn("2026-12-21T10:00:00", json.loads(request.data)["start"]["dateTime"])
        event.refresh_from_db()
        self.assertEqual(event.start_at, datetime(2026, 12, 21, 10, tzinfo=self.zone))

        with patch("app.services.google_calendar._urlopen", side_effect=urlerror.URLError("down")):
            arguments["date"] = "2026-12-22"
            text, changed = ai_chat.run_tool(self.user, "event_update", arguments)
        self.assertFalse(changed)
        self.assertIn("nicht erreichbar", text)
        event.refresh_from_db()
        self.assertEqual(event.start_at, datetime(2026, 12, 21, 10, tzinfo=self.zone))

    def test_calendar_page_offers_google_events_for_editing(self):
        event = self._mirror_event(
            start_at=timezone.now() + timedelta(hours=1), end_at=timezone.now() + timedelta(hours=2)
        )
        local = event.start_at.astimezone(self.zone)

        response = self.client.get(reverse("calendar"), {"view": "day", "date": local.date().isoformat()})

        self.assertContains(response, 'data-edit-google="Google Kalender"')
        self.assertContains(response, "endgültig aus Google Kalender löschen")

    def test_availability_reports_own_overlapping_events(self):
        self._mirror_event()
        CalendarEvent.objects.create(
            user=self.user,
            title="Geburtstag",
            start_at=datetime(2026, 12, 20, tzinfo=self.zone),
            end_at=datetime(2026, 12, 21, tzinfo=self.zone),
            is_all_day=True,
        )
        own = CalendarEvent.objects.create(
            user=self.user,
            title="Bearbeiteter Termin",
            start_at=datetime(2026, 12, 20, 10, 30, tzinfo=self.zone),
            end_at=datetime(2026, 12, 20, 11, 30, tzinfo=self.zone),
        )
        other = User.objects.create_user(username="other@example.com", password="secret-12345")
        CalendarEvent.objects.create(
            user=other,
            title="Fremd",
            start_at=datetime(2026, 12, 20, 10, tzinfo=self.zone),
            end_at=datetime(2026, 12, 20, 12, tzinfo=self.zone),
        )

        response = self.client.get(
            reverse("calendar_availability"),
            {"event_date": "2026-12-20", "start_time": "10:15", "end_time": "10:45", "exclude_event": own.pk},
        )

        data = response.json()
        self.assertEqual(data["conflict_count"], 1)
        self.assertEqual(data["conflicts"][0]["title"], "Zahnarzt")
        self.assertEqual(data["conflicts"][0]["time"], "10:00–11:00")
