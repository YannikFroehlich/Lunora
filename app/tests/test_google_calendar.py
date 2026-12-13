import json
from datetime import timedelta
from unittest.mock import patch
from urllib import parse as urlparse

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from app.models import CalendarEvent, GoogleCalendarConnection, Profile
from app.services import google_calendar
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
