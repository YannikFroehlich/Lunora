"""Unit tests for SSE realtime publishing, access control, Last-Event-ID replay, and polling fallback (LUNORA-125)."""

import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from app.models import RetroBoard, RetroParticipant
from app.services import realtime
from app.services.realtime import (
    bind_worker,
    chat_channel,
    format_sse_frame,
    is_realtime_enabled,
    iter_sse_events,
    notifications_channel,
    publish_chat_update,
    publish_event,
    publish_notification_update,
    publish_retro_update,
    retro_channel,
)
from app.services.system_settings import get_system_settings

User = get_user_model()


class FakePipe:
    def __init__(self, client):
        self.client = client
        self.ops = []

    def lpush(self, key, val):
        self.ops.append(("lpush", key, val))
        return self

    def ltrim(self, key, start, end):
        self.ops.append(("ltrim", key, start, end))
        return self

    def expire(self, key, ttl):
        self.ops.append(("expire", key, ttl))
        return self

    def publish(self, channel, message):
        self.ops.append(("publish", channel, message))
        return self

    def execute(self):
        for op in self.ops:
            kind = op[0]
            if kind == "lpush":
                self.client.lists.setdefault(op[1], []).insert(0, op[2])
            elif kind == "ltrim":
                items = self.client.lists.get(op[1], [])
                self.client.lists[op[1]] = items[op[2] : op[3] + 1]
            elif kind == "publish":
                self.client.published.append((op[1], op[2]))
        return []


class FakePubSub:
    def __init__(self, messages):
        self.messages = list(messages)
        self.subscribed = []
        self.closed = False

    def subscribe(self, *channels):
        self.subscribed.extend(channels)

    def get_message(self, ignore_subscribe_messages=True, timeout=1.0):
        if self.messages:
            return self.messages.pop(0)
        return None

    def close(self):
        self.closed = True


class FakeRedisClient:
    def __init__(self, *, messages=None, lists=None):
        self.seq = 0
        self.lists = dict(lists or {})
        self.published = []
        self.closed = False
        self._pubsub = FakePubSub(messages or [])

    def incr(self, key):
        self.seq += 1
        return self.seq

    def pipeline(self, transaction=False):
        return FakePipe(self)

    def lrange(self, key, start, end):
        items = self.lists.get(key, [])
        return items[start : end + 1]

    def pubsub(self, ignore_subscribe_messages=True):
        return self._pubsub

    def close(self):
        self.closed = True


class RealtimeServiceTests(TestCase):
    @override_settings(CACHE_URL="", LUNORA_SSE_ENABLED=True)
    def test_disabled_without_redis_cache_url(self):
        self.assertFalse(is_realtime_enabled())
        self.assertIsNone(publish_event("lunora:sse:test", "ping", {"a": 1}))

    @override_settings(CACHE_URL="redis://127.0.0.1:6379/1", LUNORA_SSE_ENABLED=False)
    def test_disabled_when_setting_off(self):
        self.assertFalse(is_realtime_enabled())

    @override_settings(CACHE_URL="redis://127.0.0.1:6379/1", LUNORA_SSE_ENABLED=True)
    def test_publish_stores_ring_buffer_and_publishes(self):
        fake = FakeRedisClient()
        with patch("app.services.realtime._redis_client", return_value=fake):
            event_id = publish_retro_update(42, event="retro_update", payload={"version": "v1"})
            self.assertEqual(event_id, 1)
            self.assertEqual(len(fake.published), 1)
            channel, raw = fake.published[0]
            self.assertEqual(channel, retro_channel(42))
            envelope = json.loads(raw)
            self.assertEqual(envelope["id"], 1)
            self.assertEqual(envelope["event"], "retro_update")
            self.assertEqual(envelope["data"]["board_id"], 42)
            self.assertEqual(envelope["data"]["version"], "v1")
            self.assertIn(f"{retro_channel(42)}:buf", fake.lists)

    @override_settings(CACHE_URL="redis://127.0.0.1:6379/1", LUNORA_SSE_ENABLED=True)
    def test_publish_chat_and_notification_helpers(self):
        fake = FakeRedisClient()
        with patch("app.services.realtime._redis_client", return_value=fake):
            publish_chat_update([10, 20, 10], conversation_id=7, event="chat_update")
            self.assertEqual(len(fake.published), 2)
            publish_notification_update(10, unread_count=3)
            self.assertEqual(len(fake.published), 3)
            _, raw = fake.published[-1]
            self.assertEqual(json.loads(raw)["data"]["unread_count"], 3)

    def test_format_sse_frame(self):
        frame = format_sse_frame(event="chat_update", data={"conversation_id": 5}, event_id=9)
        self.assertEqual(frame, 'id: 9\nevent: chat_update\ndata: {"conversation_id":5}\n\n')

    def test_iter_sse_events_replays_last_event_id_and_deduplicates(self):
        ch = retro_channel(5)
        buffered = [
            json.dumps({"id": 3, "event": "retro_update", "data": {"board_id": 5}}),
            json.dumps({"id": 2, "event": "retro_canvas", "data": {"board_id": 5}}),
            json.dumps({"id": 1, "event": "retro_update", "data": {"board_id": 5}}),
        ]
        live = [
            {
                "type": "message",
                "data": json.dumps({"id": 3, "event": "retro_update", "data": {"board_id": 5}}),
            },
            {
                "type": "message",
                "data": json.dumps({"id": 4, "event": "retro_update", "data": {"board_id": 5}}),
            },
        ]
        fake = FakeRedisClient(messages=live, lists={f"{ch}:buf": buffered})
        frames = list(
            iter_sse_events(
                [ch],
                last_event_id="1",
                heartbeat_seconds=60,
                max_duration_seconds=0.05,
                client_factory=lambda: fake,
            )
        )
        self.assertTrue(frames[0].startswith("retry: "))
        # Replayed 2 and 3 in ascending order, deduplicated 3, then yielded live 4
        ids = [line for f in frames for line in f.splitlines() if line.startswith("id: ")]
        self.assertEqual(ids, ["id: 2", "id: 3", "id: 4"])
        self.assertTrue(fake._pubsub.closed)
        self.assertTrue(fake.closed)

    def test_channels_differ_between_databases_of_one_redis_server(self):
        def names(url):
            with override_settings(CACHE_URL=url):
                return {retro_channel(1), chat_channel(1), notifications_channel(1)}

        production = names("redis://127.0.0.1:6379/1")
        self.assertEqual(len(production), 3)
        self.assertTrue(production.isdisjoint(names("redis://127.0.0.1:6379/2")))

    def _bind_worker(self, **kwargs):
        for name in ("_stream_slots", "_worker_alive"):
            self.addCleanup(setattr, realtime, name, getattr(realtime, name))
        bind_worker(**kwargs)

    def test_streams_use_at_most_half_of_the_threads(self):
        self._bind_worker(threads=4, is_alive=lambda: True)
        streams = [iter_sse_events(["c"], client_factory=FakeRedisClient) for _ in range(3)]
        self.assertEqual(
            [next(s) for s in streams], ["retry: 3000\n\n", "retry: 3000\n\n", "retry: 30000\n\n"]
        )
        self.assertEqual(list(streams[2]), [])
        streams[0].close()
        self.assertEqual(next(iter_sse_events(["c"], client_factory=FakeRedisClient)), "retry: 3000\n\n")

    def test_stream_ends_when_its_worker_stops(self):
        self._bind_worker(threads=4, is_alive=lambda: False)
        fake = FakeRedisClient()
        self.assertEqual(list(iter_sse_events(["c"], client_factory=lambda: fake)), ["retry: 3000\n\n"])
        self.assertTrue(fake.closed)


class RealtimeEndpointTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="sse_owner", password="secret")
        self.stranger = User.objects.create_user(username="sse_stranger", password="secret")
        self.board = RetroBoard.objects.create(owner=self.owner, title="SSE Retro", join_token="sse-tok")
        RetroParticipant.objects.create(board=self.board, user=self.owner)

    def test_user_stream_requires_login(self):
        res = self.client.get(reverse("sse_user_stream"))
        self.assertEqual(res.status_code, 302)

    @override_settings(CACHE_URL="", LUNORA_SSE_ENABLED=True)
    def test_user_stream_falls_back_204_when_redis_not_configured(self):
        self.client.force_login(self.owner)
        res = self.client.get(reverse("sse_user_stream"))
        self.assertEqual(res.status_code, 204)
        self.assertEqual(res["X-Lunora-SSE"], "disabled")

    @override_settings(CACHE_URL="redis://127.0.0.1:6379/1", LUNORA_SSE_ENABLED=True)
    def test_user_stream_returns_event_stream_headers(self):
        self.client.force_login(self.owner)
        with patch("app.views.realtime_views.iter_sse_events", return_value=iter(["retry: 3000\n\n"])):
            res = self.client.get(reverse("sse_user_stream"), {"topics": "notifications,chat"})
            self.assertEqual(res.status_code, 200)
            self.assertIn("text/event-stream", res["Content-Type"])
            self.assertEqual(res["X-Accel-Buffering"], "no")
            self.assertIn("no-cache", res["Cache-Control"])
            body = b"".join(res.streaming_content).decode("utf-8")
            self.assertIn("retry: 3000", body)

    def test_retro_stream_enforces_permissions_and_feature_flag(self):
        # Anonymous non-guest gets 403
        anon = self.client.get(reverse("sse_retro_stream", args=[self.board.pk]))
        self.assertEqual(anon.status_code, 403)

        # Signed-in non-participant gets 404
        self.client.force_login(self.stranger)
        denied = self.client.get(reverse("sse_retro_stream", args=[self.board.pk]))
        self.assertEqual(denied.status_code, 404)

        # Owner gets 204 fallback when Redis is off
        self.client.force_login(self.owner)
        with override_settings(CACHE_URL=""):
            ok = self.client.get(reverse("sse_retro_stream", args=[self.board.pk]))
            self.assertEqual(ok.status_code, 204)

        # Disabled tools feature returns 503
        settings_row = get_system_settings()
        settings_row.tools_enabled = False
        settings_row.save()
        disabled = self.client.get(reverse("sse_retro_stream", args=[self.board.pk]))
        self.assertEqual(disabled.status_code, 503)
