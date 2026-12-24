import json
from unittest import mock

from django.contrib.auth.models import User
from django.core.signals import request_finished
from django.test import TestCase, override_settings

from app.models import ShoppingItem, ShoppingListShare
from app.services import realtime
from app.tests.test_realtime import FakeRedisClient


@override_settings(CACHE_URL="redis://localhost:6379/0", LUNORA_SSE_ENABLED=True)
class ShoppingLiveTests(TestCase):
    """LUNORA-191: a changed shopping list is announced to everyone on it."""

    def setUp(self):
        self.mira, self.lukas, self.eva = (
            User.objects.create_user(name, f"{name}@example.com", "secret-12345")
            for name in ("mira", "lukas", "eva")
        )
        self.share = ShoppingListShare.objects.create(owner=self.mira, user=self.lukas)
        self.items = [ShoppingItem.objects.create(owner=self.mira, name=name) for name in ("Eier", "Milch")]
        self.redis = FakeRedisClient()
        patcher = mock.patch("app.services.realtime._redis_client", return_value=self.redis)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client.force_login(self.lukas)
        self.told()

    def told(self):
        """Whom the last request told about a shopping list."""
        channels = [
            channel
            for channel, message in self.redis.published
            if json.loads(message)["event"] == "shopping_update"
        ]
        self.redis.published.clear()
        return sorted(channels)

    def post(self, form_name, **data):
        self.client.post(f"/tools/shopping/?list={self.mira.pk}", {"form_name": form_name, **data})
        return self.told()

    def test_every_change_reaches_owner_and_members_once(self):
        everyone = sorted(realtime.notifications_channel(user.pk) for user in (self.mira, self.lukas))
        self.assertEqual(self.post("shopping_add", name="Brot"), everyone)
        for item in self.items:
            self.assertEqual(self.post("shopping_toggle", item_id=item.pk, done="1"), everyone)
        # Two items, one announcement.
        self.assertEqual(self.post("shopping_clear_done"), everyone)
        item = ShoppingItem.objects.get()
        self.assertEqual(self.post("shopping_delete", item_id=item.pk), everyone)

    def test_reading_tells_nobody(self):
        self.client.get(f"/tools/shopping/?list={self.mira.pk}")
        self.assertEqual(self.told(), [])

    def test_removed_member_hears_nothing(self):
        self.share.delete()
        self.client.force_login(self.mira)
        self.client.post("/tools/shopping/", {"form_name": "shopping_add", "name": "Brot"})
        self.assertEqual(self.told(), [realtime.notifications_channel(self.mira.pk)])

    def test_widget_ticks_are_announced(self):
        from app.views.app_views import _apply_actions

        _apply_actions(self.mira, [{"kind": "shopping", "id": self.items[0].pk, "done": True}])
        request_finished.send(sender=None)
        self.assertEqual(len(self.told()), 2)
