"""The AI chat page (/assistant/); logic in app/services/ai_chat.py."""

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from app.services import ai_chat
from app.services.system_settings import disabled_feature_response, feature_enabled


# never_cache also keeps the conversation out of the service worker's offline pages.
@never_cache
@login_required
@require_GET
def ai_chat_page(request):
    if not feature_enabled("ai_chat"):
        return disabled_feature_response(request, "ai_chat")
    return render(
        request,
        "app/ai_chat.html",
        {
            "active_page": "ai_chat",
            "chat_messages": [
                ai_chat.rendered_message(request.user, entry) for entry in ai_chat.load_history(request.user)
            ],
            "message_max_length": ai_chat.MESSAGE_MAX_CHARS,
        },
    )


@never_cache
@login_required
@require_POST
def ai_chat_send(request):
    if not feature_enabled("ai_chat"):
        return disabled_feature_response(request, "ai_chat", json_response=True)
    try:
        entry = ai_chat.send_message(request.user, request.POST.get("message", ""), request=request)
    except ValidationError as error:
        return JsonResponse({"ok": False, "error": " ".join(error.messages)}, status=400)
    message = ai_chat.rendered_message(request.user, entry)
    return JsonResponse({"ok": True, "html": message["html"], "actions": message["actions"]})


@login_required
@require_POST
def ai_chat_clear(request):
    ai_chat.clear_history(request.user)
    return redirect("ai_chat")
