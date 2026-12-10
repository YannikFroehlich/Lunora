"""MCP (Model Context Protocol) endpoint for AI assistants such as Claude or Gemini.

Streamable HTTP without sessions or server-sent events: every POST to /mcp carries one JSON-RPC
message and gets one JSON answer (a notification gets 202 and no body). The assistant signs in
through the Keycloak realm's own OAuth flow; /.well-known/oauth-protected-resource points it there.
Each request then brings a realm access token, which must carry the realm's signature
(`oidc_backchannel.verify_signed_token`), be unexpired, and have been issued to one of
`LUNORA_MCP_CLIENT_IDS`; its `sub` finds the Lunora account like the SSO sign-in does, but an
unlinked account is refused rather than created.

The tools work through the same service functions as the pages. Each names the area and level it
needs (TOOL_ACCESS); a user only sees and may call the tools their own choices on the settings
page allow (assistant_permissions.py), and only while the area's feature flag is on.
"""

import time

from django.conf import settings

from app.forms import ShoppingItemForm
from app.models import Profile, ShoppingItem
from app.services.assistant_permissions import AREAS, READ, WRITE, allows, area_levels
from app.services.oidc_backchannel import TokenError, verify_signed_token
from app.services.shopping import CATEGORIES, classify_item
from app.services.shopping_lists import list_owner_for, shopping_list_owners
from app.services.shopping_products import add_shopping_item
from app.services.system_settings import feature_enabled, user_can_login

# Newest first; an unknown version asked for by a client gets the newest one.
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
CLOCK_SKEW = 60  # seconds an access token is still taken after its `exp`
CALLS_PER_MINUTE = 60
MAX_ITEMS_PER_CALL = 50
# The scopes assistants ask Keycloak for. Without them a client asks for every scope the realm lists
# (service_account, kc-admin-api …) and Keycloak refuses the sign-in with "Invalid scopes".
SCOPES = ("openid",)
SERVER_INFO = {"name": "lunora", "title": "Lunora", "version": "1.0"}
INSTRUCTIONS = (
    "Lunora ist das persönliche Dashboard des Nutzers. Mit diesen Werkzeugen liest und ändert der "
    "Assistent seinen Einkaufszettel. Artikel heißen wie im Laden, auf Deutsch („Eier“, „Milch“, "
    "„Zwiebeln“); die Menge gehört nicht in den Namen, sondern in `quantity` („6 Stück“, „1 l“). "
    "Ohne `list_id` gilt der eigene Zettel; geteilte Zettel nennt shopping_list_get."
)

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602


class AccessError(Exception):
    """A request the endpoint refuses: `status` 401 (no valid token) or 403 (no usable account)."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def is_configured():
    return bool(settings.OIDC_ISSUER and settings.LUNORA_MCP_CLIENT_IDS)


def user_for_access_token(token, now=None):
    """The Lunora user a Keycloak access token stands for; AccessError if it is not good enough."""
    try:
        claims = verify_signed_token(token, issuer=settings.OIDC_ISSUER, user_agent="Lunora")
    except TokenError as error:
        raise AccessError(401, "Ungültiges Zugriffstoken.") from error
    now = time.time() if now is None else now
    expires_at = claims.get("exp")
    if (
        claims.get("iss") != settings.OIDC_ISSUER
        # Keycloak marks its token kinds: an ID or refresh token must not pass as an access token.
        or claims.get("typ") != "Bearer"
        or claims.get("azp") not in settings.LUNORA_MCP_CLIENT_IDS
        or not isinstance(expires_at, (int, float))
        or expires_at < now - CLOCK_SKEW
        or not isinstance(claims.get("sub"), str)
        or not claims["sub"]
    ):
        raise AccessError(401, "Ungültiges Zugriffstoken.")
    if settings.OIDC_REQUIRED_GROUP and settings.OIDC_REQUIRED_GROUP not in (claims.get("groups") or []):
        raise AccessError(403, "Dein Konto hat keinen Zugriff auf diese Lunora-Instanz.")
    profile = Profile.objects.select_related("user").filter(oidc_subject=claims["sub"]).first()
    if profile is None:
        raise AccessError(
            403,
            "Mit diesem Keycloak-Konto ist noch kein Lunora-Konto verknüpft. Melde dich einmal über "
            "„Mit yfserver-Konto anmelden“ bei Lunora an.",
        )
    user = profile.user
    if not user.is_active or not user_can_login(user):
        raise AccessError(403, "Dieses Lunora-Konto ist deaktiviert.")
    return user


def _list_id_schema():
    return {
        "type": "integer",
        "description": "Nummer eines geteilten Zettels aus shopping_list_get; weglassen für den eigenen.",
    }


TOOLS = [
    {
        "name": "shopping_list_get",
        "title": "Einkaufszettel anzeigen",
        "description": (
            "Zeigt den Einkaufszettel: die offenen Artikel nach Gängen im Laden, was schon im Wagen "
            "ist, und welche geteilten Zettel es gibt (mit ihrer list_id)."
        ),
        "inputSchema": {"type": "object", "properties": {"list_id": _list_id_schema()}},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "shopping_list_add",
        "title": "Auf den Einkaufszettel setzen",
        "description": (
            "Setzt Artikel auf den Einkaufszettel. Steht ein Artikel schon drauf oder ist er "
            "abgehakt, kommt er wieder als offen zurück, statt doppelt dazustehen."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": MAX_ITEMS_PER_CALL,
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "Artikel, z. B. „Milch“"},
                            "quantity": {"type": "string", "description": "Menge, z. B. „2 l“ (optional)"},
                        },
                        "required": ["name"],
                    },
                },
                "list_id": _list_id_schema(),
            },
            "required": ["items"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "shopping_list_check",
        "title": "Artikel abhaken",
        "description": (
            "Hakt Artikel auf dem Einkaufszettel ab (in den Wagen gelegt) oder mit done=false wieder auf."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "names": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": MAX_ITEMS_PER_CALL,
                    "items": {"type": "string"},
                    "description": "Namen der Artikel, wie sie auf dem Zettel stehen",
                },
                "done": {"type": "boolean", "description": "false hakt wieder auf; Standard true"},
                "list_id": _list_id_schema(),
            },
            "required": ["names"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
]


class ToolError(Exception):
    """A tool call that can't be done; the assistant sees the message and can try otherwise."""


def _list_owner(user, arguments):
    list_id = arguments.get("list_id")
    if list_id is not None and (not isinstance(list_id, int) or isinstance(list_id, bool)):
        raise ToolError("list_id muss eine Zahl aus shopping_list_get sein.")
    owner = list_owner_for(user, str(list_id) if list_id is not None else None)
    if owner is None:
        raise ToolError("Dieser Einkaufszettel ist nicht (mehr) mit dir geteilt.")
    return owner


def _list_label(user, owner):
    if owner == user:
        return "Dein Einkaufszettel"
    name = (
        getattr(getattr(owner, "profile", None), "display_name", "")
        or owner.get_full_name()
        or owner.username
    )
    return f"Einkaufszettel von {name}"


def _item_label(item):
    return f"{item.name} ({item.quantity})" if item.quantity else item.name


def _shopping_list_get(user, arguments):
    owner = _list_owner(user, arguments)
    items = list(ShoppingItem.objects.filter(owner=owner))
    open_by_category = {}
    for item in items:
        if not item.is_done:
            open_by_category.setdefault(classify_item(item.name)[0], []).append(item)
    lines = [f"{_list_label(user, owner)}:"]
    if not open_by_category:
        lines.append("Nichts offen.")
    for key, label, _emoji in CATEGORIES:
        if key in open_by_category:
            lines.append(f"{label}: " + ", ".join(_item_label(item) for item in open_by_category[key]))
    done = [item for item in items if item.is_done]
    if done:
        lines.append("Im Wagen (abgehakt): " + ", ".join(_item_label(item) for item in done))
    owners = shopping_list_owners(user)
    if len(owners) > 1:
        lines.append("")
        lines.append("Zettel, auf die du Zugriff hast:")
        lines += [f"- list_id {other.pk}: {_list_label(user, other)}" for other in owners]
    return "\n".join(lines)


def _shopping_list_add(user, arguments):
    owner = _list_owner(user, arguments)
    raw_items = arguments.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise ToolError("items muss eine Liste von Artikeln sein.")
    if len(raw_items) > MAX_ITEMS_PER_CALL:
        raise ToolError(f"Höchstens {MAX_ITEMS_PER_CALL} Artikel auf einmal.")
    added, problems = [], []
    for raw in raw_items:
        if not isinstance(raw, dict) or not isinstance(raw.get("name"), str):
            problems.append("Ein Artikel ohne Namen wurde übersprungen.")
            continue
        quantity = raw.get("quantity") if isinstance(raw.get("quantity"), str) else ""
        # The page's own form: same trimming and length limits as typing it in.
        form = ShoppingItemForm(data={"name": raw["name"], "quantity": quantity})
        if not form.is_valid():
            errors = "; ".join(error for field_errors in form.errors.values() for error in field_errors)
            problems.append(f"„{raw['name'][:60]}“: {errors}")
            continue
        name, quantity = form.cleaned_data["name"], form.cleaned_data["quantity"]
        error = add_shopping_item(owner, name, quantity)
        if error:
            problems.append(error)
            break
        added.append(f"{name} ({quantity})" if quantity else name)
    lines = []
    if added:
        target = "deinen Einkaufszettel" if owner == user else f"den {_list_label(user, owner)}"
        lines.append(f"Auf {target} gesetzt: " + ", ".join(added))
    lines += problems
    if not added:
        raise ToolError("\n".join(lines) or "Nichts hinzugefügt.")
    return "\n".join(lines)


def _shopping_list_check(user, arguments):
    owner = _list_owner(user, arguments)
    names = arguments.get("names")
    done = arguments.get("done", True)
    if not isinstance(names, list) or not names or not all(isinstance(name, str) for name in names):
        raise ToolError("names muss eine Liste von Artikelnamen sein.")
    if len(names) > MAX_ITEMS_PER_CALL:
        raise ToolError(f"Höchstens {MAX_ITEMS_PER_CALL} Artikel auf einmal.")
    if not isinstance(done, bool):
        raise ToolError("done muss true oder false sein.")
    items = list(ShoppingItem.objects.filter(owner=owner))
    changed, missing = [], []
    for raw_name in names:
        wanted = raw_name.strip().casefold()
        # Exactly the name first; otherwise the one item whose name contains it ("Milch" for
        # "Hafermilch" only when nothing else matches).
        matches = [item for item in items if item.name.casefold() == wanted]
        if not matches and wanted:
            matches = [item for item in items if wanted in item.name.casefold()]
        if len(matches) != 1:
            missing.append(raw_name.strip()[:60])
            continue
        item = matches[0]
        if item.is_done != done:
            item.is_done = done
            item.save(update_fields=["is_done"])
        changed.append(item.name)
    lines = []
    if changed:
        lines.append(("Abgehakt: " if done else "Wieder offen: ") + ", ".join(changed))
    if missing:
        lines.append("Nicht eindeutig gefunden: " + ", ".join(missing))
    if not changed:
        raise ToolError("\n".join(lines))
    return "\n".join(lines)


TOOL_HANDLERS = {
    "shopping_list_get": _shopping_list_get,
    "shopping_list_add": _shopping_list_add,
    "shopping_list_check": _shopping_list_check,
}
# tool: (area in assistant_permissions.AREAS, level it needs). Every tool must be listed here.
TOOL_ACCESS = {
    "shopping_list_get": ("shopping", READ),
    "shopping_list_add": ("shopping", WRITE),
    "shopping_list_check": ("shopping", WRITE),
}


def _refusal_reason(user, name):
    """Why `user` may not call tool `name` right now, or None if they may."""
    area, needed = TOOL_ACCESS[name]
    label = AREAS[area]["label"]
    if not feature_enabled(AREAS[area]["feature"]):
        return f"{label} ist in Lunora gerade deaktiviert."
    if not allows(area_levels(user.profile), area, needed):
        what = "ändern" if needed == WRITE else "lesen"
        return (
            f"Du hast Assistenten nicht erlaubt, den Bereich „{label}“ zu {what}. Das lässt sich in "
            "Lunora unter Einstellungen → Sicherheit → KI-Assistenten ändern."
        )
    return None


def visible_tools(user):
    """The tools `user` may call: what tools/list shows, so the assistant doesn't offer the rest."""
    return [tool for tool in TOOLS if _refusal_reason(user, tool["name"]) is None]


def _tool_result(text, *, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def call_tool(user, name, arguments):
    # Checked again here: the assistant may still hold a tool list from before a setting changed.
    if reason := _refusal_reason(user, name):
        return _tool_result(reason, is_error=True)
    try:
        return _tool_result(TOOL_HANDLERS[name](user, arguments))
    except ToolError as error:
        return _tool_result(str(error), is_error=True)


def _error(message_id, code, text):
    return {"jsonrpc": "2.0", "id": message_id, "error": {"code": code, "message": text}}


def parse_error():
    return _error(None, PARSE_ERROR, "Parse error")


def handle_message(user, message):
    """The JSON-RPC answer to one message, or None for a notification."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _error(None, INVALID_REQUEST, "Invalid Request")
    method = message.get("method")
    if "id" not in message:
        # Notifications ("notifications/initialized", cancellations): nothing to answer.
        return None
    message_id = message["id"]
    if not isinstance(method, str):
        return _error(message_id, INVALID_REQUEST, "Invalid Request")
    params = message.get("params") or {}
    if not isinstance(params, dict):
        return _error(message_id, INVALID_PARAMS, "Invalid params")
    if method == "initialize":
        asked = params.get("protocolVersion")
        result = {
            "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {}},
            "serverInfo": SERVER_INFO,
            "instructions": INSTRUCTIONS,
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": visible_tools(user)}
    elif method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if name not in TOOL_HANDLERS:
            return _error(message_id, INVALID_PARAMS, f"Unknown tool: {name}")
        if not isinstance(arguments, dict):
            return _error(message_id, INVALID_PARAMS, "Invalid params")
        result = call_tool(user, name, arguments)
    else:
        return _error(message_id, METHOD_NOT_FOUND, "Method not found")
    return {"jsonrpc": "2.0", "id": message_id, "result": result}
