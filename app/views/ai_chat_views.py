"""The AI chat page (/assistant/); logic in app/services/ai_chat.py."""

from django.contrib import messages as django_messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from app.models import AiMemory, Profile
from app.services import ai_chat, ai_memory, ai_providers, ai_speech
from app.services.system_settings import disabled_feature_response, feature_enabled


def _answer(request, data, status=200):
    """The JSON for the chat page, with what is left of today's allocation after this request."""
    quota = render_to_string("app/partials/ai_chat_quota.html", {"quota": ai_chat.quota(request.user)})
    return JsonResponse({"ok": status == 200, **data, "quota": quota}, status=status)


def _turn_data(request, turn):
    rendered = ai_chat.rendered_turns(request.user, [turn])[0]
    return {
        "chat": turn.chat_id,
        "url": reverse("ai_chat_open", args=[turn.chat_id]),
        "turn": turn.pk,
        "question": turn.question,
        "pending": rendered["pending"],
        "html": render_to_string("app/partials/ai_chat_turn.html", {"turn": rendered, "is_last": True}),
    }


def _id(value):
    return int(value) if value.isdecimal() and len(value) < 19 else 0


def _chat_from(request, data):
    """The chat a request names; None for a new one."""
    chat_id = data.get("chat", "")
    if not chat_id:
        return None
    return get_object_or_404(ai_chat.chats(request.user), pk=_id(chat_id))


# never_cache also keeps the conversation out of the service worker's offline pages.
@never_cache
@login_required
@require_GET
def ai_chat_page(request, chat_id=None, new=False):
    if not feature_enabled("ai_chat"):
        return disabled_feature_response(request, "ai_chat")
    chats = ai_chat.chats(request.user)
    chat = None
    if chat_id is not None:
        chat = chats.filter(pk=chat_id).first()
        if chat is None:  # deleted meanwhile
            return redirect("ai_chat")
    elif not new:
        chat = ai_chat.latest_chat(request.user)
    return render(
        request,
        "app/ai_chat.html",
        {
            "active_page": "ai_chat",
            "chat": chat,
            "chats": chats,
            "chat_turns": ai_chat.rendered_turns(request.user, chat.turns.all()) if chat else [],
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
    """Answer a question. The page may be left meanwhile: ai_chat_state has the answer afterwards."""
    if not feature_enabled("ai_chat"):
        return disabled_feature_response(request, "ai_chat", json_response=True)
    chat = _chat_from(request, request.POST)
    retry = None
    if "retry" in request.POST:
        # Only the latest question can be asked again, and only when it has no answer.
        retry = chat.turns.last() if chat else None
        if retry is None or retry.answer or ai_chat.is_pending(retry):
            return _answer(request, {"error": "Diese Frage ist schon beantwortet."}, status=400)
    try:
        turn = ai_chat.send_message(
            request.user,
            request.POST.get("message", ""),
            chat=chat,
            retry=retry,
            uploads=request.FILES.getlist("images"),
            request=request,
        )
    except ValidationError as error:
        return _answer(request, {"error": " ".join(error.messages)}, status=400)
    data = _turn_data(request, turn)
    if turn.error:
        return _answer(request, {"error": turn.error, **data}, status=400)
    return _answer(request, data)


@never_cache
@login_required
@require_GET
def ai_chat_state(request):
    """The latest turn of a chat, or of the latest chat, for a page that waits for its answer."""
    if not feature_enabled("ai_chat"):
        return disabled_feature_response(request, "ai_chat", json_response=True)
    chat = _chat_from(request, request.GET) or ai_chat.latest_chat(request.user)
    turn = chat.turns.last() if chat else None
    if turn is None:
        return _answer(request, {"turn": None})
    return _answer(request, _turn_data(request, turn))


@login_required
@require_POST
def ai_chat_action(request):
    """Rename or delete chats."""
    action = request.POST.get("form_name")
    if action == "chat_delete_all":
        ai_chat.delete_chats(ai_chat.chats(request.user))
        django_messages.success(request, "Alle Chats gelöscht.")
        return redirect("ai_chat_new")
    chat = _chat_from(request, request.POST)
    if chat is None:
        raise Http404
    if action == "chat_delete":
        ai_chat.delete_chats(ai_chat.chats(request.user).filter(pk=chat.pk))
        django_messages.success(request, "Chat gelöscht.")
        return redirect("ai_chat_new")
    if action == "chat_rename":
        try:
            ai_chat.rename_chat(chat, request.POST.get("title", ""))
        except ValidationError as error:
            django_messages.error(request, " ".join(error.messages))
    return redirect("ai_chat_open", chat.pk)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def ai_chat_memory(request):
    """What the chat remembers about the user: see, add, delete, switch off."""
    if not feature_enabled("ai_chat"):
        return disabled_feature_response(request, "ai_chat")
    if request.method == "POST":
        action = request.POST.get("form_name")
        entries = AiMemory.objects.filter(user=request.user)
        if action == "memory_add":
            try:
                ai_memory.remember(request.user, request.POST.get("text", ""))
            except ValidationError as error:
                django_messages.error(request, " ".join(error.messages))
        elif action == "memory_delete":
            get_object_or_404(entries, pk=_id(request.POST.get("memory_id", ""))).delete()
        elif action == "memory_clear":
            entries.delete()
            django_messages.success(request, "Gedächtnis geleert.")
        elif action == "memory_switch":
            Profile.objects.update_or_create(
                user=request.user, defaults={"ai_memory_enabled": "enabled" in request.POST}
            )
        return redirect("ai_chat_memory")
    return render(
        request,
        "app/ai_chat_memory.html",
        {
            "active_page": "ai_chat",
            "memories": ai_memory.memories(request.user),
            "memory_enabled": ai_memory.enabled(request.user),
            "text_max_length": ai_memory.TEXT_MAX_CHARS,
        },
    )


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
