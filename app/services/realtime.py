"""Server-Sent Events (SSE) over Redis Pub/Sub with safe fallback to HTTP polling (LUNORA-125).

When Redis is configured (settings.CACHE_URL starts with redis:// or rediss://) and
LUNORA_SSE_ENABLED is true, domain mutations publish lightweight JSON notifications to
channel-specific Redis Pub/Sub topics and retain a short ring buffer for Last-Event-ID
reconnect replay. Without Redis (e.g. local development with LocMemCache), publishing is a
no-op and clients stay on their existing polling loops.
"""

import json
import logging
import threading
import time
from urllib.parse import urlsplit

from django.conf import settings

logger = logging.getLogger(__name__)

EVENT_BUFFER_SIZE = 32
EVENT_BUFFER_TTL_SECONDS = 120
DEFAULT_HEARTBEAT_SECONDS = 15
DEFAULT_MAX_DURATION_SECONDS = 300
RETRY_MS = 3000
BUSY_RETRY_MS = 30000

_SEQUENCE_KEY = "lunora:sse:seq"

# Set per Gunicorn worker by bind_worker(); without Gunicorn (runserver, tests) streams are unlimited.
_stream_slots = None


def _worker_alive() -> bool:
    return True


def bind_worker(*, threads: int, is_alive) -> None:
    """Fit the streams to one Gunicorn worker (called from gunicorn.conf.py, LUNORA-195).

    A stream holds its thread for minutes, and a worker keeps accepting requests while all its threads
    are busy. So streams get at most half of the threads, and they end as soon as the worker stops.
    """
    global _stream_slots, _worker_alive
    _stream_slots = threading.BoundedSemaphore(max(1, threads // 2))
    _worker_alive = is_alive


def is_realtime_enabled() -> bool:
    """Return True when Redis Pub/Sub SSE is enabled and configured."""
    if not getattr(settings, "LUNORA_SSE_ENABLED", True):
        return False
    cache_url = (getattr(settings, "CACHE_URL", "") or "").strip().lower()
    return cache_url.startswith(("redis://", "rediss://"))


def _redis_client():
    """Return a short-timeout Redis client for Pub/Sub or None if unavailable."""
    if not is_realtime_enabled():
        return None
    try:
        import redis

        return redis.Redis.from_url(
            settings.CACHE_URL,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=5,
        )
    except Exception:
        logger.warning("SSE: Redis client could not be initialized.", exc_info=True)
        return None


def _channel(name: str) -> str:
    """Redis Pub/Sub ignores database numbers, so the name carries it: production and dev share one
    Redis server and the same user ids (LUNORA-196)."""
    database = urlsplit(settings.CACHE_URL or "").path.strip("/") or "0"
    return f"lunora:sse:{database}:{name}"


def retro_channel(board_id: int) -> str:
    return _channel(f"retro:{int(board_id)}")


def chat_channel(user_id: int) -> str:
    return _channel(f"chat:{int(user_id)}")


def notifications_channel(user_id: int) -> str:
    return _channel(f"notifications:{int(user_id)}")


def _buffer_key(channel: str) -> str:
    return f"{channel}:buf"


def format_sse_frame(*, event: str, data: dict, event_id: int | str | None = None) -> str:
    """Serialize one Server-Sent Event frame."""
    lines = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    if event:
        lines.append(f"event: {event}")
    payload = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
    lines.append(f"data: {payload}")
    return "\n".join(lines) + "\n\n"


def publish_event(channel: str, event: str, payload: dict | None = None) -> int | None:
    """Publish one event to a Redis Pub/Sub channel and store it in its replay ring buffer."""
    client = _redis_client()
    if client is None:
        return None
    try:
        event_id = int(client.incr(_SEQUENCE_KEY))
        envelope = json.dumps(
            {"id": event_id, "event": event, "data": payload or {}},
            separators=(",", ":"),
            ensure_ascii=False,
        )
        buf = _buffer_key(channel)
        pipe = client.pipeline(transaction=False)
        pipe.lpush(buf, envelope)
        pipe.ltrim(buf, 0, EVENT_BUFFER_SIZE - 1)
        pipe.expire(buf, EVENT_BUFFER_TTL_SECONDS)
        pipe.publish(channel, envelope)
        pipe.execute()
        return event_id
    except Exception:
        logger.warning("SSE: failed to publish event %s to %s.", event, channel, exc_info=True)
        return None
    finally:
        try:
            client.close()
        except Exception:
            pass


def publish_retro_update(
    board_id: int, *, event: str = "retro_update", payload: dict | None = None
) -> int | None:
    """Notify subscribers of a RetroBoard about a board or canvas change."""
    data = {"board_id": int(board_id), **(payload or {})}
    return publish_event(retro_channel(board_id), event, data)


def publish_chat_update(
    user_ids,
    *,
    conversation_id: int | None = None,
    event: str = "chat_update",
) -> None:
    """Notify all affected chat participants about a message, reaction, or typing change."""
    if not is_realtime_enabled():
        return
    payload = {}
    if conversation_id is not None:
        payload["conversation_id"] = int(conversation_id)
    for uid in {int(u) for u in user_ids if u}:
        publish_event(chat_channel(uid), event, payload)


def publish_notification_update(user_id: int, *, unread_count: int | None = None) -> int | None:
    """Notify one user about a changed unread notification count."""
    if not user_id:
        return None
    payload = {}
    if unread_count is not None:
        payload["unread_count"] = max(0, int(unread_count))
    return publish_event(notifications_channel(user_id), "notification_update", payload)


def publish_shopping_update(user_ids) -> None:
    """Tell everyone on a shopping list that it changed (LUNORA-191). This travels on the channel every
    page listens to anyway, because each further stream would hold a server thread."""
    for uid in {int(u) for u in user_ids if u}:
        publish_event(notifications_channel(uid), "shopping_update")


def _replay_since(client, channels: list[str], last_event_id: int) -> list[dict]:
    """Collect buffered events newer than last_event_id across channels, oldest first."""
    missed = []
    for ch in channels:
        try:
            raw_items = client.lrange(_buffer_key(ch), 0, EVENT_BUFFER_SIZE - 1)
        except Exception:
            continue
        for raw in raw_items:
            try:
                item = json.loads(raw)
            except (TypeError, ValueError):
                continue
            item_id = item.get("id")
            if isinstance(item_id, int) and item_id > last_event_id:
                missed.append(item)
    missed.sort(key=lambda item: item["id"])
    return missed


def iter_sse_events(
    channels: list[str],
    *,
    last_event_id: str | int | None = None,
    heartbeat_seconds: float = DEFAULT_HEARTBEAT_SECONDS,
    max_duration_seconds: float = DEFAULT_MAX_DURATION_SECONDS,
    client_factory=None,
):
    """Yield SSE frames from Redis Pub/Sub with Last-Event-ID replay and keep-alive heartbeats.

    Without a free slot the stream ends at once: the page polls and the browser asks again later.
    """
    slots = _stream_slots
    # Taken in here, not in the view: a generator that never starts would never give its slot back.
    if slots is not None and not slots.acquire(blocking=False):
        yield f"retry: {BUSY_RETRY_MS}\n\n"
        return
    try:
        yield from _iter_redis_events(
            channels, last_event_id, heartbeat_seconds, max_duration_seconds, client_factory
        )
    finally:
        if slots is not None:
            slots.release()


def _iter_redis_events(channels, last_event_id, heartbeat_seconds, max_duration_seconds, client_factory):
    factory = client_factory or _redis_client
    client = factory()
    if client is None:
        return

    yield f"retry: {RETRY_MS}\n\n"

    parsed_last_id = None
    if last_event_id is not None:
        try:
            parsed_last_id = int(str(last_event_id).strip())
        except (TypeError, ValueError):
            parsed_last_id = None

    pubsub = None
    try:
        pubsub = client.pubsub(ignore_subscribe_messages=True)
        pubsub.subscribe(*channels)

        seen_max_id = parsed_last_id or 0
        if parsed_last_id is not None:
            for item in _replay_since(client, channels, parsed_last_id):
                seen_max_id = max(seen_max_id, item["id"])
                yield format_sse_frame(
                    event=item.get("event", "message"),
                    data=item.get("data") or {},
                    event_id=item["id"],
                )

        started = time.monotonic()
        last_activity = started
        while _worker_alive() and (time.monotonic() - started) < max_duration_seconds:
            msg = pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            now = time.monotonic()
            if msg and msg.get("type") == "message":
                try:
                    item = json.loads(msg["data"])
                except (TypeError, ValueError):
                    continue
                item_id = item.get("id")
                if isinstance(item_id, int) and item_id <= seen_max_id:
                    continue
                if isinstance(item_id, int):
                    seen_max_id = item_id
                last_activity = now
                yield format_sse_frame(
                    event=item.get("event", "message"),
                    data=item.get("data") or {},
                    event_id=item_id,
                )
            elif (now - last_activity) >= heartbeat_seconds:
                last_activity = now
                yield ": keepalive\n\n"
    except GeneratorExit:
        return
    except Exception:
        logger.warning("SSE: stream terminated with error.", exc_info=True)
    finally:
        if pubsub is not None:
            try:
                pubsub.close()
            except Exception:
                pass
        try:
            client.close()
        except Exception:
            pass
