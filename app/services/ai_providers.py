"""Who answers in the AI chat: the shared free Cloudflare model or the user's own provider (LUNORA-186).

Every provider here speaks the OpenAI chat format, so ai_chat.py talks to all of them the same way.
The addresses are fixed: users choose a provider, never a URL, so no request can be sent into the
server's own network. The API key is a credential: stored encrypted, never shown again, logged or
exported, and sent to nobody but its provider.
"""

import json
import logging
import re
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError

from app.models import AiProviderConnection
from app.services.google_calendar import GoogleCalendarError, decrypt_token, encrypt_token
from app.services.throttle import count_hit

logger = logging.getLogger(__name__)

USER_AGENT = "Lunora AI Chat/1.0"
CLOUDFLARE_URL = "https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1/chat/completions"
MODELS_MAX_BYTES = 4 * 1024 * 1024
MODELS_TIMEOUT = 10
MODELS_CACHE_SECONDS = 24 * 60 * 60
ERROR_MAX_BYTES = 16 * 1024
USAGE_SECONDS = 25 * 60 * 60
MAX_DAILY_LIMIT = 10_000_000
OVERLOADED_SECONDS = 5 * 60  # how long the stand-in answers before the chosen model is tried again

KEY_RE = re.compile(r"[\x21-\x7e]{8,400}")
MODEL_RE = re.compile(r"[A-Za-z0-9@][A-Za-z0-9@._:/~-]{0,199}")
# Models in a provider's list that don't hold a text conversation.
NOT_CHAT_RE = re.compile(
    r"embed|image|audio|tts|whisper|live|moderation|dall-e|realtime|transcri|veo|imagen|guard|robotics"
    r"|computer-use|sora|search|ocr|instruct-\d|babbage|davinci|lyria|voxtral",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Provider:
    label: str
    base_url: str  # with /chat/completions and /models below it
    key_url: str  # where the user creates a key
    preferred: tuple  # patterns for the model chosen at first, the best first
    token_limit: str = "max_tokens"
    check_path: str = ""  # an address that needs the key, where /models is public
    own_headers: bool = False  # /models wants Anthropic's native headers
    day_zone: str = "UTC"  # where midnight starts a new day for its limits
    limits_url: str = ""  # where the user sees the limits per day
    stand_in: str = ""  # a quicker model that answers while the chosen one is overloaded


PROVIDERS = {
    "gemini": Provider(
        "Google Gemini",
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "https://aistudio.google.com/apikey",
        (r"^gemini-flash-latest$", r"^gemini-[\d.]+-flash$", r"flash"),
        day_zone="America/Los_Angeles",
        limits_url="https://aistudio.google.com/rate-limit",
        stand_in="gemini-flash-lite-latest",
    ),
    "openai": Provider(
        "OpenAI",
        "https://api.openai.com/v1",
        "https://platform.openai.com/api-keys",
        (r"^gpt-[\d.]+-mini$", r"mini", r"^gpt-"),
        # Its newer models refuse max_tokens.
        token_limit="max_completion_tokens",
    ),
    "anthropic": Provider(
        "Anthropic Claude",
        "https://api.anthropic.com/v1",
        "https://platform.claude.com/settings/keys",
        (r"haiku", r"sonnet"),
        own_headers=True,
    ),
    "openrouter": Provider(
        "OpenRouter",
        "https://openrouter.ai/api/v1",
        "https://openrouter.ai/settings/keys",
        (r"^openrouter/free$", r":free$", r"^openrouter/auto$"),
        check_path="/key",
    ),
    "mistral": Provider(
        "Mistral",
        "https://api.mistral.ai/v1",
        "https://console.mistral.ai/api-keys",
        (r"^mistral-small-latest$", r"^mistral-medium-latest$", r"latest$"),
    ),
    "groq": Provider(
        "Groq",
        "https://api.groq.com/openai/v1",
        "https://console.groq.com/keys",
        (r"gpt-oss-120b", r"gpt-oss", r"llama.*70b"),
    ),
}


@dataclass(frozen=True)
class Target:
    """Where one chat request goes. `shared` is the free Cloudflare model everyone uses together."""

    label: str
    url: str
    key: str
    model: str
    token_limit: str = "max_tokens"
    shared: bool = False
    connection: AiProviderConnection | None = None  # the user's own provider, whose requests are counted


def shared_available():
    return bool(settings.CLOUDFLARE_AI_ACCOUNT_ID and settings.CLOUDFLARE_AI_API_TOKEN)


def connection_for(user):
    connection = AiProviderConnection.objects.filter(user=user).first()
    return connection if connection is not None and connection.provider in PROVIDERS else None


def target_for(user):
    """The user's own provider if there is one, else the shared model; ValidationError without either.

    An own provider that fails is never replaced by the shared one: the user chose who gets the data.
    """
    connection = connection_for(user)
    if connection is not None:
        provider = PROVIDERS[connection.provider]
        return Target(
            label=provider.label,
            url=f"{provider.base_url}/chat/completions",
            key=_stored_key(connection),
            model=connection.model,
            token_limit=provider.token_limit,
            connection=connection,
        )
    if not shared_available():
        raise ValidationError("Trag zuerst unter „Anbieter“ deinen eigenen API-Key ein.")
    return Target(
        label="Cloudflare",
        url=CLOUDFLARE_URL.format(account=quote(settings.CLOUDFLARE_AI_ACCOUNT_ID, safe="")),
        key=settings.CLOUDFLARE_AI_API_TOKEN,
        model=settings.CLOUDFLARE_AI_CHAT_MODEL,
        shared=True,
    )


def describe(user):
    """What the chat page says about who answers."""
    connection = connection_for(user)
    if connection is not None:
        provider = PROVIDERS[connection.provider]
        return {
            "label": provider.label,
            "model": connection.model,
            "own": True,
            "limits_url": provider.limits_url,
        }
    if shared_available():
        return {"label": "Cloudflare", "model": "", "own": False}
    return None


def _stored_key(connection):
    try:
        return decrypt_token(connection.api_key_encrypted)
    except GoogleCalendarError:
        # The server's secret changed, or this is the dev instance with a copy of production's data.
        raise ValidationError(
            "Dein gespeicherter API-Key ist hier nicht lesbar. Trag ihn unter „Anbieter“ neu ein."
        ) from None


# ---- An overloaded model -------------------------------------------------------------------------
# Google's Flash models can take most of a minute for one word or answer 503 while its smaller ones
# answer at once. The stand-in is always a model of the same provider.


class Overloaded(ValidationError):
    """The model took too long or its provider answered with a server error."""


def _stand_in(connection):
    """The model that takes over from the chosen one, or "" if there is none."""
    model = PROVIDERS[connection.provider].stand_in
    return model if model != connection.model else ""


def _overloaded_key(connection):
    return f"ai-overloaded:{connection.user_id}:{connection.provider}:{connection.model}"


def model_in_use(connection):
    """The chosen model, or its stand-in as long as the chosen one is overloaded."""
    stand_in = _stand_in(connection)
    return stand_in if stand_in and cache.get(_overloaded_key(connection)) else connection.model


def ask(target, timeout, call):
    """`call(target, timeout)`, and once more with the stand-in when the chosen model is Overloaded."""
    if target.connection is None or not (stand_in := _stand_in(target.connection)):
        return call(target, timeout)
    if model_in_use(target.connection) != stand_in:
        started = time.monotonic()
        try:
            # The stand-in needs the rest.
            return call(target, timeout / 2)
        except Overloaded:
            cache.set(_overloaded_key(target.connection), 1, OVERLOADED_SECONDS)
            timeout -= time.monotonic() - started
    return call(replace(target, model=stand_in), timeout)


# ---- Usage of an own provider (LUNORA-204) -------------------------------------------------------
# With an API key alone no provider here tells how much of the day is left, so Lunora counts what it
# sends itself. Limits hold per model, so the count does too.


def _usage_day(connection):
    return datetime.now(ZoneInfo(PROVIDERS[connection.provider].day_zone)).date()


def _usage_key(connection, model, unit):
    return f"ai-own-{unit}:{connection.user_id}:{connection.provider}:{model}:{_usage_day(connection)}"


def count_request(target, data=None):
    """Count one request with the user's own key, and the tokens its answer names."""
    if target.connection is None:
        return
    usage = data.get("usage") if isinstance(data, dict) else None
    tokens = usage.get("total_tokens") if isinstance(usage, dict) else None
    count_hit(_usage_key(target.connection, target.model, "requests"), USAGE_SECONDS)
    if isinstance(tokens, int) and tokens > 0:
        count_hit(_usage_key(target.connection, target.model, "tokens"), USAGE_SECONDS, tokens)


def usage_today(connection):
    """Today's requests and tokens of the model that answers now, and what is left of the daily limit if
    it is known. The limit belongs to the chosen model, so a stand-in has none."""
    model = model_in_use(connection)
    requests = cache.get(_usage_key(connection, model, "requests"), 0)
    limit = connection.daily_limit if model == connection.model else None
    zone = ZoneInfo(PROVIDERS[connection.provider].day_zone)
    return {
        "model": connection.model,
        "stand_in": model if model != connection.model else "",
        "requests": requests,
        "tokens": cache.get(_usage_key(connection, model, "tokens"), 0),
        "limit": limit,
        "left": max(limit - requests, 0) if limit else None,
        "resets_at": datetime.combine(
            _usage_day(connection) + timedelta(days=1), datetime.min.time(), tzinfo=zone
        ),
    }


def _named_daily_limit(body):
    """The requests per day Gemini names once they are used up; None for every other refusal."""
    try:
        data = json.loads(body)
        # Its OpenAI-style address wraps the error in a list.
        error = (data[0] if isinstance(data, list) else data)["error"]
        for detail in error["details"]:
            for violation in detail.get("violations", ()):
                if "RequestsPerDay" in violation["quotaId"]:
                    limit = int(violation["quotaValue"])
                    return limit if 0 < limit <= MAX_DAILY_LIMIT else None
    except (ValueError, LookupError, TypeError, AttributeError):
        pass
    return None


def refused(target, error):
    """What an HTTP error of the user's own provider means; also keeps today's count right.

    Raises Overloaded when the provider itself failed."""
    body = _error_body(error)
    if limit := _named_daily_limit(body):
        connection = target.connection
        AiProviderConnection.objects.filter(pk=connection.pk, model=target.model).update(daily_limit=limit)
        # Used up, whatever other apps with the same key had part in it.
        cache.set(_usage_key(connection, target.model, "requests"), limit, USAGE_SECONDS)
    elif error.code not in (401, 403, 429):
        # Gemini counts failed requests too, only refused ones not.
        count_request(target)
    text = _refusal_text(target.label, error.code, body)
    if error.code >= 500:
        raise Overloaded(text)
    return text


def unanswered(target, error):
    """The same for a request that got no usable answer; raises Overloaded when it took too long."""
    if isinstance(error, TimeoutError):
        count_request(target)  # it arrived, so the provider counts it
        raise Overloaded(_overloaded_text(target.label))
    return f"{target.label} ist gerade nicht erreichbar. Versuch es gleich noch einmal."


def _overloaded_text(label):
    return (
        f"{label} ist gerade überlastet und antwortet nicht rechtzeitig. Versuch es später noch einmal oder "
        "wähl unter „Anbieter“ ein anderes Modell."
    )


def _error_body(error):
    try:
        return error.read(ERROR_MAX_BYTES).decode("utf-8", "replace")
    except (OSError, ValueError, AttributeError):
        return ""


def refusal_text(label, error):
    return _refusal_text(label, error.code, _error_body(error))


def _refusal_text(label, code, body):
    """An HTTP error of the user's own provider in words. Its text is never shown or logged: some
    providers repeat part of the key in it."""
    body = body.lower()
    # Gemini answers a wrong key with 400.
    if code in (401, 403) or (code == 400 and "api key" in body):
        return f"{label} nimmt deinen API-Key nicht an. Prüf ihn unter „Anbieter“."
    if code == 402 or "insufficient_quota" in body or "credit balance" in body:
        return f"Dein Guthaben bei {label} ist aufgebraucht."
    if code == 429:
        return f"Dein Limit bei {label} ist gerade erreicht. Versuch es später noch einmal."
    if code in (400, 404, 422):
        return f"{label} kann mit diesem Modell nicht antworten. Wähl unter „Anbieter“ ein anderes."
    if code == 503:
        return _overloaded_text(label)
    return f"{label} ist gerade nicht erreichbar. Versuch es gleich noch einmal."


def _get(provider, path, key):
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if provider.own_headers:
        headers |= {"x-api-key": key, "anthropic-version": "2023-06-01"}
    else:
        headers["Authorization"] = f"Bearer {key}"
    try:
        with urlopen(
            Request(f"{provider.base_url}{path}", headers=headers), timeout=MODELS_TIMEOUT
        ) as response:
            data = json.loads(response.read(MODELS_MAX_BYTES).decode("utf-8"))
    except HTTPError as error:
        logger.warning("AI provider %s refused with HTTP %s", provider.label, error.code)
        raise ValidationError(refusal_text(provider.label, error)) from None
    except (URLError, TimeoutError, OSError, ValueError) as error:
        logger.warning("AI provider %s failed: %s", provider.label, error.__class__.__name__)
        raise ValidationError(f"{provider.label} ist gerade nicht erreichbar.") from None
    return data if isinstance(data, dict) else {}


def _fetch_models(provider, key):
    if provider.check_path:
        _get(provider, provider.check_path, key)
    path = "/models?limit=1000" if provider.own_headers else "/models"
    rows = _get(provider, path, key).get("data")
    names = set()
    for row in rows if isinstance(rows, list) else []:
        name = row.get("id") if isinstance(row, dict) else None
        if isinstance(name, str):
            name = name.removeprefix("models/")
            if MODEL_RE.fullmatch(name) and not NOT_CHAT_RE.search(name):
                names.add(name)
    return sorted(names, key=_version_key, reverse=True)


def _version_key(name):
    """Sorts "gpt-10" after "gpt-9"; dates and version numbers count as numbers."""
    return [(1, int(part), "") if part.isdigit() else (0, 0, part) for part in re.split(r"(\d+)", name)]


def _first_choice(provider, models):
    for pattern in provider.preferred:
        for name in models:
            if re.search(pattern, name):
                return name
    return models[0]


def _models_key(user):
    return f"ai-chat-models:{user.pk}"


def model_names(user):
    """The models of the user's provider for the suggestions; empty when it can't be asked right now."""
    connection = connection_for(user)
    if connection is None:
        return []
    names = cache.get(_models_key(user))
    if names is None:
        try:
            names = _fetch_models(PROVIDERS[connection.provider], _stored_key(connection))
        except ValidationError:
            return []
        cache.set(_models_key(user), names, MODELS_CACHE_SECONDS)
    return names


def connect(user, provider_id, key):
    """Check the key with its provider, store it and pick a first model."""
    provider = PROVIDERS.get(provider_id)
    if provider is None:
        raise ValidationError("Wähl einen Anbieter aus.")
    key = key.strip()
    if not KEY_RE.fullmatch(key):
        raise ValidationError("Das sieht nicht nach einem API-Key aus.")
    models = _fetch_models(provider, key)
    if not models:
        raise ValidationError(f"{provider.label} bietet für diesen Key kein passendes Modell an.")
    connection, _created = AiProviderConnection.objects.update_or_create(
        user=user,
        defaults={
            "provider": provider_id,
            "model": _first_choice(provider, models),
            "api_key_encrypted": encrypt_token(key),
            "daily_limit": None,
        },
    )
    cache.set(_models_key(user), models, MODELS_CACHE_SECONDS)
    return connection


def set_model(user, model, daily_limit=""):
    """Choose the model and the requests per day it allows ("" when unknown)."""
    model = model.strip()
    if not MODEL_RE.fullmatch(model):
        raise ValidationError("Diesen Modellnamen gibt es nicht.")
    limit = None
    if daily_limit.strip():
        try:
            limit = int(daily_limit)
        except ValueError:
            limit = 0
        if not 0 < limit <= MAX_DAILY_LIMIT:
            raise ValidationError("Das Tageslimit muss eine ganze Zahl ab 1 sein.")
    connection = connection_for(user)
    if connection is None:
        return
    if model != connection.model and limit == connection.daily_limit:
        limit = None  # the old model's limit, left standing in the form
    AiProviderConnection.objects.filter(pk=connection.pk).update(model=model, daily_limit=limit)


def disconnect(user):
    AiProviderConnection.objects.filter(user=user).delete()
    cache.delete(_models_key(user))
