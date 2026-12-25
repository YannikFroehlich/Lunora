from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from app.models import CalendarEvent, Task

PORTAL = "https://my.example.com"


@override_settings(LUNORA_PORTAL_ORIGINS=[PORTAL])
class PortalOverviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.user = users.create_user("mira", "mira@example.com", "secret-12345")
        cls.other = users.create_user("tom", "tom@example.com", "secret-12345")
        start = timezone.now() + timedelta(days=1)
        for user, title in ((cls.user, "Zahnarzt"), (cls.other, "Fremder Termin")):
            CalendarEvent.objects.create(
                user=user, title=title, start_at=start, end_at=start + timedelta(hours=1)
            )
            Task.objects.create(user=user, title=f"Ticket von {user.username}")
        Task.objects.create(user=cls.user, title="Erledigt", is_done=True)

    def get(self, name="portal_overview", origin=PORTAL, **params):
        return self.client.get(reverse(name), params, headers={"Origin": origin})

    def test_shows_only_the_users_own_data(self):
        self.client.force_login(self.user)
        data = self.get().json()
        self.assertEqual([event["title"] for event in data["events"]], ["Zahnarzt"])
        self.assertEqual([task["title"] for task in data["tasks"]["items"]], ["Ticket von mira"])
        self.assertEqual(data["tasks"]["count"], 1)
        self.assertEqual(data["unread"], 0)

    def test_signed_out_gets_a_readable_401(self):
        response = self.get()
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response["Access-Control-Allow-Origin"], PORTAL)

    def test_only_listed_origins_may_read_the_answer(self):
        self.client.force_login(self.user)
        for name in ("portal_overview", "quick_search"):
            allowed = self.get(name, q="Zahnarzt")
            self.assertEqual(allowed["Access-Control-Allow-Origin"], PORTAL)
            self.assertEqual(allowed["Access-Control-Allow-Credentials"], "true")
            for origin in ("https://evil.example.com", "null", PORTAL + ".evil.com"):
                blocked = self.get(name, origin=origin, q="Zahnarzt")
                self.assertNotIn("Access-Control-Allow-Origin", blocked)
                self.assertIn("Origin", blocked["Vary"])

    @override_settings(LUNORA_PORTAL_ORIGINS=[])
    def test_nobody_may_read_it_by_default(self):
        self.client.force_login(self.user)
        self.assertNotIn("Access-Control-Allow-Origin", self.get())
