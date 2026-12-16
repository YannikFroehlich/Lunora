from django.contrib import messages as django_messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.db.models import Count
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from app.models import PokerRound, PokerSession, TaskList
from app.services import poker
from app.services.audit_log import client_ip
from app.services.system_settings import disabled_feature_response, feature_enabled
from app.services.throttle import count_hit
from app.views.navigation import posted_id

TITLE_MAX_LENGTH = PokerSession._meta.get_field("title").max_length
ROUND_TITLE_MAX_LENGTH = PokerRound._meta.get_field("title").max_length
GUEST_NAME_MAX_LENGTH = 60
ACTIONS_PER_MINUTE = 120
JOINS_PER_HOUR = 30

OWNER_FORMS = {
    "poker_reveal",
    "poker_reset",
    "poker_round_add",
    "poker_round_select",
    "poker_round_delete",
    "poker_import_tickets",
    "poker_apply_points",
    "poker_link_renew",
    "poker_delete",
}


def _private(response):
    response["Referrer-Policy"] = "same-origin"
    response["X-Robots-Tag"] = "noindex, nofollow"
    response["Cache-Control"] = "private, no-cache"
    return response


def _text(request, name, max_length):
    return " ".join(request.POST.get(name, "").split())[:max_length]


@login_required
def poker_sessions(request):
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools")

    if request.method == "POST" and request.POST.get("form_name") == "poker_create":
        title = _text(request, "title", TITLE_MAX_LENGTH)
        if not title:
            django_messages.error(request, "Der Titel darf nicht leer sein.")
            return redirect("poker_sessions")
        deck = request.POST.get("deck", PokerSession.DECK_FIBONACCI)
        if deck not in dict(PokerSession.DECK_CHOICES):
            deck = PokerSession.DECK_FIBONACCI
        project_id = posted_id(request, "project_id")
        project = TaskList.objects.filter(pk=project_id, owner=request.user).first() if project_id else None
        session = poker.create_session(request.user, title, deck=deck, project=project)
        if project and request.POST.get("import_open") == "1":
            poker.import_tickets(session, request.user, project_id=project.pk, only_unestimated=True)
        django_messages.success(request, f"Planning Poker „{session.title}“ erstellt.")
        return redirect("poker_session", session_id=session.pk)

    sessions = list(
        poker.accessible_poker_sessions(request.user).annotate(
            round_count=Count("rounds", distinct=True),
            participant_count=Count("participants", distinct=True),
        )
    )
    projects = list(TaskList.objects.filter(owner=request.user, key__gt="").order_by("name"))
    return render(
        request,
        "app/tools/poker_list.html",
        {
            "sessions": sessions,
            "deck_choices": PokerSession.DECK_CHOICES,
            "projects": projects,
            "title_max_length": TITLE_MAX_LENGTH,
        },
    )


def poker_join(request, token):
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools")
    session = get_object_or_404(PokerSession.objects.select_related("owner__profile"), join_token=token)

    if request.user.is_authenticated:
        poker.join_session_as_user(session, request.user)
        return _private(redirect("poker_session", session_id=session.pk))

    existing = poker.participant_for_request(request, session)
    if existing is not None:
        return _private(redirect("poker_session", session_id=session.pk))

    error = ""
    if request.method == "POST":
        if count_hit(f"poker-join:{client_ip(request)}", 3600) > JOINS_PER_HOUR:
            error = "Zu viele Beitrittsversuche. Bitte warte kurz."
        else:
            name = _text(request, "name", GUEST_NAME_MAX_LENGTH)
            if not name:
                error = "Bitte gib deinen Namen ein."
            else:
                spectator = request.POST.get("is_spectator") == "1"
                poker.join_session_as_guest(request, session, name, is_spectator=spectator)
                return _private(redirect("poker_session", session_id=session.pk))

    return _private(
        render(
            request,
            "app/tools/poker_join.html",
            {
                "session": session,
                "error": error,
                "name_max_length": GUEST_NAME_MAX_LENGTH,
            },
        )
    )


def poker_session(request, session_id):
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools")
    session = get_object_or_404(
        PokerSession.objects.select_related("owner__profile", "project", "active_round"),
        pk=session_id,
    )
    participant = poker.participant_for_request(request, session)
    if participant is None:
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        raise Http404("Session nicht gefunden.")

    is_owner = request.user.is_authenticated and session.owner_id == request.user.pk

    if request.method == "GET" and request.GET.get("export") == "csv":
        csv_body = poker.export_session_csv(session)
        response = HttpResponse(csv_body, content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="planning-poker-{session.pk}.csv"'
        return _private(response)

    if request.method == "POST":
        form_name = request.POST.get("form_name", "")
        if count_hit(f"poker-action:{participant.pk}", 60) > ACTIONS_PER_MINUTE:
            django_messages.error(request, "Zu viele Aktionen. Bitte warte einen Moment.")
            return _private(redirect("poker_session", session_id=session.pk))
        if form_name in OWNER_FORMS and not is_owner:
            raise Http404("Nicht erlaubt.")

        if form_name == "poker_vote":
            active = session.active_round
            if active is None:
                django_messages.error(request, "Es ist noch keine Runde aktiv.")
            else:
                err = poker.cast_vote(session, active, participant, request.POST.get("value", ""))
                if err:
                    django_messages.error(request, err)
        elif form_name == "poker_toggle_spectator":
            is_spec = poker.toggle_spectator(session, participant)
            django_messages.info(
                request,
                "Du schaust jetzt als Zuschauer zu." if is_spec else "Du stimmst jetzt wieder mit ab.",
            )
        elif form_name == "poker_reveal":
            if session.active_round is not None:
                poker.reveal_round(session, session.active_round)
        elif form_name == "poker_reset":
            if session.active_round is not None:
                poker.reset_round(session, session.active_round)
        elif form_name == "poker_round_add":
            title = _text(request, "title", ROUND_TITLE_MAX_LENGTH)
            description = (request.POST.get("description") or "").strip()[:2000]
            if not title:
                django_messages.error(request, "Bitte gib einen Titel für die Runde an.")
            else:
                round_obj, err = poker.add_round(session, title, description=description)
                if err:
                    django_messages.error(request, err)
                elif round_obj is not None:
                    poker.select_round(session, round_obj.pk)
        elif form_name == "poker_round_select":
            rid = posted_id(request, "round_id")
            if rid:
                poker.select_round(session, rid)
        elif form_name == "poker_round_delete":
            rid = posted_id(request, "round_id")
            if rid:
                poker.delete_round(session, rid)
        elif form_name == "poker_import_tickets":
            project_id = posted_id(request, "project_id")
            sprint_raw = (request.POST.get("sprint_id") or "").strip()
            sprint_id = "backlog" if sprint_raw == "backlog" else posted_id(request, "sprint_id")
            only_unestimated = request.POST.get("only_unestimated") == "1"
            count = poker.import_tickets(
                session,
                request.user,
                project_id=project_id,
                sprint_id=sprint_id,
                only_unestimated=only_unestimated,
            )
            if count:
                django_messages.success(request, f"{count} Ticket(s) in die Session übernommen.")
            else:
                django_messages.info(request, "Keine passenden neuen Tickets gefunden.")
        elif form_name == "poker_apply_points":
            active = session.active_round
            if active is not None:
                err = poker.apply_story_points(
                    session,
                    request.user,
                    active,
                    request.POST.get("story_points", ""),
                    final_label=_text(request, "final_estimate", 16),
                )
                if err:
                    django_messages.error(request, err)
                else:
                    django_messages.success(request, "Story Points gespeichert.")
        elif form_name == "poker_link_renew":
            poker.renew_join_token(session)
            django_messages.success(request, "Neuer Einladungslink erstellt.")
        elif form_name == "poker_delete":
            session.delete()
            django_messages.success(request, "Planning-Poker-Session gelöscht.")
            return redirect("poker_sessions")

        return _private(redirect("poker_session", session_id=session.pk))

    context = poker.session_context(session, participant, request.user)
    context["join_url"] = request.build_absolute_uri(reverse("poker_join", args=[session.join_token]))
    context["round_title_max_length"] = ROUND_TITLE_MAX_LENGTH
    return _private(render(request, "app/tools/poker_session.html", context))
