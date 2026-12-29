"""One answer from an AI to one text, on demand only: the buttons on tickets (ticket_summary.py) and
documentation pages (doc_summary.py) and questions to the search page (ai_search.py).

Uses the AI chat's settings (ai_providers.py): the user's own provider and model if there is one, else
Cloudflare Workers AI (free daily allocation; Cloudflare doesn't train on the content). Without either
the buttons are hidden.
"""

import json
import logging
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError

from app.services import ai_providers

logger = logging.getLogger(__name__)

API_URL = "https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/{model}"
RESPONSE_MAX_BYTES = 256 * 1024
# One request per person every 30 seconds keeps the free daily allocation for everyone.
THROTTLE_SECONDS = 30
# With an own key it only catches double clicks.
OWN_THROTTLE_SECONDS = 5
ANSWER_MAX_TOKENS = 600
# Own models may think first, and that counts too.
OWN_ANSWER_MAX_TOKENS = 4000
UNAVAILABLE = "Die KI ist gerade nicht verfügbar."


def provider_label(user):
    """The name of who would answer, or "" when nobody is set up and the buttons stay hidden."""
    provider = ai_providers.describe(user)
    return provider["label"] if provider else ""


class Throttled(ValidationError):
    """The user asked again too soon."""


def complete(user, system_prompt, prompt, *, timeout=None, follow_up=False):
    """The answer to ``prompt``; ValidationError with a message for the user when there is none.

    ``follow_up`` marks the second request of one click, which the throttle lets through."""
    target = ai_providers.target_for(user)
    throttle = THROTTLE_SECONDS if target.shared else OWN_THROTTLE_SECONDS
    if not follow_up and not cache.add(f"ai-text-throttle:{user.pk}", 1, throttle):
        raise Throttled("Bitte warte einen Moment vor der nächsten KI-Anfrage.")
    return ai_providers.ask(
        target,
        timeout or settings.CLOUDFLARE_AI_TIMEOUT,
        lambda asked, seconds: _call_model(asked, system_prompt, prompt, seconds),
    )


def _call_model(target, system_prompt, prompt, timeout):
    payload = {
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt},
        ]
    }
    if target.shared:
        url = API_URL.format(
            account=quote(settings.CLOUDFLARE_AI_ACCOUNT_ID, safe=""),
            model=quote(settings.CLOUDFLARE_AI_MODEL, safe="@/"),
        )
        payload["max_tokens"] = ANSWER_MAX_TOKENS
    else:
        url = target.url
        payload |= {"model": target.model, target.token_limit: OWN_ANSWER_MAX_TOKENS}
    request = Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {target.key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "Lunora AI Text/1.0",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read(RESPONSE_MAX_BYTES).decode("utf-8"))
    except HTTPError as error:
        logger.warning("AI text request to %s failed with HTTP %s", target.label, error.code)
        if not target.shared:
            raise ValidationError(ai_providers.refused(target, error)) from None
        # 429: the free daily allocation is used up (resets at 00:00 UTC) or rate limited.
        if error.code == 429:
            raise ValidationError(
                "Das KI-Kontingent für heute ist aufgebraucht. Versuch es morgen wieder."
            ) from None
        raise ValidationError(UNAVAILABLE) from None
    except (URLError, TimeoutError, OSError, ValueError) as error:
        logger.warning("AI text request to %s failed: %s", target.label, error.__class__.__name__)
        if not target.shared:
            raise ValidationError(ai_providers.unanswered(target, error)) from None
        raise ValidationError(UNAVAILABLE) from None
    ai_providers.count_request(target, data)
    text = _answer_text(data)
    if not text:
        logger.warning("AI text answer from %s has no text", target.label)
        raise ValidationError("Die KI hat nichts geliefert. Versuch es noch einmal.")
    return text


def _answer_text(data):
    """Cloudflare wraps its answer in "result": classic models put the text in "response", OpenAI-style
    ones in "choices", as every own provider does."""
    result = data.get("result", data) if isinstance(data, dict) else None
    if not isinstance(result, dict):
        return ""
    text = result.get("response")
    choices = result.get("choices")
    if not text and isinstance(choices, list) and choices and isinstance(choices[0], dict):
        text = (choices[0].get("message") or {}).get("content")
    if not isinstance(text, str):
        return ""
    # Some models put their reasoning into the answer.
    return re.sub(r"<think>.*?(?:</think>|$)", "", text, flags=re.DOTALL).strip()
