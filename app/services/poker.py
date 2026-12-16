"""Planning Poker domain logic (LUNORA-126): sessions, guests, decks, hidden voting, stats,
Lunora ticket import and 1-click Story Points write-back."""

import csv
import io
import secrets
from statistics import median as _median

from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

from app.models import (
    PokerParticipant,
    PokerRound,
    PokerSession,
    PokerVote,
    Sprint,
    Task,
    TaskList,
    TicketEvent,
)
from app.services.notes import display_name
from app.services.tasks import visible_tasks

DECKS = {
    PokerSession.DECK_FIBONACCI: ["0", "1", "2", "3", "5", "8", "13", "21", "?", "☕"],
    PokerSession.DECK_MODIFIED: ["0", "0.5", "1", "2", "3", "5", "8", "13", "20", "40", "100", "?", "☕"],
    PokerSession.DECK_TSHIRT: ["XS", "S", "M", "L", "XL", "XXL", "?", "☕"],
}

TSHIRT_TO_POINTS = {
    "XS": 1,
    "S": 2,
    "M": 3,
    "L": 5,
    "XL": 8,
    "XXL": 13,
}

GUEST_SESSION_KEY = "poker_guest_tokens"
MAX_ROUNDS_PER_SESSION = 100


def deck_cards(deck):
    return list(DECKS.get(deck, DECKS[PokerSession.DECK_FIBONACCI]))


def participant_name(participant):
    if participant.user_id:
        return display_name(participant.user)
    return participant.guest_name or f"Gast #{participant.pk}"


def initials(name):
    parts = [part for part in (name or "").split() if part]
    if not parts:
        return "?"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[-1][0]).upper()


def accessible_poker_sessions(user):
    """Sessions the signed-in user owns or joined as a participant."""
    if not getattr(user, "is_authenticated", False):
        return PokerSession.objects.none()
    participant_ids = PokerParticipant.objects.filter(user=user).values("session_id")
    return PokerSession.objects.filter(Q(owner=user) | Q(pk__in=participant_ids)).select_related(
        "owner__profile", "project", "active_round"
    )


def create_session(owner, title, deck=PokerSession.DECK_FIBONACCI, project=None):
    if deck not in DECKS:
        deck = PokerSession.DECK_FIBONACCI
    with transaction.atomic():
        session = PokerSession.objects.create(
            owner=owner,
            title=title,
            deck=deck,
            project=project,
        )
        PokerParticipant.objects.create(session=session, user=owner)
    return session


def renew_join_token(session):
    session.join_token = secrets.token_urlsafe(24)
    session.save(update_fields=["join_token", "updated_at"])
    return session.join_token


def join_session_as_user(session, user, *, is_spectator=False):
    participant, created = PokerParticipant.objects.get_or_create(
        session=session,
        user=user,
        defaults={"is_spectator": bool(is_spectator)},
    )
    if not created and is_spectator and not participant.is_spectator:
        participant.is_spectator = True
        participant.save(update_fields=["is_spectator"])
    return participant


def join_session_as_guest(request, session, name, *, is_spectator=False):
    tokens = dict(request.session.get(GUEST_SESSION_KEY) or {})
    existing_token = tokens.get(str(session.pk))
    if existing_token:
        existing = session.participants.filter(user__isnull=True, guest_token=existing_token).first()
        if existing is not None:
            existing.guest_name = name
            existing.is_spectator = bool(is_spectator)
            existing.save(update_fields=["guest_name", "is_spectator"])
            return existing
    token = secrets.token_urlsafe(24)
    participant = PokerParticipant.objects.create(
        session=session,
        guest_token=token,
        guest_name=name,
        is_spectator=bool(is_spectator),
    )
    tokens[str(session.pk)] = token
    request.session[GUEST_SESSION_KEY] = tokens
    request.session.modified = True
    return participant


def participant_for_request(request, session):
    """Resolve the current viewer's participant row (signed-in user or guest cookie), or None."""
    if request.user.is_authenticated:
        if session.owner_id == request.user.pk:
            participant, _ = PokerParticipant.objects.get_or_create(session=session, user=request.user)
            return participant
        return session.participants.filter(user=request.user).first()
    tokens = request.session.get(GUEST_SESSION_KEY) or {}
    token = tokens.get(str(session.pk))
    if not token:
        return None
    return session.participants.filter(user__isnull=True, guest_token=token).first()


def _touch(session):
    PokerSession.objects.filter(pk=session.pk).update(updated_at=timezone.now())


def add_round(session, title, description="", task=None):
    if session.rounds.count() >= MAX_ROUNDS_PER_SESSION:
        return None, f"Eine Session kann höchstens {MAX_ROUNDS_PER_SESSION} Runden enthalten."
    max_pos = session.rounds.aggregate(m=Max("position"))["m"]
    next_pos = 0 if max_pos is None else max_pos + 1
    round_obj = PokerRound.objects.create(
        session=session,
        task=task,
        title=title,
        description=description,
        position=next_pos,
    )
    if session.active_round_id is None:
        session.active_round = round_obj
        session.save(update_fields=["active_round", "updated_at"])
    else:
        _touch(session)
    return round_obj, None


def import_tickets(session, user, *, project_id=None, sprint_id=None, only_unestimated=True):
    """Import visible Lunora tickets from a project or sprint as estimation rounds."""
    qs = (
        visible_tasks(user)
        .filter(task_list__isnull=False, is_done=False, archived_at__isnull=True, parent__isnull=True)
        .exclude(kind=Task.KIND_EPIC)
        .select_related("task_list")
        .order_by("position", "id")
    )
    if project_id:
        qs = qs.filter(task_list_id=project_id)
    if sprint_id == "backlog":
        qs = qs.filter(sprint__isnull=True)
    elif sprint_id:
        qs = qs.filter(sprint_id=sprint_id)
    if only_unestimated:
        qs = qs.filter(story_points__isnull=True)

    existing_task_ids = set(session.rounds.filter(task__isnull=False).values_list("task_id", flat=True))
    remaining = max(0, MAX_ROUNDS_PER_SESSION - session.rounds.count())
    created = 0
    max_pos = session.rounds.aggregate(m=Max("position"))["m"]
    next_pos = 0 if max_pos is None else max_pos + 1
    first_new = None
    for task in qs:
        if created >= remaining:
            break
        if task.pk in existing_task_ids:
            continue
        label = f"{task.key}: {task.title}" if task.key else task.title
        round_obj = PokerRound.objects.create(
            session=session,
            task=task,
            title=label[:180],
            description=(task.description or "")[:2000],
            position=next_pos,
        )
        if first_new is None:
            first_new = round_obj
        next_pos += 1
        created += 1
    if first_new is not None and session.active_round_id is None:
        session.active_round = first_new
        session.save(update_fields=["active_round", "updated_at"])
    elif created:
        _touch(session)
    return created


def select_round(session, round_id):
    round_obj = session.rounds.filter(pk=round_id).first()
    if round_obj is None:
        return None
    session.active_round = round_obj
    session.save(update_fields=["active_round", "updated_at"])
    return round_obj


def delete_round(session, round_id):
    round_obj = session.rounds.filter(pk=round_id).first()
    if round_obj is None:
        return False
    was_active = session.active_round_id == round_obj.pk
    round_obj.delete()
    if was_active:
        session.active_round = session.rounds.first()
        session.save(update_fields=["active_round", "updated_at"])
    else:
        _touch(session)
    return True


def cast_vote(session, round_obj, participant, value):
    if participant.is_spectator:
        return "Zuschauer können nicht abstimmen."
    if round_obj.state != PokerRound.STATE_VOTING:
        return "Diese Runde ist bereits aufgedeckt."
    cards = deck_cards(session.deck)
    if value not in cards:
        return "Ungültige Karte für dieses Deck."
    PokerVote.objects.update_or_create(
        round=round_obj,
        participant=participant,
        defaults={"value": value},
    )
    _touch(session)
    return None


def toggle_spectator(session, participant):
    participant.is_spectator = not participant.is_spectator
    participant.save(update_fields=["is_spectator"])
    if participant.is_spectator and session.active_round_id:
        active = session.active_round
        if active and active.state == PokerRound.STATE_VOTING:
            PokerVote.objects.filter(round=active, participant=participant).delete()
    _touch(session)
    return participant.is_spectator


def reveal_round(session, round_obj):
    round_obj.state = PokerRound.STATE_REVEALED
    round_obj.save(update_fields=["state", "updated_at"])
    _touch(session)
    return round_obj


def reset_round(session, round_obj):
    with transaction.atomic():
        round_obj.votes.all().delete()
        round_obj.state = PokerRound.STATE_VOTING
        round_obj.final_estimate = ""
        round_obj.save(update_fields=["state", "final_estimate", "updated_at"])
        _touch(session)
    return round_obj


def _numeric_value(card_value):
    if card_value in TSHIRT_TO_POINTS:
        return float(TSHIRT_TO_POINTS[card_value])
    try:
        return float(card_value)
    except (TypeError, ValueError):
        return None


def round_stats(round_obj, deck):
    """Summary stats for a revealed round; returns None while still voting so votes never leak."""
    if round_obj is None or round_obj.state != PokerRound.STATE_REVEALED:
        return None
    votes = list(round_obj.votes.select_related("participant__user__profile"))
    if not votes:
        return {
            "count": 0,
            "average": None,
            "median": None,
            "consensus": False,
            "suggested_points": None,
            "outlier_ids": set(),
            "distribution": [],
        }

    numeric = []
    counts = {}
    for vote in votes:
        counts[vote.value] = counts.get(vote.value, 0) + 1
        num = _numeric_value(vote.value)
        if num is not None:
            numeric.append((vote.participant_id, num))

    distinct_values = set(counts.keys())
    consensus = len(votes) >= 2 and len(distinct_values) == 1

    avg = round(sum(v for _, v in numeric) / len(numeric), 1) if numeric else None
    med = round(_median([v for _, v in numeric]), 1) if numeric else None
    suggested = None
    if med is not None:
        suggested = max(0, min(100, int(round(med))))

    outlier_ids = set()
    if len(numeric) >= 3:
        vals = [v for _, v in numeric]
        low, high = min(vals), max(vals)
        if low != high:
            for pid, v in numeric:
                if v == low or v == high:
                    outlier_ids.add(pid)

    deck_order = {card: idx for idx, card in enumerate(deck_cards(deck))}
    distribution = sorted(
        [{"value": val, "count": cnt} for val, cnt in counts.items()],
        key=lambda item: deck_order.get(item["value"], 999),
    )

    return {
        "count": len(votes),
        "average": avg,
        "median": med,
        "consensus": consensus,
        "suggested_points": suggested,
        "outlier_ids": outlier_ids,
        "distribution": distribution,
    }


def apply_story_points(session, user, round_obj, points_raw, final_label=""):
    """Write the consensus Story Points (0..100) back to the linked Lunora ticket (owner-only)."""
    if session.owner_id != user.pk:
        return "Nur die Sitzungsleitung kann Story Points übernehmen."
    try:
        points = int(str(points_raw).strip())
    except (TypeError, ValueError):
        return "Story Points müssen eine ganze Zahl zwischen 0 und 100 sein."
    if not (0 <= points <= 100):
        return "Story Points müssen zwischen 0 und 100 liegen."

    round_obj.final_estimate = (final_label or str(points))[:16]
    round_obj.applied_story_points = points
    round_obj.save(update_fields=["final_estimate", "applied_story_points", "updated_at"])

    if round_obj.task_id:
        task = visible_tasks(user).filter(pk=round_obj.task_id).first()
        if task is None:
            return "Kein Zugriff auf das verknüpfte Ticket."
        old_val = "" if task.story_points is None else str(task.story_points)
        if task.story_points != points:
            task.story_points = points
            task.save(update_fields=["story_points", "updated_at"])
            TicketEvent.objects.create(
                task=task,
                actor=user,
                field="story_points",
                old_value=old_val,
                new_value=str(points),
            )
    _touch(session)
    return None


def session_context(session, viewer_participant, request_user):
    """Build template/JSON context for the live poker table without leaking hidden votes."""
    rounds = list(session.rounds.select_related("task__task_list").order_by("position", "id"))
    active_round = session.active_round
    if active_round is None and rounds:
        active_round = rounds[0]
        session.active_round = active_round
        session.save(update_fields=["active_round"])

    participants = list(session.participants.select_related("user__profile").order_by("joined_at", "id"))
    is_revealed = bool(active_round and active_round.state == PokerRound.STATE_REVEALED)

    votes_by_pid = {}
    if active_round is not None:
        for vote in active_round.votes.all():
            votes_by_pid[vote.participant_id] = vote.value

    stats = round_stats(active_round, session.deck) if is_revealed else None
    outlier_ids = stats["outlier_ids"] if stats else set()

    seats = []
    voters_total = 0
    voters_voted = 0
    for p in participants:
        has_voted = p.pk in votes_by_pid
        if not p.is_spectator:
            voters_total += 1
            if has_voted:
                voters_voted += 1
        is_self = viewer_participant is not None and p.pk == viewer_participant.pk
        # Never expose another participant's vote value before reveal.
        visible_value = votes_by_pid.get(p.pk) if (is_revealed or is_self) else None
        name = participant_name(p)
        seats.append(
            {
                "id": p.pk,
                "name": name,
                "initials": initials(name),
                "is_owner": p.user_id == session.owner_id,
                "is_self": is_self,
                "is_spectator": p.is_spectator,
                "has_voted": has_voted,
                "value": visible_value,
                "is_outlier": is_revealed and p.pk in outlier_ids,
            }
        )

    my_vote = (
        votes_by_pid.get(viewer_participant.pk)
        if viewer_participant is not None and not viewer_participant.is_spectator
        else None
    )

    is_owner = bool(getattr(request_user, "is_authenticated", False) and session.owner_id == request_user.pk)
    projects = []
    sprints = []
    if is_owner:
        projects = list(TaskList.objects.filter(owner=request_user, key__gt="").order_by("name"))
        sprints = list(
            Sprint.objects.filter(
                owner=request_user, state__in=[Sprint.STATE_ACTIVE, Sprint.STATE_PLANNED]
            ).order_by("state", "name")
        )

    return {
        "session": session,
        "viewer": viewer_participant,
        "is_owner": is_owner,
        "cards": deck_cards(session.deck),
        "rounds": rounds,
        "active_round": active_round,
        "is_revealed": is_revealed,
        "seats": seats,
        "voters_total": voters_total,
        "voters_voted": voters_voted,
        "my_vote": my_vote,
        "stats": stats,
        "projects": projects,
        "sprints": sprints,
    }


def export_session_csv(session):
    """Export all rounds and estimation results of a Planning Poker session as CSV."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";")
    writer.writerow(["Runde", "Ticket", "Status", "Durchschnitt", "Median", "Ergebnis", "Story Points"])
    for r in session.rounds.select_related("task__task_list").order_by("position", "id"):
        stats = round_stats(r, session.deck) if r.state == PokerRound.STATE_REVEALED else None
        writer.writerow(
            [
                r.title,
                r.task.key if r.task_id and r.task.key else "",
                r.get_state_display(),
                "" if not stats or stats["average"] is None else str(stats["average"]).replace(".", ","),
                "" if not stats or stats["median"] is None else str(stats["median"]).replace(".", ","),
                r.final_estimate,
                "" if r.applied_story_points is None else str(r.applied_story_points),
            ]
        )
    return buffer.getvalue()
