import base64
import hashlib
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from app.models import CalendarEvent, CalendarEventAttendee, Profile, ShoppingItem, Task
from app.services.system_settings import get_system_settings

VERIFIER = "v" * 43
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()


class AppTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.user = users.create_user("mira", "mira@example.com", "secret-12345")
        cls.other = users.create_user("tom", "tom@example.com", "secret-12345")


class AppWidgetTests(AppTestCase):
    def setUp(self):
        self.client.force_login(self.user)
        self.url = reverse("app_widgets")

    def post(self, *actions):
        return self.client.post(
            self.url, json.dumps({"actions": list(actions)}), content_type="application/json"
        )

    def test_signed_out_gets_401_instead_of_a_login_page(self):
        self.assertEqual(Client().get(self.url).status_code, 401)

    def test_lists_only_the_users_own_items_with_ticked_ones_last(self):
        ShoppingItem.objects.create(owner=self.user, name="Milch", is_done=True)
        ShoppingItem.objects.create(owner=self.user, name="Eier", quantity="6 Stück")
        ShoppingItem.objects.create(owner=self.other, name="Bier")
        Task.objects.create(user=self.user, title="Müll")
        Task.objects.create(user=self.user, title="Alt", is_done=True)
        Task.objects.create(user=self.other, title="Fremd")
        data = self.client.get(self.url).json()
        self.assertEqual([item["title"] for item in data["shopping"]], ["Eier", "Milch"])
        self.assertEqual(data["shopping"][0]["detail"], "6 Stück")
        self.assertEqual([task["title"] for task in data["tasks"]], ["Müll"])

    def test_ticks_are_applied_and_can_be_sent_twice(self):
        item = ShoppingItem.objects.create(owner=self.user, name="Milch")
        task = Task.objects.create(user=self.user, title="Müll")
        actions = [
            {"kind": "shopping", "id": item.pk, "done": True},
            {"kind": "task", "id": task.pk, "done": True},
        ]
        for _ in range(2):
            data = self.post(*actions).json()
        self.assertTrue(data["shopping"][0]["done"])
        self.assertEqual(data["tasks"], [])
        task.refresh_from_db()
        self.assertTrue(task.is_done)

    def test_other_peoples_rows_stay_untouched(self):
        item = ShoppingItem.objects.create(owner=self.other, name="Bier")
        task = Task.objects.create(user=self.other, title="Fremd")
        response = self.post(
            {"kind": "shopping", "id": item.pk, "done": True}, {"kind": "task", "id": task.pk, "done": True}
        )
        self.assertEqual(response.status_code, 200)
        item.refresh_from_db()
        task.refresh_from_db()
        self.assertFalse(item.is_done or task.is_done)

    def test_malformed_actions_are_refused(self):
        for action in (
            {},
            "x",
            {"kind": "note", "id": 1, "done": True},
            {"kind": "task", "id": "1", "done": 1},
        ):
            self.assertEqual(self.post(action).status_code, 400)
        self.assertEqual(self.client.post(self.url, "[]", content_type="application/json").status_code, 400)

    def test_posting_needs_a_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        body = json.dumps({"actions": []})
        self.assertEqual(client.post(self.url, body, content_type="application/json").status_code, 403)
        client.get(self.url)
        token = client.cookies["csrftoken"].value
        response = client.post(
            self.url, body, content_type="application/json", headers={"X-CSRFToken": token}
        )
        self.assertEqual(response.status_code, 200)

    def test_lists_the_next_events_with_day_and_time(self):
        zone = ZoneInfo("Europe/Berlin")
        Profile.objects.update_or_create(user=self.user, defaults={"timezone_name": zone.key})

        def event(title, first, last, user=self.user, **fields):
            start_at, end_at = (datetime(*moment, tzinfo=zone) for moment in (first, last))
            return CalendarEvent.objects.create(
                user=user, title=title, start_at=start_at, end_at=end_at, **fields
            )

        event("Messe", (2099, 3, 12), (2099, 3, 14), is_all_day=True)
        dentist = event("Zahnarzt", (2099, 3, 10, 14), (2099, 3, 10, 15, 30))
        event("Läuft gerade", (2020, 1, 1), (2099, 1, 1))
        event("Vorbei", (2020, 1, 1), (2020, 1, 2))
        event("Fremd", (2099, 3, 10, 14), (2099, 3, 10, 15), user=self.other)
        for title, status in (("Offen", "invited"), ("Abgesagt", "declined")):
            invitation = event(title, (2099, 3, 15, 9), (2099, 3, 15, 10), user=self.other)
            CalendarEventAttendee.objects.create(
                event=invitation, user=self.user, invited_by=self.other, status=status
            )
        rows = self.client.get(self.url).json()["events"]
        self.assertEqual([row["title"] for row in rows], ["Läuft gerade", "Zahnarzt", "Messe", "Offen"])
        self.assertEqual(
            rows[1],
            {
                "id": dentist.pk,
                "title": "Zahnarzt",
                "detail": "Dienstag, 10.03.2099, 14:00–15:30",
                "done": False,
            },
        )
        self.assertEqual(rows[2]["detail"], "Donnerstag, 12.03.2099 bis 13.03.2099, ganztägig")

    def test_switched_off_areas_are_null(self):
        settings = get_system_settings()
        settings.tools_enabled = False
        settings.save()
        data = self.client.get(self.url).json()
        self.assertIsNone(data["shopping"])
        self.assertEqual(data["tasks"], [])


class AppSignInTests(AppTestCase):
    def code(self, **params):
        self.client.force_login(self.user)
        response = self.client.get(reverse("app_connect"), {"challenge": CHALLENGE, **params})
        return re.search(r"intent://login\?code=([\w-]+)#", response.content.decode()).group(1)

    def redeem(self, client, code, verifier=VERIFIER):
        return client.post(reverse("app_login"), {"code": code, "verifier": verifier}).status_code

    def test_code_signs_the_app_in_once(self):
        code = self.code()
        app = Client(enforce_csrf_checks=True)
        self.assertEqual(self.redeem(app, code), 200)
        self.assertEqual(app.get(reverse("app_widgets")).status_code, 200)
        self.assertEqual(self.redeem(Client(), code), 403)

    def test_wrong_verifier_gets_nothing_and_burns_the_code(self):
        code = self.code()
        app = Client()
        self.assertEqual(self.redeem(app, code, "wrong"), 403)
        self.assertEqual(self.redeem(app, code), 403)
        self.assertEqual(app.get(reverse("app_widgets")).status_code, 401)

    def test_deactivated_account_is_refused(self):
        code = self.code()
        get_user_model().objects.filter(pk=self.user.pk).update(is_active=False)
        self.assertEqual(self.redeem(Client(), code), 403)

    def test_link_goes_back_to_the_app_that_asked(self):
        self.client.force_login(self.user)
        for package in ("de.yfserver.lunora", "de.yfserver.lunora.dev"):
            response = self.client.get(reverse("app_connect"), {"challenge": CHALLENGE, "package": package})
            self.assertContains(response, f"package={package};end")

    def test_connect_page_needs_a_login_and_a_known_app(self):
        url = reverse("app_connect")
        self.assertEqual(self.client.get(url, {"challenge": CHALLENGE}).status_code, 302)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(url, {"challenge": "x"}).status_code, 400)
        self.assertEqual(
            self.client.get(url, {"challenge": CHALLENGE, "package": "evil.app"}).status_code, 400
        )
