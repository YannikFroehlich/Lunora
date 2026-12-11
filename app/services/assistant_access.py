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

import copy
import time
from datetime import date, datetime, timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, F, Q
from django.utils import timezone

from app.forms import CalendarEventForm, ShoppingItemForm, TaskForm, WishListForm
from app.models import (
    TASK_COLOR_CHOICES,
    CalendarEvent,
    CalendarEventAttendee,
    Profile,
    ShoppingItem,
    Task,
    TaskLabel,
    TaskList,
    TicketLink,
    VacationYear,
    WeatherLocation,
    WishList,
    WishListItem,
)
from app.services.assistant_permissions import AREAS, READ, WRITE, allows, area_levels
from app.services.calendar_service import EVENT_REMINDER_MINUTES, move_calendar_event
from app.services.data_import import create_markdown_note, markdown_blocks
from app.services.note_markdown import render_note_markdown
from app.services.note_search import search_notes
from app.services.notes import (
    NoteConflictError,
    accessible_notes,
    can_edit_note,
    clean_note_tags,
    display_name,
    filter_by_tags,
    note_tags_by_note,
    save_note,
    set_note_tags,
    split_tag_filters,
)
from app.services.notifications import materialize_task_comment_notification
from app.services.oidc_backchannel import TokenError, verify_signed_token
from app.services.safe_fetch import FetchError
from app.services.shopping import CATEGORIES, classify_item
from app.services.shopping_lists import list_owner_for, shopping_list_owners
from app.services.shopping_products import add_shopping_item
from app.services.system_settings import feature_enabled, user_can_login
from app.services.tasks import (
    DEFAULT_DUE_TIME,
    UPCOMING_WINDOW_DAYS,
    add_task_comment,
    create_task_list,
    delete_task_list,
    find_ticket,
    rearm_task_reminders,
    record_ticket_changes,
    record_ticket_created,
    rename_task_list,
    reschedule_task,
    set_task_status,
    ticket_context,
    ticket_snapshot,
    visible_tasks,
)
from app.services.tickets import (
    LINK_CHOICES,
    add_ticket_link,
    delete_ticket_link,
    mine_filter,
    save_release,
    set_ticket_assistant,
    set_ticket_release,
    ticket_links,
)
from app.services.trash import trash_events, trash_task
from app.services.user_preferences import (
    format_user_date,
    format_user_datetime,
    get_user_weekday_name,
    get_user_zoneinfo,
    localtime_for_user,
)
from app.services.vacation_planner import annual_summary, calendar_day_markers, period_items
from app.services.weather_service import get_weather_context
from app.services.wishlist import MAX_LISTS, accessible_wish_lists, add_item, money, sorted_items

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
    "Assistent, was der Nutzer freigegeben hat. Einkaufszettel-Artikel heißen wie im Laden, auf Deutsch („Eier“, „Milch“, "
    "„Zwiebeln“); die Menge gehört nicht in den Namen, sondern in `quantity` („6 Stück“, „1 l“). "
    "Ohne `list_id` gilt der eigene Zettel; geteilte Zettel nennt shopping_list_get. "
    "Auf eine Wunschliste kommt ein Produkt über den Link zu seiner Seite im Shop; Titel, Preis und "
    "Bild liest Lunora selbst von dort. Welche Listen es gibt, nennt wish_lists_get. "
    "Aufgaben (mit task_id) nennt tasks_get; Fälligkeiten gelten in der Ortszeit des Nutzers und "
    "werden als „2026-12-24“ oder „2026-12-24T14:00“ angegeben. Aufgaben in Projekten sind Tickets "
    "mit Schlüssel wie „LUNORA-12“: ticket_get liest eines ganz, und überall, wo task_id steht, geht "
    "auch key. Arbeitet der Assistent ein Ticket ab, setzt er es mit task_set_status auf in_progress, "
    "danach je nach Stand auf in_review, in_test oder done. "
    "Termine (mit event_id) nennt calendar_events_get; Datum als „2026-12-24“, Uhrzeit als „14:30“, "
    "beides in der Ortszeit des Nutzers. "
    "Notizen findet notes_search (mit note_id); Inhalte werden als Markdown gelesen und geschrieben. "
    "Das Wetter für den Standardort oder einen genannten Ort liefert weather_get."
)
MAX_NOTES_SHOWN = 25
MAX_NOTE_CHARS = 60_000
MAX_NOTE_WRITE_CHARS = 100_000
MAX_CALENDAR_DAYS = 62
MAX_EVENTS_SHOWN = 200
MAX_TASKS_SHOWN = 100
MAX_DONE_SHOWN = 20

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
        "name": "weather_get",
        "title": "Wetter anzeigen",
        "description": (
            "Zeigt das Wetter aus Lunora: aktuelle Werte, die nächsten Stunden, die Vorhersage für die "
            "nächsten Tage und, falls es eine gibt, Lunoras Unwetter-Einschätzung. Ohne `place` gilt der "
            "Standardort des Nutzers; `place` kann einer seiner gespeicherten Orte oder ein beliebiger "
            "Ortsname sein („Berlin“, „Bünde,de“)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"place": {"type": "string", "description": "Ort (Standard: der Standardort)"}},
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": True},
    },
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


def _wish_list_id_schema(description):
    return {"type": "integer", "description": description}


TOOLS += [
    {
        "name": "wish_lists_get",
        "title": "Wunschlisten anzeigen",
        "description": (
            "Ohne list_id: die eigenen Wunschlisten und die mit dir geteilten, jeweils mit list_id. "
            "Mit list_id: die Artikel dieser Liste, die wichtigsten zuerst, mit Preis, Anzahl, Link "
            "und item_id."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"list_id": _wish_list_id_schema("Nummer einer Liste aus wish_lists_get")},
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "wish_list_create",
        "title": "Wunschliste anlegen",
        "description": "Legt eine neue, leere Wunschliste an, z. B. „Geburtstag“ oder „Weihnachten“.",
        "inputSchema": {
            "type": "object",
            "properties": {"title": {"type": "string", "description": "Name der Liste"}},
            "required": ["title"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "wish_list_add",
        "title": "Auf die Wunschliste setzen",
        "description": (
            "Setzt ein Produkt auf eine eigene Wunschliste. Nötig ist der Link zur Produktseite im "
            "Shop (z. B. Amazon); Titel, Preis und Bild liest Lunora selbst von der Seite. Ohne "
            "list_id geht es auf die einzige eigene Liste; bei mehreren muss list_id gesetzt sein."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Link zur Produktseite"},
                "list_id": _wish_list_id_schema("Nummer einer eigenen Liste aus wish_lists_get"),
                "priority": {
                    "type": "string",
                    "enum": [choice for choice, _label in WishListItem.PRIORITY_CHOICES],
                    "description": "high = muss haben, normal (Standard), low = wäre schön",
                },
            },
            "required": ["url"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            # Lunora fetches the shop's page.
            "openWorldHint": True,
        },
    },
    {
        "name": "wish_list_remove",
        "title": "Von der Wunschliste nehmen",
        "description": "Entfernt einen Artikel (item_id aus wish_lists_get) von einer eigenen Wunschliste.",
        "inputSchema": {
            "type": "object",
            "properties": {"item_id": {"type": "integer", "description": "item_id aus wish_lists_get"}},
            "required": ["item_id"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
]


def _due_schema(description):
    return {
        "type": "string",
        "description": description
        + " Format „JJJJ-MM-TT“ oder „JJJJ-MM-TTTHH:MM“, Ortszeit des Nutzers; ohne Uhrzeit 09:00.",
    }


TASK_REPEATS = [choice for choice, _label in Task.RECURRENCE_CHOICES]
_TASK_EXTRA_PROPERTIES = {
    "labels": {
        "type": "array",
        "items": {"type": "string"},
        "description": "Namen vorhandener eigener Labels (tasks_get nennt sie)",
    },
    "repeat": {
        "type": "string",
        "enum": TASK_REPEATS,
        "description": "Wiederholung: DAILY, WEEKLY, MONTHLY, YEARLY; none beendet sie",
    },
    "repeat_interval": {
        "type": "integer",
        "minimum": 1,
        "maximum": Task.RECURRENCE_MAX_INTERVAL,
        "description": "Alle wie viele Tage/Wochen/Monate/Jahre (Standard 1)",
    },
    "repeat_weekdays": {
        "type": "array",
        "items": {"type": "integer", "minimum": 0, "maximum": 6},
        "description": "Bei WEEKLY: Wochentage, 0 = Montag … 6 = Sonntag",
    },
    "repeat_until": {"type": "string", "description": "Letzter Tag der Wiederholung, „JJJJ-MM-TT“"},
    "project": {
        "type": "string",
        "description": 'Schlüssel eines eigenen Projekts, z. B. „LUNORA“ (tasks_get nennt sie); "" = Eingang',
    },
    "kind": {
        "type": "string",
        "enum": [choice for choice, _label in Task.KIND_CHOICES],
        "description": "Tickettyp: task = Aufgabe (Standard), story, bug, epic",
    },
    "epic": {
        "type": "string",
        "description": 'Schlüssel eines offenen Epics im selben Projekt, z. B. „LUNORA-3“; "" nimmt es weg',
    },
    "assignee": {
        "type": "string",
        "description": 'Bearbeiter: Name, E-Mail oder Benutzername eines anderen Lunora-Nutzers; "" nimmt ihn weg',
    },
    "shared_with": {
        "type": "array",
        "items": {"type": "string"},
        "description": "Teilen mit diesen Nutzern (Name, E-Mail oder Benutzername); ersetzt die bisherigen",
    },
    "release": {
        "type": "string",
        "description": 'Name eines Releases im Projekt des Tickets (releases_get nennt sie); "" nimmt es weg',
    },
    "claude": {
        "type": "boolean",
        "description": "true gibt das Ticket dir (dem KI-Assistenten) als Bearbeiter, false nimmt es zurück",
    },
}
_TASK_KEY_PROPERTY = {
    "type": "string",
    "description": "Ticket-Schlüssel wie „LUNORA-12“, statt task_id",
}

TASK_VIEWS = {
    "open": "Offene Aufgaben",
    "today": "Heute fällig oder überfällig",
    "upcoming": f"Fällig in den nächsten {UPCOMING_WINDOW_DAYS} Tagen",
    "overdue": "Überfällige Aufgaben",
    "done": "Zuletzt erledigt",
}

TOOLS += [
    {
        "name": "tasks_get",
        "title": "Aufgaben anzeigen",
        "description": (
            "Zeigt die Aufgaben des Nutzers (eigene, ihm zugewiesene und mit ihm geteilte) mit "
            "Ticket-Schlüssel, task_id, Status, Fälligkeit, Priorität, Projekt, Labels und "
            "Unteraufgaben, dazu seine Projekte mit Schlüssel und list_id, seine Labels und das "
            "heutige Datum."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "view": {
                    "type": "string",
                    "enum": list(TASK_VIEWS),
                    "description": (
                        "open = alle offenen (Standard), today = heute fällig oder überfällig, "
                        f"upcoming = in den nächsten {UPCOMING_WINDOW_DAYS} Tagen fällig, "
                        "overdue = überfällig, done = zuletzt erledigt"
                    ),
                },
                "list_id": {"type": "integer", "description": "Nur diese Liste (list_id aus tasks_get)"},
            },
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "task_add",
        "title": "Aufgabe anlegen",
        "description": (
            "Legt eine Aufgabe an. Ohne list_id landet sie im Eingang. Mit parent_id wird sie "
            "Unteraufgabe einer eigenen Hauptaufgabe. Mit repeat wiederholt sie sich: beim Erledigen "
            "entsteht die nächste."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Was zu tun ist, z. B. „Steuererklärung abgeben“"},
                "description": {"type": "string", "description": "Details (optional)"},
                "due": _due_schema("Fälligkeit (optional)."),
                "start": {
                    "type": "string",
                    "description": "Startdatum für die Zeitachse, z. B. „2026-12-01“ (optional)",
                },
                "priority": {
                    "type": "string",
                    "enum": [choice for choice, _label in Task.PRIORITY_CHOICES],
                    "description": "none (Standard), low, medium, high",
                },
                "list_id": {"type": "integer", "description": "Eigenes Projekt (list_id aus tasks_get)"},
                "parent_id": {"type": "integer", "description": "task_id einer eigenen Hauptaufgabe"},
                "parent": {
                    "type": "string",
                    "description": "Schlüssel einer eigenen Hauptaufgabe, statt parent_id; die Unteraufgabe "
                    "kommt in deren Projekt",
                },
                **_TASK_EXTRA_PROPERTIES,
            },
            "required": ["title"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "task_set_status",
        "title": "Ticketstatus setzen",
        "description": (
            "Setzt eine Aufgabe oder ein Ticket auf einen Status: open, in_progress, in_review, "
            "in_test oder done. Eine wiederkehrende Aufgabe legt beim Erledigen ihre nächste "
            "Wiederholung an."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "integer", "description": "task_id aus tasks_get"},
                "status": {
                    "type": "string",
                    "enum": [choice for choice, _label in Task.STATUS_CHOICES],
                    "description": (
                        "done = erledigt (Standard), in_progress = in Arbeit, in_review = in Review, "
                        "in_test = in Test, open = wieder offen"
                    ),
                },
            },
            "required": ["task_id"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "task_update",
        "title": "Aufgabe bearbeiten",
        "description": (
            "Ändert eine eigene Aufgabe oder ein eigenes Ticket; nur die angegebenen Felder ändern sich: "
            "Titel, Beschreibung, Fälligkeit, Start, Priorität, Projekt, Typ, Epic, Hauptaufgabe, "
            "Bearbeiter, Teilen, Labels, Release, Wiederholung und ob du es bearbeitest. "
            'due "" nimmt die Fälligkeit weg, list_id 0 oder project "" legt sie in den Eingang, '
            "labels und shared_with ersetzen die bisherigen, repeat none beendet die Wiederholung. "
            "Den Status setzt task_set_status, Verknüpfungen ticket_link."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "integer", "description": "task_id aus tasks_get"},
                "title": {"type": "string", "description": "Neuer Titel"},
                "description": {"type": "string", "description": 'Neue Beschreibung ("" leert sie)'},
                "due": _due_schema('Neue Fälligkeit, oder "" für keine.'),
                "start": {
                    "type": "string",
                    "description": 'Neues Startdatum für die Zeitachse, oder "" für keins',
                },
                "priority": {
                    "type": "string",
                    "enum": [choice for choice, _label in Task.PRIORITY_CHOICES],
                    "description": "none, low, medium, high",
                },
                "list_id": {"type": "integer", "description": "Eigenes Projekt aus tasks_get; 0 = Eingang"},
                "parent": {
                    "type": "string",
                    "description": 'Schlüssel einer eigenen Hauptaufgabe: macht sie zur Unteraufgabe; "" löst sie',
                },
                **_TASK_EXTRA_PROPERTIES,
            },
            "required": ["task_id"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "task_delete",
        "title": "Aufgabe löschen",
        "description": (
            "Legt eine eigene Aufgabe samt Unteraufgaben in Lunoras Papierkorb, wo der Nutzer sie "
            "wiederherstellen kann."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"task_id": {"type": "integer", "description": "task_id aus tasks_get"}},
            "required": ["task_id"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "task_reschedule",
        "title": "Aufgabe verschieben",
        "description": (
            "Gibt einer eigenen offenen Aufgabe eine neue Fälligkeit. Ohne Uhrzeit bleibt die "
            "bisherige Uhrzeit."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "integer", "description": "task_id aus tasks_get"},
                "due": _due_schema("Neue Fälligkeit."),
            },
            "required": ["task_id", "due"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
]


TOOLS.append(
    {
        "name": "ticket_get",
        "title": "Ticket lesen",
        "description": (
            "Liest ein Ticket ganz: Typ, Status, Projekt, Epic, Priorität, Fälligkeit, Bearbeiter, "
            "Beschreibung, Unteraufgaben, bei Epics alle Tickets darin, und Kommentare."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"key": {**_TASK_KEY_PROPERTY, "description": "Ticket-Schlüssel wie „LUNORA-12“"}},
            "required": ["key"],
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    }
)
TICKET_STATUS_FILTERS = ["open", "all", *(value for value, _name in Task.STATUS_CHOICES)]
MAX_TICKETS_LISTED = 50
TOOLS += [
    {
        "name": "tickets_list",
        "title": "Tickets suchen",
        "description": (
            "Listet Tickets (Projekt-Aufgaben mit Schlüssel) mit Status, Typ, Priorität, Bearbeiter, "
            "Fälligkeit, Epic und Release. assigned=claude zeigt die Tickets, die der Nutzer dir "
            "(dem KI-Assistenten) gegeben hat: die bearbeitest du, mit ticket_get, task_set_status "
            "und ticket_comment."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Projekt-Schlüssel wie „LUNORA“"},
                "status": {
                    "type": "string",
                    "enum": TICKET_STATUS_FILTERS,
                    "description": "open = alle offenen (Standard), all = auch erledigte, sonst ein Status",
                },
                "assigned": {
                    "type": "string",
                    "enum": ["any", "me", "claude"],
                    "description": "me = dem Nutzer zugewiesen oder eigene ohne Bearbeiter, claude = dir gegeben",
                },
                "epic": {"type": "string", "description": "Nur Tickets in diesem Epic (Schlüssel)"},
                "query": {"type": "string", "description": "Suchtext in Titel und Beschreibung"},
            },
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "ticket_comment",
        "title": "Ticket kommentieren",
        "description": (
            "Schreibt einen Kommentar unter ein Ticket, im Namen des Nutzers und als „über KI-Assistent“ "
            "markiert. Gut für Zwischenstände und Rückfragen bei Tickets, die dir gegeben wurden."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {**_TASK_KEY_PROPERTY, "description": "Ticket-Schlüssel wie „LUNORA-12“"},
                "text": {"type": "string", "description": "Der Kommentar (höchstens 2000 Zeichen)"},
            },
            "required": ["key", "text"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    },
]
# Tools that name one task take its ticket key as well as its task_id.
for _tool in TOOLS:
    if _tool["name"] in {"task_set_status", "task_update", "task_delete", "task_reschedule"}:
        _tool["inputSchema"]["properties"]["key"] = _TASK_KEY_PROPERTY
        _tool["inputSchema"]["required"].remove("task_id")

_PROJECT_KEY_ARGUMENT = {"type": "string", "description": "Schlüssel eines eigenen Projekts wie „LUNORA“"}
_COLOR_ARGUMENT = {
    "type": "string",
    "enum": [value for value, _label in TASK_COLOR_CHOICES],
    "description": "Farbe: " + ", ".join(f"{value} = {label}" for value, label in TASK_COLOR_CHOICES),
}
_WRITES = {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}
TOOLS += [
    {
        "name": "project_create",
        "title": "Projekt anlegen",
        "description": (
            "Legt ein Projekt an. Ohne key bildet Lunora den Schlüssel aus dem Namen; mit ihm beginnen "
            "alle Ticket-Schlüssel (z. B. LUNORA-1). Der Schlüssel lässt sich später nicht ändern."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Projektname"},
                "key": {"type": "string", "description": "2–10 Großbuchstaben oder Ziffern, z. B. „HAUS“"},
                "color": _COLOR_ARGUMENT,
            },
            "required": ["name"],
        },
        "annotations": {**_WRITES, "idempotentHint": False},
    },
    {
        "name": "project_update",
        "title": "Projekt ändern",
        "description": "Benennt ein eigenes Projekt um oder ändert seine Farbe. Der Schlüssel bleibt.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": _PROJECT_KEY_ARGUMENT,
                "name": {"type": "string", "description": "Neuer Name"},
                "color": _COLOR_ARGUMENT,
            },
            "required": ["project"],
        },
        "annotations": {**_WRITES, "idempotentHint": True},
    },
    {
        "name": "project_delete",
        "title": "Projekt löschen",
        "description": (
            "Löscht ein eigenes Projekt samt seinen Releases. Seine Aufgaben bleiben erhalten und "
            "liegen danach im Eingang, ohne Ticket-Schlüssel. Nur auf ausdrücklichen Wunsch des Nutzers."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"project": _PROJECT_KEY_ARGUMENT},
            "required": ["project"],
        },
        "annotations": {**_WRITES, "destructiveHint": True, "idempotentHint": True},
    },
    {
        "name": "releases_get",
        "title": "Releases anzeigen",
        "description": "Zeigt die Releases eines Projekts mit Datum, Stand und wie viele Tickets darin erledigt sind.",
        "inputSchema": {
            "type": "object",
            "properties": {"project": _PROJECT_KEY_ARGUMENT},
            "required": ["project"],
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "release_save",
        "title": "Release anlegen oder ändern",
        "description": (
            "Legt in einem eigenen Projekt ein Release an oder ändert eines mit diesem Namen: Datum, "
            "neuer Name (rename_to) und ob es veröffentlicht ist. Tickets kommen per task_update "
            "(release) hinein."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": _PROJECT_KEY_ARGUMENT,
                "name": {"type": "string", "description": "Name des Releases, z. B. „Winter 1.0“"},
                "date": {"type": "string", "description": 'Geplantes Datum „JJJJ-MM-TT“; "" für keins'},
                "rename_to": {"type": "string", "description": "Neuer Name eines vorhandenen Releases"},
                "released": {
                    "type": "boolean",
                    "description": "true = veröffentlicht, false = wieder geplant",
                },
            },
            "required": ["project", "name"],
        },
        "annotations": {**_WRITES, "idempotentHint": True},
    },
    {
        "name": "release_delete",
        "title": "Release löschen",
        "description": "Löscht ein Release eines eigenen Projekts; seine Tickets bleiben, nur ohne Release.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": _PROJECT_KEY_ARGUMENT,
                "name": {"type": "string", "description": "Name des Releases"},
            },
            "required": ["project", "name"],
        },
        "annotations": {**_WRITES, "destructiveHint": True, "idempotentHint": True},
    },
    {
        "name": "ticket_link",
        "title": "Tickets verknüpfen",
        "description": (
            "Verknüpft ein eigenes Ticket mit einem anderen sichtbaren Ticket (blocks = blockiert, "
            "blocked_by = wird blockiert von, relates = hängt zusammen mit), oder löst die "
            "Verknüpfung der beiden mit remove=true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {**_TASK_KEY_PROPERTY, "description": "Eigenes Ticket wie „LUNORA-12“"},
                "other": {"type": "string", "description": "Das andere Ticket wie „LUNORA-3“"},
                "kind": {
                    "type": "string",
                    "enum": [value for value, _label in LINK_CHOICES],
                    "description": "blocks, blocked_by oder relates (Standard)",
                },
                "remove": {"type": "boolean", "description": "true löst die Verknüpfung"},
            },
            "required": ["key", "other"],
        },
        "annotations": {**_WRITES, "idempotentHint": True},
    },
]


EVENT_REPEATS = ("DAILY", "WEEKLY", "MONTHLY", "YEARLY")

TOOLS += [
    {
        "name": "calendar_events_get",
        "title": "Termine anzeigen",
        "description": (
            "Zeigt die Termine des Nutzers in einem Zeitraum, Tag für Tag mit event_id, Uhrzeit, Ort "
            "und Kategorie: eigene, Einladungen anderer (mit seiner Antwort) und abonnierte Kalender "
            "(nur lesbar), dazu Feiertage und Urlaube aus dem Urlaubsplaner und das heutige Datum."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "from": {"type": "string", "description": "Erster Tag, „JJJJ-MM-TT“; Standard heute"},
                "days": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_CALENDAR_DAYS,
                    "description": "Wie viele Tage ab from (Standard 7)",
                },
            },
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "vacation_get",
        "title": "Urlaub anzeigen",
        "description": (
            "Zeigt den Urlaub des Nutzers aus Lunoras Urlaubsplaner für ein Jahr: Anspruch, verplante "
            "und übrige Tage sowie jeden eingetragenen Urlaub (Tarifurlaub, Sonderurlaub, "
            "Überstundenabbau) mit Zeitraum, benötigten Urlaubstagen und ob er genommen, aktuell oder "
            "geplant ist."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"year": {"type": "integer", "description": "Jahr (Standard: das aktuelle)"}},
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "calendar_event_add",
        "title": "Termin eintragen",
        "description": (
            "Trägt einen Termin in den Kalender des Nutzers ein. Ohne start ist er ganztägig; ohne "
            "end dauert er eine Stunde. Mit end_date geht er über mehrere Tage, mit repeat und "
            "repeat_until wiederholt er sich. Andere Personen lädt das Werkzeug nicht ein."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "z. B. „Zahnarzt“"},
                "date": {"type": "string", "description": "Tag, „JJJJ-MM-TT“"},
                "start": {"type": "string", "description": "Beginn, „HH:MM“; weglassen für ganztägig"},
                "end": {"type": "string", "description": "Ende, „HH:MM“ (optional)"},
                "end_date": {"type": "string", "description": "Letzter Tag bei mehrtägigen Terminen"},
                "location": {"type": "string", "description": "Ort oder Link zur Videokonferenz"},
                "category": {
                    "type": "string",
                    "enum": [choice for choice, _label in CalendarEvent.CATEGORY_CHOICES],
                    "description": "appointment = Termin (Standard), meeting, deadline, personal, other",
                },
                "reminder_minutes": {
                    "type": "integer",
                    "enum": sorted(EVENT_REMINDER_MINUTES),
                    "description": "Erinnerung so viele Minuten vor Beginn (optional)",
                },
                "repeat": {"type": "string", "enum": list(EVENT_REPEATS), "description": "Wiederholung"},
                "repeat_until": {
                    "type": "string",
                    "description": "Letzter Tag der Wiederholung, „JJJJ-MM-TT“",
                },
            },
            "required": ["title", "date"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "calendar_event_move",
        "title": "Termin verschieben",
        "description": (
            "Verschiebt einen eigenen Termin auf einen anderen Tag, auf Wunsch mit neuer "
            "Anfangszeit; die Dauer bleibt. Bei einer Serie nur diesen einen Termin."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "event_id": {"type": "integer", "description": "event_id aus calendar_events_get"},
                "date": {"type": "string", "description": "Neuer Tag, „JJJJ-MM-TT“"},
                "start": {
                    "type": "string",
                    "description": "Neuer Beginn, „HH:MM“; weglassen für die alte Uhrzeit",
                },
            },
            "required": ["event_id", "date"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "calendar_event_delete",
        "title": "Termin löschen",
        "description": (
            "Legt einen eigenen Termin in Lunoras Papierkorb, wo der Nutzer ihn wiederherstellen "
            "kann. Bei einer Serie nur diesen einen Termin."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "event_id": {"type": "integer", "description": "event_id aus calendar_events_get"}
            },
            "required": ["event_id"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
]


TOOLS += [
    {
        "name": "notes_search",
        "title": "Notizen suchen",
        "description": (
            "Sucht in den Notizen des Nutzers (eigene und mit ihm geteilte) nach Titel und Text: alle "
            "Wörter müssen vorkommen, „Phrase“ in Anführungszeichen, -wort schließt aus, #tag filtert "
            "nach seinen Tags. Ohne query die zuletzt geänderten. Liefert note_id, Titel, Datum, Tags "
            "und einen Textanfang."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "Suchbegriffe (optional)"}},
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "note_read",
        "title": "Notiz lesen",
        "description": "Liest eine Notiz (note_id aus notes_search) vollständig als Markdown.",
        "inputSchema": {
            "type": "object",
            "properties": {"note_id": {"type": "integer", "description": "note_id aus notes_search"}},
            "required": ["note_id"],
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "note_create",
        "title": "Notiz anlegen",
        "description": (
            "Legt eine neue Notiz an. content ist Markdown: Überschriften (##), Listen, Checklisten "
            "(- [ ] …), Tabellen, Zitate, Code, **fett**, *kursiv* und Links werden übernommen."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Titel der Notiz"},
                "content": {"type": "string", "description": "Inhalt als Markdown"},
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": 'Tags, z. B. ["rezepte", "urlaub"] (optional)',
                },
            },
            "required": ["title", "content"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "note_append",
        "title": "An Notiz anhängen",
        "description": (
            "Hängt Markdown-Text unten an eine Notiz an, die der Nutzer bearbeiten darf; der "
            "bisherige Inhalt bleibt unverändert."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "note_id": {"type": "integer", "description": "note_id aus notes_search"},
                "content": {"type": "string", "description": "Anzuhängender Text als Markdown"},
            },
            "required": ["note_id", "content"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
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


def _integer_argument(arguments, key, *, required=False):
    value = arguments.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise ToolError(f"{key} muss eine Zahl aus wish_lists_get sein.")
    return value


def _owner_name(owner):
    return (
        getattr(getattr(owner, "profile", None), "display_name", "")
        or owner.get_full_name()
        or owner.username
    )


def _priority_label(item):
    return dict(WishListItem.PRIORITY_CHOICES).get(item.priority, "Normal")


def _wish_lists_get(user, arguments):
    list_id = _integer_argument(arguments, "list_id")
    lists = accessible_wish_lists(user).select_related("owner__profile")
    if list_id is None:
        lists = list(lists.prefetch_related("items"))
        own = [wish_list for wish_list in lists if wish_list.owner_id == user.pk]
        shared = [wish_list for wish_list in lists if wish_list.owner_id != user.pk]
        lines = ["Deine Wunschlisten:"] if own else ["Du hast noch keine Wunschliste."]
        lines += [f"- list_id {w.pk}: {w.title} ({len(w.items.all())} Artikel)" for w in own]
        if shared:
            lines += ["", "Mit dir geteilt:"]
            lines += [f"- list_id {w.pk}: {w.title} von {_owner_name(w.owner)}" for w in shared]
        return "\n".join(lines)
    wish_list = lists.filter(pk=list_id).first()
    if wish_list is None:
        raise ToolError("Diese Wunschliste gibt es nicht oder sie ist nicht (mehr) mit dir geteilt.")
    is_owner = wish_list.owner_id == user.pk
    items = sorted_items(wish_list.items.all())
    if not is_owner:
        # Members don't see items set to 0, as on the page. Reservations are never read here.
        items = [item for item in items if item.quantity > 0]
    title = wish_list.title if is_owner else f"{wish_list.title} von {_owner_name(wish_list.owner)}"
    lines = [f"Wunschliste „{title}“:"]
    if not items:
        lines.append("Noch keine Artikel.")
    for item in items:
        details = [_priority_label(item)]
        if item.price is not None:
            details.append(money(item.price, item.currency))
        if item.quantity != 1:
            details.append(f"{item.quantity}×")
        if is_owner and item.target_price is not None:
            details.append(f"Preisalarm bei {money(item.target_price, item.currency)}")
        lines.append(f"- item_id {item.pk}: {item.title} ({', '.join(details)}) {item.url}")
    return "\n".join(lines)


def _wish_list_create(user, arguments):
    title = arguments.get("title")
    if not isinstance(title, str):
        raise ToolError("title muss der Name der Liste sein.")
    if WishList.objects.filter(owner=user).count() >= MAX_LISTS:
        raise ToolError(f"Du kannst höchstens {MAX_LISTS} Wunschlisten anlegen.")
    # The page's own form: same trimming and length limit.
    form = WishListForm(data={"title": title})
    if not form.is_valid():
        raise ToolError("; ".join(error for errors in form.errors.values() for error in errors))
    wish_list = form.save(commit=False)
    wish_list.owner = user
    wish_list.save()
    return f"Wunschliste „{wish_list.title}“ angelegt (list_id {wish_list.pk})."


def _own_wish_list(user, list_id):
    own = WishList.objects.filter(owner=user)
    if list_id is not None:
        wish_list = own.filter(pk=list_id).first()
        if wish_list is None:
            raise ToolError(
                "Das ist keine deiner Wunschlisten; geteilte Listen kann nur ihr Besitzer ändern."
            )
        return wish_list
    lists = list(own[:2])
    if not lists:
        raise ToolError("Du hast noch keine Wunschliste. Leg zuerst eine an (wish_list_create).")
    if len(lists) > 1:
        raise ToolError("Du hast mehrere Wunschlisten: gib list_id an (siehe wish_lists_get).")
    return lists[0]


def _wish_list_add(user, arguments):
    url = arguments.get("url")
    if not isinstance(url, str) or not url.strip():
        raise ToolError("url muss der Link zur Produktseite sein.")
    priority = arguments.get("priority", WishListItem.PRIORITY_NORMAL)
    if priority not in dict(WishListItem.PRIORITY_CHOICES):
        raise ToolError("priority muss high, normal oder low sein.")
    wish_list = _own_wish_list(user, _integer_argument(arguments, "list_id"))
    try:
        item, problem = add_item(user, wish_list, url.strip()[:500])
    except FetchError as error:
        raise ToolError(str(error)) from error
    if priority != item.priority:
        item.priority = priority
        item.save(update_fields=["priority"])
    text = f"„{item.title}“ steht jetzt auf der Wunschliste „{wish_list.title}“ (item_id {item.pk})"
    if item.price is not None:
        text += f", {money(item.price, item.currency)}"
    text += "."
    if problem:
        text += f" Die Angaben ließen sich nicht lesen ({problem}); Titel und Preis lassen sich in Lunora nachtragen."
    return text


def _wish_list_remove(user, arguments):
    item_id = _integer_argument(arguments, "item_id", required=True)
    item = WishListItem.objects.filter(pk=item_id, wish_list__owner=user).select_related("wish_list").first()
    if item is None:
        raise ToolError("Diesen Artikel gibt es auf keiner deiner Wunschlisten.")
    title, list_title = item.title, item.wish_list.title
    item.delete()
    return f"„{title}“ von der Wunschliste „{list_title}“ genommen."


def _id_argument(arguments, key, source, *, required=False):
    value = arguments.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise ToolError(f"{key} muss eine Zahl aus {source} sein.")
    return value


def _today_line(user):
    today = localtime_for_user(profile_or_user=user).date()
    return f"Heute ist {get_user_weekday_name(today, user)}, {format_user_date(today, user)}."


def _parse_due(value):
    """(date, time or None) from „2026-12-24“ or „2026-12-24T14:00“; ToolError otherwise."""
    if not isinstance(value, str):
        raise ToolError("due muss ein Datum wie „2026-12-24“ oder „2026-12-24T14:00“ sein.")
    text = value.strip()
    try:
        if len(text) == 10:
            return date.fromisoformat(text), None
        moment = datetime.fromisoformat(text)
    except ValueError as error:
        raise ToolError("due muss ein Datum wie „2026-12-24“ oder „2026-12-24T14:00“ sein.") from error
    if moment.tzinfo is not None:
        raise ToolError("due ohne Zeitzone angeben; es gilt die Ortszeit des Nutzers.")
    return moment.date(), moment.time().replace(second=0, microsecond=0)


def _task_line(user, task, now):
    details = []
    if task.due_at:
        due = f"fällig {format_user_datetime(task.due_at, user)}"
        if not task.is_done and task.due_at < now:
            due += " (überfällig)"
        details.append(due)
    if task.is_done and task.completed_at:
        details.append(f"erledigt {format_user_datetime(task.completed_at, user)}")
    elif task.is_in_progress:
        details.append(dict(Task.STATUS_CHOICES)[task.status])
    if task.kind != Task.KIND_TASK:
        details.append(task.get_kind_display())
    if task.priority and task.priority != Task.PRIORITY_NONE:
        details.append(f"Priorität {task.get_priority_display().lower()}")
    if task.task_list_id and task.user_id == user.pk and not task.key:
        details.append(f"Projekt „{task.task_list.name}“")
    details += [f"#{label.name}" for label in task.labels.all()]
    if task.recurrence_rule != Task.RECURRENCE_NONE:
        details.append("wiederkehrend")
    if task.user_id != user.pk:
        details.append(f"von {_owner_name(task.user)}")
    if task.assignee_id == user.pk and task.user_id != user.pk:
        details.append("dir zugewiesen")
    elif task.assignee_id:
        details.append(f"zugewiesen an {_owner_name(task.assignee)}")
    line = f"{task.key} (task_id {task.pk}): {task.title}" if task.key else f"task_id {task.pk}: {task.title}"
    return f"{line} ({', '.join(details)})" if details else line


def _tasks_get(user, arguments):
    view = arguments.get("view", "open")
    if view not in TASK_VIEWS:
        raise ToolError("view muss open, today, upcoming, overdue oder done sein.")
    list_id = _id_argument(arguments, "list_id", "tasks_get")
    now = timezone.now()
    tasks = (
        visible_tasks(user)
        .select_related("task_list", "user__profile", "assignee__profile", "parent")
        .prefetch_related("labels")
    )
    if list_id is not None:
        if not TaskList.objects.filter(owner=user, pk=list_id).exists():
            raise ToolError("Dieses Projekt gibt es nicht; list_id nennt tasks_get.")
        tasks = tasks.filter(task_list_id=list_id)
    if view == "done":
        tasks = list(tasks.filter(is_done=True).order_by("-completed_at", "-pk")[:MAX_DONE_SHOWN])
    else:
        tasks = tasks.filter(is_done=False)
        today = localtime_for_user(now, user).date()
        zone = get_user_zoneinfo(user)
        end_of_today = datetime.combine(today + timedelta(days=1), datetime.min.time(), tzinfo=zone)
        if view == "today":
            tasks = tasks.filter(due_at__lt=end_of_today)
        elif view == "overdue":
            tasks = tasks.filter(due_at__lt=now)
        elif view == "upcoming":
            tasks = tasks.filter(
                due_at__gte=now,
                due_at__lt=end_of_today + timedelta(days=UPCOMING_WINDOW_DAYS - 1),
            )
        tasks = list(
            tasks.order_by(F("due_at").asc(nulls_last=True), "position", "pk")[: MAX_TASKS_SHOWN * 2]
        )
    shown_ids = {task.pk for task in tasks}
    children = {}
    for task in tasks:
        if task.parent_id in shown_ids:
            children.setdefault(task.parent_id, []).append(task)
    top_level = [task for task in tasks if task.parent_id not in shown_ids][:MAX_TASKS_SHOWN]
    lines = [_today_line(user), f"{TASK_VIEWS[view]}:"]
    if not top_level:
        lines.append("Keine.")
    for task in top_level:
        line = _task_line(user, task, now)
        if task.parent_id:
            line += f" – Unteraufgabe von „{task.parent.title}“"
        lines.append(f"- {line}")
        lines += [f"  - {_task_line(user, child, now)}" for child in children.get(task.pk, [])]
    lists = list(TaskList.objects.filter(owner=user))
    if lists:
        lines += ["", "Deine Projekte (ohne Projekt: Eingang):"]
        lines += [f"- {task_list.key} (list_id {task_list.pk}): {task_list.name}" for task_list in lists]
    labels = list(TaskLabel.objects.filter(owner=user).values_list("name", flat=True))
    if labels:
        lines += ["", "Deine Labels: " + ", ".join(f"#{name}" for name in labels)]
    return "\n".join(lines)


def _task_form_data(user, task):
    """The edit form's data for an existing task, as the page's edit dialog would send it."""
    due_at = ""
    if task.due_at:
        due_at = localtime_for_user(task.due_at, user).strftime("%Y-%m-%dT%H:%M")
    return {
        "title": task.title,
        "description": task.description,
        "due_at": due_at,
        "start_date": task.start_date.isoformat() if task.start_date else "",
        "task_list": task.task_list_id or "",
        "kind": task.kind,
        "epic": task.epic_id or "",
        "parent": task.parent_id or "",
        "priority": task.priority or Task.PRIORITY_NONE,
        "labels": [str(pk) for pk in task.labels.values_list("pk", flat=True)],
        "recurrence_rule": task.recurrence_rule or Task.RECURRENCE_NONE,
        "recurrence_interval": task.recurrence_interval or 1,
        "recurrence_weekdays": [day for day in task.recurrence_weekdays.split(",") if day],
        "recurrence_until": task.recurrence_until.isoformat() if task.recurrence_until else "",
        "recurrence_count": task.recurrence_count or "",
        "assignee": task.assignee_id or "",
        "note": task.note_id or "",
        "shared_with": [str(pk) for pk in task.shares.values_list("user_id", flat=True)],
    }


def _apply_task_arguments(user, arguments, data):
    """Fill `data` (TaskForm fields) from the tool arguments that are given; ToolError on bad input."""
    if "title" in arguments:
        if not isinstance(arguments["title"], str) or not arguments["title"].strip():
            raise ToolError("title muss beschreiben, was zu tun ist.")
        data["title"] = arguments["title"]
    if "description" in arguments:
        if not isinstance(arguments["description"], str):
            raise ToolError("description muss Text sein.")
        data["description"] = arguments["description"]
    if "priority" in arguments:
        if arguments["priority"] not in dict(Task.PRIORITY_CHOICES):
            raise ToolError("priority muss none, low, medium oder high sein.")
        data["priority"] = arguments["priority"]
    if "list_id" in arguments:
        list_id = _id_argument(arguments, "list_id", "tasks_get")
        data["task_list"] = list_id or ""
    if "project" in arguments:
        key = arguments["project"]
        if not isinstance(key, str):
            raise ToolError("project muss ein Projektschlüssel wie „LUNORA“ sein.")
        project = (
            TaskList.objects.filter(owner=user, key=key.strip().upper()).first() if key.strip() else None
        )
        if key.strip() and project is None:
            raise ToolError(f"Ein eigenes Projekt {key} gibt es nicht; tasks_get nennt die Projekte.")
        data["task_list"] = project.pk if project else ""
    if "kind" in arguments:
        if arguments["kind"] not in dict(Task.KIND_CHOICES):
            raise ToolError("kind muss task, story, bug oder epic sein.")
        data["kind"] = arguments["kind"]
    if "epic" in arguments:
        data["epic"] = _ticket_argument(user, arguments, "epic").pk if arguments["epic"] else ""
    if "parent" in arguments:
        data["parent"] = _ticket_argument(user, arguments, "parent").pk if arguments["parent"] else ""
    if "assignee" in arguments:
        data["assignee"] = (
            _user_argument(user, arguments["assignee"], "assignee").pk if arguments["assignee"] else ""
        )
    if "shared_with" in arguments:
        names = arguments["shared_with"]
        if not isinstance(names, list):
            raise ToolError("shared_with muss eine Liste von Namen sein.")
        data["shared_with"] = [str(_user_argument(user, name, "shared_with").pk) for name in names]
    if "due" in arguments:
        if arguments["due"] in (None, ""):
            data["due_at"] = ""
        else:
            due_date, due_time = _parse_due(arguments["due"])
            data["due_at"] = datetime.combine(due_date, due_time or DEFAULT_DUE_TIME).strftime(
                "%Y-%m-%dT%H:%M"
            )
    if "start" in arguments:
        start = arguments["start"]
        if start in (None, ""):
            data["start_date"] = ""
        else:
            try:
                data["start_date"] = date.fromisoformat(start).isoformat()
            except (TypeError, ValueError) as error:
                raise ToolError("start muss ein Datum wie „2026-12-24“ sein.") from error
    if "labels" in arguments:
        names = arguments["labels"]
        if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
            raise ToolError("labels muss eine Liste von Label-Namen sein.")
        own = {label.name.casefold(): label for label in TaskLabel.objects.filter(owner=user)}
        unknown = [name for name in names if name.strip().lstrip("#").casefold() not in own]
        if unknown:
            known = ", ".join(f"#{label.name}" for label in own.values()) or "keine"
            raise ToolError(f"Unbekannte Labels: {', '.join(unknown)}. Deine Labels: {known}.")
        data["labels"] = [str(own[name.strip().lstrip("#").casefold()].pk) for name in names]
    if "repeat" in arguments:
        if arguments["repeat"] not in TASK_REPEATS:
            raise ToolError("repeat muss none, DAILY, WEEKLY, MONTHLY oder YEARLY sein.")
        data["recurrence_rule"] = arguments["repeat"]
        if arguments["repeat"] == Task.RECURRENCE_NONE:
            data.update(
                recurrence_interval=1, recurrence_weekdays=[], recurrence_until="", recurrence_count=""
            )
    if "repeat_interval" in arguments:
        interval = arguments["repeat_interval"]
        if not isinstance(interval, int) or isinstance(interval, bool):
            raise ToolError("repeat_interval muss eine Zahl sein.")
        data["recurrence_interval"] = interval
    if "repeat_weekdays" in arguments:
        weekdays = arguments["repeat_weekdays"]
        if not isinstance(weekdays, list) or not all(
            isinstance(day, int) and not isinstance(day, bool) and 0 <= day <= 6 for day in weekdays
        ):
            raise ToolError("repeat_weekdays muss eine Liste von Zahlen 0 (Montag) bis 6 (Sonntag) sein.")
        data["recurrence_weekdays"] = [str(day) for day in sorted(set(weekdays))]
    if "repeat_until" in arguments:
        until = _date_argument(arguments, "repeat_until")
        data["recurrence_until"] = until.isoformat() if until else ""
    return data


def _save_task_form(user, data, instance=None):
    """Validate `data` with the page's TaskForm (same limits, scoped lists, labels and parents, and
    quick-add in a new title) and save it. Its due date is read in the user's time zone, as the page
    does through UserTimezoneMiddleware."""
    previous_due_at = instance.due_at if instance is not None else None
    before = ticket_snapshot(instance) if instance is not None else None
    with timezone.override(get_user_zoneinfo(user)):
        form = TaskForm(data=data, instance=instance, user=user)
        if not form.is_valid():
            messages = []
            for field, errors in form.errors.items():
                if field == "task_list":
                    messages.append("Dieses Projekt gibt es nicht; list_id nennt tasks_get.")
                elif field == "epic":
                    # The form's own checks speak for themselves; "not a choice" means no open own epic.
                    messages += [
                        error
                        if error.startswith(("Das Epic", "Ein Epic"))
                        else "epic muss ein offenes eigenes Epic sein."
                        for error in errors
                    ]
                elif field == "parent":
                    messages.append("parent_id muss eine eigene Hauptaufgabe sein.")
                else:
                    messages += errors
            raise ToolError("; ".join(messages))
        task = form.save(commit=False)
        if instance is None:
            task.user = user
        else:
            rearm_task_reminders(task, previous_due_at)
        task.priority = task.priority or Task.PRIORITY_NONE
        task.recurrence_rule = task.recurrence_rule or Task.RECURRENCE_NONE
        task.save()
        form.save_m2m()
        if before is None:
            record_ticket_created(task, user, via_assistant=True)
        else:
            record_ticket_changes(task, before, user, via_assistant=True)
    return task


def _task_summary(user, task):
    text = f"{task.key} „{task.title}“" if task.key else f"„{task.title}“ (task_id {task.pk})"
    if task.due_at:
        text += f", fällig {format_user_datetime(task.due_at, user)}"
    if task.kind != Task.KIND_TASK:
        text += f", {task.get_kind_display()}"
    text += f", in „{task.task_list.name}“" if task.task_list_id else ", im Eingang"
    labels = [f"#{label.name}" for label in task.labels.all()]
    if labels:
        text += ", " + " ".join(labels)
    if task.recurrence_rule != Task.RECURRENCE_NONE:
        text += f", wiederholt sich {task.get_recurrence_rule_display().lower()}"
    return text


def _task_add(user, arguments):
    if not isinstance(arguments.get("title"), str) or not arguments["title"].strip():
        raise ToolError("title muss beschreiben, was zu tun ist.")
    data = {
        "title": "",
        "description": "",
        "due_at": "",
        "priority": Task.PRIORITY_NONE,
        "task_list": "",
        "parent": _id_argument(arguments, "parent_id", "tasks_get") or "",
        "recurrence_rule": Task.RECURRENCE_NONE,
    }
    with transaction.atomic():
        task = _save_task_form(user, _apply_task_arguments(user, arguments, data))
        _apply_ticket_extras(user, task, arguments)
    return f"Aufgabe {_task_summary(user, task)} angelegt."


def _user_argument(user, value, name):
    """Another active user, named by display name, e-mail or username (as the page's pickers offer)."""
    wanted = value.strip().casefold() if isinstance(value, str) else ""
    if not wanted:
        raise ToolError(f"{name}: gib einen Namen, eine E-Mail oder einen Benutzernamen an.")
    # ponytail: scans all active users; fine for a household-sized instance, query by field if it grows.
    candidates = get_user_model().objects.filter(is_active=True).exclude(pk=user.pk).select_related("profile")
    matches = [
        other
        for other in candidates
        if wanted
        in {display_name(other).casefold(), (other.email or "").casefold(), other.get_username().casefold()}
    ]
    if len(matches) != 1:
        problem = "mehrdeutig" if matches else "unbekannt"
        raise ToolError(f"{name}: „{value}“ ist {problem}; nenne die E-Mail des Nutzers.")
    return matches[0]


def _apply_ticket_extras(user, task, arguments):
    """Release and the assistant flag, which the edit form leaves out; ToolError on bad input."""
    if "release" in arguments:
        name = arguments["release"]
        if not isinstance(name, str):
            raise ToolError("release muss der Name eines Releases sein.")
        if task.parent_id or not task.task_list_id:
            raise ToolError("Ein Release bekommen nur Hauptaufgaben in einem Projekt.")
        release = task.task_list.releases.filter(name__iexact=name.strip()).first() if name.strip() else None
        if name.strip() and release is None:
            raise ToolError(
                f"Im Projekt {task.task_list.key} gibt es kein Release „{name}“; releases_get nennt sie."
            )
        set_ticket_release(user, task.pk, release.pk if release else "", via_assistant=True)
    if "claude" in arguments:
        if not isinstance(arguments["claude"], bool):
            raise ToolError("claude muss true oder false sein.")
        if task.number is None:
            raise ToolError("Dir geben lassen sich nur Tickets (Aufgaben in einem Projekt).")
        set_ticket_assistant(user, task.pk, arguments["claude"], via_assistant=True)
    task.refresh_from_db()


def _ticket_argument(user, arguments, name):
    """The visible ticket whose key is `arguments[name]`; ToolError otherwise."""
    key = arguments.get(name)
    task = find_ticket(user, key) if isinstance(key, str) else None
    if task is None:
        raise ToolError(f"{name}: Ein Ticket „{key}“ gibt es nicht oder du siehst es nicht.")
    return task


def _task_id_argument(user, arguments):
    """The task_id, or the id of the ticket named by `key`."""
    if arguments.get("key") is not None:
        return _ticket_argument(user, arguments, "key").pk
    if arguments.get("task_id") is None:
        raise ToolError("Gib task_id oder key an.")
    return _id_argument(arguments, "task_id", "tasks_get", required=True)


def _own_task(user, arguments):
    task_id = _task_id_argument(user, arguments)
    task = Task.objects.filter(user=user, pk=task_id).first()
    if task is None:
        raise ToolError("Das geht nur bei eigenen Aufgaben; zugewiesene oder geteilte ändert ihr Besitzer.")
    return task


def _task_update(user, arguments):
    task = _own_task(user, arguments)
    changes = set(arguments) - {"task_id", "key"}
    if not changes:
        raise ToolError("Nichts zu ändern: gib mindestens ein Feld an.")
    data = _apply_task_arguments(user, arguments, _task_form_data(user, task))
    with transaction.atomic():
        task = _save_task_form(user, data, instance=task)
        _apply_ticket_extras(user, task, arguments)
    return f"Aufgabe {_task_summary(user, task)} geändert."


def _task_delete(user, arguments):
    task = _own_task(user, arguments)
    with transaction.atomic():
        item = trash_task(user, task.pk)
    if item is None:
        raise ToolError("Die Aufgabe ließ sich nicht löschen.")
    extra = f" mit {item.item_count - 1} Unteraufgaben" if item.item_count > 1 else ""
    return f"„{task.title}“{extra} liegt jetzt im Papierkorb von Lunora."


def _task_set_status(user, arguments):
    task_id = _task_id_argument(user, arguments)
    status = arguments.get("status", Task.STATUS_DONE)
    if status not in dict(Task.STATUS_CHOICES):
        raise ToolError("status muss open, in_progress, in_review, in_test oder done sein.")
    before = visible_tasks(user).filter(pk=task_id).first()
    if before is None:
        raise ToolError("Diese Aufgabe gibt es nicht oder sie ist nicht (mehr) mit dir geteilt.")
    started = timezone.now()
    task = set_task_status(user, task_id, status, via_assistant=True)
    name = f"{task.key} „{task.title}“" if task.key else f"„{task.title}“"
    text = f"{name} ist jetzt {dict(Task.STATUS_CHOICES)[status]}."
    if status == Task.STATUS_DONE and not before.is_done and task.recurrence_rule != Task.RECURRENCE_NONE:
        following = (
            Task.objects.filter(
                user=task.user, parent=task.parent, title=task.title, is_done=False, created_at__gte=started
            )
            .order_by("-pk")
            .first()
        )
        if following is not None and following.due_at:
            text += f" Die nächste Wiederholung ist fällig {format_user_datetime(following.due_at, user)}."
    return text


def _task_reschedule(user, arguments):
    task_id = _task_id_argument(user, arguments)
    due_date, due_time = _parse_due(arguments.get("due"))
    task = reschedule_task(user, task_id, due_date=due_date, due_time=due_time)
    if task is None:
        raise ToolError(
            "Verschieben geht nur bei eigenen, offenen Aufgaben; zugewiesene oder geteilte kann nur "
            "ihr Besitzer verschieben."
        )
    return f"„{task.title}“ ist jetzt fällig {format_user_datetime(task.due_at, user)}."


def _ticket_get(user, arguments):
    task = _ticket_argument(user, arguments, "key")
    context = ticket_context(user, task)
    lines = [
        f"{task.key} ({task.kind_label}, task_id {task.pk}): {task.title}",
        f"Status: {context['status_name']}",
        f"Projekt: {task.task_list.name} ({task.task_list.key})",
    ]
    if task.epic_id:
        lines.append(f"Epic: {task.epic.key} {task.epic.title}")
    if task.parent_id:
        lines.append(f"Unteraufgabe von: {task.parent.key} {task.parent.title}")
    lines += [
        f"Priorität: {task.get_priority_display()}",
        f"Fällig: {context['due_label']}",
        f"Bearbeiter: {'du (KI-Assistent)' if task.assistant_assigned else context['assignee_name'] or context['owner_name']}",
        "",
        "Beschreibung:",
        task.description or "(keine)",
    ]
    for heading, rows in (("Tickets im Epic", context["epic_items"]), ("Unteraufgaben", context["subtasks"])):
        if rows:
            lines += ["", f"{heading}:"]
            lines += [f"- {row['key']} [{row['status_name']}] {row['title']}" for row in rows]
    if task.release_id:
        lines.insert(4, f"Release: {task.release.name}")
    links = ticket_links(task)
    if links:
        lines += ["", "Verknüpfungen:"]
        lines += [
            f"- {item['label']} {item['other'].key} [{item['status_name']}] {item['other'].title}"
            for item in links
        ]
    if context["comments"]:
        lines += ["", "Kommentare:"]
        lines += [f"- {c['author_name']} ({c['time_label']}): {c['body']}" for c in context["comments"]]
    return "\n".join(lines)


def _tickets_list(user, arguments):
    status = arguments.get("status") or "open"
    if status not in TICKET_STATUS_FILTERS:
        raise ToolError("status muss " + ", ".join(TICKET_STATUS_FILTERS) + " sein.")
    tickets = (
        visible_tasks(user)
        .filter(number__isnull=False, parent__isnull=True)
        .select_related("task_list", "epic__task_list", "release", "user__profile", "assignee__profile")
    )
    project = (arguments.get("project") or "").strip()
    if project:
        tickets = tickets.filter(task_list__key=project.upper())
    if status == "open":
        tickets = tickets.filter(is_done=False)
    elif status != "all":
        tickets = tickets.filter(stage=status)
    assigned = arguments.get("assigned") or "any"
    if assigned == "claude":
        tickets = tickets.filter(user=user, assistant_assigned=True)
    elif assigned == "me":
        tickets = tickets.filter(mine_filter(user))
    elif assigned != "any":
        raise ToolError("assigned muss any, me oder claude sein.")
    if arguments.get("epic"):
        epic = _ticket_argument(user, arguments, "epic")
        tickets = tickets.filter(epic=epic)
    query = (arguments.get("query") or "").strip()
    if query:
        tickets = tickets.filter(Q(title__icontains=query) | Q(description__icontains=query))
    rows = list(tickets.order_by("task_list__key", "number")[: MAX_TICKETS_LISTED + 1])
    lines = [_today_line(user)]
    if not rows:
        lines.append("Keine Tickets gefunden.")
    statuses = dict(Task.STATUS_CHOICES)
    for task in rows[:MAX_TICKETS_LISTED]:
        details = [statuses[task.status], task.kind_label]
        if task.priority and task.priority != Task.PRIORITY_NONE:
            details.append(f"Priorität {task.get_priority_display().lower()}")
        if task.assistant_assigned:
            details.append("dir gegeben")
        elif task.assignee_id:
            details.append(f"Bearbeiter {_owner_name(task.assignee)}")
        if task.due_at:
            details.append(f"fällig {format_user_datetime(task.due_at, user)}")
        if task.epic_id:
            details.append(f"Epic {task.epic.key}")
        if task.release_id:
            details.append(f"Release {task.release.name}")
        lines.append(f"- {task.key}: {task.title} ({', '.join(details)})")
    if len(rows) > MAX_TICKETS_LISTED:
        lines.append(f"(Nur die ersten {MAX_TICKETS_LISTED}; bitte enger filtern.)")
    return "\n".join(lines)


def _ticket_comment(user, arguments):
    task = _ticket_argument(user, arguments, "key")
    try:
        comment = add_task_comment(user, task.pk, arguments.get("text") or "", via_assistant=True)
    except ValidationError as error:
        raise ToolError(" ".join(error.messages)) from error
    if comment is None:
        raise ToolError("Dieses Ticket kann nicht kommentiert werden.")
    materialize_task_comment_notification(comment)
    return f"Kommentar unter {task.key} geschrieben."


def _date_argument(arguments, key, *, required=False):
    value = arguments.get(key)
    if value is None and not required:
        return None
    try:
        return date.fromisoformat(value.strip())
    except (AttributeError, ValueError) as error:
        raise ToolError(f"{key} muss ein Datum wie „2026-12-24“ sein.") from error


def _time_argument(arguments, key):
    value = arguments.get(key)
    if value is None:
        return None
    try:
        parsed = datetime.strptime(value.strip(), "%H:%M")
    except (AttributeError, ValueError) as error:
        raise ToolError(f"{key} muss eine Uhrzeit wie „14:30“ sein.") from error
    return parsed.time()


def _visible_events(user):
    """Own events and invitations; subscribed calendars only while that feature is on (as the page)."""
    events = CalendarEvent.objects.filter(Q(user=user) | Q(attendees__user=user))
    if not feature_enabled("calendar_subscriptions"):
        events = events.filter(subscription=None)
    return events.distinct()


def _event_when(user, event, day):
    if event.is_all_day:
        return "ganztägig"
    start = localtime_for_user(event.start_at, user)
    end = localtime_for_user(event.end_at, user)
    if start.date() == end.date():
        return f"{start:%H:%M}–{end:%H:%M}"
    if start.date() == day:
        return f"ab {start:%H:%M} bis {format_user_datetime(event.end_at, user)}"
    if end.date() == day:
        return f"bis {end:%H:%M}"
    return "den ganzen Tag (mehrtägig)"


def _event_line(user, event, day, invitations):
    details = [_event_when(user, event, day), event.get_category_display()]
    if event.location:
        details.append(f"Ort: {event.location}")
    if event.recurrence_id:
        details.append("Serie")
    if event.subscription_id:
        details.append(f"aus dem abonnierten Kalender „{event.subscription.name}“, nur lesbar")
    elif event.user_id != user.pk:
        status = invitations.get(event.pk)
        answer = dict(CalendarEventAttendee.STATUS_CHOICES).get(status, "eingeladen").lower()
        details.append(f"Einladung von {_owner_name(event.user)}, {answer}")
    return f"event_id {event.pk}: {event.title} ({', '.join(details)})"


def _calendar_events_get(user, arguments):
    today = localtime_for_user(profile_or_user=user).date()
    first_day = _date_argument(arguments, "from") or today
    days = arguments.get("days", 7)
    if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= MAX_CALENDAR_DAYS:
        raise ToolError(f"days muss eine Zahl von 1 bis {MAX_CALENDAR_DAYS} sein.")
    zone = get_user_zoneinfo(user)
    range_start = datetime.combine(first_day, datetime.min.time(), tzinfo=zone)
    range_end = datetime.combine(first_day + timedelta(days=days), datetime.min.time(), tzinfo=zone)
    events = list(
        _visible_events(user)
        .filter(start_at__lt=range_end, end_at__gt=range_start)
        .select_related("subscription", "user__profile")
        .order_by("start_at", "title")[:MAX_EVENTS_SHOWN]
    )
    invitations = dict(
        CalendarEventAttendee.objects.filter(user=user, event__in=events).values_list("event_id", "status")
    )
    last_day = first_day + timedelta(days=days - 1)
    span = format_user_date(first_day, user)
    if days > 1:
        span += f" bis {format_user_date(last_day, user)}"
    # Holidays and vacations from the planner, as the calendar page shows them on each day.
    markers = calendar_day_markers(user, first_day, last_day) if feature_enabled("vacation_planner") else {}
    marker_labels = {"holiday": "Feiertag", "vacation": "Urlaub"}
    lines = [_today_line(user), f"Termine {span}:"]
    shown = False
    for offset in range(days):
        day = first_day + timedelta(days=offset)
        day_start = datetime.combine(day, datetime.min.time(), tzinfo=zone)
        day_end = day_start + timedelta(days=1)
        todays = [event for event in events if event.start_at < day_end and event.end_at > day_start]
        day_markers = markers.get(day, [])
        if not todays and not day_markers:
            continue
        shown = True
        lines.append(f"{get_user_weekday_name(day, user)}, {format_user_date(day, user)}:")
        lines += [f"- {marker_labels[marker['kind']]}: {marker['label']}" for marker in day_markers]
        lines += [f"- {_event_line(user, event, day, invitations)}" for event in todays]
    if not shown:
        lines.append("Keine Termine.")
    return "\n".join(lines)


MAX_WEATHER_PLACE_CHARS = 120
# Values of the weather page's summary tiles that come from the provider (the UV index and the
# tiles' hints are fixed texts there, so they are left out).
WEATHER_SUMMARY_LABELS = (
    "Niederschlag",
    "Luftfeuchtigkeit",
    "Wind",
    "Luftdruck",
    "Sonnenaufgang / Sonnenuntergang",
)


def _weather_params(user, place):
    """The weather page's request parameters for a saved place of the user or a free place name."""
    if not place:
        return {}
    wanted = place.casefold()
    for location in WeatherLocation.objects.filter(user=user).order_by("order", "id"):
        names = {
            (value or "").strip().casefold() for value in (location.name, location.label, location.query)
        }
        if wanted not in names:
            continue
        if location.lat is not None and location.lon is not None:
            return {
                "lat": str(location.lat),
                "lon": str(location.lon),
                "name": location.name,
                "details": location.details,
                "label": location.label or location.name,
            }
        return {"q": location.query or location.name}
    return {"q": place}


def _weather_get(user, arguments):
    place = arguments.get("place") or ""
    if not isinstance(place, str):
        raise ToolError("place muss ein Ortsname sein.")
    place = " ".join(place.split())
    if len(place) > MAX_WEATHER_PLACE_CHARS:
        raise ToolError("Der Ortsname ist zu lang.")
    weather = get_weather_context(_weather_params(user, place), user=user)
    notice = weather.get("api_notice") or ""
    if notice.startswith("Ort nicht gefunden"):
        raise ToolError(f"Lunora hat den Ort „{place}“ nicht gefunden.")
    if notice:
        # Without a key or with the provider down the page shows demo values; never pass those on.
        raise ToolError("Lunora hat gerade keine echten Wetterdaten, nur Demo-Werte.")

    current = weather["current"]
    where = current["city"] + (f" ({current['detail']})" if current.get("detail") else "")
    lines = [
        _today_line(user),
        f"Wetter in {where}, Stand {current['updated']}:",
        f"Jetzt {current['temperature']}°, gefühlt {current['feels_like']}°, {current['description']}; "
        f"heute {current['low']}° bis {current['high']}°.",
    ]
    values = [
        f"{item['label']} {item['value']}"
        for item in weather.get("summary", [])
        if item.get("label") in WEATHER_SUMMARY_LABELS
    ]
    if values:
        lines.append(", ".join(values) + ".")
    alert = weather.get("weather_alert")
    if alert:
        lines.append(
            f"{alert['title']} (Lunoras eigene Einschätzung, keine amtliche Warnung): {alert['text']}"
        )
    hours = [
        f"{hour['time']} {hour['temperature']}° (Regen {hour['rain']} %)"
        for hour in weather.get("hourly_forecast", [])
    ]
    if hours:
        lines.append("Nächste Stunden: " + ", ".join(hours) + ".")
    days = weather.get("daily_forecast", [])
    if days:
        lines.append("Nächste Tage:")
    for day in days:
        label = day["day"]
        if day.get("date"):
            label += f", {format_user_date(day['date'], user)}"
        lines.append(
            f"- {label}: {day['description']}, {day['low']}° bis {day['high']}°, Regen {day['rain']} %"
        )
    tip = (weather.get("weather_tip") or {}).get("text")
    if tip:
        lines.append(f"Tipp aus Lunora: {tip}")
    saved = [location.name or location.label for location in WeatherLocation.objects.filter(user=user)]
    saved = [name for name in saved if name]
    if saved:
        lines.append("Gespeicherte Orte: " + ", ".join(saved) + ".")
    return "\n".join(lines)


def _vacation_get(user, arguments):
    today = localtime_for_user(profile_or_user=user).date()
    year = arguments.get("year", today.year)
    if not isinstance(year, int) or isinstance(year, bool) or not 2000 <= year <= 2100:
        raise ToolError("year muss eine Jahreszahl sein, z. B. 2027.")
    summary = annual_summary(user, year)
    lines = [_today_line(user), f"Urlaub {year}:"]
    if VacationYear.objects.filter(user=user, year=year).exists():
        lines.append(
            f"Anspruch {summary['allowance_label']} Tage, verplant {summary['planned_label']}, "
            f"übrig {summary['remaining_label']}" + (" (überbucht)" if summary["is_overbooked"] else "") + "."
        )
    else:
        lines.append("Für dieses Jahr ist im Urlaubsplaner noch kein Urlaubsanspruch eingerichtet.")
    items = period_items(user, year)
    if not items:
        lines.append("Keine Urlaube eingetragen.")
    for item in items:
        period = item["period"]
        span = format_user_date(period.start_date, user)
        if period.end_date != period.start_date:
            span += f" bis {format_user_date(period.end_date, user)}"
        line = (
            f"- {period.get_name_display()}: {span} ({item['calculation']['required_days_label']} Urlaubstage, "
            f"{item['status']['label'].lower()})"
        )
        if period.notes:
            line += f" – {' '.join(period.notes.split())[:200]}"
        lines.append(line)
    return "\n".join(lines)


def _calendar_event_add(user, arguments):
    title = arguments.get("title")
    if not isinstance(title, str) or not title.strip():
        raise ToolError("title muss sagen, was für ein Termin es ist.")
    event_date = _date_argument(arguments, "date", required=True)
    end_date = _date_argument(arguments, "end_date")
    start, end = _time_argument(arguments, "start"), _time_argument(arguments, "end")
    if end is not None and start is None:
        raise ToolError("end geht nur zusammen mit start; ohne start ist der Termin ganztägig.")
    location = arguments.get("location") or ""
    if not isinstance(location, str):
        raise ToolError("location muss Text sein.")
    category = arguments.get("category", CalendarEvent.CATEGORY_APPOINTMENT)
    if category not in dict(CalendarEvent.CATEGORY_CHOICES):
        raise ToolError("category muss appointment, meeting, deadline, personal oder other sein.")
    reminder = arguments.get("reminder_minutes")
    if reminder is not None and (isinstance(reminder, bool) or reminder not in EVENT_REMINDER_MINUTES):
        raise ToolError(
            "reminder_minutes muss einer dieser Werte sein: "
            + ", ".join(map(str, sorted(EVENT_REMINDER_MINUTES)))
        )
    repeat = arguments.get("repeat")
    if repeat is not None and repeat not in EVENT_REPEATS:
        raise ToolError("repeat muss DAILY, WEEKLY, MONTHLY oder YEARLY sein.")
    repeat_until = _date_argument(arguments, "repeat_until")
    data = {
        "title": title,
        "event_date": event_date.isoformat(),
        "end_date": end_date.isoformat() if end_date else "",
        "start_time": start.strftime("%H:%M") if start else "",
        "end_time": end.strftime("%H:%M") if end else "",
        "is_all_day": "on" if start is None else "",
        "category": category,
        "location": location,
        "reminder_minutes": "" if reminder is None else str(reminder),
        "repeat": repeat or "none",
        "repeat_until": repeat_until.isoformat() if repeat_until else "",
    }
    # The page's own form: same limits and checks, times in the user's zone, series expanded the
    # same way and reminders synced. No attendees: inviting people stays the user's own step.
    form = CalendarEventForm(data=data, user=user)
    if not form.is_valid():
        raise ToolError("; ".join(error for errors in form.errors.values() for error in errors))
    event = form.save(user=user)
    count = (
        CalendarEvent.objects.filter(recurrence_id=event.recurrence_id).count() if event.recurrence_id else 1
    )
    text = (
        f"Termin „{event.title}“ eingetragen (event_id {event.pk}): {format_user_date(event.start_at, user)}"
    )
    text += (
        ", ganztägig"
        if event.is_all_day
        else f", {_event_when(user, event, localtime_for_user(event.start_at, user).date())}"
    )
    if count > 1:
        text += f"; die Serie hat {count} Termine"
    return text + "."


def _own_event(user, arguments):
    event_id = _id_argument(arguments, "event_id", "calendar_events_get", required=True)
    event = CalendarEvent.objects.filter(pk=event_id, user=user).first()
    if event is None or event.subscription_id:
        raise ToolError(
            "Das geht nur bei eigenen Terminen; Einladungen ändert ihr Organisator, abonnierte "
            "Kalender ihre Quelle."
        )
    return event


def _calendar_event_move(user, arguments):
    event = _own_event(user, arguments)
    target = _date_argument(arguments, "date", required=True)
    start = _time_argument(arguments, "start")
    start_minute = None if start is None else start.hour * 60 + start.minute
    moved = move_calendar_event(user, event.pk, target_date=target, start_minute=start_minute)
    if moved is None:
        raise ToolError("Der Termin ließ sich nicht verschieben.")
    when = format_user_date(moved.start_at, user)
    if not moved.is_all_day:
        when += f", {_event_when(user, moved, localtime_for_user(moved.start_at, user).date())}"
    return f"„{moved.title}“ ist jetzt am {when}."


def _calendar_event_delete(user, arguments):
    event = _own_event(user, arguments)
    with transaction.atomic():
        item = trash_events(user, CalendarEvent.objects.filter(pk=event.pk))
    if item is None:
        raise ToolError("Der Termin ließ sich nicht löschen.")
    return (
        f"„{event.title}“ am {format_user_date(event.start_at, user)} liegt jetzt im Papierkorb von Lunora."
    )


def _note_snippet(note, length=160):
    text = " ".join((note.plain_text or "").split())
    return text if len(text) <= length else text[: length - 1].rstrip() + "…"


def _notes_search(user, arguments):
    query = arguments.get("query") or ""
    if not isinstance(query, str):
        raise ToolError("query muss Text sein.")
    tags, rest = split_tag_filters(query[:500])
    notes = filter_by_tags(accessible_notes(user), user, tags)
    if rest:
        notes = search_notes(notes, rest).order_by("-search_rank", "-updated_at")
    else:
        notes = notes.order_by("-updated_at")
    notes = list(notes[:MAX_NOTES_SHOWN])
    tags_by_note = note_tags_by_note(user, [note.pk for note in notes])
    lines = [f"Notizen zu „{query.strip()}“:" if query.strip() else "Zuletzt geänderte Notizen:"]
    if not notes:
        lines.append("Keine gefunden.")
    for note in notes:
        details = [f"geändert {format_user_date(note.updated_at, user)}"]
        if note.owner_id != user.pk:
            details.append(f"von {_owner_name(note.owner)}")
        details += [f"#{tag}" for tag in tags_by_note.get(note.pk, [])]
        line = f"- note_id {note.pk}: {note.title} ({', '.join(details)})"
        if snippet := _note_snippet(note):
            line += f" – {snippet}"
        lines.append(line)
    return "\n".join(lines)


def _readable_note(user, arguments):
    note_id = _id_argument(arguments, "note_id", "notes_search", required=True)
    note = accessible_notes(user).filter(pk=note_id).first()
    if note is None:
        raise ToolError("Diese Notiz gibt es nicht oder sie ist nicht (mehr) mit dir geteilt.")
    return note


def _note_read(user, arguments):
    note = _readable_note(user, arguments)
    text = render_note_markdown(note)
    if len(text) > MAX_NOTE_CHARS:
        text = text[:MAX_NOTE_CHARS] + "\n\n[… gekürzt, die Notiz ist länger]"
    tags = note_tags_by_note(user, [note.pk]).get(note.pk, [])
    header = f"note_id {note.pk}"
    if note.owner_id != user.pk:
        header += f", von {_owner_name(note.owner)}, " + (
            "bearbeitbar" if can_edit_note(note, user) else "nur lesbar"
        )
    if tags:
        header += ", Tags: " + " ".join(f"#{tag}" for tag in tags)
    return f"{header}\n\n{text}"


def _note_content(arguments):
    content = arguments.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ToolError("content muss der Text der Notiz sein.")
    if len(content) > MAX_NOTE_WRITE_CHARS:
        raise ToolError(f"content darf höchstens {MAX_NOTE_WRITE_CHARS} Zeichen lang sein.")
    return content


def _note_create(user, arguments):
    title = arguments.get("title")
    if not isinstance(title, str) or not title.strip():
        raise ToolError("title muss der Titel der Notiz sein.")
    if len(title.strip()) > 200:
        raise ToolError("Der Titel darf höchstens 200 Zeichen lang sein.")
    content = _note_content(arguments)
    tags = arguments.get("tags")
    try:
        clean_tags = clean_note_tags(tags) if tags is not None else []
        with transaction.atomic():
            note = create_markdown_note(user, content, "Notiz", title=title.strip())
            if clean_tags:
                set_note_tags(user, note.pk, clean_tags)
    except ValidationError as error:
        raise ToolError(" ".join(error.messages)) from error
    text = f"Notiz „{note.title}“ angelegt (note_id {note.pk})"
    if clean_tags:
        text += ", Tags: " + " ".join(f"#{tag}" for tag in clean_tags)
    return text + "."


def _note_append(user, arguments):
    note = _readable_note(user, arguments)
    if not can_edit_note(note, user):
        raise ToolError("Diese Notiz ist nur zum Lesen mit dir geteilt.")
    content = _note_content(arguments)
    try:
        blocks = markdown_blocks(content)
        document = copy.deepcopy(note.document) if isinstance(note.document, dict) else {"type": "doc"}
        existing = document.get("content") or []
        if existing == [{"type": "paragraph"}]:
            # An empty note holds one empty paragraph; the new text takes its place.
            existing = []
        document["content"] = existing + blocks or [{"type": "paragraph"}]
        with transaction.atomic():
            save_note(user, note.pk, title=note.title, document=document, base_revision=note.revision)
    except NoteConflictError as error:
        raise ToolError("Die Notiz wurde gerade geändert; bitte noch einmal versuchen.") from error
    except (ValidationError, PermissionDenied) as error:
        raise ToolError(" ".join(getattr(error, "messages", [str(error)]))) from error
    return f"Text an „{note.title}“ angehängt."


def _own_project(user, arguments):
    key = arguments.get("project")
    project = None
    if isinstance(key, str) and key.strip():
        project = TaskList.objects.filter(owner=user, key=key.strip().upper()).first()
    if project is None:
        raise ToolError(f"Ein eigenes Projekt „{key}“ gibt es nicht; tasks_get nennt die Projekte.")
    return project


def _color_argument(arguments):
    color = arguments.get("color")
    if color is not None and color not in dict(TASK_COLOR_CHOICES):
        raise ToolError("color muss " + ", ".join(dict(TASK_COLOR_CHOICES)) + " sein.")
    return color


def _project_create(user, arguments):
    name, key = arguments.get("name"), arguments.get("key") or ""
    if not isinstance(name, str) or not isinstance(key, str):
        raise ToolError("name und key müssen Text sein.")
    try:
        project = create_task_list(user, name=name, color=_color_argument(arguments), key=key)
    except ValidationError as error:
        raise ToolError(" ".join(error.messages)) from error
    return f"Projekt {project.key} „{project.name}“ angelegt; seine Tickets heißen {project.key}-1, {project.key}-2 …"


def _project_update(user, arguments):
    project = _own_project(user, arguments)
    color = _color_argument(arguments)
    if "name" not in arguments and color is None:
        raise ToolError("Nichts zu ändern: gib name oder color an.")
    if "name" in arguments:
        try:
            project = rename_task_list(
                user, project.pk, name=arguments["name"] if isinstance(arguments["name"], str) else ""
            )
        except ValidationError as error:
            raise ToolError(" ".join(error.messages)) from error
    if color:
        project.color = color
        project.save(update_fields=["color"])
    return f"Projekt {project.key} heißt „{project.name}“ ({project.get_color_display()})."


def _project_delete(user, arguments):
    project = _own_project(user, arguments)
    count = project.tasks.count()
    delete_task_list(user, project.pk)
    return f"Projekt {project.key} „{project.name}“ gelöscht; seine {count} Aufgaben liegen jetzt im Eingang."


def _releases_get(user, arguments):
    project = _own_project(user, arguments)
    releases = project.releases.annotate(
        total=Count("tickets"), done=Count("tickets", filter=Q(tickets__is_done=True))
    ).order_by(F("release_date").asc(nulls_last=True), "name")
    lines = [_today_line(user), f"Releases in {project.key} „{project.name}“:"]
    for release in releases:
        when = format_user_date(release.release_date, user) if release.release_date else "ohne Datum"
        state = "veröffentlicht" if release.released_at else "geplant"
        lines.append(
            f"- {release.name}: {when}, {state}, {release.done} von {release.total} Tickets erledigt"
        )
    if len(lines) == 2:
        lines.append("(noch keine)")
    return "\n".join(lines)


def _release_named(project, arguments, key="name"):
    name = arguments.get(key)
    release = project.releases.filter(name__iexact=name.strip()).first() if isinstance(name, str) else None
    if release is None:
        raise ToolError(f"Im Projekt {project.key} gibt es kein Release „{name}“; releases_get nennt sie.")
    return release


def _release_save(user, arguments):
    project = _own_project(user, arguments)
    name = arguments.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ToolError("name muss den Namen des Releases nennen.")
    release = project.releases.filter(name__iexact=name.strip()).first()
    new_name = arguments.get("rename_to") or name
    if not isinstance(new_name, str):
        raise ToolError("rename_to muss Text sein.")
    if "date" in arguments:
        release_date = _date_argument(arguments, "date")
    else:
        release_date = release.release_date if release else None
    with transaction.atomic():
        error = save_release(user, project.pk, new_name, release_date, release.pk if release else None)
        if error:
            raise ToolError(error)
        release = project.releases.get(name__iexact=new_name.strip()[:60])
        if "released" in arguments:
            if not isinstance(arguments["released"], bool):
                raise ToolError("released muss true oder false sein.")
            if arguments["released"] != bool(release.released_at):
                release.released_at = timezone.now() if arguments["released"] else None
                release.save(update_fields=["released_at"])
    when = format_user_date(release.release_date, user) if release.release_date else "ohne Datum"
    state = "veröffentlicht" if release.released_at else "geplant"
    return f"Release „{release.name}“ in {project.key}: {when}, {state}."


def _release_delete(user, arguments):
    project = _own_project(user, arguments)
    release = _release_named(project, arguments)
    count = release.tickets.count()
    release.delete()
    return f"Release „{release.name}“ gelöscht; {count} Tickets sind jetzt ohne Release."


def _ticket_link(user, arguments):
    task = _ticket_argument(user, arguments, "key")
    other = _ticket_argument(user, arguments, "other")
    if task.user_id != user.pk:
        raise ToolError("Verknüpfen geht nur von eigenen Tickets aus; nimm das eigene als key.")
    if arguments.get("remove"):
        link = TicketLink.objects.filter(
            Q(from_task=task, to_task=other) | Q(from_task=other, to_task=task)
        ).first()
        if link is None:
            raise ToolError(f"{task.key} und {other.key} sind nicht verknüpft.")
        delete_ticket_link(user, link.pk, via_assistant=True)
        return f"Verknüpfung zwischen {task.key} und {other.key} gelöst."
    kind = arguments.get("kind") or TicketLink.KIND_RELATES
    error = add_ticket_link(user, task.pk, kind, other.key, via_assistant=True)
    if error:
        raise ToolError(error)
    return f"{task.key} {dict(LINK_CHOICES)[kind]} {other.key}."


TOOL_HANDLERS = {
    "weather_get": _weather_get,
    "shopping_list_get": _shopping_list_get,
    "shopping_list_add": _shopping_list_add,
    "shopping_list_check": _shopping_list_check,
    "wish_lists_get": _wish_lists_get,
    "wish_list_create": _wish_list_create,
    "wish_list_add": _wish_list_add,
    "wish_list_remove": _wish_list_remove,
    "tasks_get": _tasks_get,
    "task_add": _task_add,
    "task_set_status": _task_set_status,
    "task_update": _task_update,
    "task_delete": _task_delete,
    "task_reschedule": _task_reschedule,
    "ticket_get": _ticket_get,
    "tickets_list": _tickets_list,
    "ticket_comment": _ticket_comment,
    "ticket_link": _ticket_link,
    "project_create": _project_create,
    "project_update": _project_update,
    "project_delete": _project_delete,
    "releases_get": _releases_get,
    "release_save": _release_save,
    "release_delete": _release_delete,
    "calendar_events_get": _calendar_events_get,
    "vacation_get": _vacation_get,
    "calendar_event_add": _calendar_event_add,
    "calendar_event_move": _calendar_event_move,
    "calendar_event_delete": _calendar_event_delete,
    "notes_search": _notes_search,
    "note_read": _note_read,
    "note_create": _note_create,
    "note_append": _note_append,
}
# tool: (area in assistant_permissions.AREAS, level it needs). Every tool must be listed here.
TOOL_ACCESS = {
    "weather_get": ("weather", READ),
    "shopping_list_get": ("shopping", READ),
    "shopping_list_add": ("shopping", WRITE),
    "shopping_list_check": ("shopping", WRITE),
    "wish_lists_get": ("wishlist", READ),
    "wish_list_create": ("wishlist", WRITE),
    "wish_list_add": ("wishlist", WRITE),
    "wish_list_remove": ("wishlist", WRITE),
    "tasks_get": ("tasks", READ),
    "task_add": ("tasks", WRITE),
    "task_set_status": ("tasks", WRITE),
    "task_update": ("tasks", WRITE),
    "task_delete": ("tasks", WRITE),
    "task_reschedule": ("tasks", WRITE),
    "ticket_get": ("tasks", READ),
    "tickets_list": ("tasks", READ),
    "ticket_comment": ("tasks", WRITE),
    "ticket_link": ("tasks", WRITE),
    "project_create": ("tasks", WRITE),
    "project_update": ("tasks", WRITE),
    "project_delete": ("tasks", WRITE),
    "releases_get": ("tasks", READ),
    "release_save": ("tasks", WRITE),
    "release_delete": ("tasks", WRITE),
    "calendar_events_get": ("calendar", READ),
    "vacation_get": ("calendar", READ),
    "calendar_event_add": ("calendar", WRITE),
    "calendar_event_move": ("calendar", WRITE),
    "calendar_event_delete": ("calendar", WRITE),
    "notes_search": ("notes", READ),
    "note_read": ("notes", READ),
    "note_create": ("notes", WRITE),
    "note_append": ("notes", WRITE),
}
# Tools that also need a feature flag beyond their area's (the area itself may have none).
TOOL_FEATURES = {
    "vacation_get": "vacation_planner",
    "calendar_event_add": "calendar_event_creation",
    "calendar_event_move": "calendar_event_creation",
    "calendar_event_delete": "calendar_event_creation",
}


def _refusal_reason(user, name):
    """Why `user` may not call tool `name` right now, or None if they may."""
    area, needed = TOOL_ACCESS[name]
    label = AREAS[area]["label"]
    feature = AREAS[area]["feature"]
    if feature and not feature_enabled(feature):
        return f"{label} ist in Lunora gerade deaktiviert."
    if name in TOOL_FEATURES and not feature_enabled(TOOL_FEATURES[name]):
        if TOOL_FEATURES[name] == "vacation_planner":
            return "Der Urlaubsplaner ist in Lunora gerade deaktiviert."
        return "Termine anlegen und ändern ist in Lunora gerade deaktiviert."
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
