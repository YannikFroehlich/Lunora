"""Retrospectives: boards, participants (Lunora users and guests), cards, votes and actions.

Guests have no account: joining through the invite link stores their participant id in the
session (``retro_guests``), which is what identifies them on later requests."""

import re
import secrets
import time
from collections import defaultdict
from datetime import timedelta

from django.core.cache import cache
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from app.models import RetroAction, RetroBoard, RetroCard, RetroColumn, RetroParticipant, RetroVote, Task
from app.services.data_import import create_markdown_note
from app.services.notes import display_name

TEMPLATES = {
    "start_stop": (
        "Start / Stop / Weitermachen",
        [("Start", "green"), ("Stop", "red"), ("Weitermachen", "sand")],
    ),
    "good_bad": ("Gut / Schlecht / Ideen", [("Gut", "green"), ("Schlecht", "red"), ("Ideen", "blue")]),
    "mad_sad_glad": ("Wütend / Traurig / Froh", [("Wütend", "red"), ("Traurig", "blue"), ("Froh", "green")]),
    "four_l": (
        "4L",
        [("Gemocht", "green"), ("Gelernt", "blue"), ("Gefehlt", "red"), ("Gewünscht", "violet")],
    ),
    "blank": ("Leer", [("Notizen", "sand")]),
}
CANVAS_WIDTH = 1600
CANVAS_HEIGHT = 1000
CANVAS_CARD_WIDTH = 220
CANVAS_CARD_HEIGHT = 140
CANVAS_TEMPLATES = {
    RetroBoard.CANVAS_SAILBOAT: {
        "label": "Segelboot",
        "description": "Rückenwind, Insel, Anker und Riffe",
        "zones": [
            {"key": "wind", "title": "Rückenwind", "tone": "green", "x": 0, "y": 0, "w": 800, "h": 500},
            {"key": "island", "title": "Insel / Ziel", "tone": "blue", "x": 800, "y": 0, "w": 800, "h": 500},
            {"key": "anchor", "title": "Anker", "tone": "sand", "x": 0, "y": 500, "w": 800, "h": 500},
            {
                "key": "reefs",
                "title": "Riffe / Risiken",
                "tone": "red",
                "x": 800,
                "y": 500,
                "w": 800,
                "h": 500,
            },
        ],
    },
    RetroBoard.CANVAS_BALLOON: {
        "label": "Heißluftballon",
        "description": "Auftrieb, Wolken, Sandsäcke und Ziel",
        "zones": [
            {"key": "hot_air", "title": "Auftrieb", "tone": "green", "x": 0, "y": 0, "w": 800, "h": 500},
            {
                "key": "clouds",
                "title": "Sturm / Wolken",
                "tone": "violet",
                "x": 800,
                "y": 0,
                "w": 800,
                "h": 500,
            },
            {"key": "sandbags", "title": "Sandsäcke", "tone": "red", "x": 0, "y": 500, "w": 800, "h": 500},
            {"key": "goal", "title": "Ziel", "tone": "blue", "x": 800, "y": 500, "w": 800, "h": 500},
        ],
    },
    RetroBoard.CANVAS_STARFISH: {
        "label": "Seestern",
        "description": "Mehr, Beibehalten, Anfangen, Weniger und Aufhören",
        "zones": [
            {"key": "more", "title": "Mehr davon", "tone": "blue", "x": 0, "y": 0, "w": 533, "h": 500},
            {"key": "keep", "title": "Beibehalten", "tone": "green", "x": 533, "y": 0, "w": 534, "h": 500},
            {"key": "start", "title": "Anfangen", "tone": "violet", "x": 1067, "y": 0, "w": 533, "h": 500},
            {"key": "less", "title": "Weniger davon", "tone": "sand", "x": 0, "y": 500, "w": 800, "h": 500},
            {"key": "stop", "title": "Aufhören", "tone": "red", "x": 800, "y": 500, "w": 800, "h": 500},
        ],
    },
    RetroBoard.CANVAS_MAD_SAD_GLAD: {
        "label": "Wütend / Traurig / Froh",
        "description": "Drei offene Flächen für Stimmungen",
        "zones": [
            {"key": "mad", "title": "Wütend", "tone": "red", "x": 0, "y": 0, "w": 533, "h": 1000},
            {"key": "sad", "title": "Traurig", "tone": "blue", "x": 533, "y": 0, "w": 534, "h": 1000},
            {"key": "glad", "title": "Froh", "tone": "green", "x": 1067, "y": 0, "w": 533, "h": 1000},
        ],
    },
    RetroBoard.CANVAS_BLANK: {
        "label": "Freie Fläche (leer)",
        "description": "Offene Fläche mit Punktraster",
        "zones": [
            {"key": "notes", "title": "Notizen", "tone": "sand", "x": 0, "y": 0, "w": 1600, "h": 1000},
        ],
    },
}
PHASES = [key for key, _label in RetroBoard.PHASE_CHOICES]
ICEBREAKER_PRESETS = (
    "Wenn dieser Sprint ein Wetter wäre – welches und warum?",
    "Welches Lied beschreibt deinen aktuellen Sprint am besten?",
    "Was war dein kleines Highlight diese Woche?",
    "Ein Wort oder Emoji für deine Energie heute?",
    "Welche Superkraft hättest du gern für den nächsten Sprint?",
    "Kaffee, Tee oder was ganz anderes – womit bist du heute gestartet?",
)
MAX_PARTICIPANTS = 50
MAX_COLUMNS = 6
GUEST_NAME_MAX_LENGTH = 40
SESSION_KEY = "retro_guests"


def accessible_retros(user):
    joined = RetroParticipant.objects.filter(user=user).values("board_id")
    return RetroBoard.objects.filter(Q(owner=user) | Q(pk__in=joined))


def touch_board(board):
    RetroBoard.objects.filter(pk=board.pk).update(updated_at=timezone.now())


def board_version(board):
    board.refresh_from_db(fields=["updated_at"])
    return board.updated_at.isoformat()


def new_join_token():
    return secrets.token_urlsafe(32)


def previous_choices(user, exclude=None):
    """The user's own retros a new one can follow up on, newest first. Only own ones, so a board's
    participants never see actions from a retro its owner merely joined."""
    boards = RetroBoard.objects.filter(owner=user).order_by("-created_at", "-id")
    return boards.exclude(pk=exclude.pk) if exclude else boards


def canvas_template_spec(template_key):
    return CANVAS_TEMPLATES.get(template_key, CANVAS_TEMPLATES[RetroBoard.CANVAS_SAILBOAT])


def clamp_canvas_position(pos_x, pos_y):
    """Clamp arbitrary numeric coordinates into the valid logical canvas area."""
    max_x = CANVAS_WIDTH - CANVAS_CARD_WIDTH
    max_y = CANVAS_HEIGHT - CANVAS_CARD_HEIGHT
    try:
        x = int(round(float(pos_x)))
    except (TypeError, ValueError):
        x = 60
    try:
        y = int(round(float(pos_y)))
    except (TypeError, ValueError):
        y = 80
    return max(0, min(x, max_x)), max(0, min(y, max_y))


def zone_column_for_position(board, pos_x, pos_y):
    """Return the board's RetroColumn whose template zone contains the card's center."""
    columns = list(board.columns.all())
    if not columns:
        return None
    if board.mode != RetroBoard.MODE_CANVAS:
        return columns[0]
    zones = canvas_template_spec(board.canvas_template)["zones"]
    cx = pos_x + CANVAS_CARD_WIDTH // 2
    cy = pos_y + CANVAS_CARD_HEIGHT // 2
    for index, zone in enumerate(zones):
        if (
            zone["x"] <= cx <= zone["x"] + zone["w"]
            and zone["y"] <= cy <= zone["y"] + zone["h"]
            and index < len(columns)
        ):
            return columns[index]
    return columns[0]


def default_position_for_column(board, column):
    """Pick a deterministic, slightly staggered position inside ``column``'s canvas zone."""
    columns = list(board.columns.all())
    zones = canvas_template_spec(board.canvas_template)["zones"]
    index = next((i for i, col in enumerate(columns) if col.pk == column.pk), 0)
    zone = zones[index] if index < len(zones) else zones[0]
    existing = board.cards.filter(column=column).count()
    cols_in_zone = max(1, (zone["w"] - 40) // (CANVAS_CARD_WIDTH + 20))
    row, col = divmod(existing, cols_in_zone)
    x = zone["x"] + 28 + col * (CANVAS_CARD_WIDTH + 20)
    y = zone["y"] + 68 + (row % 4) * (CANVAS_CARD_HEIGHT + 16)
    return clamp_canvas_position(x, y)


@transaction.atomic
def create_retro(
    user,
    title,
    template,
    previous=None,
    columns=None,
    *,
    mode=RetroBoard.MODE_COLUMNS,
    canvas_template="",
    icebreaker="",
    **settings,
):
    """A new board with the template's columns, or ``columns`` as (title, tone) pairs."""
    clean_mode = mode if mode in dict(RetroBoard.MODE_CHOICES) else RetroBoard.MODE_COLUMNS
    clean_canvas = ""
    if clean_mode == RetroBoard.MODE_CANVAS:
        clean_canvas = canvas_template if canvas_template in CANVAS_TEMPLATES else RetroBoard.CANVAS_SAILBOAT
        if columns is None:
            columns = [(zone["title"], zone["tone"]) for zone in CANVAS_TEMPLATES[clean_canvas]["zones"]]
    elif columns is None:
        _label, columns = TEMPLATES.get(template, TEMPLATES["start_stop"])
    board = RetroBoard.objects.create(
        owner=user,
        title=title,
        icebreaker=(icebreaker or "").strip()[: RetroBoard._meta.get_field("icebreaker").max_length],
        mode=clean_mode,
        canvas_template=clean_canvas,
        join_token=new_join_token(),
        previous=previous,
        **settings,
    )
    RetroColumn.objects.bulk_create(
        RetroColumn(board=board, title=name, tone=tone, position=index)
        for index, (name, tone) in enumerate(columns)
    )
    RetroParticipant.objects.create(board=board, user=user)
    return board


# What a follow-up retro takes over; cards, votes, actions and participants stay behind.
COPIED_SETTINGS = [
    "mode",
    "canvas_template",
    "max_cards",
    "votes_per_person",
    "votes_per_card",
    "timer_minutes",
    "anonymous",
    "hide_cards",
    "hide_votes",
    "join_enabled",
]


def next_title(title):
    """Sprint 47 → Sprint 48 (leading zeros kept); without a number, "(Kopie)" is added."""
    numbers = list(re.finditer(r"\d+", title))
    if not numbers:
        return f"{title} (Kopie)"[: RetroBoard._meta.get_field("title").max_length]
    last = numbers[-1]
    bumped = str(int(last.group()) + 1).zfill(len(last.group()))
    return f"{title[: last.start()]}{bumped}{title[last.end() :]}"[
        : RetroBoard._meta.get_field("title").max_length
    ]


def duplicate_retro(board, title):
    """A fresh retro with the board's columns and settings that reviews the board's actions. Guests
    can't come along (their session knows only the old board), so it gets its own invite link."""
    return create_retro(
        board.owner,
        title,
        None,
        previous=board,
        columns=list(board.columns.values_list("title", "tone")),
        **{name: getattr(board, name) for name in COPIED_SETTINGS},
    )


# ---- participants ---------------------------------------------------------------------------------


def participant_for(request, board):
    """The participant this request acts as, or None. Signed-in users are matched by account (the
    owner always is one), guests by the id their session remembers for this board."""
    if request.user.is_authenticated:
        if board.owner_id == request.user.pk:
            return join_as_user(board, request.user)
        return board.participants.filter(user=request.user).first()
    participant_id = request.session.get(SESSION_KEY, {}).get(str(board.pk))
    if participant_id is None:
        return None
    return board.participants.filter(pk=participant_id, user=None).first()


def join_as_user(board, user):
    participant = board.participants.filter(user=user).first()
    if participant is None and (board.owner_id == user.pk or board.participants.count() < MAX_PARTICIPANTS):
        participant, _created = RetroParticipant.objects.get_or_create(board=board, user=user)
    return participant


def join_as_guest(request, board, name):
    """Returns (participant, error). Same names get a number, so "Tom" and "Tom (2)" stay apart."""
    name = " ".join(name.split())[:GUEST_NAME_MAX_LENGTH]
    if not name:
        return None, "Bitte gib einen Namen ein."
    if board.participants.count() >= MAX_PARTICIPANTS:
        return None, "Diese Retro ist voll."
    taken = {
        participant_name(participant) for participant in board.participants.select_related("user__profile")
    }
    unique, number = name, 2
    while unique in taken:
        unique, number = f"{name} ({number})", number + 1
    participant = RetroParticipant.objects.create(board=board, guest_name=unique)
    guests = request.session.get(SESSION_KEY, {})
    guests[str(board.pk)] = participant.pk
    request.session[SESSION_KEY] = guests
    return participant, None


def remove_participants(board, participant_ids):
    """The owner removes people; the owner can't be removed. Their cards stay (without author),
    their votes and rating go with them. Anyone still holding the invite link can join again."""
    people = board.participants.filter(pk__in=participant_ids).exclude(user_id=board.owner_id)
    _total, deleted = people.delete()
    return deleted.get(RetroParticipant._meta.label, 0)


def hand_over(board, participant):
    """Makes a Lunora user on the board its owner; the previous owner stays as a participant.
    Guests can't take over: owning a board needs an account (export, the retro list, follow-ups)."""
    if participant.board_id != board.pk or participant.user_id is None:
        return "Abgeben geht nur an Teilnehmende mit Lunora-Konto."
    if participant.user_id == board.owner_id:
        return None
    board.owner_id = participant.user_id
    board.save(update_fields=["owner", "updated_at"])
    return None


def participant_name(participant):
    return display_name(participant.user) if participant.user_id else participant.guest_name


def initials(name):
    parts = name.split()
    return "".join(part[0] for part in parts[:2]).upper() or "?"


# ---- cards ------------------------------------------------------------------------------------------


def cards_left(board, participant):
    if not board.max_cards:
        return None
    return max(board.max_cards - board.cards.filter(author=participant).count(), 0)


def add_card(board, participant, column, text, *, pos_x=None, pos_y=None, tone=""):
    if board.phase != RetroBoard.PHASE_COLLECT:
        return "Karten kommen nur beim Sammeln dazu."
    if cards_left(board, participant) == 0:
        return "Du hast alle deine Karten geschrieben."
    clean_x = None
    clean_y = None
    clean_tone = ""
    if board.mode == RetroBoard.MODE_CANVAS:
        if pos_x is not None and pos_y is not None:
            clean_x, clean_y = clamp_canvas_position(pos_x, pos_y)
            if column is None:
                column = zone_column_for_position(board, clean_x, clean_y)
        else:
            column = column or board.columns.first()
            clean_x, clean_y = default_position_for_column(board, column)
        clean_tone = _tone(tone) if tone else column.tone
    RetroCard.objects.create(
        board=board,
        column=column,
        author=participant,
        text=text,
        pos_x=clean_x,
        pos_y=clean_y,
        tone=clean_tone,
    )
    return None


def move_card(board, participant, card, pos_x, pos_y, *, column=None):
    """Move a card on a canvas board and update its zone column."""
    if board.mode != RetroBoard.MODE_CANVAS:
        return "Verschieben ist nur im Flächenmodus möglich."
    if board.phase not in {RetroBoard.PHASE_COLLECT, RetroBoard.PHASE_GROUP}:
        return "Karten lassen sich nur beim Sammeln und Gruppieren verschieben."
    if board.phase == RetroBoard.PHASE_COLLECT and not can_change_card(board, participant, card):
        return "Du darfst diese Karte nicht verschieben."
    clean_x, clean_y = clamp_canvas_position(pos_x, pos_y)
    target_column = column or zone_column_for_position(board, clean_x, clean_y) or card.column
    card.pos_x = clean_x
    card.pos_y = clean_y
    card.column = target_column
    card.save(update_fields=["pos_x", "pos_y", "column"])
    return None


def set_card_tone(board, participant, card, tone):
    if board.mode != RetroBoard.MODE_CANVAS:
        return "Farben lassen sich nur im Flächenmodus wählen."
    if board.phase not in {RetroBoard.PHASE_COLLECT, RetroBoard.PHASE_GROUP}:
        return "Farben lassen sich nur beim Sammeln und Gruppieren ändern."
    if not can_change_card(board, participant, card):
        return "Du darfst diese Karte nicht ändern."
    card.tone = _tone(tone)
    card.save(update_fields=["tone"])
    return None


CURSOR_TTL_SECONDS = 12


def _cursor_cache_key(board_id, participant_id):
    return f"retro-canvas-cursor:{board_id}:{participant_id}"


def update_canvas_cursor(board, participant, pos_x, pos_y):
    """Store a participant's latest canvas cursor position under its own cache key (no read-modify-write)."""
    if board.mode != RetroBoard.MODE_CANVAS:
        return
    try:
        x = max(0, min(int(round(float(pos_x))), CANVAS_WIDTH))
        y = max(0, min(int(round(float(pos_y))), CANVAS_HEIGHT))
    except (TypeError, ValueError):
        return
    name = participant_name(participant)
    cache.set(
        _cursor_cache_key(board.pk, participant.pk),
        {
            "name": name,
            "initials": initials(name),
            "x": x,
            "y": y,
            "ts": time.time(),
        },
        timeout=CURSOR_TTL_SECONDS,
    )


def canvas_live_state(board, participant):
    """Lightweight JSON snapshot for canvas live sync: card positions and active participant cursors."""
    now = time.time()
    other_ids = list(board.participants.exclude(pk=participant.pk).values_list("pk", flat=True))
    key_to_pid = {_cursor_cache_key(board.pk, pid): str(pid) for pid in other_ids}
    cached = cache.get_many(list(key_to_pid.keys())) if key_to_pid else {}
    cursors = [
        {
            "id": key_to_pid[key],
            "name": data["name"],
            "initials": data["initials"],
            "x": data["x"],
            "y": data["y"],
        }
        for key, data in cached.items()
        if isinstance(data, dict) and now - data.get("ts", 0) <= CURSOR_TTL_SECONDS
    ]
    positions = [
        {
            "id": card.pk,
            "x": card.pos_x if card.pos_x is not None else 60,
            "y": card.pos_y if card.pos_y is not None else 80,
            "tone": card.tone or card.column.tone,
            "column_id": card.column_id,
        }
        for card in board.cards.filter(group__isnull=True).select_related("column")
    ]
    return {
        "version": board_version(board),
        "phase": board.phase,
        "positions": positions,
        "cursors": cursors,
    }


def can_change_card(board, participant, card):
    """Authors change their own cards; the owner others' only once they are revealed, so a hidden
    card is never overwritten unseen. Which phase allows changes is the caller's check."""
    if card.author_id == participant.pk:
        return True
    hidden = board.phase == RetroBoard.PHASE_COLLECT and board.hide_cards
    return board.owner_id == participant.user_id and not hidden


@transaction.atomic
def group_card(card, target):
    """Stack ``card`` (and whatever was stacked under it) under ``target``'s group; their votes move
    to the group's top card, which is what gets voted on."""
    root = target.group or target
    if root.pk == card.pk:
        return
    members = RetroCard.objects.filter(Q(pk=card.pk) | Q(group=card))
    RetroVote.objects.filter(card__in=members).update(card=root)
    members.update(group=root)


@transaction.atomic
def ungroup_card(card):
    """Takes a card out of its group; a group's top card hands the group to its oldest member."""
    if card.group_id:
        RetroCard.objects.filter(pk=card.pk).update(group=None)
        return
    members = list(card.grouped_cards.order_by("created_at", "id"))
    if members:
        new_root, rest = members[0], members[1:]
        RetroCard.objects.filter(pk__in=[member.pk for member in rest]).update(group=new_root)
        RetroCard.objects.filter(pk=new_root.pk).update(group=None)
        RetroVote.objects.filter(card=card).update(card=new_root)


# ---- votes --------------------------------------------------------------------------------------------


def votes_left(board, participant):
    return max(board.votes_per_person - participant.votes.filter(card__board=board).count(), 0)


@transaction.atomic
def vote(board, participant, card, delta):
    RetroParticipant.objects.select_for_update().filter(pk=participant.pk).first()
    if board.phase != RetroBoard.PHASE_VOTE:
        return "Abstimmen geht nur in der Abstimmungsphase."
    card = card.group or card
    own = participant.votes.filter(card=card)
    if delta < 0:
        first = own.first()
        if first:
            first.delete()
        return None
    if votes_left(board, participant) == 0:
        return "Du hast alle Stimmen vergeben."
    if own.count() >= board.votes_per_card:
        return "Mehr Stimmen gehen auf diese Karte nicht."
    RetroVote.objects.create(card=card, participant=participant)
    return None


# ---- owner actions ------------------------------------------------------------------------------------


def set_phase(board, phase):
    if phase in PHASES:
        board.phase = phase
        board.presented_card = None
        board.timer_ends_at = None
        board.save(update_fields=["phase", "presented_card", "timer_ends_at", "updated_at"])


def start_timer(board, minutes):
    board.timer_minutes = minutes
    board.timer_ends_at = timezone.now() + timedelta(minutes=minutes)
    board.save(update_fields=["timer_minutes", "timer_ends_at", "updated_at"])


MAX_TIMER_MINUTES = 60


def extend_timer(board):
    """One more minute; a timer that already ran out starts again from now. Never more than an
    hour from now, like the timer itself."""
    if board.timer_ends_at is None:
        return
    now = timezone.now()
    board.timer_ends_at = min(
        max(board.timer_ends_at, now) + timedelta(minutes=1), now + timedelta(minutes=MAX_TIMER_MINUTES)
    )
    board.save(update_fields=["timer_ends_at", "updated_at"])


def stop_timer(board):
    board.timer_ends_at = None
    board.save(update_fields=["timer_ends_at", "updated_at"])


def present_card(board, card):
    """Whatever was presented before counts as discussed once the owner moves on (forward, back or
    closing); a wrong tick is undone with `set_discussed`."""
    if board.presented_card_id:
        RetroCard.objects.filter(pk=board.presented_card_id).update(discussed=True)
    board.presented_card = (card.group or card) if card else None
    board.save(update_fields=["presented_card", "updated_at"])


def set_discussed(card, discussed):
    RetroCard.objects.filter(pk=card.group_id or card.pk).update(discussed=discussed)


def _renumber(columns):
    for position, column in enumerate(columns):
        column.position = position
    RetroColumn.objects.bulk_update(columns, ["position"])


def _tone(tone):
    return tone if tone in dict(RetroColumn.TONE_CHOICES) else "sand"


def add_column(board, after, title, tone):
    """Inserts a column right after ``after``."""
    columns = list(board.columns.all())
    if len(columns) >= MAX_COLUMNS:
        return f"Mehr als {MAX_COLUMNS} Spalten gehen nicht."
    column = RetroColumn.objects.create(board=board, title=title, tone=_tone(tone))
    columns.insert(columns.index(after) + 1, column)
    _renumber(columns)
    return None


def edit_column(column, title, tone):
    column.title, column.tone = title, _tone(tone)
    column.save(update_fields=["title", "tone"])


def move_column(board, column, delta):
    columns = list(board.columns.all())
    index = columns.index(column)
    if 0 <= index + delta < len(columns):
        columns[index], columns[index + delta] = columns[index + delta], columns[index]
        _renumber(columns)


def delete_column(board, column):
    """Deletes the column with its cards (and their votes); the last column stays."""
    if board.columns.count() <= 1:
        return "Eine Spalte muss bleiben."
    column.delete()
    return None


@transaction.atomic
def set_canvas_template(board, template_key):
    """Switch a canvas board's visual template while keeping all existing cards intact."""
    if board.mode != RetroBoard.MODE_CANVAS or template_key not in CANVAS_TEMPLATES:
        return "Ungültige Flächen-Vorlage."
    zones = CANVAS_TEMPLATES[template_key]["zones"]
    existing = list(board.columns.order_by("position", "id"))
    for index, zone in enumerate(zones):
        if index < len(existing):
            col = existing[index]
            col.title = zone["title"]
            col.tone = zone["tone"]
            col.position = index
            col.save(update_fields=["title", "tone", "position"])
        else:
            existing.append(
                RetroColumn.objects.create(
                    board=board, title=zone["title"], tone=zone["tone"], position=index
                )
            )
    if len(existing) > len(zones):
        extras = existing[len(zones) :]
        fallback = existing[0]
        RetroCard.objects.filter(column__in=extras).update(column=fallback)
        RetroColumn.objects.filter(pk__in=[col.pk for col in extras]).delete()
    board.canvas_template = template_key
    board.save(update_fields=["canvas_template", "updated_at"])
    # Re-map card columns to the new template's zones by position.
    for card in board.cards.filter(pos_x__isnull=False, pos_y__isnull=False):
        target = zone_column_for_position(board, card.pos_x, card.pos_y)
        if target and card.column_id != target.pk:
            card.column = target
            card.save(update_fields=["column"])
    return None


def renew_join_token(board):
    board.join_token = new_join_token()
    board.save(update_fields=["join_token", "updated_at"])


# ---- closing rating ------------------------------------------------------------------------------------

RATINGS = {
    1: "Verschwendete Zeit",
    2: "Eher wenig gebracht",
    3: "Okay",
    4: "Gut investiert",
    5: "Sehr wertvoll",
}


def set_icebreaker_answer(board, participant, text):
    if not board.icebreaker:
        return "Diese Retro hat keinen Icebreaker."
    if board.phase == RetroBoard.PHASE_DONE:
        return "Der Icebreaker lässt sich nach Abschluss nicht mehr ändern."
    participant.icebreaker_answer = text
    participant.save(update_fields=["icebreaker_answer"])
    return None


def rate(board, participant, score):
    if board.phase != RetroBoard.PHASE_DONE:
        return "Bewerten geht erst zum Abschluss."
    if score not in RATINGS:
        return "Bitte wähl eine Bewertung von 1 bis 5."
    participant.rating = score
    participant.save(update_fields=["rating"])
    return None


def rating_summary(board):
    """Totals only: how many gave each score and the average, never who gave which."""
    scores = list(board.participants.exclude(rating=None).values_list("rating", flat=True))
    counts = {score: scores.count(score) for score in RATINGS}
    return {
        "count": len(scores),
        "average": sum(scores) / len(scores) if scores else None,
        "counts": counts,
    }


# ---- actions -----------------------------------------------------------------------------------------


def take_action_as_task(action, user):
    """A Lunora user turns an action into their own task; it then counts as theirs."""
    task = Task.objects.create(
        user=user,
        title=action.title[: Task._meta.get_field("title").max_length],
        description=action.description,
    )
    action.task = task
    if action.assignee_id is None:
        action.assignee = action.board.participants.filter(user=user).first()
    action.save(update_fields=["task", "assignee"])
    return task


def reviewable_actions(board):
    """Actions a board's participants may tick off: its own and those of the retro it follows up on."""
    return RetroAction.objects.filter(board_id__in=[board.pk, board.previous_id]).select_related("board")


def set_action_done(action, done):
    """An action taken over as a task gets its state from the task, so only the others change."""
    if action.task_id:
        return "Der Stand kommt aus der Aufgabe."
    action.done = done
    action.save(update_fields=["done"])
    touch_board(action.board)
    return None


def action_done(action):
    return action.task.is_done if action.task_id else action.done


def save_as_note(board, user):
    topics = ranked_topics(board)
    lines = [f"# Retro: {board.title}", ""]
    if board.icebreaker:
        lines.append(f"**Icebreaker:** {board.icebreaker}")
        answers = [
            f"- {participant_name(person)}: {person.icebreaker_answer}"
            for person in board.participants.select_related("user__profile")
            if person.icebreaker_answer
        ]
        if answers:
            lines.extend(answers)
        lines.append("")
    for column in board.columns.all():
        lines.append(f"## {column.title}")
        for topic in (topic for topic in topics if topic["column_id"] == column.pk):
            votes = f" ({topic['votes']} Stimmen)" if topic["votes"] else ""
            lines.append(f"- {topic['text']}{votes}")
            lines.extend(f"  - {child}" for child in topic["children"])
        lines.append("")
    actions = list(board.actions.select_related("assignee__user__profile", "task"))
    if actions:
        lines.append("## Actions")
        for action in actions:
            mark = "x" if action_done(action) else " "
            owner = f" ({participant_name(action.assignee)})" if action.assignee else ""
            details = f" – {' '.join(action.description.split())}" if action.description else ""
            lines.append(f"- [{mark}] {action.title}{owner}{details}")
    totals = rating_summary(board)
    if totals["count"]:
        average = f"{totals['average']:.1f}".replace(".", ",")
        lines.extend(["", "## Bewertung", f"Ø {average} von 5 ({totals['count']} Bewertungen)"])
    return create_markdown_note(user, "\n".join(lines), f"Retro: {board.title}")


# ---- view model --------------------------------------------------------------------------------------


def ranked_topics(board):
    """Top-level cards with their grouped cards' texts and vote totals, most votes first."""
    cards = list(board.cards.annotate(vote_count=Count("votes")).order_by("created_at", "id"))
    children = defaultdict(list)
    for card in cards:
        if card.group_id:
            children[card.group_id].append(card.text)
    topics = [
        {
            "id": card.pk,
            "text": card.text,
            "children": children[card.pk],
            "votes": card.vote_count,
            "column_id": card.column_id,
            "discussed": card.discussed,
            "pos_x": card.pos_x,
            "pos_y": card.pos_y,
            "tone": card.tone,
        }
        for card in cards
        if not card.group_id
    ]
    topics.sort(key=lambda topic: -topic["votes"])
    return topics


def board_context(board, participant):
    is_owner = board.owner_id == participant.user_id
    phase = board.phase
    revealed = phase != RetroBoard.PHASE_COLLECT or not board.hide_cards
    votes_shown = phase in {RetroBoard.PHASE_DISCUSS, RetroBoard.PHASE_DONE} or not board.hide_votes
    participants = list(board.participants.select_related("user__profile"))
    names = {item.pk: participant_name(item) for item in participants}
    cards = list(board.cards.annotate(vote_count=Count("votes")).order_by("created_at", "id"))
    my_votes = defaultdict(int)
    for card_id in participant.votes.filter(card__board=board).values_list("card_id", flat=True):
        my_votes[card_id] += 1
    # Who voted how often per card; only named once votes are shown and the board isn't anonymous.
    voters = defaultdict(lambda: defaultdict(int))
    vote_counts = defaultdict(int)
    for card_id, voter_id in RetroVote.objects.filter(card__board=board).values_list(
        "card_id", "participant_id"
    ):
        voters[card_id][voter_id] += 1
        vote_counts[voter_id] += 1
    show_voters = votes_shown and not board.anonymous
    show_authors = phase != RetroBoard.PHASE_COLLECT and not board.anonymous
    children = defaultdict(list)
    for card in cards:
        if card.group_id:
            children[card.group_id].append(card)

    def card_item(card):
        own = card.author_id == participant.pk
        visible = own or revealed
        return {
            "id": card.pk,
            "text": card.text if visible else "",
            "hidden": not visible,
            "own": own,
            "can_change": can_change_card(board, participant, card),
            # Authors show from grouping on, and never on anonymous boards.
            "author": names.get(card.author_id, "") if show_authors else "",
            "votes": card.vote_count if votes_shown else None,
            "my_votes": my_votes[card.pk],
            "voters": ", ".join(
                f"{names.get(voter_id, '?')} ×{count}" if count > 1 else names.get(voter_id, "?")
                for voter_id, count in voters[card.pk].items()
            )
            if show_voters
            else "",
            "children": [card_item(child) for child in children[card.pk]],
            "column_id": card.column_id,
            "discussed": card.discussed,
            "pos_x": card.pos_x,
            "pos_y": card.pos_y,
            "tone": card.tone,
        }

    tops = [card_item(card) for card in cards if not card.group_id]
    columns = []
    for column in board.columns.all():
        column_cards = [item for item in tops if item["column_id"] == column.pk]
        if votes_shown and phase in {RetroBoard.PHASE_DISCUSS, RetroBoard.PHASE_DONE}:
            column_cards.sort(key=lambda item: -item["votes"])
        columns.append({"id": column.pk, "title": column.title, "tone": column.tone, "cards": column_cards})

    ranked = sorted(tops, key=lambda item: -(item["votes"] or 0)) if votes_shown else tops
    presented = None
    if board.presented_card_id and phase == RetroBoard.PHASE_DISCUSS:
        order = [item["id"] for item in ranked]
        if board.presented_card_id in order:
            index = order.index(board.presented_card_id)
            column = next(column for column in columns if column["id"] == ranked[index]["column_id"])
            presented = {
                **ranked[index],
                "column": column["title"],
                "column_tone": column["tone"],
                "number": index + 1,
                "total": len(order),
                "previous_id": order[index - 1] if index > 0 else None,
                "next_id": order[index + 1] if index + 1 < len(order) else None,
            }
    card_counts = defaultdict(int)
    for card in cards:
        card_counts[card.author_id] += 1
    actions = [
        {
            "id": action.pk,
            "title": action.title,
            "description": action.description,
            "assignee_id": action.assignee_id,
            "assignee": names.get(action.assignee_id, ""),
            "has_task": action.task_id is not None,
            "done": action_done(action),
            "can_take": (
                participant.user_id is not None
                and action.task_id is None
                and action.assignee_id in {None, participant.pk}
            ),
        }
        for action in board.actions.select_related("task")
    ]
    # Reviewed while collecting: what the retro this one follows up on decided.
    previous_actions = None
    if board.previous_id and phase == RetroBoard.PHASE_COLLECT:
        previous_actions = [
            {
                "id": action.pk,
                "title": action.title,
                "description": action.description,
                "assignee": participant_name(action.assignee) if action.assignee else "",
                "has_task": action.task_id is not None,
                "done": action_done(action),
            }
            for action in board.previous.actions.select_related("task", "assignee__user__profile")
        ]
    # Results show only to those who rated themselves, so nobody is nudged by the others' scores.
    rating = None
    if phase == RetroBoard.PHASE_DONE:
        totals = rating_summary(board)
        shown = participant.rating is not None
        rating = {
            "mine": participant.rating,
            "shown": shown,
            "count": totals["count"],
            "average": totals["average"] if shown else None,
            "options": [
                {
                    "score": score,
                    "label": label,
                    "count": totals["counts"][score] if shown else None,
                    "share": round(100 * totals["counts"][score] / totals["count"]) if shown else 0,
                }
                for score, label in RATINGS.items()
            ],
        }
    left_cards = cards_left(board, participant)
    left_votes = votes_left(board, participant)
    canvas_zones = []
    canvas_cards = []
    if board.mode == RetroBoard.MODE_CANVAS:
        spec = canvas_template_spec(board.canvas_template)
        db_columns = list(board.columns.all())
        col_by_id = {col.pk: col for col in db_columns}
        for index, col_dict in enumerate(columns):
            zone = spec["zones"][index] if index < len(spec["zones"]) else spec["zones"][0]
            canvas_zones.append(
                {
                    "id": col_dict["id"],
                    "key": zone["key"],
                    "title": col_dict["title"],
                    "tone": col_dict["tone"],
                    "count": len(col_dict["cards"]),
                    "x": zone["x"],
                    "y": zone["y"],
                    "w": zone["w"],
                    "h": zone["h"],
                }
            )
            for card_dict in col_dict["cards"]:
                card_dict["tone"] = card_dict.get("tone") or col_dict["tone"]
                card_dict["column_id"] = col_dict["id"]
                card_dict["column_title"] = col_dict["title"]
                if card_dict.get("pos_x") is None or card_dict.get("pos_y") is None:
                    card_dict["pos_x"], card_dict["pos_y"] = default_position_for_column(
                        board, col_by_id[col_dict["id"]]
                    )
                card_dict["can_move"] = (phase == RetroBoard.PHASE_COLLECT and card_dict["can_change"]) or (
                    phase == RetroBoard.PHASE_GROUP
                )
                card_dict["can_color"] = (
                    phase in {RetroBoard.PHASE_COLLECT, RetroBoard.PHASE_GROUP} and card_dict["can_change"]
                )
                canvas_cards.append(card_dict)

    return {
        "board": board,
        "is_owner": is_owner,
        "is_canvas": board.mode == RetroBoard.MODE_CANVAS,
        "canvas_width": CANVAS_WIDTH,
        "canvas_height": CANVAS_HEIGHT,
        "canvas_zones": canvas_zones,
        "canvas_cards": canvas_cards,
        "icebreaker_answers": [
            {
                "id": person.pk,
                "name": names[person.pk],
                "initials": initials(names[person.pk]),
                "answer": person.icebreaker_answer,
                "is_me": person.pk == participant.pk,
            }
            for person in participants
            if person.icebreaker_answer
        ],
        "me": participant,
        "phases": [
            {
                "key": key,
                "label": label,
                "current": key == phase,
                "done": PHASES.index(key) < PHASES.index(phase),
            }
            for key, label in RetroBoard.PHASE_CHOICES
        ],
        "next_phase": PHASES[PHASES.index(phase) + 1] if phase != RetroBoard.PHASE_DONE else None,
        "columns": columns,
        "ranked": ranked,
        "top_three": ranked[:3] if votes_shown else [],
        "presented": presented,
        "cards_left": left_cards,
        "votes_left": left_votes,
        "participants": [
            {
                "id": item.pk,
                "name": names[item.pk],
                "initials": initials(names[item.pk]),
                "is_guest": item.user_id is None,
                "is_me": item.pk == participant.pk,
                "is_owner": item.user_id == board.owner_id,
                # Progress without content: how many cards someone wrote and votes they gave.
                "cards": card_counts[item.pk],
                "votes": vote_counts[item.pk],
            }
            for item in participants
        ],
        "actions": actions,
        "handover_candidates": [
            {"id": item.pk, "name": names[item.pk]}
            for item in participants
            if item.user_id is not None and item.user_id != board.owner_id
        ],
        "previous_actions": previous_actions,
        "rating": rating,
        "card_count": len(cards),
        "vote_count": sum(vote_counts.values()),
        "topic_count": len(tops),
        "discussed_count": sum(item["discussed"] for item in tops),
    }
