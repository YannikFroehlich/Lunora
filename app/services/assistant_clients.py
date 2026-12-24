"""Which AI assistants use the MCP endpoint for a user, what they changed, and cutting one off.

Every assistant signs in through its own Keycloak client; the access token's `azp` names it. The
endpoint notes each client per user (`AssistantClient`) and refuses a client the user disconnected
until they allow it again. Lunora holds no token of its own it could revoke, and Keycloak hands out
fresh tokens without asking, so disconnecting is a block on Lunora's side, not a token revocation.

Every tool call that needs write access goes into the audit log (`ACTION_ASSISTANT_CALL`) with the
client, the tool, the ticket keys it named and the outcome, never other arguments: those may carry
whatever the assistant typed. The settings page shows the user their own recent entries.
"""

from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from app.models import AssistantClient, AuditLogEntry
from app.services import audit_log
from app.services.user_preferences import format_user_datetime

# last_used_at is written at most this often per client, not on every call.
TOUCH_INTERVAL = timedelta(minutes=1)
RECENT_CALLS_SHOWN = 20
MAX_KEYS_LOGGED = 5

OUTCOME_OK = "erfolgreich"
OUTCOME_REFUSED = "abgelehnt"
OUTCOME_FAILED = "fehlgeschlagen"

# Keycloak client ids are whatever the admin named them; these read better in the list.
KNOWN_NAMES = (
    ("lunora-chat", "KI-Chat"),
    ("claude", "Claude"),
    ("gemini", "Gemini"),
    ("chatgpt", "ChatGPT"),
    ("openai", "ChatGPT"),
)


def client_label(client_id):
    lowered = client_id.lower()
    for fragment, name in KNOWN_NAMES:
        if fragment in lowered:
            return name
    return client_id


def touch_client(user, client_id, *, now=None):
    """The user's row for this client, created on first use and kept fresh."""
    now = now or timezone.now()
    client = AssistantClient.objects.filter(user=user, client_id=client_id).first()
    if client is None:
        try:
            with transaction.atomic():
                return AssistantClient.objects.create(user=user, client_id=client_id, last_used_at=now)
        except IntegrityError:
            # A parallel first call created it a moment ago.
            return AssistantClient.objects.get(user=user, client_id=client_id)
    if client.revoked_at is None and client.last_used_at < now - TOUCH_INTERVAL:
        AssistantClient.objects.filter(pk=client.pk).update(last_used_at=now)
        client.last_used_at = now
    return client


def revoke_client(user, client_pk, request=None):
    """Disconnect one of the user's clients; False when there is no such connected client."""
    client = AssistantClient.objects.filter(user=user, pk=client_pk, revoked_at__isnull=True).first()
    if client is None:
        return False
    client.revoked_at = timezone.now()
    client.save(update_fields=["revoked_at"])
    audit_log.record(
        AuditLogEntry.ACTION_ASSISTANT_REVOKED, request, actor=user, summary=_client_summary(client)
    )
    return True


def allow_client(user, client_pk, request=None):
    """Let a disconnected client in again; False when there is no such disconnected client."""
    client = AssistantClient.objects.filter(user=user, pk=client_pk, revoked_at__isnull=False).first()
    if client is None:
        return False
    client.revoked_at = None
    client.save(update_fields=["revoked_at"])
    audit_log.record(
        AuditLogEntry.ACTION_ASSISTANT_ALLOWED, request, actor=user, summary=_client_summary(client)
    )
    return True


def _client_summary(client):
    label = client_label(client.client_id)
    return label if label == client.client_id else f"{label} ({client.client_id})"


def _ticket_keys(arguments):
    """Ticket keys an assistant named: no secrets and what the user needs to find the change."""
    keys = []
    if isinstance(arguments.get("key"), str):
        keys.append(arguments["key"])
    if isinstance(arguments.get("keys"), list):
        keys.extend(key for key in arguments["keys"] if isinstance(key, str))
    keys = [key.strip()[:30] for key in keys if key.strip()]
    shown = ", ".join(keys[:MAX_KEYS_LOGGED])
    if len(keys) > MAX_KEYS_LOGGED:
        shown += f" und {len(keys) - MAX_KEYS_LOGGED} weitere"
    return shown


def call_summary(client_id, tool_title, arguments, outcome):
    """The audit log summary of a changing tool call: client, tool, ticket keys, outcome."""
    keys = _ticket_keys(arguments if isinstance(arguments, dict) else {})
    what = f"{tool_title} ({keys})" if keys else tool_title
    who = client_label(client_id) if client_id else "Assistent"
    return f"{who}: {what} – {outcome}"


def record_call(user, *, client_id, tool_title, arguments, outcome, request=None):
    """One audit log entry for a changing tool call."""
    audit_log.record(
        AuditLogEntry.ACTION_ASSISTANT_CALL,
        request,
        actor=user,
        summary=call_summary(client_id, tool_title, arguments, outcome),
    )


def settings_context(user):
    """The connected clients and the latest changes for Settings → Sicherheit → KI-Assistenten."""
    clients = [
        {
            "id": client.pk,
            "label": client_label(client.client_id),
            "client_id": client.client_id,
            "first_used": format_user_datetime(client.first_used_at, user),
            "last_used": format_user_datetime(client.last_used_at, user),
            "revoked": client.revoked_at is not None,
            "revoked_at": format_user_datetime(client.revoked_at, user) if client.revoked_at else "",
        }
        for client in AssistantClient.objects.filter(user=user)
    ]
    calls = [
        {
            "summary": entry.summary,
            "created_label": format_user_datetime(entry.created_at, user),
            "created_iso": entry.created_at.isoformat(),
            "failed": not entry.summary.endswith(OUTCOME_OK),
        }
        for entry in AuditLogEntry.objects.filter(actor=user, action=AuditLogEntry.ACTION_ASSISTANT_CALL)[
            :RECENT_CALLS_SHOWN
        ]
    ]
    return {"clients": clients, "calls": calls, "retention_days": audit_log.AUDIT_LOG_RETENTION.days}
