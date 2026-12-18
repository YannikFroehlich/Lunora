"""Server-Sent Events (SSE) HTTP endpoints for Retro, Chat, and Notifications (LUNORA-125)."""

from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse, StreamingHttpResponse
from django.views.decorators.http import require_GET

from app.models import RetroBoard
from app.services import retro
from app.services.realtime import (
    chat_channel,
    is_realtime_enabled,
    iter_sse_events,
    notifications_channel,
    retro_channel,
)
from app.services.system_settings import disabled_feature_response, feature_enabled


def _sse_disabled_response() -> HttpResponse:
    """Returned when Redis SSE is not active so clients fall back to polling cleanly."""
    return HttpResponse(
        status=204,
        headers={
            "Cache-Control": "no-store",
            "X-Lunora-SSE": "disabled",
        },
    )


def _sse_response(channels: list[str], request) -> StreamingHttpResponse:
    last_event_id = request.headers.get("Last-Event-ID") or request.GET.get("last_event_id")
    response = StreamingHttpResponse(
        iter_sse_events(channels, last_event_id=last_event_id),
        content_type="text/event-stream; charset=utf-8",
    )
    response["Cache-Control"] = "no-cache, no-transform"
    response["X-Accel-Buffering"] = "no"
    return response


@login_required
@require_GET
def sse_user_stream(request):
    """Per-user SSE stream for notification badge and/or chat live updates."""
    raw_topics = (request.GET.get("topics") or "notifications,chat").split(",")
    topics = {item.strip().lower() for item in raw_topics if item.strip()}
    channels = []
    if "notifications" in topics:
        channels.append(notifications_channel(request.user.pk))
    if "chat" in topics:
        if not feature_enabled("messages"):
            if not channels:
                return disabled_feature_response(request, "messages", json_response=True)
        else:
            channels.append(chat_channel(request.user.pk))
    if not channels:
        return HttpResponse(status=400)
    if not is_realtime_enabled():
        return _sse_disabled_response()
    return _sse_response(channels, request)


@require_GET
def sse_retro_stream(request, board_id):
    """SSE stream for one RetroBoard (supports both signed-in users and Retro guests)."""
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools", json_response=True)
    board = RetroBoard.objects.filter(pk=board_id).first()
    participant = retro.participant_for(request, board) if board else None
    if participant is None:
        if not request.user.is_authenticated:
            return HttpResponse(status=403)
        raise Http404
    if not is_realtime_enabled():
        return _sse_disabled_response()
    return _sse_response([retro_channel(board.pk)], request)
