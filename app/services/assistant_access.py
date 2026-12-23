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

import base64
import contextvars
import io
import secrets
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.db.models import Count, F, Q
from django.http import QueryDict
from django.template.defaultfilters import filesizeformat
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from app.forms import DocSpaceForm, ShoppingItemForm, TaskForm, WishListForm
from app.models import (
    TASK_COLOR_CHOICES,
    DocSpace,
    Profile,
    ProjectComponent,
    ShoppingItem,
    Sprint,
    Task,
    TaskLabel,
    TaskList,
    TicketAttachment,
    TicketLink,
    TicketStar,
    WishList,
    WishListItem,
)
from app.services import assistant_clients, docs
from app.services.assistant_permissions import AREAS, READ, WRITE, allows, area_levels
from app.services.data_import import markdown_blocks
from app.services.note_content import validate_note_document
from app.services.note_files import IMAGE_EXTENSIONS, NOTE_IMAGE_MAX_BYTES
from app.services.note_markdown import NoteMarkdownRenderer
from app.services.notes import (
    NoteConflictError,
    collab_head,
    create_attachment,
    display_name,
    note_title,
    save_note,
)
from app.services.notifications import (
    materialize_task_assignment_notifications,
    materialize_task_comment_notification,
    materialize_task_share_notifications,
    sync_task_mention_notifications,
)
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
    create_task_label,
    create_task_list,
    delete_task_comment,
    delete_task_label,
    delete_task_list,
    duplicate_ticket,
    edit_task_comment,
    find_project,
    find_ticket,
    project_overview,
    rearm_task_reminders,
    record_ticket_changes,
    record_ticket_created,
    rename_task_list,
    reschedule_task,
    set_task_resolution,
    set_task_status,
    ticket_context,
    ticket_snapshot,
    visible_tasks,
)
from app.services.ticket_files import (
    IMAGE_TYPES,
    add_ticket_attachments,
    assistant_image,
    attachment_content_type,
    delete_ticket_attachment,
    find_visible_attachment,
)
from app.services.tickets import (
    LINK_CHOICES,
    _sprint_meta,
    add_ticket_link,
    archive_done_tickets,
    archive_ticket,
    complete_sprint,
    delete_component,
    delete_sprint,
    delete_ticket_link,
    mine_filter,
    open_blockers,
    project_components,
    project_overview_extras,
    project_releases,
    release_notes_markdown,
    save_component,
    save_release,
    save_sprint,
    set_ticket_release,
    set_ticket_sprint,
    sprint_report,
    start_sprint,
    ticket_board,
    ticket_links,
    ticket_projects_context,
    toggle_ticket_star,
    unarchive_ticket,
    visible_projects,
    visible_sprints,
)
from app.services.tickets import (
    _event_line as _ticket_event_line,
)
from app.services.time_tracking import (
    MANUAL_ENTRY_MAX_MINUTES,
    add_manual_entry,
    format_duration,
    running_entry,
    start_timer,
    stop_timer,
    task_totals,
)
from app.services.trash import trash_task
from app.services.user_preferences import (
    format_user_date,
    format_user_datetime,
    get_user_weekday_name,
    get_user_zoneinfo,
    localtime_for_user,
)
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
    "mit Schlüssel wie „LUNORA-12“: ticket_board_get zeigt das Board mit dem aktiven Sprint nach "
    "Spalten, sprints_get nennt alle Sprints, tickets_list filtert u. a. nach sprint (active, backlog "
    "oder Sprint-Name/-ID) und Archiv, ticket_get liest ein Ticket ganz, ticket_attachment_get zeigt "
    "einen angehängten Screenshot, ticket_attachment_add hängt ein Bild (z. B. einen eigenen Screenshot "
    "zum Vergleich) an, auf Wunsch mit Kommentar; liegt das Bild als Datei vor, ohne data_base64 aufrufen "
    "und die Datei an die zurückgegebene Upload-Adresse schicken (curl -T datei.png <Adresse>), statt "
    "Base64 selbst zu schreiben; ticket_attachment_delete entfernt einen falsch angehängten Anhang wieder, und überall, wo task_id steht, geht auch key. Mit ticket_sprint wandern Tickets zwischen Sprint und Backlog, mit sprint_save/"
    "sprint_start/sprint_complete/sprint_delete werden Sprints verwaltet, und mit ticket_archive werden "
    "erledigte Tickets archiviert oder wiederhergestellt. Arbeitet der Assistent ein Ticket ab, setzt "
    "er es mit task_set_status auf in_progress, danach je nach Stand auf in_review, in_test oder done. "
    "In der Doku stehen Seiten zu Projekten und Tickets: docs_get nennt Bereiche und Seiten oder liest eine "
    "Seite, docs_create schreibt eine neue und docs_update ändert eine; verknüpfte Tickets gehören in keys. "
    "docs_image_add fügt einen Screenshot ein, als Datei über eine Upload-Adresse wie bei Tickets. "
    "docs_move ordnet Seiten um, docs_delete legt eine in den Papierkorb, docs_space_save verwaltet Bereiche. "
    "Datum als „2026-12-24“, Uhrzeit als „14:30“, beides in der Ortszeit des Nutzers."
)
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
    return access_for_token(token, now)[0]


def access_for_token(token, now=None):
    """(user, client id) a Keycloak access token stands for; AccessError if it is not good enough.

    The client id is the token's `azp`, the Keycloak client the assistant signed in through.
    """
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
    return user, claims["azp"]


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
    "component": {
        "type": "string",
        "description": (
            'Name einer Komponente im Projekt des Tickets (projects_get nennt sie); "" nimmt sie weg. '
            "Ein neues Ticket ohne Bearbeiter geht an den Standard-Bearbeiter der Komponente"
        ),
    },
    "story_points": {
        "type": ["integer", "null"],
        "minimum": 0,
        "maximum": Task.STORY_POINT_MAX,
        "description": (
            "Schätzung in Story Points, ganze Zahl von 0 bis 100 (üblich: 1, 2, 3, 5, 8, 13, 21, 40); "
            "null nimmt sie weg. "
            "Epics und Unteraufgaben haben keine"
        ),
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
    "sprint": {
        "type": "string",
        "description": (
            'Sprint für das Ticket: "active" für den aktuellen aktiven Sprint, Name oder sprint_id '
            'eines eigenen aktiven/geplanten Sprints (sprints_get nennt sie), oder "" bzw. "backlog" '
            "fürs Backlog"
        ),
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
                "stage": {
                    "type": "string",
                    "enum": [Task.STATUS_OPEN, *Task.WORKING_STAGES],
                    "description": "Start-Status auf dem Board: open (Standard), in_progress, in_review, in_test",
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
                "resolution": {
                    "type": "string",
                    "enum": [choice for choice, _label in Task.RESOLUTION_CHOICES],
                    "description": (
                        "Nur mit status done: warum erledigt. done = erledigt (Standard), duplicate = "
                        "Duplikat, wont_do = wird nicht gemacht, cannot_reproduce = nicht reproduzierbar"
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
            "Bearbeiter, Teilen, Labels, Release, Sprint, verknüpfte Notiz, Wiederholung und ob du es "
            'bearbeitest. due "" nimmt die Fälligkeit weg, list_id 0 oder project "" legt sie in den '
            'Eingang, sprint "" oder "backlog" legt das Ticket ins Backlog, labels und shared_with '
            "ersetzen die bisherigen, repeat none beendet die Wiederholung. "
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
            "Liest ein Ticket ganz: Typ, Status, Projekt, Sprint/Backlog, Archiv-Stand, Release, Epic, "
            "Priorität, Start, Fälligkeit, Labels, Bearbeiter, geteilte Personen, erfasste Zeit, "
            "Beschreibung, Unteraufgaben, bei Epics alle Tickets darin, Verknüpfungen, Anhänge (mit "
            "attachment_id), Kommentare (mit comment_id) und auf Wunsch den Verlauf. Angehängte Bilder zeigt "
            "ticket_attachment_get."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {**_TASK_KEY_PROPERTY, "description": "Ticket-Schlüssel wie „LUNORA-12“"},
                "include_history": {
                    "type": "boolean",
                    "description": "true zeigt zusätzlich die letzten Einträge aus dem Verlauf",
                },
            },
            "required": ["key"],
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    }
)
TOOLS.append(
    {
        "name": "ticket_attachment_get",
        "title": "Ticket-Bild ansehen",
        "description": (
            "Zeigt ein an ein Ticket angehängtes Bild (z. B. einen Screenshot). Die attachment_id nennt "
            "ticket_get. Andere Dateien (PDF, Logs …) lassen sich damit nicht öffnen."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "attachment_id": {"type": "string", "description": "attachment_id aus ticket_get"},
            },
            "required": ["attachment_id"],
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    }
)
TOOLS.append(
    {
        "name": "ticket_attachment_add",
        "title": "Bild an Ticket anhängen",
        "description": (
            "Hängt ein Bild (PNG, JPEG oder WebP, höchstens 8 MB und 4096×4096 Pixel) an ein Ticket, im "
            "Namen des Nutzers und als „über KI-Assistent“ markiert, z. B. einen Screenshot zum Vergleich. "
            "Mit comment erscheint es unter einem neuen Kommentar mit diesem Text, sonst nur bei den "
            "Anhängen. Ein Bild pro Aufruf. Liegt das Bild als Datei vor (z. B. ein eigener Screenshot), "
            "data_base64 weglassen: dann kommt eine einmalige Upload-Adresse zurück (10 Minuten gültig), an "
            "die du die Datei selbst schickst, z. B. mit curl -T bild.png <Adresse>. Base64 nie von Hand "
            "abtippen."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {**_TASK_KEY_PROPERTY, "description": "Ticket-Schlüssel wie „LUNORA-12“"},
                "filename": {
                    "type": "string",
                    "description": "Dateiname mit Endung .png, .jpg, .jpeg oder .webp, z. B. „startseite.png“",
                },
                "data_base64": {
                    "type": "string",
                    "description": "Optional: das Bild als Base64 (ohne data:-Präfix), nur wenn ein Werkzeug es "
                    "erzeugt hat. Ohne: Upload-Adresse für die Datei",
                },
                "comment": {
                    "type": "string",
                    "description": "Optional: Kommentar, unter dem das Bild erscheint (höchstens 2000 Zeichen)",
                },
            },
            "required": ["key", "filename"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    }
)
TOOLS.append(
    {
        "name": "ticket_attachment_delete",
        "title": "Ticket-Anhang löschen",
        "description": (
            "Löscht einen Anhang eines Tickets endgültig, z. B. ein versehentlich an das falsche Ticket "
            "gehängtes Bild. Wie auf der Ticketseite nur eigene Anhänge oder Anhänge an eigenen Tickets. "
            "Die attachment_id nennt ticket_get."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "attachment_id": {"type": "string", "description": "attachment_id aus ticket_get"}
            },
            "required": ["attachment_id"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": False},
    }
)
TICKET_STATUS_FILTERS = ["open", "all", "todo", *Task.WORKING_STAGES, Task.STATUS_DONE]
TICKET_ARCHIVED_FILTERS = ("exclude", "only", "all")
MAX_TICKETS_LISTED = 50
TOOLS += [
    {
        "name": "tickets_list",
        "title": "Tickets suchen",
        "description": (
            "Listet Tickets (Projekt-Aufgaben mit Schlüssel) mit Status, Typ, Priorität, Bearbeiter, "
            "Fälligkeit, Epic, Komponente, Release, Sprint, Erledigungsgrund und Blockierung. Filtert u. a. "
            "nach sprint (active = aktueller Sprint / Board, backlog = ohne Sprint, oder Sprint-Name/-ID), "
            "archived (exclude/only/all), kind, priority, label, release, epic, component, assignee, "
            "resolution und query."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Projekt-Schlüssel wie „LUNORA“"},
                "status": {
                    "type": "string",
                    "enum": TICKET_STATUS_FILTERS,
                    "description": (
                        "open = alle offenen (Standard), all = auch erledigte, todo = nur Spalte Offen, "
                        "sonst in_progress, in_review, in_test oder done"
                    ),
                },
                "assigned": {
                    "type": "string",
                    "enum": ["any", "me"],
                    "description": "me = dem Nutzer zugewiesen oder eigene ohne Bearbeiter",
                },
                "sprint": {
                    "type": "string",
                    "description": (
                        "active = im aktiven Sprint (auf dem Board), backlog = im Backlog (ohne Sprint), "
                        "oder Name bzw. sprint_id eines Sprints (sprints_get nennt sie)"
                    ),
                },
                "archived": {
                    "type": "string",
                    "enum": list(TICKET_ARCHIVED_FILTERS),
                    "description": "exclude = ohne archivierte (Standard), only = nur Archiv, all = alle",
                },
                "kind": {
                    "type": "string",
                    "enum": [choice for choice, _label in Task.KIND_CHOICES],
                    "description": "Nur dieser Tickettyp: task, story, bug oder epic",
                },
                "priority": {
                    "type": "string",
                    "enum": [choice for choice, _label in Task.PRIORITY_CHOICES],
                    "description": "Nur diese Priorität: none, low, medium oder high",
                },
                "label": {"type": "string", "description": "Nur Tickets mit diesem Label-Namen"},
                "release": {"type": "string", "description": "Nur Tickets in diesem Release (Name)"},
                "epic": {"type": "string", "description": "Nur Tickets in diesem Epic (Schlüssel)"},
                "component": {
                    "type": "string",
                    "description": 'Nur Tickets dieser Komponente (Name); "none" = ohne Komponente',
                },
                "assignee": {
                    "type": "string",
                    "description": "Nur Tickets dieser Person (Name, E-Mail oder Benutzername; ohne "
                    "Bearbeiter zählt der Ersteller)",
                },
                "resolution": {
                    "type": "string",
                    "enum": [choice for choice, _label in Task.RESOLUTION_CHOICES],
                    "description": (
                        "Nur erledigte Tickets mit diesem Erledigungsgrund: done, duplicate, wont_do, "
                        "cannot_reproduce (gilt statt status)"
                    ),
                },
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
    {
        "name": "ticket_comment_edit",
        "title": "Ticket-Kommentar ändern oder löschen",
        "description": (
            "Bearbeitet einen eigenen Ticket-Kommentar (comment_id aus ticket_get) oder löscht ihn mit "
            "delete=true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "comment_id": {"type": "integer", "description": "comment_id aus ticket_get"},
                "text": {"type": "string", "description": "Neuer Kommentartext (höchstens 2000 Zeichen)"},
                "delete": {"type": "boolean", "description": "true löscht den Kommentar"},
            },
            "required": ["comment_id"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": True,
            "openWorldHint": False,
        },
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
            "alle Ticket-Schlüssel (z. B. LUNORA-1). Der Schlüssel lässt sich später nicht ändern. "
            "Jedes Projekt gehört zu einem GitHub-Repository."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Projektname"},
                "key": {"type": "string", "description": "2–10 Großbuchstaben oder Ziffern, z. B. „HAUS“"},
                "repository": {"type": "string", "description": "GitHub-Repository als „besitzer/name“"},
                "color": _COLOR_ARGUMENT,
            },
            "required": ["name", "repository"],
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
            "blocked_by = wird blockiert von, duplicates = ist Duplikat von, duplicated_by = hat "
            "Duplikat, causes = verursacht, caused_by = wird verursacht von, relates = hängt zusammen "
            "mit), oder löst die Verknüpfung der beiden mit remove=true. Ein Duplikat, das ohne Lösung "
            "geschlossen wird, bekommt die Lösung „Duplikat“."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {**_TASK_KEY_PROPERTY, "description": "Eigenes Ticket wie „LUNORA-12“"},
                "other": {"type": "string", "description": "Das andere Ticket wie „LUNORA-3“"},
                "kind": {
                    "type": "string",
                    "enum": [value for value, _label in LINK_CHOICES],
                    "description": "Art der Verknüpfung, Standard relates",
                },
                "remove": {"type": "boolean", "description": "true löst die Verknüpfung"},
            },
            "required": ["key", "other"],
        },
        "annotations": {**_WRITES, "idempotentHint": True},
    },
    {
        "name": "ticket_board_get",
        "title": "Board und aktuellen Sprint anzeigen",
        "description": (
            "Zeigt das Ticket-Board mit dem aktiven Sprint (Name, Ziel, Zeitraum, Fortschritt) und "
            "allen fünf Spalten (Offen, In Arbeit, In Review, In Test, Erledigt) genau wie auf /tickets/, "
            "dazu die Anzahl der Tickets im Backlog, weitere aktive/geplante Sprints und das Archiv."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {
                    "type": "string",
                    "description": "Optionaler Projektschlüssel wie „LUNORA“; weglassen für alle Projekte",
                },
                "sprint": {
                    "type": "string",
                    "description": "Name oder sprint_id eines aktiven Sprints (falls mehrere aktiv sind)",
                },
            },
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "sprints_get",
        "title": "Sprints anzeigen",
        "description": (
            "Listet Sprints mit sprint_id, Status (Aktiv, Geplant, Abgeschlossen), Ziel, Zeitraum "
            "oder Unendlich, Fortschritt und Anzahl offener/erledigter Tickets sowie der Größe des "
            "Backlogs. Mit include_tickets=true werden die Tickets jedes Sprints direkt mit ausgegeben."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "state": {
                    "type": "string",
                    "enum": ["open", "active", "planned", "completed", "all"],
                    "description": "open = aktive und geplante (Standard), active, planned, completed oder all",
                },
                "include_tickets": {
                    "type": "boolean",
                    "description": "true listet die Tickets in jedem Sprint mit auf",
                },
                "project": {
                    "type": "string",
                    "description": "Optionaler Projektschlüssel wie „LUNORA“ zum Eingrenzen der Tickets",
                },
            },
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "sprint_save",
        "title": "Sprint anlegen oder ändern",
        "description": (
            "Legt einen neuen Sprint an (Standard: geplant, mit start_now=true direkt aktiv) oder "
            "bearbeitet einen vorhandenen eigenen Sprint (über sprint_id oder name): Ziel, Zeitraum, "
            "is_infinite (unendlich) oder rename_to."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Name des Sprints (z. B. „Sprint 12“)"},
                "sprint_id": {
                    "type": "integer",
                    "description": "sprint_id eines eigenen Sprints zum Bearbeiten (sprints_get nennt sie)",
                },
                "rename_to": {"type": "string", "description": "Neuer Name beim Bearbeiten"},
                "goal": {"type": "string", "description": "Sprint-Ziel (optional)"},
                "start_date": {"type": "string", "description": 'Startdatum „JJJJ-MM-TT“; "" leert es'},
                "end_date": {"type": "string", "description": 'Enddatum „JJJJ-MM-TT“; "" leert es'},
                "is_infinite": {
                    "type": "boolean",
                    "description": "true für einen unendlichen Sprint ohne Enddatum",
                },
                "start_now": {
                    "type": "boolean",
                    "description": "Nur beim Anlegen: true startet den Sprint sofort als aktiv",
                },
            },
        },
        "annotations": {**_WRITES, "idempotentHint": False},
    },
    {
        "name": "sprint_start",
        "title": "Sprint starten",
        "description": (
            "Startet einen eigenen geplanten Sprint (über Name oder sprint_id) und setzt ihn als aktiv "
            "aufs Board. Optional können Name, Ziel, Zeitraum oder is_infinite beim Start angepasst werden."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "sprint": {"type": "string", "description": "Name oder sprint_id des geplanten Sprints"},
                "name": {"type": "string", "description": "Optional neuer Name"},
                "goal": {"type": "string", "description": "Optional neues Sprint-Ziel"},
                "start_date": {"type": "string", "description": "Optionales Startdatum „JJJJ-MM-TT“"},
                "end_date": {"type": "string", "description": "Optionales Enddatum „JJJJ-MM-TT“"},
                "is_infinite": {"type": "boolean", "description": "Optional: unendlicher Sprint"},
            },
            "required": ["sprint"],
        },
        "annotations": {**_WRITES, "idempotentHint": True},
    },
    {
        "name": "sprint_complete",
        "title": "Sprint abschließen",
        "description": (
            "Schließt einen eigenen aktiven Sprint ab. Noch offene Tickets wandern ins Backlog oder "
            "in den mit target_sprint genannten eigenen geplanten/aktiven Sprint."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "sprint": {
                    "type": "string",
                    "description": (
                        "Name oder sprint_id des aktiven Sprints; kann entfallen, wenn genau ein eigener "
                        "Sprint aktiv ist"
                    ),
                },
                "target_sprint": {
                    "type": "string",
                    "description": (
                        'Name oder sprint_id eines anderen eigenen Sprints für offene Tickets; "" oder '
                        '"backlog" (Standard) schiebt sie ins Backlog'
                    ),
                },
                "new_sprint": {
                    "type": "object",
                    "description": (
                        "Optional: legt beim Abschließen direkt einen neuen Sprint an und übernimmt offene "
                        "Tickets dorthin (Alternative zu target_sprint)."
                    ),
                    "properties": {
                        "name": {"type": "string", "description": "Name des neuen Sprints"},
                        "goal": {"type": "string", "description": "Optionales Sprint-Ziel"},
                        "start_date": {"type": "string", "description": "Startdatum JJJJ-MM-TT"},
                        "end_date": {"type": "string", "description": "Enddatum JJJJ-MM-TT"},
                        "is_infinite": {"type": "boolean", "description": "true für unendlichen Sprint"},
                        "start_now": {
                            "type": "boolean",
                            "description": "true (Standard) startet den neuen Sprint sofort",
                        },
                    },
                    "required": ["name"],
                },
            },
        },
        "annotations": {**_WRITES, "idempotentHint": True},
    },
    {
        "name": "sprint_delete",
        "title": "Sprint löschen",
        "description": (
            "Löscht einen eigenen Sprint. Seine Tickets bleiben erhalten und liegen danach wieder im "
            "Backlog. Nur auf ausdrücklichen Wunsch des Nutzers."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "sprint": {"type": "string", "description": "Name oder sprint_id des eigenen Sprints"}
            },
            "required": ["sprint"],
        },
        "annotations": {**_WRITES, "destructiveHint": True, "idempotentHint": True},
    },
    {
        "name": "ticket_sprint",
        "title": "Tickets in Sprint oder Backlog schieben",
        "description": (
            "Zieht ein oder mehrere eigene Tickets in einen aktiven/geplanten Sprint (z. B. "
            'sprint="active" für den aktuellen Sprint) oder zurück ins Backlog (sprint="" oder '
            '"backlog"). Mit stage lässt sich zugleich der Status ändern.'
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {**_TASK_KEY_PROPERTY, "description": "Ein eigener Ticket-Schlüssel wie „LUNORA-12“"},
                "keys": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": MAX_ITEMS_PER_CALL,
                    "items": {"type": "string"},
                    "description": "Mehrere eigene Ticket-Schlüssel wie [„LUNORA-12“, „LUNORA-13“]",
                },
                "sprint": {
                    "type": "string",
                    "description": (
                        '"active" = aktueller aktiver Sprint, Name oder sprint_id eines eigenen '
                        'aktiven/geplanten Sprints, oder "" bzw. "backlog" fürs Backlog'
                    ),
                },
                "stage": {
                    "type": "string",
                    "enum": [choice for choice, _label in Task.STATUS_CHOICES],
                    "description": "Optional neuer Status: open, in_progress, in_review, in_test oder done",
                },
            },
            "required": ["sprint"],
        },
        "annotations": {**_WRITES, "idempotentHint": True},
    },
    {
        "name": "ticket_archive",
        "title": "Tickets archivieren oder wiederherstellen",
        "description": (
            "Archiviert eigene erledigte Tickets (key/keys), stellt archivierte Tickets mit "
            "unarchive=true wieder her, oder archiviert mit all_done=true alle erledigten, noch nicht "
            "archivierten Tickets (optional eingegrenzt auf sprint und/oder project)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {**_TASK_KEY_PROPERTY, "description": "Ein eigener Ticket-Schlüssel wie „LUNORA-12“"},
                "keys": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": MAX_ITEMS_PER_CALL,
                    "items": {"type": "string"},
                    "description": "Mehrere eigene Ticket-Schlüssel",
                },
                "unarchive": {
                    "type": "boolean",
                    "description": "true holt archivierte Tickets zurück aus dem Archiv",
                },
                "all_done": {
                    "type": "boolean",
                    "description": "true archiviert alle eigenen erledigten Tickets (optional nach sprint/project)",
                },
                "sprint": {
                    "type": "string",
                    "description": 'Bei all_done=true: nur dieser Sprint ("active", Name oder sprint_id)',
                },
                "project": {
                    "type": "string",
                    "description": "Bei all_done=true: nur dieses Projekt (Schlüssel wie „LUNORA“)",
                },
            },
        },
        "annotations": {**_WRITES, "idempotentHint": True},
    },
    {
        "name": "projects_get",
        "title": "Projekte und Übersicht anzeigen",
        "description": (
            "Ohne project: listet alle sichtbaren Projekte mit Schlüssel, Name, offenen/erledigten/"
            "überfälligen Tickets und Fortschritt. Mit project: zeigt die Projektübersicht mit "
            "Status-Verteilung, Epics samt Fortschritt, Komponenten, bald fälligen Tickets und letzten Änderungen."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Optionaler Projektschlüssel wie „LUNORA“"}
            },
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "label_create",
        "title": "Label anlegen",
        "description": "Legt ein neues eigenes Ticket-Label (mit optionaler Farbe) an.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Name des Labels (höchstens 40 Zeichen)"},
                "color": _COLOR_ARGUMENT,
            },
            "required": ["name"],
        },
        "annotations": {**_WRITES, "idempotentHint": False},
    },
    {
        "name": "label_delete",
        "title": "Label löschen",
        "description": "Löscht ein eigenes Ticket-Label (die Tickets bleiben erhalten).",
        "inputSchema": {
            "type": "object",
            "properties": {"name": {"type": "string", "description": "Name des eigenen Labels"}},
            "required": ["name"],
        },
        "annotations": {**_WRITES, "destructiveHint": True, "idempotentHint": True},
    },
    {
        "name": "ticket_time",
        "title": "Zeiterfassung für Ticket",
        "description": (
            "Startet oder stoppt den eigenen Zeiterfassungs-Timer für ein Ticket (action=start|stop) "
            "oder trägt mit action=log Minuten manuell für ein Datum nach."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["start", "stop", "log"],
                    "description": "start = Timer starten, stop = laufenden Timer stoppen, log = Zeit nachtragen",
                },
                "key": {**_TASK_KEY_PROPERTY, "description": "Ticket-Schlüssel wie „LUNORA-12“"},
                "task_id": {"type": "integer", "description": "task_id aus tasks_get (statt key)"},
                "minutes": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MANUAL_ENTRY_MAX_MINUTES,
                    "description": f"Bei action=log: Minuten (1 bis {MANUAL_ENTRY_MAX_MINUTES})",
                },
                "date": {
                    "type": "string",
                    "description": "Bei action=log: Tag „JJJJ-MM-TT“ (Standard: heute)",
                },
            },
            "required": ["action"],
        },
        "annotations": {**_WRITES, "idempotentHint": False},
    },
    {
        "name": "component_save",
        "title": "Komponente anlegen oder ändern",
        "description": (
            "Legt in einem eigenen Projekt eine Komponente an (z. B. „Frontend“) oder ändert die mit "
            "diesem Namen: neuer Name (rename_to) und Standard-Bearbeiter, der neue Tickets der "
            "Komponente bekommt, wenn niemand gewählt ist. Tickets kommen per task_update (component) "
            "hinein; projects_get nennt die Komponenten."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": _PROJECT_KEY_ARGUMENT,
                "name": {"type": "string", "description": "Name der Komponente"},
                "rename_to": {"type": "string", "description": "Neuer Name einer vorhandenen Komponente"},
                "default_assignee": {
                    "type": "string",
                    "description": (
                        'Standard-Bearbeiter: Name, E-Mail oder Benutzername, "me" für den Nutzer selbst; '
                        '"" nimmt ihn weg. Weggelassen bleibt er, wie er ist.'
                    ),
                },
            },
            "required": ["project", "name"],
        },
        "annotations": {**_WRITES, "idempotentHint": True},
    },
    {
        "name": "component_delete",
        "title": "Komponente löschen",
        "description": "Löscht eine Komponente eines eigenen Projekts; ihre Tickets bleiben, nur ohne Komponente.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": _PROJECT_KEY_ARGUMENT,
                "name": {"type": "string", "description": "Name der Komponente"},
            },
            "required": ["project", "name"],
        },
        "annotations": {**_WRITES, "destructiveHint": True, "idempotentHint": True},
    },
    {
        "name": "sprint_report_get",
        "title": "Sprint-Bericht anzeigen",
        "description": (
            "Der Bericht eines Sprints wie auf der Berichtsseite: Ziel und Zeitraum, zugesagte, erledigte "
            "und offene Tickets, beim Abschluss verschobene Tickets samt Ziel, Erledigungsquote und die "
            "Velocity der letzten abgeschlossenen Sprints."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "sprint": {
                    "type": "string",
                    "description": '"active" für den aktiven Sprint, sonst Name oder sprint_id (sprints_get)',
                },
            },
            "required": ["sprint"],
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "release_notes_get",
        "title": "Release-Notes anzeigen",
        "description": (
            "Die Release-Notes eines Releases als Markdown: erledigte Tickets nach Typ, nicht umgesetzte "
            "(Duplikat, Wird nicht gemacht …) und noch offene."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Projekt-Schlüssel wie „LUNORA“"},
                "name": {"type": "string", "description": "Name des Releases (releases_get nennt sie)"},
            },
            "required": ["project", "name"],
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "ticket_duplicate",
        "title": "Ticket kopieren",
        "description": (
            "Kopiert ein eigenes Ticket als neues offenes Ticket „… (Kopie)“: Beschreibung, Typ, "
            "Priorität, Labels, Epic, Komponente, Termine, Sprint und Release, auf Wunsch mit Unteraufgaben."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {**_TASK_KEY_PROPERTY, "description": "Eigenes Ticket wie „LUNORA-12“"},
                "include_subtasks": {
                    "type": "boolean",
                    "description": "Unteraufgaben mitkopieren (Standard true)",
                },
            },
            "required": ["key"],
        },
        "annotations": {**_WRITES, "idempotentHint": False},
    },
    {
        "name": "ticket_star",
        "title": "Mit Stern markieren",
        "description": (
            "Markiert ein Ticket (key) oder Projekt (project) für den Nutzer mit Stern oder nimmt den Stern "
            "weg (starred=false). Markierte stehen im Ticket-Bereich unter „Mit Stern markiert“."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {**_TASK_KEY_PROPERTY, "description": "Ticket-Schlüssel wie „LUNORA-12“"},
                "project": {"type": "string", "description": "Projekt-Schlüssel wie „LUNORA“ (statt key)"},
                "starred": {
                    "type": "boolean",
                    "description": "true = Stern setzen (Standard), false = wegnehmen",
                },
            },
        },
        "annotations": {**_WRITES, "idempotentHint": True},
    },
]


TOOLS += [
    {
        "name": "docs_get",
        "title": "Doku lesen",
        "description": (
            "Ohne page_id: alle Doku-Bereiche des Nutzers mit ihrem Seitenbaum (page_id je Seite) und den "
            "Seiten im Papierkorb. "
            "Mit page_id: diese Seite ganz, als Markdown, mit ihren verknüpften Tickets."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"page_id": {"type": "integer", "description": "page_id einer Seite"}},
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "docs_create",
        "title": "Doku-Seite anlegen",
        "description": (
            "Legt eine Doku-Seite an und verknüpft sie mit Tickets. Der Ort ist genau eines von project "
            "(Bereich des Projekts, entsteht bei Bedarf), space_id oder parent_page_id (Unterseite). "
            "Mit release (nur zusammen mit project) entsteht stattdessen die Changelog-Seite zu diesem "
            "Release aus seinen erledigten Tickets."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Titel, höchstens 200 Zeichen"},
                "markdown": {
                    "type": "string",
                    "description": "Text als Markdown, ohne den Titel; Abschnitte beginnen mit „# “",
                },
                "project": {"type": "string", "description": "Projekt-Schlüssel wie „LUNORA“"},
                "space_id": {"type": "integer", "description": "space_id aus docs_get"},
                "parent_page_id": {"type": "integer", "description": "page_id der übergeordneten Seite"},
                "release": {"type": "string", "description": "Name eines Releases im Projekt"},
                "keys": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": MAX_ITEMS_PER_CALL,
                    "description": "Tickets wie „LUNORA-12“, die zu der Seite gehören",
                },
            },
        },
        "annotations": {**_WRITES, "idempotentHint": False},
    },
    {
        "name": "docs_update",
        "title": "Doku-Seite ändern",
        "description": (
            "Ändert Titel, Text oder Tickets einer Doku-Seite. markdown ersetzt den ganzen Text (der alte "
            "bleibt im Versionsverlauf), append hängt an. Enthält die Seite etwas, das Markdown nicht "
            "abbildet (Bilder, Dateien, Kommentare, Erwähnungen), geht nur append."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "page_id": {"type": "integer", "description": "page_id aus docs_get"},
                "title": {"type": "string", "description": "Neuer Titel"},
                "markdown": {"type": "string", "description": "Neuer Text als Markdown, ohne den Titel"},
                "append": {"type": "string", "description": "Markdown, das ans Ende kommt"},
                "keys": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": MAX_ITEMS_PER_CALL,
                    "description": "Tickets, die zusätzlich verknüpft werden",
                },
                "remove_keys": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": MAX_ITEMS_PER_CALL,
                    "description": "Tickets, deren Verknüpfung wegfällt",
                },
            },
            "required": ["page_id"],
        },
        "annotations": {**_WRITES, "idempotentHint": False},
    },
    {
        "name": "docs_image_add",
        "title": "Bild in Doku-Seite einfügen",
        "description": (
            "Fügt ein Bild (PNG, JPEG oder WebP, höchstens 8 MB und 4096×4096 Pixel) in eine Doku-Seite ein, "
            "z. B. einen eigenen Screenshot: am Ende der Seite oder mit section am Ende eines Abschnitts. Ein "
            "Bild pro Aufruf. Liegt das Bild als Datei vor, data_base64 weglassen: dann kommt eine einmalige "
            "Upload-Adresse zurück (10 Minuten gültig), an die du die Datei selbst schickst, z. B. mit "
            "curl -T bild.png <Adresse>. Base64 nie von Hand abtippen. Danach ändert docs_update den Text "
            "der Seite nur noch mit append, also erst den Text fertig schreiben. Keine Zugangsdaten oder "
            "privaten Daten anderer im Bild zeigen."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "page_id": {"type": "integer", "description": "page_id aus docs_get"},
                "filename": {
                    "type": "string",
                    "description": "Dateiname mit Endung .png, .jpg, .jpeg oder .webp, z. B. „startseite.png“",
                },
                "alt": {
                    "type": "string",
                    "description": "Kurz, was das Bild zeigt (für Screenreader), höchstens 300 Zeichen",
                },
                "section": {
                    "type": "string",
                    "description": "Optional: Text der Überschrift, unter deren Text das Bild kommt",
                },
                "data_base64": {
                    "type": "string",
                    "description": "Optional: das Bild als Base64, nur wenn ein Werkzeug es erzeugt hat. "
                    "Ohne: Upload-Adresse für die Datei",
                },
            },
            "required": ["page_id", "filename"],
        },
        "annotations": {**_WRITES, "idempotentHint": False},
    },
    {
        "name": "docs_move",
        "title": "Doku-Seite verschieben",
        "description": (
            "Verschiebt eine Doku-Seite mit allen Unterseiten ans Ende eines anderen Platzes (genau eines von "
            "project, space_id für die oberste Ebene oder parent_page_id) oder mit direction um einen Platz "
            "unter ihren Nachbarn."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "page_id": {"type": "integer", "description": "page_id aus docs_get"},
                "project": {"type": "string", "description": "Projekt-Schlüssel wie „LUNORA“"},
                "space_id": {"type": "integer", "description": "space_id aus docs_get"},
                "parent_page_id": {"type": "integer", "description": "page_id der übergeordneten Seite"},
                "direction": {
                    "type": "string",
                    "enum": ["up", "down"],
                    "description": "Statt eines Platzes: up = eins nach oben, down = eins nach unten",
                },
            },
            "required": ["page_id"],
        },
        "annotations": {**_WRITES, "idempotentHint": False},
    },
    {
        "name": "docs_delete",
        "title": "Doku-Seite löschen",
        "description": (
            "Legt eine Doku-Seite in den Papierkorb, wo sie 30 Tage bleibt; docs_restore holt sie zurück. "
            "Unterseiten bleiben erhalten und rücken eine Ebene hoch."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"page_id": {"type": "integer", "description": "page_id aus docs_get"}},
            "required": ["page_id"],
        },
        "annotations": {**_WRITES, "destructiveHint": True, "idempotentHint": True},
    },
    {
        "name": "docs_restore",
        "title": "Doku-Seite wiederherstellen",
        "description": "Holt eine Doku-Seite aus dem Papierkorb an ihren alten Platz zurück.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "page_id": {"type": "integer", "description": "page_id einer Seite im Papierkorb (docs_get)"}
            },
            "required": ["page_id"],
        },
        "annotations": {**_WRITES, "idempotentHint": True},
    },
    {
        "name": "docs_space_save",
        "title": "Doku-Bereich speichern",
        "description": (
            "Ohne space_id: legt einen freien Doku-Bereich an, der zu keinem Projekt gehört (den eines "
            "Projekts legt docs_create an). Mit space_id: ändert Name, Beschreibung oder Farbe."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "space_id": {"type": "integer", "description": "space_id aus docs_get"},
                "name": {"type": "string", "description": "Name, höchstens 80 Zeichen"},
                "description": {"type": "string", "description": 'Höchstens 200 Zeichen; "" leert sie'},
                "color": _COLOR_ARGUMENT,
            },
        },
        "annotations": {**_WRITES, "idempotentHint": False},
    },
    {
        "name": "docs_space_delete",
        "title": "Doku-Bereich löschen",
        "description": (
            "Löscht einen Doku-Bereich endgültig. Die Texte seiner Seiten bleiben als Notizen erhalten, "
            "Seitenbaum und Ticket-Verknüpfungen gehen verloren. Nur auf ausdrücklichen Wunsch des Nutzers."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"space_id": {"type": "integer", "description": "space_id aus docs_get"}},
            "required": ["space_id"],
        },
        "annotations": {**_WRITES, "destructiveHint": True, "idempotentHint": True},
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
        "component": task.component_id or "",
        "parent": task.parent_id or "",
        "priority": task.priority or Task.PRIORITY_NONE,
        "story_points": "" if task.story_points is None else task.story_points,
        "labels": [str(pk) for pk in task.labels.values_list("pk", flat=True)],
        "recurrence_rule": task.recurrence_rule or Task.RECURRENCE_NONE,
        "recurrence_interval": task.recurrence_interval or 1,
        "recurrence_weekdays": [day for day in task.recurrence_weekdays.split(",") if day],
        "recurrence_until": task.recurrence_until.isoformat() if task.recurrence_until else "",
        "recurrence_count": task.recurrence_count or "",
        "assignee": task.assignee_id or "",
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
    if "story_points" in arguments:
        points = arguments["story_points"]
        if points is not None and (
            isinstance(points, bool) or not isinstance(points, int) or not 0 <= points <= Task.STORY_POINT_MAX
        ):
            raise ToolError(
                f"story_points muss eine ganze Zahl von 0 bis {Task.STORY_POINT_MAX} oder null sein."
            )
        data["story_points"] = "" if points is None else points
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
    if "component" in arguments:
        data["component"] = _component_argument(user, arguments["component"], data.get("task_list"))
    elif ("project" in arguments or "list_id" in arguments) and data.get("component"):
        # A ticket moved to another project leaves its old project's component behind.
        if not ProjectComponent.objects.filter(
            pk=data["component"], project_id=data.get("task_list") or 0
        ).exists():
            data["component"] = ""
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


def _component_argument(user, name, project_id):
    """The pk of the named component in the ticket's project, or "" for none; ToolError otherwise."""
    if not isinstance(name, str):
        raise ToolError("component muss der Name einer Komponente sein.")
    if not name.strip():
        return ""
    components = list(ProjectComponent.objects.filter(project__owner=user, project_id=project_id or 0))
    for component in components:
        if component.name.casefold() == name.strip().casefold():
            return component.pk
    known = ", ".join(component.name for component in components) or "keine"
    raise ToolError(f"Eine Komponente {name} gibt es im Projekt nicht. Komponenten: {known}.")


def _save_task_form(user, data, instance=None, *, initial_stage=None):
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
            if initial_stage in (Task.STATUS_OPEN, *Task.WORKING_STAGES):
                task.stage = initial_stage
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
        materialize_task_assignment_notifications([task])
        materialize_task_share_notifications(form.save_shares(task))
        if task.description or before is not None:
            sync_task_mention_notifications(task, user, task.description)
    return task


def _task_summary(user, task):
    text = f"{task.key} „{task.title}“" if task.key else f"„{task.title}“ (task_id {task.pk})"
    if task.due_at:
        text += f", fällig {format_user_datetime(task.due_at, user)}"
    if task.kind != Task.KIND_TASK:
        text += f", {task.get_kind_display()}"
    text += f", in „{task.task_list.name}“" if task.task_list_id else ", im Eingang"
    if task.sprint_id:
        text += f", Sprint „{task.sprint.name}“"
    labels = [f"#{label.name}" for label in task.labels.all()]
    if labels:
        text += ", " + " ".join(labels)
    if task.recurrence_rule != Task.RECURRENCE_NONE:
        text += f", wiederholt sich {task.get_recurrence_rule_display().lower()}"
    return text


def _task_add(user, arguments):
    if not isinstance(arguments.get("title"), str) or not arguments["title"].strip():
        raise ToolError("title muss beschreiben, was zu tun ist.")
    stage = arguments.get("stage")
    if stage is not None and stage not in (Task.STATUS_OPEN, *Task.WORKING_STAGES):
        raise ToolError("stage muss open, in_progress, in_review oder in_test sein.")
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
        task = _save_task_form(user, _apply_task_arguments(user, arguments, data), initial_stage=stage)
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


def _resolve_sprint(
    user,
    value,
    *,
    own_only=True,
    states=None,
    allow_active_alias=True,
    allow_backlog=False,
    field_name="sprint",
):
    """Find a sprint by `"active"`, id or name; returns None when `allow_backlog` and value is backlog/""."""
    if isinstance(value, bool):
        raise ToolError(f"{field_name} muss ein Sprint-Name, eine sprint_id oder „active“ sein.")
    if isinstance(value, int):
        raw = str(value)
        is_int = True
    elif isinstance(value, str):
        raw = value.strip()
        is_int = False
    else:
        raise ToolError(f"{field_name} muss ein Sprint-Name, eine sprint_id oder „active“ sein.")

    lowered = raw.casefold()
    if allow_backlog and lowered in ("", "backlog", "none"):
        return None
    if not raw:
        raise ToolError(f"{field_name} darf nicht leer sein; sprints_get nennt die Sprints.")

    base = Sprint.objects.filter(owner=user) if own_only else visible_sprints(user)
    if allow_active_alias and not is_int and lowered == "active":
        active = list(base.filter(state=Sprint.STATE_ACTIVE).order_by("-started_at", "id"))
        if not active:
            raise ToolError("Es gibt gerade keinen aktiven Sprint.")
        if len(active) > 1:
            names = ", ".join(f"„{s.name}“ (sprint_id {s.pk})" for s in active)
            raise ToolError(f"Es sind mehrere Sprints aktiv ({names}); nenne Name oder sprint_id.")
        return active[0]

    qs = base.filter(state__in=states) if states is not None else base
    sprint = None
    if raw.isdigit():
        sprint = qs.filter(pk=int(raw)).first()
    if sprint is None and not is_int:
        sprint = qs.filter(name__iexact=raw).first()
    if sprint is None:
        scope = "eigener " if own_only else ""
        raise ToolError(f"Kein passender {scope}Sprint „{raw}“ gefunden; sprints_get nennt die Sprints.")
    return sprint


def _apply_ticket_extras(user, task, arguments):
    """Release, sprint and the assistant flag, which the edit form leaves out; ToolError on bad input."""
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
    if "sprint" in arguments:
        if task.parent_id or task.number is None or task.kind == Task.KIND_EPIC:
            raise ToolError(
                "In einen Sprint können nur Haupt-Tickets in einem Projekt (keine Epics oder Unteraufgaben)."
            )
        sprint = _resolve_sprint(
            user,
            arguments["sprint"],
            own_only=True,
            states=(Sprint.STATE_PLANNED, Sprint.STATE_ACTIVE),
            allow_active_alias=True,
            allow_backlog=True,
        )
        set_ticket_sprint(user, task.pk, sprint.pk if sprint else "", via_assistant=True)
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
    resolution = arguments.get("resolution") or ""
    if resolution and (status != Task.STATUS_DONE or resolution not in dict(Task.RESOLUTION_CHOICES)):
        raise ToolError(
            "resolution geht nur mit status done: done, duplicate, wont_do oder cannot_reproduce."
        )
    started = timezone.now()
    if resolution:
        task = set_task_resolution(user, task_id, resolution, via_assistant=True)
    else:
        task = set_task_status(user, task_id, status, via_assistant=True)
    name = f"{task.key} „{task.title}“" if task.key else f"„{task.title}“"
    text = f"{name} ist jetzt {dict(Task.STATUS_CHOICES)[status]}."
    if task.is_undone_resolution:
        text = f"{name} ist jetzt erledigt ({task.resolution_label})."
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
    include_history = arguments.get("include_history", False)
    if not isinstance(include_history, bool):
        raise ToolError("include_history muss true oder false sein.")
    context = ticket_context(user, task)
    lines = [
        f"{task.key} ({task.kind_label}, task_id {task.pk}): {task.title}",
        f"Status: {context['status_name']}" + (f" ({task.resolution_label})" if task.resolution else ""),
        f"Projekt: {task.task_list.name} ({task.task_list.key})",
    ]
    if task.sprint_id:
        lines.append(
            f"Sprint: {task.sprint.name} ({task.sprint.get_state_display()}, sprint_id {task.sprint_id})"
        )
    elif task.parent_id is None and task.kind != Task.KIND_EPIC:
        lines.append("Sprint: Backlog")
    if task.archived_at:
        lines.append(f"Archiviert: {format_user_datetime(task.archived_at, user)}")
    if task.release_id:
        lines.append(f"Release: {task.release.name}")
    if task.epic_id:
        lines.append(f"Epic: {task.epic.key} {task.epic.title}")
    if task.component_id:
        lines.append(f"Komponente: {task.component.name}")
    if task.parent_id:
        lines.append(f"Unteraufgabe von: {task.parent.key} {task.parent.title}")
    lines.append(f"Priorität: {task.get_priority_display()}")
    if task.story_points is not None:
        lines.append(f"Story Points: {task.story_points}")
    if task.start_date:
        lines.append(f"Start: {format_user_date(task.start_date, user)}")
    lines.append(f"Fällig: {context['due_label']}")
    labels = [f"#{label.name}" for label in task.labels.all()]
    if labels:
        lines.append("Labels: " + ", ".join(labels))
    lines.append(f"Bearbeiter: {context['assignee_name'] or context['owner_name']}")
    shares = [_owner_name(share.user) for share in task.shares.select_related("user__profile").order_by("pk")]
    if shares:
        lines.append("Geteilt mit: " + ", ".join(shares))
    total_seconds = task_totals(user, [task.pk]).get(task.pk, 0)
    running = running_entry(user)
    is_running = running is not None and running.task_id == task.pk
    if total_seconds or is_running:
        time_line = f"Erfasste Zeit: {format_duration(total_seconds)}"
        if is_running:
            time_line += " (Timer läuft)"
        lines.append(time_line)
    lines += [
        "",
        "Beschreibung:",
        task.description or "(keine)",
    ]
    for heading, rows in (("Tickets im Epic", context["epic_items"]), ("Unteraufgaben", context["subtasks"])):
        if rows:
            lines += ["", f"{heading}:"]
            lines += [f"- {row['key']} [{row['status_name']}] {row['title']}" for row in rows]
    links = ticket_links(task)
    if links:
        lines += ["", "Verknüpfungen:"]
        lines += [
            f"- {item['label']} {item['other'].key} [{item['status_name']}] {item['other'].title}"
            for item in links
        ]
    if _refusal_reason(user, "docs_get") is None:
        pages = [item for item in docs.ticket_pages(user, task) if item["is_own"]]
        if pages:
            lines += ["", "Doku (docs_get liest eine Seite):"]
            lines += [f"- [page_id {item['page'].pk}] {item['title']} ({item['meta']})" for item in pages]
    dev_items = list(task.dev_items.filter(dismissed=False))
    if dev_items:
        lines += ["", "Entwicklung (GitHub):"]
        for item in dev_items:
            state = f" [{item.get_state_display()}]" if item.state else ""
            name = (
                f"#{item.ref} {item.title}"
                if item.kind == "pull"
                else item.ref[:7]
                if item.kind == "commit"
                else item.ref
            )
            extra = f" {item.title}" if item.kind == "commit" else ""
            lines.append(f"- {item.get_kind_display()} {name}{extra}{state}: {item.url}")
    attachments = list(task.attachments.all())
    if attachments:
        lines += ["", "Anhänge (Bilder zeigt ticket_attachment_get):"]
        lines += [
            f"- [attachment_id {item.file_id}] {item.original_name} "
            f"({attachment_content_type(item)}, {filesizeformat(item.size)}"
            + (f", unter comment_id {item.comment_id}" if item.comment_id else "")
            + (", über KI-Assistent" if item.via_assistant else "")
            + ")"
            for item in attachments
        ]
    if context["comments"]:
        lines += ["", "Kommentare:"]
        for c in context["comments"]:
            via = ", über KI-Assistent" if c.get("via_assistant") else ""
            lines.append(f"- [comment_id {c['id']}] {c['author_name']} ({c['time_label']}{via}): {c['body']}")
    if include_history:
        events = list(task.events.select_related("actor__profile")[:30])
        if events:
            lines += ["", "Verlauf (neueste zuerst):"]
            for event in events:
                action, old, new = _ticket_event_line(event)
                who = (
                    _owner_name(event.actor) if event.actor else ("GitHub" if event.via_github else "System")
                )
                if event.via_assistant:
                    who += " (KI)"
                when = format_user_datetime(event.created_at, user)
                change = f": {old} → {new}" if old or new else ""
                lines.append(f"- {when} · {who} {action}{change}")
    return "\n".join(lines)


def _ticket_attachment_delete(user, arguments):
    attachment = find_visible_attachment(user, arguments.get("attachment_id"))
    if attachment is None:
        raise ToolError(
            "Diesen Anhang gibt es nicht oder du siehst ihn nicht. Die attachment_id nennt ticket_get."
        )
    name, key = attachment.original_name, attachment.task.key
    if not delete_ticket_attachment(user, attachment.file_id, via_assistant=True):
        raise ToolError(
            f"„{name}“ darfst du nicht löschen: nur eigene Anhänge oder Anhänge an eigenen Tickets."
        )
    return f"„{name}“ von {key} gelöscht."


def _ticket_attachment_get(user, arguments):
    attachment = find_visible_attachment(user, arguments.get("attachment_id"))
    if attachment is None:
        raise ToolError(
            "Diesen Anhang gibt es nicht oder du siehst ihn nicht. Die attachment_id nennt ticket_get."
        )
    name = attachment.original_name
    if attachment.kind != TicketAttachment.KIND_IMAGE:
        raise ToolError(f"„{name}“ ist kein Bild. Hier lassen sich nur Bilder ansehen.")
    try:
        data, mime_type = assistant_image(attachment)
    except ValidationError as error:
        raise ToolError(f"„{name}“: {' '.join(error.messages)}") from error
    return [
        {"type": "text", "text": f"{attachment.task.key}: {name}"},
        {"type": "image", "data": base64.b64encode(data).decode("ascii"), "mimeType": mime_type},
    ]


# The MCP request being answered; set by call_tool for handlers that hand out addresses.
_request = contextvars.ContextVar("assistant_request", default=None)
UPLOAD_SECONDS = 10 * 60


def _upload_cache_key(token):
    return f"assistant-upload:{token}"


def _picture_argument(arguments):
    """The checked filename and the decoded data_base64 (None without: the file comes by upload)."""
    filename = arguments.get("filename")
    data = arguments.get("data_base64")
    if not isinstance(filename, str) or not filename.strip():
        raise ToolError("Gib filename mit Endung an, z. B. „startseite.png“.")
    filename = Path(filename.strip().replace("\\", "/")).name[:200]
    if Path(filename).suffix.lower() not in IMAGE_EXTENSIONS:
        raise ToolError("Hier gehen nur Bilder: filename muss auf .png, .jpg, .jpeg oder .webp enden.")
    if data is None or (isinstance(data, str) and not data.strip()):
        return filename, None
    if not isinstance(data, str):
        raise ToolError("data_base64 muss Text sein.")
    data = data.strip()
    if data.startswith("data:"):
        data = data.partition(",")[2]
    # Checked before decoding: base64 is a third larger than the picture.
    if len(data) * 3 // 4 > NOTE_IMAGE_MAX_BYTES + 3:
        raise ToolError(f"Das Bild darf höchstens {filesizeformat(NOTE_IMAGE_MAX_BYTES)} groß sein.")
    try:
        return filename, base64.b64decode(data, validate=True)
    except (ValueError, TypeError) as error:
        raise ToolError(
            "data_base64 ist kein gültiges Base64. Lass data_base64 weg und lade die Datei über die "
            "Upload-Adresse hoch, die dann zurückkommt."
        ) from error


def _picture_upload(content, filename):
    return SimpleUploadedFile(filename, content, content_type=IMAGE_TYPES[Path(filename).suffix.lower()])


def _ticket_attachment_add(user, arguments):
    task = _ticket_argument(user, arguments, "key")
    filename, content = _picture_argument(arguments)
    comment_text = arguments.get("comment")
    if comment_text is not None and not isinstance(comment_text, str):
        raise ToolError("comment muss Text sein.")
    if content is not None:
        return attach_picture(user, task, filename, content, comment_text)
    if comment_text is not None and len(comment_text) > 2000:
        raise ToolError("Der Kommentar darf höchstens 2000 Zeichen lang sein.")
    return _upload_address(
        user,
        f"„{filename}“ an {task.key}",
        {"tool": "ticket_attachment_add", "key": task.key, "filename": filename, "comment": comment_text},
    )


def _upload_address(user, label, pending):
    request = _request.get()
    if request is None:
        raise ToolError("Upload-Adressen gibt es nur über den MCP-Endpunkt.")
    token = secrets.token_urlsafe(32)
    cache.set(_upload_cache_key(token), {"user": user.pk, **pending}, UPLOAD_SECONDS)
    url = request.build_absolute_uri(reverse("assistant_upload", args=[token]))
    return (
        f"Upload-Adresse für {label} (einmal nutzbar, {UPLOAD_SECONDS // 60} Minuten "
        f"gültig, höchstens {filesizeformat(NOTE_IMAGE_MAX_BYTES)}):\n{url}\n\n"
        f"Datei als Rohdaten per PUT oder POST schicken, ohne Anmeldung, z. B.:\n"
        f'curl -sS -T "{pending["filename"]}" "{url}"\n'
        "Die Antwort bestätigt das Bild oder nennt den Fehler."
    )


def take_upload(token):
    """The pending upload for `token`, or None; each address works once."""
    key = _upload_cache_key(token)
    pending = cache.get(key)
    if pending is None or not cache.delete(key):
        return None
    return pending


def store_upload(user, pending, content):
    """Store the file sent to an upload address; the caller checked the permission again."""
    if pending["tool"] == "docs_image_add":
        page = _own_doc_page(user, pending)
        return _add_doc_picture(user, page, pending["filename"], content, pending["alt"], pending["section"])
    task = _ticket_argument(user, pending, "key")
    return attach_picture(user, task, pending["filename"], content, pending["comment"])


def attach_picture(user, task, filename, content, comment_text):
    """Store one picture (and an optional comment above it) like the upload form; the answer text."""
    upload = _picture_upload(content, filename)
    with transaction.atomic():
        comment = None
        if comment_text is not None and comment_text.strip():
            try:
                comment = add_task_comment(user, task.pk, comment_text, via_assistant=True)
            except ValidationError as error:
                raise ToolError(" ".join(error.messages)) from error
            if comment is None:
                raise ToolError("Dieses Ticket kann nicht kommentiert werden.")
        error = add_ticket_attachments(user, task.pk, [upload], via_assistant=True, comment=comment)
        if error:
            # Raised inside the transaction, so a comment written just before goes too.
            raise ToolError(error)
    attachment = task.attachments.filter(uploaded_by=user).latest("pk")
    answer = f"„{attachment.original_name}“ an {task.key} angehängt (attachment_id {attachment.file_id})"
    if comment is not None:
        mentioned_ids = sync_task_mention_notifications(comment.task, user, comment.body, comment=comment)
        materialize_task_comment_notification(comment, exclude_user_ids=mentioned_ids)
        answer += f", unter dem neuen Kommentar (comment_id {comment.pk})"
    return answer + "."


def _tickets_list(user, arguments):
    status = arguments.get("status") or "open"
    if status not in TICKET_STATUS_FILTERS:
        raise ToolError("status muss " + ", ".join(TICKET_STATUS_FILTERS) + " sein.")
    archived = arguments.get("archived") or "exclude"
    if archived not in TICKET_ARCHIVED_FILTERS:
        raise ToolError("archived muss exclude, only oder all sein.")
    tickets = (
        visible_tasks(user)
        .filter(number__isnull=False, parent__isnull=True)
        .select_related(
            "task_list",
            "epic__task_list",
            "component",
            "release",
            "sprint",
            "user__profile",
            "assignee__profile",
        )
        .prefetch_related("labels")
    )
    if archived == "exclude":
        tickets = tickets.filter(archived_at__isnull=True)
    elif archived == "only":
        tickets = tickets.filter(archived_at__isnull=False)
    project = (arguments.get("project") or "").strip()
    if project:
        tickets = tickets.filter(task_list__key=project.upper())
    resolution = arguments.get("resolution")
    if resolution is not None:
        if resolution not in dict(Task.RESOLUTION_CHOICES):
            raise ToolError("resolution muss done, duplicate, wont_do oder cannot_reproduce sein.")
        status = "all"
        tickets = tickets.filter(
            is_done=True,
            resolution__in=("", Task.RESOLUTION_DONE)
            if resolution == Task.RESOLUTION_DONE
            else (resolution,),
        )
    if status == "open":
        tickets = tickets.filter(is_done=False)
    elif status == "todo":
        tickets = tickets.filter(stage=Task.STATUS_OPEN)
    elif status != "all":
        tickets = tickets.filter(stage=status)
    assigned = arguments.get("assigned") or "any"
    if assigned == "me":
        tickets = tickets.filter(mine_filter(user))
    elif assigned != "any":
        raise ToolError("assigned muss any, me oder claude sein.")
    if "sprint" in arguments and arguments["sprint"] is not None:
        raw_sprint = arguments["sprint"]
        if isinstance(raw_sprint, bool) or not isinstance(raw_sprint, (str, int)):
            raise ToolError("sprint muss active, backlog, ein Sprint-Name oder eine sprint_id sein.")
        cleaned = str(raw_sprint).strip()
        lowered = cleaned.casefold()
        if lowered in ("", "backlog", "none"):
            tickets = tickets.filter(sprint__isnull=True).exclude(kind=Task.KIND_EPIC)
        elif lowered == "active":
            active = list(visible_sprints(user, states=[Sprint.STATE_ACTIVE]))
            if not active:
                return "\n".join([_today_line(user), "Kein aktiver Sprint vorhanden."])
            tickets = tickets.filter(sprint__in=active).exclude(kind=Task.KIND_EPIC)
        else:
            sprint_obj = _resolve_sprint(user, raw_sprint, own_only=False, allow_active_alias=False)
            tickets = tickets.filter(sprint=sprint_obj).exclude(kind=Task.KIND_EPIC)
    kind = arguments.get("kind")
    if kind is not None:
        if kind not in dict(Task.KIND_CHOICES):
            raise ToolError("kind muss task, story, bug oder epic sein.")
        tickets = tickets.filter(kind=kind)
    priority = arguments.get("priority")
    if priority is not None:
        if priority not in dict(Task.PRIORITY_CHOICES):
            raise ToolError("priority muss none, low, medium oder high sein.")
        tickets = tickets.filter(priority=priority)
    label_name = (arguments.get("label") or "").strip().lstrip("#")
    if label_name:
        tickets = tickets.filter(labels__name__iexact=label_name).distinct()
    release_name = (arguments.get("release") or "").strip()
    if release_name:
        tickets = tickets.filter(release__name__iexact=release_name)
    if arguments.get("epic"):
        epic = _ticket_argument(user, arguments, "epic")
        tickets = tickets.filter(epic=epic)
    component = arguments.get("component")
    if component is not None:
        if not isinstance(component, str) or not component.strip():
            raise ToolError('component muss der Name einer Komponente oder "none" sein.')
        if component.strip().casefold() == "none":
            tickets = tickets.filter(component__isnull=True)
        else:
            tickets = tickets.filter(component__name__iexact=component.strip())
    if arguments.get("assignee") is not None:
        person = _person_argument(user, arguments["assignee"], "assignee")
        tickets = tickets.filter(Q(assignee=person) | Q(user=person, assignee__isnull=True))
    query = (arguments.get("query") or "").strip()
    if query:
        tickets = tickets.filter(Q(title__icontains=query) | Q(description__icontains=query))
    rows = list(tickets.order_by("task_list__key", "number")[: MAX_TICKETS_LISTED + 1])
    shown = rows[:MAX_TICKETS_LISTED]
    blocked = open_blockers([task.pk for task in shown])
    lines = [_today_line(user)]
    if not shown:
        lines.append("Keine Tickets gefunden.")
    statuses = dict(Task.STATUS_CHOICES)
    for task in shown:
        details = [statuses[task.status], task.kind_label]
        if task.is_undone_resolution:
            details[0] = f"{details[0]}: {task.resolution_label}"
        if task.priority and task.priority != Task.PRIORITY_NONE:
            details.append(f"Priorität {task.get_priority_display().lower()}")
        if task.story_points is not None:
            details.append(f"{task.story_points} SP")
        if task.assignee_id:
            details.append(f"Bearbeiter {_owner_name(task.assignee)}")
        if task.due_at:
            details.append(f"fällig {format_user_datetime(task.due_at, user)}")
        if task.epic_id:
            details.append(f"Epic {task.epic.key}")
        if task.component_id:
            details.append(f"Komponente {task.component.name}")
        if task.release_id:
            details.append(f"Release {task.release.name}")
        if task.sprint_id:
            details.append(f"Sprint {task.sprint.name}")
        if task.archived_at:
            details.append("archiviert")
        if task.pk in blocked:
            details.append("blockiert")
        details += [f"#{label.name}" for label in task.labels.all()]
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
    mentioned_ids = sync_task_mention_notifications(comment.task, user, comment.body, comment=comment)
    materialize_task_comment_notification(comment, exclude_user_ids=mentioned_ids)
    return f"Kommentar unter {task.key} geschrieben (comment_id {comment.pk})."


def _ticket_comment_edit(user, arguments):
    comment_id = _id_argument(arguments, "comment_id", "ticket_get", required=True)
    delete = arguments.get("delete", False)
    if not isinstance(delete, bool):
        raise ToolError("delete muss true oder false sein.")
    if delete:
        task_id = delete_task_comment(user, comment_id)
        if task_id is None:
            raise ToolError("Diesen Kommentar gibt es nicht oder er gehört nicht dir.")
        return f"Kommentar {comment_id} gelöscht."
    text = arguments.get("text")
    if not isinstance(text, str):
        raise ToolError("Gib text zum Bearbeiten oder delete=true zum Löschen an.")
    try:
        comment = edit_task_comment(user, comment_id, text)
    except ValidationError as error:
        raise ToolError(" ".join(error.messages)) from error
    if comment is None:
        raise ToolError("Diesen Kommentar gibt es nicht oder er gehört nicht dir.")
    sync_task_mention_notifications(comment.task, user, comment.body, comment=comment)
    return f"Kommentar {comment.pk} geändert."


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
    repository = arguments.get("repository") or ""
    if not all(isinstance(value, str) for value in (name, key, repository)):
        raise ToolError("name, key und repository müssen Text sein.")
    try:
        project = create_task_list(
            user, name=name, repository=repository, color=_color_argument(arguments), key=key
        )
    except ValidationError as error:
        raise ToolError(" ".join(error.messages)) from error
    return (
        f"Projekt {project.key} „{project.name}“ angelegt; seine Tickets heißen {project.key}-1, "
        f"{project.key}-2 … Den GitHub-Webhook richtet der Nutzer in der Projektübersicht unter „GitHub“ ein."
    )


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


def _person_argument(user, value, name):
    """The user themselves ("me", own name, e-mail or username) or another active user."""
    wanted = value.strip().casefold() if isinstance(value, str) else ""
    own = {
        "me",
        "ich",
        display_name(user).casefold(),
        (user.email or "").casefold(),
        user.get_username().casefold(),
    }
    if wanted and wanted in own:
        return user
    return _user_argument(user, value, name)


def _component_named(project, arguments, key="name"):
    name = arguments.get(key)
    component = (
        project.components.filter(name__iexact=name.strip()).first() if isinstance(name, str) else None
    )
    if component is None:
        known = ", ".join(project.components.values_list("name", flat=True)) or "keine"
        raise ToolError(f"Im Projekt {project.key} gibt es keine Komponente „{name}“. Komponenten: {known}.")
    return component


def _component_save(user, arguments):
    project = _own_project(user, arguments)
    name = arguments.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ToolError("name muss den Namen der Komponente nennen.")
    component = project.components.filter(name__iexact=name.strip()).first()
    new_name = arguments.get("rename_to") or name
    if not isinstance(new_name, str):
        raise ToolError("rename_to muss Text sein.")
    if "default_assignee" in arguments:
        value = arguments["default_assignee"]
        if not isinstance(value, str):
            raise ToolError("default_assignee muss ein Name sein.")
        assignee_id = _person_argument(user, value, "default_assignee").pk if value.strip() else None
    else:
        assignee_id = component.default_assignee_id if component else None
    try:
        component = save_component(
            user,
            project.pk,
            name=new_name,
            default_assignee_id=assignee_id,
            component_id=component.pk if component else None,
        )
    except ValidationError as error:
        raise ToolError(" ".join(error.messages)) from error
    lead = (
        f"Standard-Bearbeiter {_owner_name(component.default_assignee)}"
        if component.default_assignee_id
        else "ohne Standard-Bearbeiter"
    )
    return f"Komponente „{component.name}“ in {project.key} gespeichert, {lead}."


def _component_delete(user, arguments):
    project = _own_project(user, arguments)
    component = _component_named(project, arguments)
    count = component.tickets.count()
    delete_component(user, component.pk)
    return f"Komponente „{component.name}“ gelöscht; {count} Tickets sind jetzt ohne Komponente."


def _report_line(card, suffix=""):
    task = card["task"]
    details = [task.kind_label]
    if task.story_points is not None:
        details.append(f"{task.story_points} SP")
    if card.get("resolution"):
        details.append(card["resolution"])
    if task.assignee_id:
        details.append(f"Bearbeiter {_owner_name(task.assignee)}")
    return f"- {card['key']}: {task.title} ({', '.join(details)}){suffix}"


def _sprint_report_get(user, arguments):
    sprint = _resolve_sprint(user, arguments.get("sprint"), own_only=False)
    report = sprint_report(user, sprint)
    today = localtime_for_user(profile_or_user=user).date()
    lines = [_today_line(user), f"Sprint {_format_sprint_header(sprint, user, today)}"]
    if sprint.goal:
        lines.append(f"Ziel: {sprint.goal}")
    if report["completed_label"]:
        lines.append(f"Abgeschlossen am {report['completed_label']}.")
    lines.append(
        f"Zugesagt {report['committed']}, erledigt {len(report['done'])} ({report['percent']} %), "
        f"nicht erledigt {report['not_done']}."
    )
    if report["points_total"] is not None:
        lines.append(f"Story Points: {report['points_done']} von {report['points_total']} erledigt.")
    for title, cards in (("Erledigt", report["done"]), ("Noch offen im Sprint", report["still_open"])):
        if cards:
            lines += ["", f"{title}:"] + [_report_line(card) for card in cards]
    if report["moved"]:
        lines += ["", "Beim Abschluss verschoben:"] + [
            _report_line(card, f" → {card['moved_to']}") for card in report["moved"]
        ]
    if report["velocity"]:
        lines += [
            "",
            "Velocity (erledigte Tickets der letzten abgeschlossenen Sprints): "
            + ", ".join(f"{row['sprint'].name} {row['done']}" for row in report["velocity"])
            + f"; Schnitt {report['velocity_average']}.",
        ]
    return "\n".join(lines)


def _release_notes_get(user, arguments):
    key = arguments.get("project")
    project = find_project(user, key.strip()) if isinstance(key, str) and key.strip() else None
    if project is None:
        raise ToolError(f"Ein Projekt „{key}“ gibt es nicht oder du siehst es nicht.")
    release = _release_named(project, arguments)
    item = next(entry for entry in project_releases(user, project) if entry["release"].pk == release.pk)
    return release_notes_markdown(item)


def _ticket_duplicate(user, arguments):
    task = _ticket_argument(user, arguments, "key")
    include = arguments.get("include_subtasks", True)
    if not isinstance(include, bool):
        raise ToolError("include_subtasks muss true oder false sein.")
    if task.user_id != user.pk:
        raise ToolError("Kopieren lassen sich nur eigene Tickets.")
    clone = duplicate_ticket(user, task.pk, include_subtasks=include)
    if clone is None:
        raise ToolError("Das Ticket ließ sich nicht kopieren.")
    subtasks = clone.subtasks.count()
    extra = f" mit {subtasks} Unteraufgaben" if subtasks else ""
    return f"Kopie {clone.key} „{clone.title}“{extra} angelegt."


def _ticket_star(user, arguments):
    starred = arguments.get("starred", True)
    if not isinstance(starred, bool):
        raise ToolError("starred muss true oder false sein.")
    if arguments.get("key"):
        task = _ticket_argument(user, arguments, "key")
        target, label = {"task_id": task.pk}, f"Ticket {task.key}"
        is_starred = TicketStar.objects.filter(user=user, task=task).exists()
    elif arguments.get("project"):
        project = find_project(user, str(arguments["project"]).strip())
        if project is None:
            raise ToolError(f"Ein Projekt „{arguments['project']}“ gibt es nicht oder du siehst es nicht.")
        target, label = {"project_id": project.pk}, f"Projekt {project.key}"
        is_starred = TicketStar.objects.filter(user=user, project=project).exists()
    else:
        raise ToolError("Nenne key (Ticket) oder project.")
    if is_starred != starred:
        toggle_ticket_star(user, **target)
    return f"{label} ist {'mit Stern markiert' if starred else 'ohne Stern'}."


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
        release_date = _clearable_date_argument(arguments, "date")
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


def _clearable_date_argument(arguments, key):
    value = arguments.get(key)
    if value in (None, ""):
        return None
    return _date_argument(arguments, key)


def _format_sprint_header(sprint, user, today):
    meta = _sprint_meta(sprint, user, today)
    parts = [meta["state_label"], f"sprint_id {sprint.pk}"]
    if meta["date_label"]:
        parts.append(meta["date_label"])
    if meta["days_left"]:
        parts.append(meta["days_left"])
    return f"„{sprint.name}“ ({', '.join(parts)})"


def _board_card_line(user, card):
    task = card["task"]
    details = [task.kind_label]
    if task.priority and task.priority != Task.PRIORITY_NONE:
        details.append(f"Priorität {task.get_priority_display().lower()}")
    if task.assignee_id:
        details.append(f"Bearbeiter {_owner_name(task.assignee)}")
    if task.due_at:
        due = f"fällig {format_user_datetime(task.due_at, user)}"
        if card.get("is_overdue"):
            due += " (überfällig)"
        details.append(due)
    if task.epic_id:
        details.append(f"Epic {task.epic.key}")
    if card.get("blocked"):
        details.append("blockiert")
    details += [f"#{label.name}" for label in card["labels"]]
    return f"- {task.key}: {task.title} ({', '.join(details)})"


def _ticket_board_get(user, arguments):
    projects = list(visible_projects(user))
    project_key = (arguments.get("project") or "").strip()
    if project_key:
        project = find_project(user, project_key)
        if project is None:
            raise ToolError(f"Ein Projekt „{project_key}“ gibt es nicht oder du siehst es nicht.")
        projects = [project]

    params = QueryDict(mutable=True)
    if project_key:
        params.setlist("project", [projects[0].key])
    if arguments.get("sprint") not in (None, ""):
        sprint = _resolve_sprint(
            user, arguments["sprint"], own_only=False, states=(Sprint.STATE_ACTIVE,), allow_active_alias=True
        )
        params["sprint"] = str(sprint.pk)

    board = ticket_board(user, projects, params)
    today = localtime_for_user(profile_or_user=user).date()
    lines = [_today_line(user)]
    scope_label = f"Projekt {projects[0].key}" if project_key else "alle Projekte"
    active = board["active_sprint"]
    if active is None:
        lines.append(f"Board ({scope_label}): Kein aktiver Sprint.")
    else:
        lines.append(f"Board ({scope_label}) – Aktiver Sprint: {_format_sprint_header(active, user, today)}")
        if active.goal:
            lines.append(f"Ziel: {active.goal}")
        lines.append(
            f"Fortschritt: {board['done_count']} von {board['sprint_total']} erledigt "
            f"({board['sprint_percent']} %), {board['open_count']} offen"
            + (f", {board['overdue_count']} überfällig" if board["overdue_count"] else "")
            + "."
        )
        for column in board["columns"]:
            cards = column["cards"]
            lines.append("")
            lines.append(f"{column['name']} ({len(cards)}):")
            if not cards:
                lines.append("(keine)")
            else:
                lines += [_board_card_line(user, card) for card in cards[:MAX_TICKETS_LISTED]]
                if len(cards) > MAX_TICKETS_LISTED:
                    lines.append(f"(… {len(cards) - MAX_TICKETS_LISTED} weitere)")

    lines.append("")
    backlog_count = board["backlog_total"]
    lines.append(
        f"Backlog: {backlog_count} offene{'s' if backlog_count == 1 else ''} Ticket"
        f'{"" if backlog_count == 1 else "s"} (abrufbar mit tickets_list sprint="backlog").'
    )
    if board["archived_count"]:
        lines.append(
            f"Archiv: {board['archived_count']} archivierte{'s' if board['archived_count'] == 1 else ''} "
            f"Ticket{'' if board['archived_count'] == 1 else 's'}."
        )
    if board["sprint_tabs"]:
        other_active = [
            _format_sprint_header(tab["sprint"], user, today) for tab in board["sprint_tabs"] if not tab["on"]
        ]
        if other_active:
            lines.append("Weitere aktive Sprints: " + "; ".join(other_active))
    if board["planned_sprints"]:
        planned = [
            f"{_format_sprint_header(item['sprint'], user, today)} – {item['count']} Tickets"
            for item in board["planned_sprints"]
        ]
        lines.append("Geplante Sprints: " + "; ".join(planned))
    return "\n".join(lines)


def _sprints_get(user, arguments):
    state = arguments.get("state") or "open"
    valid_states = {
        "open": [Sprint.STATE_ACTIVE, Sprint.STATE_PLANNED],
        "active": [Sprint.STATE_ACTIVE],
        "planned": [Sprint.STATE_PLANNED],
        "completed": [Sprint.STATE_COMPLETED],
        "all": [Sprint.STATE_ACTIVE, Sprint.STATE_PLANNED, Sprint.STATE_COMPLETED],
    }
    if state not in valid_states:
        raise ToolError("state muss open, active, planned, completed oder all sein.")
    include_tickets = arguments.get("include_tickets", False)
    if not isinstance(include_tickets, bool):
        raise ToolError("include_tickets muss true oder false sein.")
    project_key = (arguments.get("project") or "").strip().upper()
    if project_key and find_project(user, project_key) is None:
        raise ToolError(f"Ein Projekt „{project_key}“ gibt es nicht oder du siehst es nicht.")

    state_rank = {Sprint.STATE_ACTIVE: 0, Sprint.STATE_PLANNED: 1, Sprint.STATE_COMPLETED: 2}
    sprints = sorted(
        visible_sprints(user, states=valid_states[state]),
        key=lambda s: (state_rank[s.state], -(s.completed_at.timestamp() if s.completed_at else 0), s.pk),
    )
    today = localtime_for_user(profile_or_user=user).date()
    lines = [_today_line(user)]
    ticket_qs = (
        visible_tasks(user)
        .filter(number__isnull=False, parent__isnull=True, archived_at__isnull=True)
        .exclude(kind=Task.KIND_EPIC)
    )
    if project_key:
        ticket_qs = ticket_qs.filter(task_list__key=project_key)

    counts = {
        row["sprint_id"]: row
        for row in ticket_qs.filter(sprint__in=sprints)
        .order_by()
        .values("sprint_id")
        .annotate(
            total=Count("pk"),
            done=Count("pk", filter=Q(is_done=True)),
        )
    }
    tickets_by_sprint = {}
    if include_tickets and sprints:
        for task in (
            ticket_qs.filter(sprint__in=sprints)
            .select_related("task_list", "assignee__profile", "user__profile")
            .order_by("is_done", "task_list__key", "number")
        ):
            tickets_by_sprint.setdefault(task.sprint_id, []).append(task)

    statuses = dict(Task.STATUS_CHOICES)
    if not sprints:
        lines.append("Keine passenden Sprints vorhanden.")
    for sprint in sprints:
        row = counts.get(sprint.pk, {"total": 0, "done": 0})
        open_cnt = row["total"] - row["done"]
        line = f"- {_format_sprint_header(sprint, user, today)}: {open_cnt} offen, {row['done']} erledigt"
        if sprint.owner_id != user.pk:
            line += f", von {_owner_name(sprint.owner)}"
        if sprint.goal:
            line += f" – Ziel: {sprint.goal}"
        lines.append(line)
        if include_tickets:
            for task in tickets_by_sprint.get(sprint.pk, [])[:MAX_TICKETS_LISTED]:
                lines.append(f"  - {task.key} [{statuses[task.status]}] {task.title}")

    backlog_open = ticket_qs.filter(sprint__isnull=True, is_done=False).count()
    lines.append("")
    lines.append(
        f"Backlog: {backlog_open} offene{'s' if backlog_open == 1 else ''} Ticket{'' if backlog_open == 1 else 's'}."
    )
    return "\n".join(lines)


def _sprint_save(user, arguments):
    sprint_id = _id_argument(arguments, "sprint_id", "sprints_get")
    name = arguments.get("name")
    if name is not None and not isinstance(name, str):
        raise ToolError("name muss Text sein.")
    rename_to = arguments.get("rename_to")
    if rename_to is not None and not isinstance(rename_to, str):
        raise ToolError("rename_to muss Text sein.")
    existing = None
    if sprint_id is not None:
        existing = Sprint.objects.filter(owner=user, pk=sprint_id).first()
        if existing is None:
            raise ToolError(f"Einen eigenen Sprint mit sprint_id {sprint_id} gibt es nicht.")
    elif name and name.strip():
        existing = Sprint.objects.filter(owner=user, name__iexact=name.strip()).first()
    else:
        raise ToolError("Gib name (oder sprint_id zum Bearbeiten) an.")

    final_name = rename_to if rename_to is not None else (name if name is not None else existing.name)
    goal = arguments.get("goal")
    if goal is not None and not isinstance(goal, str):
        raise ToolError("goal muss Text sein.")
    final_goal = goal if goal is not None else (existing.goal if existing else "")

    is_infinite = arguments.get("is_infinite")
    if is_infinite is not None and not isinstance(is_infinite, bool):
        raise ToolError("is_infinite muss true oder false sein.")
    final_infinite = is_infinite if is_infinite is not None else (existing.is_infinite if existing else False)

    start_date = (
        _clearable_date_argument(arguments, "start_date")
        if "start_date" in arguments
        else (existing.start_date if existing else None)
    )
    end_date = (
        _clearable_date_argument(arguments, "end_date")
        if "end_date" in arguments
        else (existing.end_date if existing else None)
    )
    start_now = arguments.get("start_now", False)
    if not isinstance(start_now, bool):
        raise ToolError("start_now muss true oder false sein.")

    sprint, error = save_sprint(
        user,
        final_name,
        goal=final_goal,
        start_date=start_date,
        end_date=end_date,
        is_infinite=final_infinite,
        sprint_id=existing.pk if existing else None,
        start_now=start_now if existing is None else False,
    )
    if error:
        raise ToolError(error)
    today = localtime_for_user(profile_or_user=user).date()
    verb = (
        "aktualisiert" if existing else ("gestartet" if sprint.state == Sprint.STATE_ACTIVE else "angelegt")
    )
    return f"Sprint {_format_sprint_header(sprint, user, today)} {verb}."


def _sprint_start(user, arguments):
    sprint = _resolve_sprint(
        user,
        arguments.get("sprint"),
        own_only=True,
        states=(Sprint.STATE_PLANNED,),
        allow_active_alias=False,
    )
    name = arguments.get("name")
    if name is not None and not isinstance(name, str):
        raise ToolError("name muss Text sein.")
    goal = arguments.get("goal")
    if goal is not None and not isinstance(goal, str):
        raise ToolError("goal muss Text sein.")
    is_infinite = arguments.get("is_infinite")
    if is_infinite is not None and not isinstance(is_infinite, bool):
        raise ToolError("is_infinite muss true oder false sein.")
    start_date = _clearable_date_argument(arguments, "start_date") if "start_date" in arguments else None
    end_date = _clearable_date_argument(arguments, "end_date") if "end_date" in arguments else None
    started, error = start_sprint(
        user,
        sprint.pk,
        name=name,
        goal=goal,
        start_date=start_date,
        end_date=end_date,
        is_infinite=is_infinite,
    )
    if error:
        raise ToolError(error)
    today = localtime_for_user(profile_or_user=user).date()
    return f"Sprint {_format_sprint_header(started, user, today)} gestartet."


def _sprint_complete(user, arguments):
    raw_sprint = arguments.get("sprint")
    sprint = _resolve_sprint(
        user,
        "active" if raw_sprint in (None, "") else raw_sprint,
        own_only=True,
        states=(Sprint.STATE_ACTIVE,),
        allow_active_alias=True,
    )
    new_sprint_arg = arguments.get("new_sprint")
    new_sprint_data = None
    target = None
    if isinstance(new_sprint_arg, dict):
        new_sprint_data = {
            "name": new_sprint_arg.get("name"),
            "goal": new_sprint_arg.get("goal") or "",
            "start_date": _clearable_date_argument(new_sprint_arg, "start_date")
            if new_sprint_arg.get("start_date")
            else None,
            "end_date": _clearable_date_argument(new_sprint_arg, "end_date")
            if new_sprint_arg.get("end_date")
            else None,
            "is_infinite": bool(new_sprint_arg.get("is_infinite", False)),
            "start_now": bool(new_sprint_arg.get("start_now", True)),
        }
    elif "target_sprint" in arguments and arguments["target_sprint"] not in (None, ""):
        target = _resolve_sprint(
            user,
            arguments["target_sprint"],
            own_only=True,
            states=(Sprint.STATE_PLANNED, Sprint.STATE_ACTIVE),
            allow_active_alias=False,
            allow_backlog=True,
            field_name="target_sprint",
        )
        if target is not None and target.pk == sprint.pk:
            raise ToolError("target_sprint muss ein anderer Sprint sein (oder weglassen für das Backlog).")
    moved, done_count, error = complete_sprint(
        user,
        sprint.pk,
        target_sprint_id=str(target.pk) if target else "",
        new_sprint=new_sprint_data,
        via_assistant=True,
    )
    if error:
        raise ToolError(error)
    if new_sprint_data:
        dest = f"in den neuen Sprint „{new_sprint_data['name']}“"
    else:
        dest = f"in Sprint „{target.name}“" if target else "ins Backlog"
    extra = f", {moved} offene{'s' if moved == 1 else ''} {dest} verschoben" if moved else ""
    return f"Sprint „{sprint.name}“ abgeschlossen ({done_count} erledigt{extra})."


def _sprint_delete(user, arguments):
    sprint = _resolve_sprint(user, arguments.get("sprint"), own_only=True, allow_active_alias=False)
    name = delete_sprint(user, sprint.pk)
    if not name:
        raise ToolError("Der Sprint ließ sich nicht löschen.")
    return f"Sprint „{name}“ gelöscht; seine Tickets liegen wieder im Backlog."


def _ticket_keys_argument(arguments):
    keys = []
    if arguments.get("key") is not None:
        if not isinstance(arguments["key"], str) or not arguments["key"].strip():
            raise ToolError("key muss ein Ticket-Schlüssel wie „LUNORA-12“ sein.")
        keys.append(arguments["key"].strip())
    if arguments.get("keys") is not None:
        raw = arguments["keys"]
        if not isinstance(raw, list) or not raw or not all(isinstance(k, str) and k.strip() for k in raw):
            raise ToolError("keys muss eine Liste von Ticket-Schlüsseln sein.")
        keys.extend(k.strip() for k in raw)
    unique = list(dict.fromkeys(k.upper() for k in keys))
    if not unique:
        raise ToolError("Gib mindestens ein Ticket über key oder keys an.")
    if len(unique) > MAX_ITEMS_PER_CALL:
        raise ToolError(f"Höchstens {MAX_ITEMS_PER_CALL} Tickets auf einmal.")
    return unique


def _ticket_sprint(user, arguments):
    if "sprint" not in arguments:
        raise ToolError("sprint muss angegeben werden (z. B. „active“, Sprint-Name/-ID oder „backlog“).")
    keys = _ticket_keys_argument(arguments)
    stage = arguments.get("stage")
    if stage is not None and stage not in dict(Task.STATUS_CHOICES):
        raise ToolError("stage muss open, in_progress, in_review, in_test oder done sein.")
    sprint = _resolve_sprint(
        user,
        arguments["sprint"],
        own_only=True,
        states=(Sprint.STATE_PLANNED, Sprint.STATE_ACTIVE),
        allow_active_alias=True,
        allow_backlog=True,
    )
    tasks = []
    for key in keys:
        task = find_ticket(user, key)
        if task is None or task.user_id != user.pk:
            raise ToolError(f"Eigenes Ticket „{key}“ nicht gefunden.")
        if task.parent_id or task.kind == Task.KIND_EPIC:
            raise ToolError(f"{task.key}: Epics und Unteraufgaben gehören nicht direkt in einen Sprint.")
        tasks.append(task)
    with transaction.atomic():
        for task in tasks:
            set_ticket_sprint(user, task.pk, sprint.pk if sprint else "", stage=stage, via_assistant=True)
    target = f"Sprint „{sprint.name}“" if sprint else "das Backlog"
    stage_note = f" (Status: {dict(Task.STATUS_CHOICES)[stage]})" if stage else ""
    key_list = ", ".join(task.key for task in tasks)
    return f"{key_list} in {target} verschoben{stage_note}."


def _ticket_archive(user, arguments):
    unarchive = arguments.get("unarchive", False)
    all_done = arguments.get("all_done", False)
    if not isinstance(unarchive, bool) or not isinstance(all_done, bool):
        raise ToolError("unarchive und all_done müssen true oder false sein.")
    if all_done:
        if unarchive:
            raise ToolError("all_done lässt sich nicht mit unarchive=true kombinieren.")
        if arguments.get("key") is not None or arguments.get("keys") is not None:
            raise ToolError("Gib entweder all_done=true oder einzelne Tickets per key/keys an.")
        sprint_id = None
        if arguments.get("sprint") not in (None, ""):
            sprint = _resolve_sprint(
                user, arguments["sprint"], own_only=True, allow_active_alias=True, allow_backlog=False
            )
            sprint_id = sprint.pk
        project_key = (arguments.get("project") or "").strip().upper()
        if project_key and not TaskList.objects.filter(owner=user, key=project_key).exists():
            raise ToolError(f"Ein eigenes Projekt „{project_key}“ gibt es nicht.")
        count = archive_done_tickets(
            user,
            sprint_id=sprint_id,
            project_keys=[project_key] if project_key else None,
            via_assistant=True,
        )
        if not count:
            return "Keine erledigten Tickets zum Archivieren gefunden."
        return f"{count} erledigte{'s' if count == 1 else ''} Ticket{'' if count == 1 else 's'} archiviert."

    keys = _ticket_keys_argument(arguments)
    tasks = []
    for key in keys:
        task = find_ticket(user, key)
        if task is None or task.user_id != user.pk:
            raise ToolError(f"Eigenes Ticket „{key}“ nicht gefunden.")
        if unarchive:
            if task.archived_at is None:
                raise ToolError(f"{task.key} ist nicht archiviert.")
        else:
            if task.parent_id or task.kind == Task.KIND_EPIC:
                raise ToolError(f"{task.key}: Epics und Unteraufgaben lassen sich nicht archivieren.")
            if not task.is_done:
                raise ToolError(
                    f"{task.key} ist noch nicht erledigt; nur erledigte Tickets lassen sich archivieren."
                )
            if task.archived_at is not None:
                raise ToolError(f"{task.key} ist bereits archiviert.")
        tasks.append(task)
    with transaction.atomic():
        for task in tasks:
            if unarchive:
                unarchive_ticket(user, task.pk, via_assistant=True)
            else:
                archive_ticket(user, task.pk, via_assistant=True)
    key_list = ", ".join(task.key for task in tasks)
    return f"{key_list} aus dem Archiv wiederhergestellt." if unarchive else f"{key_list} archiviert."


def _projects_get(user, arguments):
    project_key = (arguments.get("project") or "").strip()
    if not project_key:
        ctx = ticket_projects_context(user)
        lines = [_today_line(user), "Sichtbare Projekte:"]
        if not ctx["cards"]:
            lines.append("(noch keine)")
        for card in ctx["cards"]:
            proj = card["project"]
            owner_note = f", von {_owner_name(proj.owner)}" if proj.owner_id != user.pk else ""
            overdue_note = f", {card['overdue']} überfällig" if card["overdue"] else ""
            lines.append(
                f"- {proj.key} (list_id {proj.pk}): {proj.name} "
                f"({card['open']} offen, {card['total'] - card['open']} erledigt, "
                f"{card['percent']} %{overdue_note}{owner_note})"
            )
        lines.append(f"Eingang (ohne Projekt): {ctx['inbox_open']} offen.")
        return "\n".join(lines)

    project = find_project(user, project_key)
    if project is None:
        raise ToolError(f"Ein Projekt „{project_key}“ gibt es nicht oder du siehst es nicht.")
    overview = project_overview_extras(user, project, project_overview(user, project))
    counts = overview["stage_counts"]
    lines = [
        _today_line(user),
        f"Projekt {project.key} „{project.name}“ (list_id {project.pk}):",
        "Status: "
        + ", ".join(f"{label} {counts.get(stage, 0)}" for stage, label in Task.STATUS_CHOICES)
        + f" (gesamt {overview['total']}, {overview['done_percent']} % erledigt).",
    ]
    if overview["epics"]:
        lines += ["", "Epics:"]
        for epic in overview["epics"]:
            lines.append(
                f"- {epic['task'].key}: {epic['task'].title} "
                f"({epic['done']} von {epic['total']} erledigt, {epic['percent']} %)"
            )
    components = project_components(user, project)
    if components:
        lines += ["", "Komponenten:"]
        for component in components:
            lead = (
                f", Standard-Bearbeiter {_owner_name(component.default_assignee)}"
                if component.default_assignee_id
                else ""
            )
            lines.append(f"- {component.name} ({component.open} offen, {component.total} gesamt{lead})")
    if overview["due_soon_items"]:
        lines += ["", "Bald fällig / überfällig:"]
        for item in overview["due_soon_items"]:
            lines.append(f"- {item['key']}: {item['title']} ({item['status_name']}, {item['relative']})")
    if overview["activity_items"]:
        lines += ["", "Letzte Aktivitäten:"]
        for item in overview["activity_items"]:
            who = item["actor"]["name"] if item["actor"] else "System"
            if item["via_assistant"]:
                who += " (KI)"
            when = format_user_datetime(item["created_at"], user)
            extra = f" → {item['new']}" if item["new"] else ""
            lines.append(f"- {when} · {item['task'].key}: {who} ({item['field_name']}{extra})")
    return "\n".join(lines)


def _label_create(user, arguments):
    name = arguments.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ToolError("name muss den Namen des Labels angeben.")
    try:
        label = create_task_label(user, name=name.lstrip("#"), color=_color_argument(arguments))
    except ValidationError as error:
        raise ToolError(" ".join(error.messages)) from error
    return f"Label #{label.name} angelegt ({label.get_color_display()})."


def _label_delete(user, arguments):
    name = arguments.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ToolError("name muss den Namen des Labels angeben.")
    cleaned = name.strip().lstrip("#")
    label = TaskLabel.objects.filter(owner=user, name__iexact=cleaned).first()
    if label is None:
        raise ToolError(f"Ein eigenes Label „{cleaned}“ gibt es nicht; tasks_get nennt deine Labels.")
    label_name = label.name
    delete_task_label(user, label.pk)
    return f"Label #{label_name} gelöscht."


def _ticket_time(user, arguments):
    action = arguments.get("action")
    if action not in ("start", "stop", "log"):
        raise ToolError("action muss start, stop oder log sein.")
    if action == "stop":
        running = running_entry(user)
        if running is None:
            return "Es läuft gerade kein Timer."
        task = running.task
        name = f"{task.key} „{task.title}“" if task.key else f"„{task.title}“"
        finished = stop_timer(user)
        if finished is None:
            return f"Timer für {name} gestoppt (zu kurz zum Speichern)."
        return f"Timer für {name} gestoppt ({format_duration(finished.duration_seconds())})."

    task_id = _task_id_argument(user, arguments)
    task = visible_tasks(user).filter(pk=task_id).select_related("task_list").first()
    if task is None:
        raise ToolError("Dieses Ticket gibt es nicht oder du siehst es nicht.")
    name = f"{task.key} „{task.title}“" if task.key else f"„{task.title}“"
    if action == "start":
        try:
            start_timer(user, task)
        except ValueError as error:
            raise ToolError(str(error)) from error
        return f"Timer für {name} gestartet."

    minutes = arguments.get("minutes")
    if not isinstance(minutes, int) or isinstance(minutes, bool):
        raise ToolError(f"minutes muss eine ganze Zahl von 1 bis {MANUAL_ENTRY_MAX_MINUTES} sein.")
    day = _date_argument(arguments, "date") or localtime_for_user(profile_or_user=user).date()
    try:
        entry = add_manual_entry(user, task, day, minutes)
    except ValueError as error:
        raise ToolError(str(error)) from error
    return (
        f"{format_duration(entry.duration_seconds())} für {name} am "
        f"{format_user_date(day, user)} eingetragen."
    )


def _own_doc_page(user, arguments, key="page_id"):
    page_id = _id_argument(arguments, key, "docs_get", required=True)
    page = docs.own_pages(user).filter(pk=page_id).first()
    if page is None:
        raise ToolError(f"Eine eigene Doku-Seite mit {key} {page_id} gibt es nicht; docs_get nennt sie.")
    return page


def _docs_get(user, arguments):
    if arguments.get("page_id") is None:
        lines = []
        for space in docs.own_spaces(user):
            project = f", Projekt {space.task_list.key}" if space.task_list else ""
            lines.append(f"Bereich „{space.name}“ (space_id {space.pk}{project}):")
            rows = docs.flat_tree(docs.page_tree(space))
            lines += [f"{'  ' * depth}- [page_id {page.pk}] {title}" for page, title, depth in rows]
            if not rows:
                lines.append("(noch keine Seiten)")
            lines += [
                f"- im Papierkorb: [page_id {page.pk}] {note_title(page.note)}"
                for page in docs.trashed_pages(space)
            ]
        return (
            "\n".join(lines) or "Es gibt noch keine Doku-Bereiche; docs_create legt den zu einem Projekt an."
        )
    page = docs.get_page(user, _own_doc_page(user, arguments).pk)
    lines = [
        f"{note_title(page.note)} (page_id {page.pk})",
        f"Bereich: {page.space.name} (space_id {page.space_id})",
        f"Geändert: {format_user_datetime(page.note.updated_at, user)}",
    ]
    tickets = docs.linked_tickets(user, page) if _refusal_reason(user, "ticket_get") is None else []
    if tickets:
        lines += ["Tickets:"] + [
            f"- {item['key']} [{item['status_name']}] {item['title']}" for item in tickets
        ]
    body = NoteMarkdownRenderer(page.note).blocks(page.note.document.get("content") or [])
    return "\n".join([*lines, "", "Text (Markdown):", body or "(leer)"])


def _doc_text(arguments, key):
    text = arguments.get(key)
    if text is not None and not isinstance(text, str):
        raise ToolError(f"{key} muss Text sein.")
    return text


def _doc_tickets(user, arguments, key="keys"):
    """The tickets named in `arguments[key]`; the area „Tickets“ must be open for the assistant too."""
    keys = arguments.get(key) or []
    if not isinstance(keys, list) or len(keys) > MAX_ITEMS_PER_CALL:
        raise ToolError(f"{key} muss eine Liste mit höchstens {MAX_ITEMS_PER_CALL} Ticket-Schlüsseln sein.")
    if keys and (reason := _refusal_reason(user, "ticket_get")):
        raise ToolError(reason)
    return [_ticket_argument(user, {key: value}, key) for value in keys]


def _doc_location(user, arguments):
    given = [key for key in ("project", "space_id", "parent_page_id") if arguments.get(key) is not None]
    if len(given) != 1:
        raise ToolError("Gib genau eines an: project, space_id oder parent_page_id.")
    if given == ["project"]:
        return docs.project_location(user, _own_project(user, arguments))
    if given == ["space_id"]:
        return f"space-{_id_argument(arguments, 'space_id', 'docs_get')}"
    return f"page-{_own_doc_page(user, arguments, 'parent_page_id').pk}"


def _docs_create(user, arguments):
    location = _doc_location(user, arguments)
    tickets = _doc_tickets(user, arguments)
    title, markdown = _doc_text(arguments, "title"), _doc_text(arguments, "markdown")
    release = None
    if arguments.get("release") is not None:
        if reason := _refusal_reason(user, "releases_get"):
            raise ToolError(reason)
        if arguments.get("project") is None:
            raise ToolError("release geht nur zusammen mit project.")
        release = _release_named(_own_project(user, arguments), arguments, "release")
        if existing := docs.changelog_page(user, release):
            raise ToolError(f"Den Changelog zu {release.name} gibt es schon: page_id {existing.pk}.")
    elif not (title or "").strip():
        raise ToolError("title fehlt.")
    try:
        with transaction.atomic():
            page = docs.create_page(user, title=title, location=location, release=release, markdown=markdown)
            for ticket in tickets:
                docs.link_ticket(page, ticket)
    except ValidationError as error:
        raise ToolError(" ".join(error.messages)) from error
    return f"Seite „{note_title(page.note)}“ angelegt (page_id {page.pk}) im Bereich „{page.space.name}“."


def _save_doc(user, note, document, *, title=None, changes_text=True):
    # Steps from an open editor that no snapshot holds yet would be lost.
    if collab_head(note) > note.collab_version:
        raise ToolError("Die Seite wird gerade bearbeitet. Versuche es gleich noch einmal.")
    try:
        save_note(
            user,
            note.pk,
            title=note.title if title is None else title,
            document=document,
            base_revision=note.revision,
            conflict_resolution=changes_text,
        )
    except ValidationError as error:
        raise ToolError(" ".join(error.messages)) from error
    except NoteConflictError as error:
        raise ToolError("Die Seite wird gerade bearbeitet. Versuche es gleich noch einmal.") from error


def _docs_update(user, arguments):
    page = docs.get_page(user, _own_doc_page(user, arguments).pk)
    tickets, removed = _doc_tickets(user, arguments), _doc_tickets(user, arguments, "remove_keys")
    title = _doc_text(arguments, "title")
    markdown, append = _doc_text(arguments, "markdown"), _doc_text(arguments, "append")
    if markdown is not None and append is not None:
        raise ToolError("Gib markdown oder append an, nicht beides.")
    note = page.note
    changes_text = markdown is not None or append is not None
    if changes_text or title is not None:
        document = note.document
        if markdown is not None and any(validate_note_document(document).values()):
            raise ToolError(
                "Die Seite enthält Bilder, Dateien, Kommentare, Erwähnungen oder Verweise, die beim Ersetzen "
                "verloren gingen. Ergänze sie mit append oder bitte den Nutzer, sie selbst zu ändern."
            )
        if changes_text:
            try:
                blocks = markdown_blocks(append if markdown is None else markdown)
            except ValidationError as error:
                raise ToolError(" ".join(error.messages)) from error
            kept = document.get("content") or [] if markdown is None else []
            document = {"type": "doc", "content": [*kept, *blocks] or [{"type": "paragraph"}]}
        _save_doc(user, note, document, title=title, changes_text=changes_text)
    for ticket in tickets:
        docs.link_ticket(page, ticket)
    for ticket in removed:
        docs.unlink_ticket(page, ticket.pk)
    return f"Seite {page.pk} gespeichert."


def _section_end(blocks, section):
    """Where a block at the end of the section headed `section` goes; None without such a heading."""

    def text(node):
        return node.get("text", "") + "".join(text(child) for child in node.get("content") or [])

    headings = [index for index, node in enumerate(blocks) if node["type"] == "heading"]
    wanted = section.strip().lstrip("#").strip().casefold()
    for position, index in enumerate(headings):
        if text(blocks[index]).strip().casefold() == wanted:
            return headings[position + 1] if position + 1 < len(headings) else len(blocks)
    return None


def _docs_image_add(user, arguments):
    page = docs.get_page(user, _own_doc_page(user, arguments).pk)
    filename, content = _picture_argument(arguments)
    alt = (_doc_text(arguments, "alt") or "").strip()
    section = _doc_text(arguments, "section")
    if len(alt) > 300:
        raise ToolError("alt darf höchstens 300 Zeichen lang sein.")
    if section is not None and _section_end(page.note.document.get("content") or [], section) is None:
        raise ToolError(f"Eine Überschrift „{section}“ gibt es auf dieser Seite nicht; docs_get zeigt sie.")
    if content is not None:
        return _add_doc_picture(user, page, filename, content, alt, section)
    pending = {
        "tool": "docs_image_add",
        "page_id": page.pk,
        "filename": filename,
        "alt": alt,
        "section": section,
    }
    return _upload_address(user, f"„{filename}“ auf Seite „{note_title(page.note)}“", pending)


def _add_doc_picture(user, page, filename, content, alt, section):
    note = docs.get_page(user, page.pk).note
    blocks = list(note.document.get("content") or [])
    index = len(blocks) if section is None else _section_end(blocks, section)
    if index is None:
        raise ToolError(f"Die Überschrift „{section}“ gibt es auf der Seite nicht mehr.")
    try:
        attachment = create_attachment(user, note.pk, _picture_upload(content, filename), kind="image")
    except ValidationError as error:
        raise ToolError(" ".join(error.messages)) from error
    try:
        with Image.open(io.BytesIO(content)) as image:
            width = min(max(image.width, 120), 720)  # the editor's own default is 720
        attrs = {"attachmentId": str(attachment.file_id), "alt": alt or filename, "width": width}
        blocks.insert(index, {"type": "noteImage", "attrs": attrs})
        _save_doc(user, note, {"type": "doc", "content": blocks})
    except Exception:
        # The page does not show it, so neither the row nor the file may stay behind.
        attachment.file.delete(save=False)
        attachment.delete()
        raise
    return f"„{filename}“ in Seite {page.pk} eingefügt."


def _docs_move(user, arguments):
    page = _own_doc_page(user, arguments)
    title, direction = note_title(page.note), arguments.get("direction")
    if direction is None:
        try:
            page = docs.move_page(user, page, _doc_location(user, arguments))
        except ValidationError as error:
            raise ToolError(" ".join(error.messages)) from error
        return f"Seite „{title}“ steht jetzt im Bereich „{page.space.name}“."
    if direction not in ("up", "down"):
        raise ToolError("direction muss up oder down sein.")
    if any(arguments.get(key) is not None for key in ("project", "space_id", "parent_page_id")):
        raise ToolError("Gib einen neuen Platz oder direction an, nicht beides.")
    docs.shift_page(page, -1 if direction == "up" else 1)
    return f"Seite „{title}“ umsortiert."


def _docs_delete(user, arguments):
    page = _own_doc_page(user, arguments)
    docs.trash_page(user, page)
    return f"Seite „{note_title(page.note)}“ liegt im Papierkorb; docs_restore holt sie zurück."


def _docs_restore(user, arguments):
    page_id = _id_argument(arguments, "page_id", "docs_get", required=True)
    for space in docs.own_spaces(user):
        if page := docs.trashed_pages(space).filter(pk=page_id).first():
            docs.restore_page(user, page)
            return f"Seite „{note_title(page.note)}“ wiederhergestellt."
    raise ToolError(f"Im Papierkorb der Doku liegt keine Seite mit page_id {page_id}.")


def _own_doc_space(user, arguments):
    space_id = _id_argument(arguments, "space_id", "docs_get", required=True)
    space = docs.own_spaces(user).filter(pk=space_id).first()
    if space is None:
        raise ToolError(f"Einen eigenen Doku-Bereich mit space_id {space_id} gibt es nicht.")
    return space


def _docs_space_save(user, arguments):
    is_new = arguments.get("space_id") is None
    space = DocSpace(owner=user) if is_new else _own_doc_space(user, arguments)
    given = {
        "name": _doc_text(arguments, "name"),
        "description": _doc_text(arguments, "description"),
        "color": _color_argument(arguments),
    }
    form = DocSpaceForm(
        {field: getattr(space, field) if value is None else value for field, value in given.items()},
        instance=space,
    )
    if not form.is_valid():
        raise ToolError(
            " ".join(f"{field}: {error}" for field, errors in form.errors.items() for error in errors)
        )
    form.save()
    return f"Bereich „{space.name}“ {'angelegt' if is_new else 'geändert'} (space_id {space.pk})."


def _docs_space_delete(user, arguments):
    space = _own_doc_space(user, arguments)
    space.delete()
    return f"Bereich „{space.name}“ gelöscht; die Texte seiner Seiten liegen jetzt in den Notizen."


TOOL_HANDLERS = {
    "docs_get": _docs_get,
    "docs_create": _docs_create,
    "docs_update": _docs_update,
    "docs_image_add": _docs_image_add,
    "docs_move": _docs_move,
    "docs_delete": _docs_delete,
    "docs_restore": _docs_restore,
    "docs_space_save": _docs_space_save,
    "docs_space_delete": _docs_space_delete,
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
    "ticket_attachment_get": _ticket_attachment_get,
    "ticket_attachment_add": _ticket_attachment_add,
    "ticket_attachment_delete": _ticket_attachment_delete,
    "tickets_list": _tickets_list,
    "ticket_board_get": _ticket_board_get,
    "ticket_comment": _ticket_comment,
    "ticket_comment_edit": _ticket_comment_edit,
    "ticket_link": _ticket_link,
    "ticket_sprint": _ticket_sprint,
    "ticket_archive": _ticket_archive,
    "ticket_time": _ticket_time,
    "sprints_get": _sprints_get,
    "sprint_save": _sprint_save,
    "sprint_start": _sprint_start,
    "sprint_complete": _sprint_complete,
    "sprint_delete": _sprint_delete,
    "projects_get": _projects_get,
    "project_create": _project_create,
    "project_update": _project_update,
    "project_delete": _project_delete,
    "releases_get": _releases_get,
    "release_save": _release_save,
    "release_delete": _release_delete,
    "label_create": _label_create,
    "label_delete": _label_delete,
    "component_save": _component_save,
    "component_delete": _component_delete,
    "sprint_report_get": _sprint_report_get,
    "release_notes_get": _release_notes_get,
    "ticket_duplicate": _ticket_duplicate,
    "ticket_star": _ticket_star,
}
# tool: (area in assistant_permissions.AREAS, level it needs). Every tool must be listed here.
TOOL_ACCESS = {
    "docs_get": ("docs", READ),
    "docs_create": ("docs", WRITE),
    "docs_update": ("docs", WRITE),
    "docs_image_add": ("docs", WRITE),
    "docs_move": ("docs", WRITE),
    "docs_delete": ("docs", WRITE),
    "docs_restore": ("docs", WRITE),
    "docs_space_save": ("docs", WRITE),
    "docs_space_delete": ("docs", WRITE),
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
    "ticket_attachment_get": ("tasks", READ),
    "ticket_attachment_add": ("tasks", WRITE),
    "ticket_attachment_delete": ("tasks", WRITE),
    "tickets_list": ("tasks", READ),
    "ticket_board_get": ("tasks", READ),
    "ticket_comment": ("tasks", WRITE),
    "ticket_comment_edit": ("tasks", WRITE),
    "ticket_link": ("tasks", WRITE),
    "ticket_sprint": ("tasks", WRITE),
    "ticket_archive": ("tasks", WRITE),
    "ticket_time": ("tasks", WRITE),
    "sprints_get": ("tasks", READ),
    "sprint_save": ("tasks", WRITE),
    "sprint_start": ("tasks", WRITE),
    "sprint_complete": ("tasks", WRITE),
    "sprint_delete": ("tasks", WRITE),
    "projects_get": ("tasks", READ),
    "project_create": ("tasks", WRITE),
    "project_update": ("tasks", WRITE),
    "project_delete": ("tasks", WRITE),
    "releases_get": ("tasks", READ),
    "release_save": ("tasks", WRITE),
    "release_delete": ("tasks", WRITE),
    "label_create": ("tasks", WRITE),
    "label_delete": ("tasks", WRITE),
    "component_save": ("tasks", WRITE),
    "component_delete": ("tasks", WRITE),
    "sprint_report_get": ("tasks", READ),
    "release_notes_get": ("tasks", READ),
    "ticket_duplicate": ("tasks", WRITE),
    "ticket_star": ("tasks", WRITE),
}


def _refusal_reason(user, name):
    """Why `user` may not call tool `name` right now, or None if they may."""
    area, needed = TOOL_ACCESS[name]
    label = AREAS[area]["label"]
    feature = AREAS[area]["feature"]
    if feature and not feature_enabled(feature):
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


def _tool_result(content, *, is_error=False):
    """`content` is the answer's text, or a list of ready MCP content blocks (text, images)."""
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    return {"content": content, "isError": is_error}


TOOL_TITLES = {tool["name"]: tool.get("title") or tool["name"] for tool in TOOLS}


def call_tool(user, name, arguments, *, client_id="", request=None):
    """Run one tool; every call that needs write access lands in the audit log, refused ones too."""
    logged = TOOL_ACCESS[name][1] == WRITE

    def log(outcome):
        if logged:
            assistant_clients.record_call(
                user,
                client_id=client_id,
                tool_title=TOOL_TITLES[name],
                arguments=arguments,
                outcome=outcome,
                request=request,
            )

    # Checked again here: the assistant may still hold a tool list from before a setting changed.
    if reason := _refusal_reason(user, name):
        log(assistant_clients.OUTCOME_REFUSED)
        return _tool_result(reason, is_error=True)
    request_token = _request.set(request)
    try:
        result = _tool_result(TOOL_HANDLERS[name](user, arguments))
    except ToolError as error:
        log(assistant_clients.OUTCOME_FAILED)
        return _tool_result(str(error), is_error=True)
    except Exception:
        log(assistant_clients.OUTCOME_FAILED)
        raise
    finally:
        _request.reset(request_token)
    log(assistant_clients.OUTCOME_OK)
    return result


def _error(message_id, code, text):
    return {"jsonrpc": "2.0", "id": message_id, "error": {"code": code, "message": text}}


def parse_error():
    return _error(None, PARSE_ERROR, "Parse error")


def handle_message(user, message, *, client_id="", request=None):
    """The JSON-RPC answer to one message, or None for a notification.

    `client_id` and `request` only feed the audit log entries of changing tool calls.
    """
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
        result = call_tool(user, name, arguments, client_id=client_id, request=request)
    else:
        return _error(message_id, METHOD_NOT_FOUND, "Method not found")
    return {"jsonrpc": "2.0", "id": message_id, "result": result}
