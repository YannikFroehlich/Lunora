"""eBay product details for wish lists through eBay's official Browse API.

eBay answers automated page requests with 403, so its listings are read through the API instead,
with the app keys of a free eBay developer account (`LUNORA_EBAY_CLIENT_ID`/`_SECRET`). An
application token (client credentials) is cached until shortly before it expires. Every call goes to
the fixed host api.ebay.com with a numeric item number taken from the link, so no user-supplied
address is fetched here; the keys and the token are never logged.

Listings with variants (size, color …) are an item group: with the link's `var` the exact variant is
read, without it the group's first variant.
"""

import base64
import json
import logging
from decimal import Decimal, InvalidOperation
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import urlencode

from django.conf import settings
from django.core.cache import cache

from app.services.safe_fetch import FetchError

logger = logging.getLogger(__name__)

API_BASE = "https://api.ebay.com"
SCOPE = "https://api.ebay.com/oauth/api_scope"
TOKEN_CACHE_KEY = "ebay:application-token"
TIMEOUT_SECONDS = 10
USER_AGENT = "Lunora-Wunschliste/1.0"
AVAILABILITY_LABELS = {
    "IN_STOCK": "Auf Lager",
    "LIMITED_STOCK": "Nur noch wenige",
    "OUT_OF_STOCK": "Nicht verfügbar",
}
CURRENCY_SYMBOLS = {"EUR": "€", "USD": "$", "GBP": "£"}
# eBay's error for an item number that stands for a listing with variants.
ITEM_GROUP_ERROR_ID = 11006


def is_configured():
    return bool(settings.LUNORA_EBAY_CLIENT_ID and settings.LUNORA_EBAY_CLIENT_SECRET)


class ApiError(Exception):
    def __init__(self, status, error_ids):
        super().__init__(status)
        self.status = status
        self.error_ids = error_ids


def _request(url, *, headers, data=None):
    """The parsed JSON body of one call; raises ApiError for HTTP errors, FetchError when eBay can't be
    reached. The only place that talks to eBay, so tests replace it."""
    req = urlrequest.Request(url, data=data, headers={"User-Agent": USER_AGENT, **headers})
    try:
        with urlrequest.urlopen(req, timeout=TIMEOUT_SECONDS) as response:
            return json.loads(response.read(2_000_000).decode("utf-8"))
    except urlerror.HTTPError as error:
        try:
            body = json.loads(error.read(200_000).decode("utf-8"))
        except ValueError:
            body = {}
        errors = body.get("errors") if isinstance(body, dict) else None
        ids = [entry.get("errorId") for entry in errors or [] if isinstance(entry, dict)]
        raise ApiError(error.code, ids) from None
    except (urlerror.URLError, TimeoutError, OSError, ValueError):
        raise FetchError("eBay ist gerade nicht erreichbar.") from None


def _access_token():
    token = cache.get(TOKEN_CACHE_KEY)
    if token:
        return token
    credentials = f"{settings.LUNORA_EBAY_CLIENT_ID}:{settings.LUNORA_EBAY_CLIENT_SECRET}"
    try:
        body = _request(
            f"{API_BASE}/identity/v1/oauth2/token",
            headers={
                "Authorization": "Basic " + base64.b64encode(credentials.encode()).decode(),
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data=urlencode({"grant_type": "client_credentials", "scope": SCOPE}).encode(),
        )
    except ApiError as error:
        logger.warning("eBay refused the application token request (HTTP %s).", error.status)
        raise FetchError("eBay hat die Zugangsdaten von Lunora abgelehnt.") from None
    token = body.get("access_token") if isinstance(body, dict) else None
    if not isinstance(token, str) or not token:
        raise FetchError("eBay hat die Zugangsdaten von Lunora abgelehnt.")
    expires_in = body.get("expires_in")
    lifetime = expires_in if isinstance(expires_in, int) else 7200
    cache.set(TOKEN_CACHE_KEY, token, max(60, lifetime - 300))
    return token


def _browse(path, params, marketplace):
    query = urlencode(params)
    return _request(
        f"{API_BASE}/buy/browse/v1/{path}?{query}",
        headers={
            "Authorization": f"Bearer {_access_token()}",
            "X-EBAY-C-MARKETPLACE-ID": marketplace,
            "Accept-Language": "de-DE",
            "Accept": "application/json",
        },
    )


def _amount(price):
    if not isinstance(price, dict):
        return None, "€"
    currency = str(price.get("currency") or "EUR").upper()
    try:
        value = Decimal(str(price.get("value"))).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None, CURRENCY_SYMBOLS.get(currency, currency[:3])
    if not Decimal(0) <= value < Decimal("100000000"):
        value = None
    return value, CURRENCY_SYMBOLS.get(currency, currency[:3])


def _product(item):
    """The wish list's product fields from one Browse API item."""
    title = " ".join(str(item.get("title") or "").split())
    if not title:
        raise FetchError("eBay hat zu diesem Artikel keine Angaben geliefert.")
    # Auctions have a current bid instead of a fixed price.
    price, currency = _amount(item.get("price") or item.get("currentBidPrice"))
    image = item.get("image") if isinstance(item.get("image"), dict) else {}
    image_url = str(image.get("imageUrl") or "")
    if not image_url.startswith("https://"):
        image_url = ""
    availabilities = item.get("estimatedAvailabilities")
    status = ""
    if isinstance(availabilities, list) and availabilities and isinstance(availabilities[0], dict):
        status = AVAILABILITY_LABELS.get(availabilities[0].get("estimatedAvailabilityStatus"), "")
    condition = " ".join(str(item.get("condition") or "").split())
    return {
        "title": title[:300],
        "price": price,
        "currency": currency,
        # eBay's 1600 px picture is more than a wish list needs.
        "image_url": image_url.replace("/s-l1600.", "/s-l500.")[:500],
        "rating": None,
        "review_count": None,
        "availability": " · ".join(part for part in (condition, status) if part)[:120],
        "canonical": "",
    }


def fetch_item(item_number, variation, marketplace):
    """The product fields of an eBay listing; raises FetchError with a German reason."""
    params = {"legacy_item_id": item_number}
    if variation:
        params["legacy_variation_id"] = variation
    try:
        return _product(_browse("item/get_item_by_legacy_id", params, marketplace))
    except ApiError as error:
        if error.status in (400, 404) and ITEM_GROUP_ERROR_ID in error.error_ids and not variation:
            return _first_of_group(item_number, marketplace)
        if error.status in (400, 404):
            raise FetchError("Diesen eBay-Artikel gibt es nicht (mehr).") from None
        if error.status in (401, 403):
            cache.delete(TOKEN_CACHE_KEY)
            raise FetchError("eBay hat die Zugangsdaten von Lunora abgelehnt.") from None
        if error.status == 429:
            raise FetchError("eBay nimmt gerade keine weiteren Abfragen an.") from None
        raise FetchError("eBay ist gerade nicht erreichbar.") from None


def _first_of_group(item_number, marketplace):
    try:
        body = _browse("item/get_items_by_item_group", {"item_group_id": item_number}, marketplace)
    except ApiError:
        raise FetchError("Diesen eBay-Artikel gibt es nicht (mehr).") from None
    items = body.get("items") if isinstance(body, dict) else None
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        raise FetchError("Diesen eBay-Artikel gibt es nicht (mehr).")
    return _product(items[0])
