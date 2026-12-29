"""The AI chat page (/assistant/); logic in app/services/ai_chat.py."""

from django.contrib import messages as django_messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from app.services import ai_chat, ai_providers, ai_speech
from app.services.system_settings import disabled_feature_response, feature_enabled


def _answer(request, data, status=200):
    """The JSON for the chat page, with what is left of today's allocation after this request."""
    quota = render_to_string("app/partials/ai_chat_quota.html", {"quota": ai_chat.quota(request.user)})
    return JsonResponse({"ok": status == 200, **data, "quota": quota}, status=status)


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
            "chat_provider": ai_providers.describe(request.user),
            "quota": ai_chat.quota(request.user),
            "speech_provider": ai_speech.provider_label(request.user),
            "speech_max_seconds": ai_speech.MAX_SECONDS,
            "max_images": ai_chat.MAX_IMAGES,
            "image_max_bytes": ai_chat.IMAGE_MAX_BYTES,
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
        entry = ai_chat.send_message(
            request.user,
            request.POST.get("message", ""),
            uploads=request.FILES.getlist("images"),
            request=request,
        )
    except ValidationError as error:
        return _answer(request, {"error": " ".join(error.messages)}, status=400)
    message = ai_chat.rendered_message(request.user, entry)
    return _answer(request, {"html": message["html"], "actions": message["actions"]})


@never_cache
@login_required
@require_POST
def ai_chat_transcribe(request):
    if not feature_enabled("ai_chat"):
        return disabled_feature_response(request, "ai_chat", json_response=True)
    try:
        text = ai_speech.transcribe(request.user, request.FILES.get("audio"))
    except ValidationError as error:
        return _answer(request, {"error": " ".join(error.messages)}, status=400)
    return _answer(request, {"text": text})


@login_required
@require_POST
def ai_chat_clear(request):
    ai_chat.clear_history(request.user)
    return redirect("ai_chat")


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def ai_chat_provider(request):
    """Which provider answers: connect an own API key, choose its model, or go back to the free one."""
    if not feature_enabled("ai_chat"):
        return disabled_feature_response(request, "ai_chat")
    if request.method == "POST":
        action = request.POST.get("form_name")
        try:
            if action == "provider_connect":
                connection = ai_providers.connect(
                    request.user, request.POST.get("provider", ""), request.POST.get("api_key", "")
                )
                label = ai_providers.PROVIDERS[connection.provider].label
                django_messages.success(request, f"Der KI-Chat läuft jetzt über {label}.")
            elif action == "provider_model":
                ai_providers.set_model(
                    request.user, request.POST.get("model", ""), request.POST.get("daily_limit", "")
                )
                django_messages.success(request, "Gespeichert.")
            elif action == "provider_disconnect":
                ai_providers.disconnect(request.user)
                django_messages.success(request, "API-Key gelöscht.")
        except ValidationError as error:
            django_messages.error(request, " ".join(error.messages))
        return redirect("ai_chat_provider")
    return render(
        request,
        "app/ai_chat_provider.html",
        {
            "active_page": "ai_chat",
            "providers": ai_providers.PROVIDERS,
            "connection": ai_providers.connection_for(request.user),
            "chat_provider": ai_providers.describe(request.user),
            "model_names": ai_providers.model_names(request.user),
            "shared_available": ai_providers.shared_available(),
        },
    )
