"""Speech input for the AI chat (LUNORA-189): turns a short recording into text.

The recording goes to the user's own provider where that offers transcription, else to Whisper on
Cloudflare Workers AI, on the same free daily allocation as the chat. It is never stored; the text only
lands in the chat's input field, where the user can correct it before sending.
"""

import base64
import json
import logging
import secrets
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone

from app.services import ai_chat, ai_providers
from app.services.chat_files import AUDIO_EXTENSIONS, audio_content_type, validate_audio
from app.services.throttle import count_hit
from app.services.user_preferences import localtime_for_user

logger = logging.getLogger(__name__)

CLOUDFLARE_URL = (
    "https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/@cf/openai/whisper-large-v3-turbo"
)
# Providers with OpenAI's /audio/transcriptions, and the model for it.
OWN_MODELS = {
    "openai": "gpt-4o-mini-transcribe",
    "groq": "whisper-large-v3-turbo",
    "mistral": "voxtral-mini-latest",
}
LANGUAGE = "de"
MAX_SECONDS = 120
MAX_BYTES = 5 * 1024 * 1024
RESPONSE_MAX_BYTES = 512 * 1024
TIMEOUT = 40
RECORDINGS_PER_DAY = 60
# 46.63 neurons per minute of audio. The length is estimated from the size at a low bitrate (24 kbit/s),
# so the count is rather too high than too low.
NEURONS_PER_MINUTE = 47
BYTES_PER_MINUTE = 24_000 // 8 * 60


def provider_label(user):
    """Who would write down what the user says, or "" when nobody can and the button stays hidden."""
    connection = ai_providers.connection_for(user)
    if connection is not None and connection.provider in OWN_MODELS:
        return ai_providers.PROVIDERS[connection.provider].label
    return "Cloudflare" if ai_providers.shared_available() else ""


def transcribe(user, upload):
    """The text spoken in ``upload``; ValidationError with a message for the user when there is none."""
    if upload is None or Path(upload.name).suffix.lower() not in AUDIO_EXTENSIONS:
        raise ValidationError("Diese Aufnahme kann Lunora nicht lesen.")
    if upload.size > MAX_BYTES:
        raise ValidationError("Die Aufnahme ist zu lang.")
    validate_audio(upload)
    upload.seek(0)
    audio = upload.read()
    label = provider_label(user)
    if not label:
        raise ValidationError("Die Spracheingabe ist nicht eingerichtet.")
    connection = ai_providers.connection_for(user)
    if connection is not None and connection.provider in OWN_MODELS:
        request = _own_request(user, connection.provider, audio, Path(upload.name).suffix.lower())
        own = True
    else:
        day = localtime_for_user(timezone.now(), user).date()
        if count_hit(f"ai-speech:{user.pk}:{day}", 25 * 60 * 60) > RECORDINGS_PER_DAY:
            raise ValidationError(f"Mehr als {RECORDINGS_PER_DAY} Aufnahmen am Tag gehen nicht.")
        ai_chat.check_neurons()
        request = _shared_request(audio)
        own = False
    data = _send(request, label, own=own)
    if not own:
        ai_chat.add_neurons(len(audio) * NEURONS_PER_MINUTE // BYTES_PER_MINUTE + 1)
    result = data.get("result", data) if isinstance(data, dict) else None
    text = result.get("text") if isinstance(result, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise ValidationError("Ich habe nichts verstanden. Versuch es noch einmal.")
    return text.strip()[: ai_chat.MESSAGE_MAX_CHARS]


def _shared_request(audio):
    body = {"audio": base64.b64encode(audio).decode("ascii"), "language": LANGUAGE}
    return Request(
        CLOUDFLARE_URL.format(account=quote(settings.CLOUDFLARE_AI_ACCOUNT_ID, safe="")),
        data=json.dumps(body).encode("ascii"),
        headers=_headers(settings.CLOUDFLARE_AI_API_TOKEN, "application/json"),
        method="POST",
    )


def _own_request(user, provider_id, audio, extension):
    target = ai_providers.target_for(user)
    boundary = f"lunora-{secrets.token_hex(16)}"
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        for name, value in (("model", OWN_MODELS[provider_id]), ("language", LANGUAGE))
    ]
    # The name is ours: the browser's could break out of the header.
    parts.append(
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="aufnahme{extension}"\r\n'
            f"Content-Type: {audio_content_type('aufnahme' + extension)}\r\n\r\n"
        ).encode()
        + audio
        + f"\r\n--{boundary}--\r\n".encode()
    )
    return Request(
        f"{ai_providers.PROVIDERS[provider_id].base_url}/audio/transcriptions",
        data=b"".join(parts),
        headers=_headers(target.key, f"multipart/form-data; boundary={boundary}"),
        method="POST",
    )


def _headers(key, content_type):
    return {
        "Authorization": f"Bearer {key}",
        "Content-Type": content_type,
        "Accept": "application/json",
        "User-Agent": ai_providers.USER_AGENT,
    }


def _send(request, label, *, own):
    try:
        with urlopen(request, timeout=TIMEOUT) as response:
            return json.loads(response.read(RESPONSE_MAX_BYTES).decode("utf-8"))
    except HTTPError as error:
        logger.warning("Speech request to %s failed with HTTP %s", label, error.code)
        if own and error.code in (401, 402, 403, 429):
            raise ValidationError(ai_providers.refusal_text(label, error)) from None
        if error.code == 429:
            raise ValidationError(ai_chat.USED_UP) from None
        raise ValidationError(f"{label} konnte die Aufnahme nicht verarbeiten.") from None
    except (URLError, TimeoutError, OSError, ValueError) as error:
        logger.warning("Speech request to %s failed: %s", label, error.__class__.__name__)
        raise ValidationError("Die Spracheingabe ist gerade nicht verfügbar.") from None
