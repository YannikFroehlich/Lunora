"""The ticket area's shared parts: which projects a user sees, the sidebar and the start page.

Projects are ``TaskList`` rows and tickets are numbered ``Task`` rows (see app/services/tasks.py);
the area is called "Tickets" in the UI, the models kept their old names.
"""

import re
from datetime import datetime, time, timedelta
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Case, CharField, Count, F, IntegerField, OuterRef, Q, Subquery, Sum, Value, When
from django.db.models.functions import Cast, Concat, Lower
from django.urls import reverse
from django.utils import timezone

from app.models import (
    Conversation,
    Profile,
    ProjectComponent,
    Release,
    SavedTicketFilter,
    Sprint,
    Task,
    TaskComment,
    TaskCommentReaction,
    TaskLabel,
    TaskList,
    TicketAttachment,
    TicketEvent,
    TicketLink,
    TicketStar,
)
from app.services.github_integration import card_pull, dev_items_context, with_pulls
from app.services.notes import (
    display_name,
    fill_placeholders,
    note_title,
    readable_note_ids,
    template_placeholders,
)
from app.services.tasks import (
    TICKET_KEY_PATTERN,
    TRACKED_FIELDS,
    project_timeline,
    task_participants,
    ticket_context,
    visible_tasks,
)
from app.services.ticket_markdown import (
    checklist_progress,
    render_ticket_markdown,
    visible_mention_map,
    visible_ticket_map,
)
from app.services.ticket_summary import summary_provider
from app.services.ticket_watchers import is_watching, watcher_people
from app.services.user_preferences import format_user_date, format_user_datetime, localtime_for_user


def visible_projects(user):
    """Projects the user owns or sees a ticket of, in the owner's order."""
    return TaskList.objects.filter(Q(owner=user) | Q(pk__in=visible_tasks(user).values("task_list_id")))


def scope_tickets(user, projects):
    """The tickets (numbered tasks, subtasks included) of these projects the user may see."""
    return visible_tasks(user).filter(
        task_list__in=[project.pk for project in projects], number__isnull=False
    )


def project_tickets(user, project):
    """The project's tickets (numbered tasks, subtasks included) the user may see."""
    return scope_tickets(user, [project])


def ticket_scope(user, params):
    """Which projects the board, backlog and timeline show: ?project=KEY (repeatable) picks some,
    none picked means all. ``single`` is the one picked project, if exactly one is."""
    projects = list(visible_projects(user))
    keys = {key.strip().upper() for key in params.getlist("project")}
    picked = [project for project in projects if project.key in keys]
    return {
        "projects": projects,
        "picked": picked,
        "shown": picked or projects,
        "single": picked[0] if len(picked) == 1 else None,
    }


# Query parameters a project chip keeps when it changes the picked projects.
SCOPE_KEEPS = ("group", "view", "sort", "scale", "start", "sprint", "markers")


def scope_chips(scope, params, *, has_default_filter=False):
    """The project chips above the board, backlog and timeline: each links to the same page with that
    project added to or taken out of the picked ones."""
    picked = [project.key for project in scope["picked"]]
    kept = [(name, params.get(name)) for name in SCOPE_KEEPS if params.get(name)]

    def query(keys):
        encoded = urlencode([*[("project", key) for key in keys], *kept])
        if not encoded and has_default_filter:
            return "?all=1"
        return "?" + encoded

    names = [project.name for project in scope["picked"]]
    return {
        # The phone's dropdown button (LUNORA-94): "Alle Projekte", one name, or "Lunora +2".
        "label": "Alle Projekte"
        if not names
        else names[0] + (f" +{len(names) - 1}" if len(names) > 1 else ""),
        "all_url": query([]),
        "all_on": not picked,
        "chips": [
            {
                "project": project,
                "on": project.key in picked,
                "url": query(
                    [key for key in picked if key != project.key]
                    if project.key in picked
                    else [*picked, project.key]
                ),
            }
            for project in scope["projects"]
        ],
        "hidden": [("project", key) for key in picked]
        + [(name, value) for name, value in kept if name in ("group", "sprint", "scale", "start", "markers")],
        "reset_url": query(picked),
        "query": urlencode([("project", key) for key in picked]),
    }


def mine_filter(user):
    """Tickets the user works on: assigned to them, or their own without an assignee."""
    return Q(assignee=user) | Q(user=user, assignee__isnull=True)


def starred_items(user):
    """The user's starred projects and tickets that they still have permission to see."""
    project_ids = set(visible_projects(user).values_list("pk", flat=True))
    task_ids = set(visible_tasks(user).filter(number__isnull=False).values_list("pk", flat=True))
    items = []
    stars = TicketStar.objects.filter(user=user).select_related("project", "task__task_list")
    for star in stars:
        if star.project_id and star.project_id in project_ids:
            project = star.project
            items.append(
                {
                    "kind": "project",
                    "project": project,
                    "key": project.key,
                    "title": project.name,
                    "url": f"{reverse('tickets_home')}?project={project.key}",
                    "overview_url": reverse("ticket_project", args=[project.key]),
                    "target_field": "project_id",
                    "target_id": project.pk,
                    "search_text": f"{project.key} {project.name}".lower(),
                }
            )
        elif star.task_id and star.task_id in task_ids:
            task = star.task
            items.append(
                {
                    "kind": "ticket",
                    "task": task,
                    "key": task.key,
                    "title": task.title,
                    "url": reverse("ticket_detail", args=[task.key]),
                    "target_field": "task_id",
                    "target_id": task.pk,
                    "search_text": f"{task.key} {task.title}".lower(),
                }
            )
    return items


def toggle_ticket_star(user, *, project_id=None, task_id=None):
    """Star or unstar a visible project or ticket for ``user``. Returns True if now starred,
    False if unstarred, or None when the target is missing or invisible."""
    if str(project_id or "").isdigit():
        project = visible_projects(user).filter(pk=int(project_id)).first()
        if project is None:
            return None
        deleted, _ = TicketStar.objects.filter(user=user, project=project).delete()
        if deleted:
            return False
        TicketStar.objects.create(user=user, project=project)
        return True
    if str(task_id or "").isdigit():
        task = visible_tasks(user).filter(pk=int(task_id), number__isnull=False).first()
        if task is None:
            return None
        deleted, _ = TicketStar.objects.filter(user=user, task=task).delete()
        if deleted:
            return False
        TicketStar.objects.create(user=user, task=task)
        return True
    return None


SAVED_FILTER_PARAM_KEYS = (
    "q",
    "person",
    "epic",
    "kind",
    "label",
    "priority",
    "status",
    "release",
    "blocked",
    "group",
    "hide_done",
)
MAX_SAVED_TICKET_FILTERS = 30


def extract_saved_filter_params(params):
    """Normalize board/backlog/timeline filter parameters from a QueryDict or dict."""
    if not params:
        return {}
    if hasattr(params, "getlist"):
        raw_projects = params.getlist("project")
    else:
        raw_projects = params.get("projects") or params.get("project") or []
        if isinstance(raw_projects, str):
            raw_projects = [raw_projects]
    projects = []
    seen = set()
    for key in raw_projects:
        clean = (key or "").strip().upper()
        if clean and clean not in seen:
            seen.add(clean)
            projects.append(clean)
    cleaned = {}
    if projects:
        cleaned["projects"] = projects
    for key in SAVED_FILTER_PARAM_KEYS:
        value = (params.get(key) or "").strip() if isinstance(params.get(key), str) else ""
        if not value:
            continue
        if key in ("blocked", "hide_done"):
            if value == "1":
                cleaned[key] = "1"
        elif key == "group":
            if value == "project":
                cleaned[key] = "project"
        else:
            cleaned[key] = value
    return cleaned


def saved_filter_query_string(params):
    """Build a URL query string from a saved filter's ``params`` dict."""
    if not isinstance(params, dict):
        return ""
    pairs = [("project", key) for key in (params.get("projects") or []) if key]
    for key in SAVED_FILTER_PARAM_KEYS:
        value = params.get(key)
        if value:
            pairs.append((key, str(value)))
    return urlencode(pairs)


def saved_ticket_filters(user, base_url, current_params=None):
    """All saved filters of ``user`` with URLs targeting ``base_url`` and active-state matching."""
    active_params = extract_saved_filter_params(current_params) if current_params is not None else None
    items = []
    for saved in SavedTicketFilter.objects.filter(user=user):
        normalized = extract_saved_filter_params(saved.params)
        query = saved_filter_query_string(normalized)
        url = f"{base_url}?{query}" if query else base_url
        items.append(
            {
                "filter": saved,
                "id": saved.pk,
                "name": saved.name,
                "is_default": saved.is_default,
                "params": normalized,
                "query": query,
                "url": url,
                "is_active": active_params is not None and bool(normalized) and active_params == normalized,
            }
        )
    return items


def save_ticket_filter(user, *, name, params=None, is_default=False, filter_id=None):
    """Create or rename a saved ticket filter for ``user``. Returns ``(saved_filter, error_message)``."""
    clean_name = (name or "").strip()
    if not clean_name:
        return None, "Bitte gib einen Namen für den Filter an."
    if len(clean_name) > 80:
        return None, "Der Filtername darf höchstens 80 Zeichen lang sein."

    with transaction.atomic():
        if filter_id is not None:
            saved = SavedTicketFilter.objects.filter(user=user, pk=filter_id).first()
            if saved is None:
                return None, "Dieser Filter wurde nicht gefunden."
            if (
                SavedTicketFilter.objects.filter(user=user, name__iexact=clean_name)
                .exclude(pk=saved.pk)
                .exists()
            ):
                return None, f"Es gibt bereits einen Filter mit dem Namen „{clean_name}“."
            saved.name = clean_name
            if params is not None:
                saved.params = extract_saved_filter_params(params)
            if is_default:
                SavedTicketFilter.objects.filter(user=user, is_default=True).exclude(pk=saved.pk).update(
                    is_default=False
                )
            saved.is_default = bool(is_default)
            saved.save()
            return saved, None

        if SavedTicketFilter.objects.filter(user=user).count() >= MAX_SAVED_TICKET_FILTERS:
            return None, f"Höchstens {MAX_SAVED_TICKET_FILTERS} gespeicherte Filter sind möglich."
        if SavedTicketFilter.objects.filter(user=user, name__iexact=clean_name).exists():
            return None, f"Es gibt bereits einen Filter mit dem Namen „{clean_name}“."
        clean_params = extract_saved_filter_params(params)
        if not clean_params:
            return None, "Aktiviere zuerst mindestens einen Filter, ein Projekt oder eine Gruppierung."
        if is_default:
            SavedTicketFilter.objects.filter(user=user, is_default=True).update(is_default=False)
        saved = SavedTicketFilter.objects.create(
            user=user, name=clean_name, params=clean_params, is_default=bool(is_default)
        )
        return saved, None


def toggle_default_ticket_filter(user, filter_id):
    """Toggle ``is_default`` on one of ``user``'s saved filters; returns the updated filter or None."""
    with transaction.atomic():
        saved = SavedTicketFilter.objects.filter(user=user, pk=filter_id).first()
        if saved is None:
            return None
        new_state = not saved.is_default
        if new_state:
            SavedTicketFilter.objects.filter(user=user, is_default=True).exclude(pk=saved.pk).update(
                is_default=False
            )
        saved.is_default = new_state
        saved.save(update_fields=["is_default", "updated_at"])
        return saved


def delete_ticket_filter(user, filter_id):
    """Delete one of ``user``'s saved filters. Returns True if deleted."""
    deleted, _ = SavedTicketFilter.objects.filter(user=user, pk=filter_id).delete()
    return bool(deleted)


def ticket_sidebar(user, project, active, base_url="", current_params=None):
    """The sidebar on every ticket page: the views with counts over all projects, every project with its
    open tickets (a link filters ``base_url``, the board by default), and the Eingang.

    ``project`` is the one in focus (picked alone or the page's own); it shows its overview and releases."""
    tickets = (
        visible_tasks(user).filter(number__isnull=False, parent__isnull=True).exclude(kind=Task.KIND_EPIC)
    )
    active_tickets = tickets.filter(archived_at__isnull=True)
    counts = active_tickets.aggregate(
        mine=Count("pk", filter=mine_filter(user) & Q(is_done=False)),
        overdue=Count("pk", filter=Q(is_done=False, due_at__lt=timezone.now())),
        done=Count("pk", filter=Q(is_done=True)),
    )
    counts["mine"] += (
        visible_tasks(user)
        .filter(
            number__isnull=False,
            parent__isnull=False,
            assignee=user,
            is_done=False,
            archived_at__isnull=True,
        )
        .count()
    )
    counts["archived"] = tickets.filter(archived_at__isnull=False).count()
    counts["inbox"] = (
        visible_tasks(user).filter(task_list__isnull=True, parent__isnull=True, is_done=False).count()
    )
    open_counts = dict(
        active_tickets.filter(is_done=False).order_by().values_list("task_list_id").annotate(Count("pk"))
    )
    starred = starred_items(user)
    starred_project_ids = {item["project"].pk for item in starred if item["kind"] == "project"}
    projects = list(visible_projects(user))
    for item in projects:
        item.open_count = open_counts.get(item.pk, 0)
        item.is_starred = item.pk in starred_project_ids
    return {
        "project": project,
        "active": active,
        "counts": counts,
        "projects": projects,
        "starred": starred,
        "saved_filters": saved_ticket_filters(user, base_url or reverse("tickets_home"), current_params),
        "base_url": base_url,
    }


def ticket_projects_context(user):
    """The projects page: one card per project with its open tickets and progress, and my open work."""
    tickets = visible_tasks(user).filter(number__isnull=False)
    stats = {
        row["task_list_id"]: row
        for row in tickets.order_by()
        .values("task_list_id")
        .annotate(
            total=Count("pk"),
            done=Count("pk", filter=Q(is_done=True)),
            overdue=Count("pk", filter=Q(is_done=False, due_at__lt=timezone.now())),
        )
    }
    cards = []
    for project in visible_projects(user):
        row = stats.get(project.pk, {"total": 0, "done": 0, "overdue": 0})
        cards.append(
            {
                "project": project,
                "total": row["total"],
                "open": row["total"] - row["done"],
                "overdue": row["overdue"],
                "percent": round(row["done"] * 100 / row["total"]) if row["total"] else 0,
            }
        )
    now = timezone.now()
    today = localtime_for_user(now, user).date()
    mine = (
        tickets.filter(mine_filter(user), is_done=False, parent__isnull=True)
        .exclude(kind=Task.KIND_EPIC)
        .select_related("task_list", "epic__task_list", "user__profile", "assignee__profile")
        .prefetch_related("labels")
    )
    work = sorted(
        (ticket_card(ticket, user, now) for ticket in mine),
        key=lambda card: (card["task"].due_at is None, card["task"].due_at, *_board_order(card)),
    )
    for card in work:
        due = card["task"].due_at
        card["relative"] = _relative_day(localtime_for_user(due, user).date(), today) if due else ""
    return {
        "cards": cards,
        "my_work": work[:8],
        "my_work_count": len(work),
        "inbox_open": visible_tasks(user)
        .filter(task_list__isnull=True, parent__isnull=True, is_done=False)
        .count(),
    }


BOARD_STAGES = list(Task.STATUS_CHOICES)
WIP_STAGES = [(value, name) for value, name in BOARD_STAGES if value != Task.STATUS_DONE]
WIP_STAGE_KEYS = {value for value, _name in WIP_STAGES}
PRIORITY_RANK = {Task.PRIORITY_HIGH: 0, Task.PRIORITY_MEDIUM: 1, Task.PRIORITY_LOW: 2, Task.PRIORITY_NONE: 3}


def user_wip_limits(user):
    """Return the user's configured positive per-column WIP limits for open board stages."""
    profile = getattr(user, "profile", None)
    raw = getattr(profile, "ticket_wip_limits", None)
    if not isinstance(raw, dict):
        return {}
    limits = {}
    for stage in WIP_STAGE_KEYS:
        val = raw.get(stage)
        if isinstance(val, int) and not isinstance(val, bool) and 1 <= val <= 99:
            limits[stage] = val
    return limits


def save_wip_limits(user, raw_limits):
    """Validate and persist per-column WIP limits (1..99; empty or 0 removes the limit)."""
    cleaned = {}
    for stage, _name in WIP_STAGES:
        raw = str(raw_limits.get(stage, "") or "").strip()
        if not raw or raw == "0":
            continue
        if not raw.isdigit():
            return None, "WIP-Limits müssen ganze Zahlen zwischen 1 und 99 sein."
        number = int(raw)
        if number < 1 or number > 99:
            return None, "WIP-Limits müssen zwischen 1 und 99 liegen."
        cleaned[stage] = number
    profile, _created = Profile.objects.get_or_create(user=user)
    profile.ticket_wip_limits = cleaned
    profile.save(update_fields=["ticket_wip_limits"])
    return cleaned, None


def _person(user):
    profile = getattr(user, "profile", None)
    image = getattr(profile, "profile_image", None)
    try:
        avatar_url = image.url if image else ""
    except ValueError:
        avatar_url = ""
    return {
        "id": user.pk,
        "username": user.username,
        "name": display_name(user),
        "initials": Conversation.initials_for_user(user),
        "avatar_url": avatar_url,
    }


def ticket_mention_candidates(task):
    """Active users who can see ``task``, sorted by display name, for @mention autocomplete."""
    user_ids = task_participants(task)
    if not user_ids:
        return []
    User = get_user_model()
    users = User.objects.filter(pk__in=user_ids, is_active=True).select_related("profile")
    candidates = [_person(person) for person in users]
    candidates.sort(key=lambda item: (item["name"].casefold(), item["username"].casefold()))
    return candidates


def ticket_card(ticket, user, now):
    """What a board card or backlog row shows of one ticket."""
    worker = ticket.assignee or ticket.user
    return {
        "task": ticket,
        "key": ticket.key,
        "title": ticket.title,
        "kind": "subtask" if ticket.parent_id else ticket.kind,
        "kind_label": ticket.kind_label,
        "status": ticket.status,
        "status_name": dict(Task.STATUS_CHOICES)[ticket.status],
        # Set only when a done ticket wasn't really done ("Duplikat", LUNORA-99).
        "resolution": ticket.resolution_label if ticket.is_undone_resolution else "",
        "priority": ticket.priority if ticket.priority != Task.PRIORITY_NONE else "",
        "priority_label": ticket.get_priority_display(),
        "story_points": ticket.story_points,
        "epic": ticket.epic,
        "component": ticket.component,
        "sprint": ticket.sprint,
        "is_archived": ticket.is_archived,
        "archived_label": format_user_date(ticket.archived_at, user) if ticket.archived_at else "",
        "due_label": format_user_date(ticket.due_at, user) if ticket.due_at else "",
        "is_overdue": bool(ticket.due_at and not ticket.is_done and ticket.due_at < now),
        "person": _person(worker),
        "labels": list(ticket.labels.all()),
        # Counts annotated by board_annotations (only the board's query has them).
        "subtask_total": getattr(ticket, "subtask_total", 0),
        "subtask_done": getattr(ticket, "subtask_done", 0),
        "checklist_done": (check_counts := checklist_progress(ticket.description))[0],
        "checklist_total": check_counts[1],
        "comment_count": getattr(ticket, "comment_count", 0),
        "pull": card_pull(ticket),
        "cover_url": (
            reverse("ticket_attachment", args=[cover_id, "inline"])
            if (cover_id := getattr(ticket, "cover_file_id", None))
            else ""
        ),
    }


def story_point_sums(tickets):
    """Story points of ``tickets`` in all and of the done ones (LUNORA-95). ``points_total`` is None
    when none is estimated, so a sprint without estimates shows no "0 Punkte"; a ticket that was
    closed without being done ("Duplikat", LUNORA-99) counts as not done."""
    total = done = 0
    estimated = False
    for ticket in tickets:
        if ticket.story_points is None:
            continue
        estimated = True
        total += ticket.story_points
        if ticket.is_done and not ticket.is_undone_resolution:
            done += ticket.story_points
    return {"points_total": total if estimated else None, "points_done": done}


def board_annotations(tickets):
    """Subtask progress, comment count and first image cover for board cards in the same query, and
    their pull requests in one more."""
    cover_subquery = (
        TicketAttachment.objects.filter(task_id=OuterRef("pk"), kind=TicketAttachment.KIND_IMAGE)
        .order_by("created_at", "id")
        .values("file_id")[:1]
    )
    return with_pulls(tickets).annotate(
        subtask_total=Count("subtasks", distinct=True),
        subtask_done=Count("subtasks", filter=Q(subtasks__is_done=True), distinct=True),
        comment_count=Count("comments", distinct=True),
        cover_file_id=Subquery(cover_subquery),
    )


# Status filter choices: one stage, or "Review & Test" for both of those stages together.
STATUS_FILTERS = {
    **dict(Task.STATUS_CHOICES),
    f"{Task.STATUS_IN_REVIEW},{Task.STATUS_IN_TEST}": "Review & Test",
}
# Filter parameters; any of them set means the list is filtered.
FILTER_KEYS = (
    "q",
    "person",
    "epic",
    "component",
    "kind",
    "label",
    "priority",
    "status",
    "release",
    "resolution",
    "blocked",
    "hide_done",
)


def board_filters(user, projects, params):
    """The board's and backlog's filters from the query string, with the choices they offer."""
    tickets = scope_tickets(user, projects).select_related("user__profile", "assignee__profile")
    people = {}
    for ticket in tickets:
        worker = ticket.assignee or ticket.user
        people.setdefault(worker.pk, worker)
    status = params.get("status") or ""
    filters = {
        "q": (params.get("q") or "").strip()[:100],
        "person": params.get("person") or "",
        "epic": params.get("epic") or "",
        "component": params.get("component") or "",
        "kind": params.get("kind") or "",
        "label": params.get("label") or "",
        "priority": params.get("priority") if params.get("priority") in dict(Task.PRIORITY_CHOICES) else "",
        "status": status if status in STATUS_FILTERS else "",
        "release": params.get("release") or "",
        "resolution": params.get("resolution")
        if params.get("resolution") in dict(Task.RESOLUTION_CHOICES)
        else "",
        "resolutions": Task.RESOLUTION_CHOICES,
        "blocked": "1" if params.get("blocked") == "1" else "",
        "hide_done": "1" if params.get("hide_done") == "1" else "",
        "people": [_person(person) for person in people.values()],
        "epics": tickets.filter(kind=Task.KIND_EPIC).order_by("number"),
        "components": ProjectComponent.objects.filter(
            project__in=[project.pk for project in projects]
        ).select_related("project"),
        "kinds": [(value, name) for value, name in Task.KIND_CHOICES if value != Task.KIND_EPIC],
        "labels": TaskLabel.objects.filter(tasks__in=tickets).distinct(),
        "priorities": [(value, name) for value, name in Task.PRIORITY_CHOICES if value != Task.PRIORITY_NONE],
        "statuses": list(STATUS_FILTERS.items()),
        "releases": Release.objects.filter(task_list__in=[project.pk for project in projects]).select_related(
            "task_list"
        ),
        "several_projects": len(projects) > 1,
    }
    # For the phone's folded filter bar; the search field stays visible there.
    filters["active_count"] = sum(bool(filters[key]) for key in FILTER_KEYS if key != "q")
    return filters


def is_filtered(filters):
    return any(filters[key] for key in FILTER_KEYS)


def filter_tickets(tickets, filters):
    if filters["q"]:
        query = filters["q"]
        match = TICKET_KEY_PATTERN.match(query)
        tickets = tickets.filter(
            Q(title__icontains=query)
            | Q(description__icontains=query)
            | (
                Q(task_list__key=match.group(1).upper(), number=int(match.group(2)))
                if match
                else Q(pk__in=[])
            )
        )
    if filters["person"].isdigit():
        person = int(filters["person"])
        tickets = tickets.filter(Q(assignee_id=person) | Q(user_id=person, assignee__isnull=True))
    if filters["epic"] == "none":
        tickets = tickets.filter(epic__isnull=True)
    elif filters["epic"].isdigit():
        tickets = tickets.filter(epic_id=int(filters["epic"]))
    if filters.get("component") == "none":
        tickets = tickets.filter(component__isnull=True)
    elif (filters.get("component") or "").isdigit():
        tickets = tickets.filter(component_id=int(filters["component"]))
    if filters["kind"] in dict(Task.KIND_CHOICES):
        tickets = tickets.filter(kind=filters["kind"])
    if filters["label"].isdigit():
        tickets = tickets.filter(labels__id=int(filters["label"]))
    if filters["priority"]:
        tickets = tickets.filter(priority=filters["priority"])
    if filters["status"]:
        tickets = tickets.filter(stage__in=filters["status"].split(","))
    if filters["release"] == "none":
        tickets = tickets.filter(release__isnull=True)
    elif filters["release"].isdigit():
        tickets = tickets.filter(release_id=int(filters["release"]))
    if filters.get("resolution") == Task.RESOLUTION_DONE:
        tickets = tickets.filter(is_done=True, resolution__in=("", Task.RESOLUTION_DONE))
    elif filters.get("resolution"):
        tickets = tickets.filter(is_done=True, resolution=filters["resolution"])
    if filters["blocked"]:
        tickets = tickets.filter(
            pk__in=TicketLink.objects.filter(kind=TicketLink.KIND_BLOCKS, from_task__is_done=False).values(
                "to_task_id"
            )
        )
    if filters.get("hide_done"):
        tickets = tickets.filter(is_done=False)
    return tickets


def ticket_timeline(user, projects, params):
    """The timeline view over ``projects`` with search/filters, archive exclusion and milestone markers."""
    filters = board_filters(user, projects, params)
    filtered = is_filtered(filters)
    base = (
        scope_tickets(user, projects)
        .filter(parent__isnull=True, archived_at__isnull=True)
        .select_related("task_list")
    )
    if filtered:
        matching_non_epics = list(filter_tickets(base.exclude(kind=Task.KIND_EPIC), filters).distinct())
        matched_epic_ids = {ticket.epic_id for ticket in matching_non_epics if ticket.epic_id}
        if filters["epic"] == "none":
            matching_epics = []
        else:
            epic_qs = base.filter(kind=Task.KIND_EPIC)
            if filters["hide_done"]:
                epic_qs = epic_qs.filter(is_done=False)
            if filters["epic"].isdigit():
                matching_epics = list(epic_qs.filter(pk=int(filters["epic"])))
            else:
                direct_epics = filter_tickets(epic_qs, filters).values_list("pk", flat=True)
                matching_epics = list(
                    epic_qs.filter(Q(pk__in=direct_epics) | Q(pk__in=matched_epic_ids)).distinct()
                )
        selected_ids = {ticket.pk for ticket in matching_epics} | {ticket.pk for ticket in matching_non_epics}
        ticket_qs = base.filter(pk__in=selected_ids)
    else:
        ticket_qs = base

    project_ids = [project.pk for project in projects]
    several_projects = len(projects) > 1
    raw_markers = []
    for release in Release.objects.filter(
        task_list_id__in=project_ids, release_date__isnull=False
    ).select_related("task_list"):
        prefix = f"{release.task_list.key} · " if several_projects else ""
        raw_markers.append(
            {
                "date": release.release_date,
                "kind": "release",
                "label": f"Release: {prefix}{release.name}",
            }
        )
    for sprint in visible_sprints(user):
        if sprint.start_date:
            raw_markers.append(
                {
                    "date": sprint.start_date,
                    "kind": "sprint-start",
                    "label": f"Sprint-Start: {sprint.name}",
                }
            )
        if sprint.end_date and not sprint.is_infinite:
            raw_markers.append(
                {
                    "date": sprint.end_date,
                    "kind": "sprint-end",
                    "label": f"Sprint-Ende: {sprint.name}",
                }
            )

    show_markers = params.get("markers") != "0"
    data = project_timeline(
        user,
        projects,
        params.get("start") or params.get("month"),
        params.get("scale"),
        ticket_qs=ticket_qs,
        markers=raw_markers,
    )
    active_filter_params = [(key, filters[key]) for key in FILTER_KEYS if filters[key]]
    if not show_markers:
        active_filter_params.append(("markers", "0"))
    marker_toggle_params = [
        *[("project", key) for key in params.getlist("project") if key],
        *[(name, params.get(name)) for name in ("scale", "start") if params.get(name)],
        *[(key, filters[key]) for key in FILTER_KEYS if filters[key]],
    ]
    if show_markers:
        marker_toggle_params.append(("markers", "0"))
    data.update(
        filters=filters,
        is_filtered=filtered,
        filter_query=urlencode(active_filter_params),
        show_markers=show_markers,
        has_markers=bool(data["markers"]),
        marker_toggle_url="?" + urlencode(marker_toggle_params),
    )
    return data


def visible_sprints(user, *, states=None):
    """Sprints the user owns or sees a ticket of."""
    qs = Sprint.objects.filter(Q(owner=user) | Q(pk__in=visible_tasks(user).values("sprint_id")))
    if states is not None:
        qs = qs.filter(state__in=states)
    return qs.distinct()


def own_sprint(user, sprint_id):
    return Sprint.objects.filter(owner=user, pk=sprint_id if str(sprint_id).isdigit() else 0).first()


def _sprint_meta(sprint, user, today):
    """Display strings for a sprint's timeframe, goal and remaining days."""
    if sprint.is_infinite:
        date_label = "Unendlich"
        days_left = ""
        is_overdue = False
    else:
        start_str = format_user_date(sprint.start_date, user) if sprint.start_date else ""
        end_str = format_user_date(sprint.end_date, user) if sprint.end_date else ""
        if start_str and end_str:
            date_label = f"{start_str} – {end_str}"
        elif start_str:
            date_label = f"ab {start_str}"
        elif end_str:
            date_label = f"bis {end_str}"
        else:
            date_label = ""
        is_overdue = bool(sprint.state == Sprint.STATE_ACTIVE and sprint.end_date and sprint.end_date < today)
        if sprint.state == Sprint.STATE_ACTIVE and sprint.end_date:
            delta = (sprint.end_date - today).days
            if delta == 0:
                days_left = "endet heute"
            elif delta == 1:
                days_left = "noch 1 Tag"
            elif delta > 1:
                days_left = f"noch {delta} Tage"
            elif delta == -1:
                days_left = "seit 1 Tag überfällig"
            else:
                days_left = f"seit {-delta} Tagen überfällig"
        else:
            days_left = ""
    return {
        "state_label": sprint.get_state_display(),
        "date_label": date_label,
        "days_left": days_left,
        "is_overdue": is_overdue,
        "is_infinite": sprint.is_infinite,
    }


BURNDOWN_MAX_DAYS = 90
BURNDOWN_SIZE = (640, 200)
BURNDOWN_PAD = {"left": 34, "right": 14, "top": 14, "bottom": 28}
_DONE_LABEL = dict(Task.STATUS_CHOICES)[Task.STATUS_DONE]


def _sprint_intervals(ticket, events, sprint):
    """When ``ticket`` sat in ``sprint``: (start, end-or-None) pairs read from its sprint history.

    The history holds sprint names; renaming a sprint rewrites them (rename_sprint_history).
    """
    name = sprint.name
    inside = events[0].old_value == name if events else ticket.sprint_id == sprint.pk
    start = ticket.created_at if inside else None
    intervals = []
    for event in events:
        if event.new_value == name and start is None:
            start = event.created_at
        elif event.old_value == name and event.new_value != name and start is not None:
            intervals.append((start, event.created_at))
            start = None
    if start is not None:
        intervals.append((start, None))
    if not intervals and ticket.sprint_id == sprint.pk:
        intervals.append((ticket.created_at, None))
    return intervals


def _done_at(moment, ticket, events):
    """Whether ``ticket`` was done at ``moment``, read from its status history."""
    earlier = [event for event in events if event.created_at <= moment]
    if earlier:
        return earlier[-1].new_value == _DONE_LABEL
    if events:
        return events[0].old_value == _DONE_LABEL
    return ticket.is_done and (ticket.completed_at is None or ticket.completed_at <= moment)


def _open_at(moment, histories, points=False):
    """Open tickets at ``moment``, or with ``points`` their story points (unestimated ones count 0)."""
    return sum(
        (ticket.story_points or 0) if points else 1
        for ticket, intervals, status_events in histories
        if any(start <= moment and (end is None or moment < end) for start, end in intervals)
        and not _done_at(moment, ticket, status_events)
    )


def sprint_burndown(user, sprint, projects, *, now=None, points=False):
    """Open tickets per day of ``sprint`` against the ideal line from its start to its end date.

    With ``points`` the chart counts the open tickets' story points instead (LUNORA-95), each ticket
    with its current estimate.

    Counts top-level, non-epic tickets of ``projects`` the user sees, at the end of each day in the
    user's timezone, from the status and sprint changes in the ticket history. A sprint without an end
    date (or an infinite one) gets no ideal line. Returns None before the sprint has begun.
    """
    now = now or timezone.now()
    local_now = localtime_for_user(now, user)
    zone = local_now.tzinfo
    today = local_now.date()
    if sprint.start_date:
        start = sprint.start_date
    else:
        start = localtime_for_user(sprint.started_at or sprint.created_at, user).date()
    if sprint.state == Sprint.STATE_COMPLETED and sprint.completed_at:
        stop_at = min(sprint.completed_at, now)
    else:
        stop_at = now
    last_day = localtime_for_user(stop_at, user).date()
    if last_day < start:
        return None
    end = sprint.end_date if sprint.end_date and not sprint.is_infinite and sprint.end_date > start else None

    candidates = (
        scope_tickets(user, projects)
        .filter(parent__isnull=True)
        .exclude(kind=Task.KIND_EPIC)
        .filter(
            Q(sprint=sprint)
            | Q(events__field="sprint", events__old_value=sprint.name)
            | Q(events__field="sprint", events__new_value=sprint.name)
        )
        .distinct()
    )
    tickets = {ticket.pk: ticket for ticket in candidates}
    sprint_events = {pk: [] for pk in tickets}
    status_events = {pk: [] for pk in tickets}
    for event in TicketEvent.objects.filter(task_id__in=tickets, field__in=("sprint", "status")).order_by(
        "created_at", "pk"
    ):
        (sprint_events if event.field == "sprint" else status_events)[event.task_id].append(event)
    histories = [
        (ticket, intervals, status_events[pk])
        for pk, ticket in tickets.items()
        if (intervals := _sprint_intervals(ticket, sprint_events[pk], sprint))
    ]

    def day_end(day):
        moment = datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone)
        return min(moment, stop_at)

    first_day = max(start, max(last_day, end or start) - timedelta(days=BURNDOWN_MAX_DAYS - 1))
    axis_end = max(last_day, end or last_day)
    days = [first_day + timedelta(days=offset) for offset in range((axis_end - first_day).days + 1)]
    start_value = _open_at(day_end(start), histories, points)
    span = (end - start).days if end else 0

    rows = []
    for day in days:
        actual = _open_at(day_end(day), histories, points) if day <= last_day else None
        ideal = None
        if end and day <= end:
            ideal = round(start_value * (1 - (day - start).days / span), 1)
        rows.append(
            {
                "day": day,
                "label": format_user_date(day, user),
                "actual": actual,
                "ideal": ideal,
                "ideal_label": f"{ideal:g}".replace(".", ",") if ideal is not None else "",
            }
        )

    peak = max([start_value, *(row["actual"] or 0 for row in rows)], default=0)
    top = max(peak, 1)
    width, height = BURNDOWN_SIZE
    plot_w = width - BURNDOWN_PAD["left"] - BURNDOWN_PAD["right"]
    plot_h = height - BURNDOWN_PAD["top"] - BURNDOWN_PAD["bottom"]
    step = plot_w / (len(days) - 1) if len(days) > 1 else 0

    def x_at(index):
        return round(BURNDOWN_PAD["left"] + (index * step if len(days) > 1 else plot_w / 2), 1)

    def y_at(value):
        return round(BURNDOWN_PAD["top"] + plot_h * (1 - value / top), 1)

    for index, row in enumerate(rows):
        row["x"] = x_at(index)
        row["y"] = y_at(row["actual"]) if row["actual"] is not None else None
        row["hit_x"] = round(row["x"] - (step or plot_w) / 2, 1)
        row["is_today"] = row["day"] == today
    hit_w = round(step or plot_w, 1)
    actual_points = " ".join(f"{row['x']},{row['y']}" for row in rows if row["y"] is not None)
    ideal_rows = [row for row in rows if row["ideal"] is not None]
    if end and ideal_rows:
        ideal_line = {
            "x1": ideal_rows[0]["x"],
            "y1": y_at(ideal_rows[0]["ideal"]),
            "x2": ideal_rows[-1]["x"],
            "y2": y_at(ideal_rows[-1]["ideal"]),
        }
    else:
        ideal_line = None
    ticks = sorted({0, top, *([round(top / 2)] if top >= 4 else [])})
    current = next(row for row in reversed(rows) if row["actual"] is not None)
    unit = "Story Points" if points else "Tickets"
    summary = f"{current['actual']} von {start_value} {unit} offen am {current['label']}"
    if current["ideal"] is not None:
        summary += f", Ideal {current['ideal_label']}"
    return {
        "rows": rows,
        "width": width,
        "height": height,
        "plot_left": BURNDOWN_PAD["left"],
        "plot_right": width - BURNDOWN_PAD["right"],
        "plot_bottom": height - BURNDOWN_PAD["bottom"],
        "label_y": height - 8,
        "hit_top": BURNDOWN_PAD["top"],
        "hit_h": plot_h,
        "hit_w": hit_w,
        "ticks": [{"value": value, "y": y_at(value)} for value in ticks],
        "actual_points": actual_points,
        "current": current,
        "ideal_line": ideal_line,
        "has_ideal": ideal_line is not None,
        "start_label": rows[0]["label"],
        "end_label": rows[-1]["label"],
        "start_value": start_value,
        "summary": summary,
        "points": points,
        # The switch to points only appears once a ticket of the sprint is estimated.
        "has_points": points or any(ticket.story_points is not None for ticket, _i, _e in histories),
    }


def _board_order(card):
    ticket = card["task"]
    return (PRIORITY_RANK.get(ticket.priority, 3), ticket.due_at is None, ticket.due_at, ticket.number)


def _done_order(card):
    ticket = card["task"]
    completed = ticket.completed_at.timestamp() if ticket.completed_at else 0
    return (-completed, ticket.number or 0)


# The board's backlog drawer shows its tickets in pages (LUNORA-93): the first page comes with the
# board, the next ones are fetched as the drawer is scrolled (board_backlog_items view).
BACKLOG_PAGE_SIZE = 30
BACKLOG_MAX_PAGE = 300


def board_active_sprint(user, params):
    """The sprint the board shows: ``?sprint=<id>`` among the active ones the user sees, else the latest
    started one. Returns it together with all active sprints."""
    active_sprints = list(visible_sprints(user, states=[Sprint.STATE_ACTIVE]).order_by("-started_at", "id"))
    requested = params.get("sprint") or ""
    active_sprint = None
    if requested.isdigit():
        active_sprint = next((s for s in active_sprints if s.pk == int(requested)), None)
    if active_sprint is None and active_sprints:
        active_sprint = active_sprints[0]
    return active_sprint, active_sprints


def board_backlog_page(user, projects, filters, *, offset=0, limit=BACKLOG_PAGE_SIZE, search="", now=None):
    """One page of the board's backlog drawer: open top-level, non-epic tickets without a sprint that
    pass the board's filters, in board order (priority, due date, number), optionally narrowed by the
    drawer's own search (every word in the key or title). Sorting and slicing happen in the database,
    so a long backlog never builds more cards than one page."""
    now = now or timezone.now()
    offset = max(0, offset)
    limit = max(1, min(limit, BACKLOG_MAX_PAGE))
    tickets = (
        filter_tickets(scope_tickets(user, projects), filters)
        .filter(parent__isnull=True, sprint__isnull=True, is_done=False, archived_at__isnull=True)
        .exclude(kind=Task.KIND_EPIC)
    )
    words = search.lower().split()[:10]
    if words:
        tickets = tickets.annotate(
            search_key=Lower(Concat("task_list__key", Value("-"), Cast("number", CharField())))
        )
        for word in words:
            tickets = tickets.filter(Q(title__icontains=word) | Q(search_key__contains=word))
    page = (
        tickets.annotate(
            priority_rank=Case(
                *[When(priority=value, then=Value(rank)) for value, rank in PRIORITY_RANK.items()],
                default=Value(3),
                output_field=IntegerField(),
            )
        )
        .order_by("priority_rank", F("due_at").asc(nulls_last=True), "number", "pk")
        .select_related("task_list", "epic", "component", "sprint", "user__profile", "assignee__profile")
        .prefetch_related("labels")[offset : offset + limit]
    )
    cards = [ticket_card(ticket, user, now) for ticket in page]
    mark_blocked(cards)
    # A page that isn't full is the last one: no count query needed (most backlogs fit one page).
    total = offset + len(cards) if len(cards) < limit and (cards or not offset) else tickets.count()
    next_offset = offset + len(cards)
    return {
        "cards": cards,
        "total": total,
        "next_offset": next_offset if next_offset < total else None,
        "remaining": max(0, total - next_offset),
        "search": " ".join(words),
    }


def ticket_board(user, projects, params, *, grouped=False):
    """The board over ``projects``: shows the active sprint with all five columns (open, working stages
    and unarchived done tickets), plus a backlog drawer for pulling backlog tickets onto the board."""
    now = timezone.now()
    today = localtime_for_user(now, user).date()
    filters = board_filters(user, projects, params)
    active_sprint, active_sprints = board_active_sprint(user, params)
    planned_sprints = list(Sprint.objects.filter(owner=user, state=Sprint.STATE_PLANNED))

    columns = {value: [] for value, _name in BOARD_STAGES}
    open_count = 0
    done_count = 0
    own_done_count = 0
    overdue_count = 0
    done_this_week = 0
    week_start = today - timedelta(days=6)

    if active_sprint is not None:
        tickets = (
            filter_tickets(scope_tickets(user, projects), filters)
            .filter(parent__isnull=True, sprint=active_sprint, archived_at__isnull=True)
            .exclude(kind=Task.KIND_EPIC)
            .select_related(
                "task_list", "epic", "component", "sprint", "release", "user__profile", "assignee__profile"
            )
            .prefetch_related("labels")
        )
        for ticket in board_annotations(tickets):
            card = ticket_card(ticket, user, now)
            columns[ticket.status].append(card)
            if ticket.is_done:
                done_count += 1
                if ticket.user_id == user.pk:
                    own_done_count += 1
            else:
                open_count += 1
                if card["is_overdue"]:
                    overdue_count += 1
        mark_blocked([card for cards in columns.values() for card in cards])
        done_this_week = tickets.filter(is_done=True, completed_at__date__gte=week_start).count()
        for stage, cards in columns.items():
            cards.sort(key=_done_order if stage == Task.STATUS_DONE else _board_order)

    lanes = []
    if grouped and active_sprint is not None:
        for project in projects:
            cells = [
                {
                    "status": value,
                    "name": name,
                    "cards": [card for card in columns[value] if card["task"].task_list_id == project.pk],
                }
                for value, name in BOARD_STAGES
            ]
            open_lane = sum(len(cell["cards"]) for cell in cells if cell["status"] != Task.STATUS_DONE)
            own_done = sum(
                1
                for cell in cells
                if cell["status"] == Task.STATUS_DONE
                for card in cell["cards"]
                if card["task"].user_id == user.pk
            )
            lanes.append(
                {
                    "project": project,
                    "own": [project],
                    "cells": cells,
                    "count": open_lane,
                    "own_done": own_done,
                }
            )

    # The drawer follows the board's filters; its own search field narrows it further, and the
    # pages after the first one are fetched while scrolling (LUNORA-93, tickets.js).
    backlog = board_backlog_page(user, projects, filters, now=now)

    archived_count = (
        scope_tickets(user, projects)
        .filter(parent__isnull=True, archived_at__isnull=False)
        .exclude(kind=Task.KIND_EPIC)
        .count()
    )
    sprint_total = open_count + done_count
    sprint_percent = round(done_count * 100 / sprint_total) if sprint_total else 0

    sprint_tabs = []
    if len(active_sprints) > 1:
        kept_projects = [("project", key) for key in params.getlist("project") if key.strip()]
        kept_group = [("group", params.get("group"))] if params.get("group") else []
        for sprint in active_sprints:
            sprint_tabs.append(
                {
                    "sprint": sprint,
                    "on": active_sprint is not None and sprint.pk == active_sprint.pk,
                    "url": "?" + urlencode([*kept_projects, *kept_group, ("sprint", sprint.pk)]),
                }
            )

    complete_targets = (
        list(
            Sprint.objects.filter(owner=user, state__in=(Sprint.STATE_PLANNED, Sprint.STATE_ACTIVE)).exclude(
                pk=active_sprint.pk
            )
        )
        if active_sprint and active_sprint.owner_id == user.pk
        else []
    )
    planned_counts = dict(
        Task.objects.filter(sprint__in=planned_sprints, parent__isnull=True, archived_at__isnull=True)
        .exclude(kind=Task.KIND_EPIC)
        .order_by()
        .values_list("sprint_id")
        .annotate(Count("pk"))
    )
    blockers = backlog_blockers(planned_sprints)
    planned_items = [
        {
            "sprint": sprint,
            "meta": _sprint_meta(sprint, user, today),
            "count": planned_counts.get(sprint.pk, 0),
            "blockers": blockers.get(sprint.pk, []),
        }
        for sprint in planned_sprints
    ]

    wip_limits = user_wip_limits(user)
    board_columns = []
    for value, name in BOARD_STAGES:
        cards_for_stage = columns[value]
        limit = wip_limits.get(value)
        board_columns.append(
            {
                "status": value,
                "name": name,
                "cards": cards_for_stage,
                "wip_limit": limit,
                "wip_exceeded": bool(limit and len(cards_for_stage) > limit),
            }
        )
    wip_stage_fields = [
        {"status": value, "name": name, "limit": wip_limits.get(value, "")} for value, name in WIP_STAGES
    ]

    return {
        "filters": filters,
        "lanes": lanes,
        "status_choices": Task.STATUS_CHOICES,
        "is_filtered": is_filtered(filters),
        "columns": board_columns,
        "wip_limits": wip_limits,
        "wip_stage_fields": wip_stage_fields,
        "open_count": open_count,
        # Story points of the sprint's tickets (LUNORA-95).
        **story_point_sums(card["task"] for cards in columns.values() for card in cards),
        "overdue_count": overdue_count,
        "done_count": done_count,
        "own_done_count": own_done_count,
        "archived_count": archived_count,
        "done_this_week": done_this_week,
        "active_sprint": active_sprint,
        "active_sprint_meta": _sprint_meta(active_sprint, user, today) if active_sprint else None,
        "active_sprint_is_owner": bool(active_sprint and active_sprint.owner_id == user.pk),
        "burndown": sprint_burndown(
            user, active_sprint, projects, now=now, points=params.get("unit") == "points"
        )
        if active_sprint
        else None,
        "sprint_total": sprint_total,
        "sprint_percent": sprint_percent,
        "sprint_tabs": sprint_tabs,
        "planned_sprints": planned_items,
        "complete_targets": complete_targets,
        "backlog": backlog,
        "backlog_cards": backlog["cards"],
        "backlog_total": backlog["total"],
    }


VELOCITY_SPRINTS = 6


def sprint_report(user, sprint, *, now=None, points=False):
    """A sprint looked back on: which tickets were done in it, which were still open when it ended and
    where they went, the completion rate, the final burndown and the velocity of the owner's last
    completed sprints. Covers the top-level, non-epic tickets the user sees, over all their projects.
    With ``points`` the burndown and the velocity count story points instead of tickets (LUNORA-95)."""
    now = now or timezone.now()
    today = localtime_for_user(now, user).date()
    projects = list(visible_projects(user))
    tickets = (
        scope_tickets(user, projects)
        .filter(parent__isnull=True)
        .exclude(kind=Task.KIND_EPIC)
        .select_related("task_list", "epic", "component", "sprint", "user__profile", "assignee__profile")
        .prefetch_related("labels")
    )
    in_sprint = [ticket_card(ticket, user, now) for ticket in tickets.filter(sprint=sprint)]
    done = sorted((card for card in in_sprint if card["task"].is_done), key=_done_order)
    still_open = sorted((card for card in in_sprint if not card["task"].is_done), key=_board_order)

    # Open tickets moved out when the sprint was completed (or since, for an active one).
    moved = []
    if sprint.state == Sprint.STATE_COMPLETED and sprint.completed_at:
        moves = TicketEvent.objects.filter(
            field="sprint",
            task__user_id=sprint.owner_id,
            old_value=sprint.name,
            created_at__gte=sprint.completed_at,
        ).exclude(new_value=sprint.name)
        targets = {}
        for event in moves.order_by("created_at", "pk"):
            targets.setdefault(event.task_id, event.new_value)
        for ticket in tickets.filter(pk__in=targets).exclude(sprint=sprint):
            moved.append({**ticket_card(ticket, user, now), "moved_to": targets[ticket.pk] or "Backlog"})
        moved.sort(key=_board_order)

    committed = len(done) + len(still_open) + len(moved)
    completed = list(
        Sprint.objects.filter(owner=sprint.owner, state=Sprint.STATE_COMPLETED)
        .exclude(completed_at=None)
        .order_by("-completed_at", "-id")[:VELOCITY_SPRINTS]
    )
    if sprint.state == Sprint.STATE_COMPLETED and sprint not in completed:
        completed = [sprint, *completed[: VELOCITY_SPRINTS - 1]]
    done_counts = {
        sprint_id: value or 0
        for sprint_id, value in Task.objects.filter(sprint__in=completed, parent__isnull=True, is_done=True)
        .exclude(kind=Task.KIND_EPIC)
        .exclude(resolution__in=Task.UNDONE_RESOLUTIONS)
        .order_by()
        .values_list("sprint_id")
        .annotate(Sum("story_points") if points else Count("pk"))
    }
    velocity_top = max([1, *done_counts.values()])
    velocity = [
        {
            "sprint": item,
            "done": done_counts.get(item.pk, 0),
            "percent": round(done_counts.get(item.pk, 0) * 100 / velocity_top),
            "is_current": item.pk == sprint.pk,
        }
        for item in reversed(completed)
    ]
    return {
        "sprint": sprint,
        "meta": _sprint_meta(sprint, user, today),
        "completed_label": format_user_date(sprint.completed_at, user) if sprint.completed_at else "",
        "done": done,
        "still_open": still_open,
        "moved": moved,
        "committed": committed,
        "not_done": len(moved) + len(still_open),
        "percent": round(len(done) * 100 / committed) if committed else 0,
        "burndown": sprint_burndown(user, sprint, projects, now=now, points=points),
        "points": points,
        **story_point_sums(card["task"] for card in [*done, *still_open, *moved]),
        "velocity": velocity,
        "velocity_average": round(sum(row["done"] for row in velocity) / len(velocity), 1) if velocity else 0,
    }


def find_sprint(user, sprint_id):
    """A sprint the user owns or sees a ticket of, or None."""
    return visible_sprints(user).filter(pk=sprint_id).first()


EVENT_NAMES = {
    **TRACKED_FIELDS,
    # Kept so historical TicketEvent rows from before LUNORA-78 remain readable.
    "assistant": "KI-Bearbeiter",
    "link": "Verknüpfungen",
    "labels": "Labels",
    "attachment": "Anhänge",
}


def _event_line(event):
    """One history entry as text: what changed, from what, to what."""
    if event.field == "created":
        return "hat das Ticket erstellt", "", ""
    name = EVENT_NAMES.get(event.field, event.field)
    if event.field == "description":
        return "hat die Beschreibung geändert", "", ""
    return f"hat {name} geändert", event.old_value or "–", event.new_value or "–"


COMMENT_REACTION_EMOJIS = tuple(emoji for emoji, _label in TaskCommentReaction.EMOJI_CHOICES)


def comment_reactions_summary(reactions, user):
    """Aggregate comment reactions by emoji in canonical order with user tooltips (LUNORA-118)."""
    grouped = {}
    for reaction in reactions:
        entry = grouped.setdefault(reaction.emoji, {"names": [], "reacted": False})
        entry["names"].append(display_name(reaction.user))
        if reaction.user_id == user.pk:
            entry["reacted"] = True
    order = {emoji: idx for idx, emoji in enumerate(COMMENT_REACTION_EMOJIS)}
    return [
        {
            "emoji": emoji,
            "count": len(data["names"]),
            "reacted": data["reacted"],
            "names": ", ".join(data["names"]),
        }
        for emoji, data in sorted(grouped.items(), key=lambda item: order.get(item[0], 99))
    ]


def toggle_comment_reaction(user, task, comment_id, emoji):
    """Toggle one predefined emoji reaction on a comment belonging to ``task``."""
    if emoji not in COMMENT_REACTION_EMOJIS:
        return None
    comment = TaskComment.objects.filter(pk=comment_id, task=task).first()
    if comment is None:
        return None
    existing = TaskCommentReaction.objects.filter(comment=comment, user=user, emoji=emoji)
    if existing.exists():
        existing.delete()
        reacted = False
    else:
        TaskCommentReaction.objects.create(comment=comment, user=user, emoji=emoji)
        reacted = True
    reactions = list(comment.reactions.select_related("user__profile"))
    return reacted, comment_reactions_summary(reactions, user)


ACTIVITY_TABS = ("all", "comments", "history", "time")


def ticket_page_context(user, task, *, activity="comments"):
    """Everything the ticket page shows on top of ticket_context: people, labels, subtask progress,
    and the activity tab (comments, history or the user's own tracked time)."""
    from app.services.time_tracking import format_duration, running_entry

    now = timezone.now()
    context = ticket_context(user, task)
    subtasks = context["subtasks"]
    for row in subtasks:
        sub = row["task"]
        row["person"] = _person(sub.assignee) if sub.assignee_id else None
        row["priority"] = sub.priority
        row["priority_label"] = sub.get_priority_display()
    entries = list(task.time_entries.filter(user=user).order_by("-started_at"))
    total = sum(entry.duration_seconds(now) for entry in entries)
    running = running_entry(user)
    events = list(task.events.select_related("actor__profile"))
    # The linked note only shows to someone who may open it; a shared viewer may not.
    linked_note = (
        task.note if task.note_id and task.note_id in readable_note_ids(user, [task.note_id]) else None
    )
    comments = list(
        task.comments.select_related("author__profile").prefetch_related("reactions__user__profile")
    )
    ticket_map = visible_ticket_map(user, [task.description, *(comment.body for comment in comments)])
    mention_map = visible_mention_map(task, user)
    mention_candidates = ticket_mention_candidates(task)
    checklist_done, checklist_total = checklist_progress(task.description)
    context.update(
        description_html=render_ticket_markdown(
            task.description,
            ticket_map=ticket_map,
            mention_map=mention_map,
            interactive_checks=context["can_edit"],
        ),
        checklist_done=checklist_done,
        checklist_total=checklist_total,
        mention_candidates=mention_candidates,
        is_starred=TicketStar.objects.filter(user=user, task=task).exists(),
        is_watching=is_watching(user, task),
        watchers=[_person(person) for person in watcher_people(task)],
        linked_note={"id": linked_note.pk, "title": note_title(linked_note)} if linked_note else None,
        start_label=format_user_date(task.start_date, user) if task.start_date else "",
        links=(links := ticket_links(task)),
        blocked=", ".join(item["other"].key for item in links if item["blocks_this"]),
        project_releases=list(task.task_list.releases.order_by(*NEWEST_RELEASES_FIRST))
        if task.task_list_id
        else [],
        assignable_sprints=list(
            Sprint.objects.filter(owner=user, state__in=(Sprint.STATE_PLANNED, Sprint.STATE_ACTIVE)).order_by(
                "state", "created_at", "id"
            )
        ),
        archived_label=format_user_datetime(task.archived_at, user) if task.archived_at else "",
        link_choices=LINK_CHOICES,
        activity=activity if activity in ACTIVITY_TABS else "comments",
        card=ticket_card(task, user, now),
        reporter=_person(task.user),
        worker=_person(task.assignee) if task.assignee_id else None,
        labels=list(task.labels.all()),
        subtasks_done=sum(1 for row in subtasks if row["is_done"]),
        can_comment=True,
        summary_provider=summary_provider(user),
        reaction_emojis=COMMENT_REACTION_EMOJIS,
        comment_items=[
            {
                "comment": comment,
                "body_html": render_ticket_markdown(
                    comment.body, ticket_map=ticket_map, mention_map=mention_map
                ),
                "author": _person(comment.author),
                "time_label": format_user_datetime(comment.created_at, user),
                "is_own": comment.author_id == user.pk,
                "at": comment.created_at,
                "reactions": comment_reactions_summary(comment.reactions.all(), user),
            }
            for comment in comments
        ],
        history=[
            {
                "actor": _person(event.actor) if event.actor else None,
                "via_assistant": event.via_assistant,
                "via_github": event.via_github,
                "at": event.created_at,
                "time_label": format_user_datetime(event.created_at, user),
                "text": line[0],
                "old": line[1],
                "new": line[2],
            }
            for event in events
            for line in [_event_line(event)]
        ],
        time_entries=[
            {
                "day": format_user_date(entry.started_at, user),
                "duration": format_duration(entry.duration_seconds(now)),
                "running": entry.ended_at is None,
            }
            for entry in entries
        ],
        time_total=format_duration(total) if total else "",
        timer_running=running is not None and running.task_id == task.pk,
        comment_count=task.comments.count(),
        event_count=len(events),
        dev=dev_items_context(task),
        dev_repository=getattr(task.task_list, "repository", None) if task.task_list_id else None,
    )
    # "Alle" (LUNORA-135): comments and history in one timeline, oldest first like the comments.
    context["activity_items"] = sorted(
        [{"comment": item, "at": item["at"]} for item in context["comment_items"]]
        + [{"event": item, "at": item["at"]} for item in context["history"]],
        key=lambda entry: entry["at"],
    )
    return context


DEFAULT_DESCRIPTION_TEMPLATES = {
    Task.KIND_BUG: (
        "**Schritte zum Reproduzieren**\n1. \n\n**Erwartet**\n\n\n**Tatsächlich**\n\n\n**Umgebung**\n"
    ),
    Task.KIND_STORY: "Als … möchte ich … damit …\n\n**Akzeptanzkriterien**\n- [ ] …\n",
}
MAX_DESCRIPTION_TEMPLATE_LENGTH = 5000


def description_templates(project):
    """The description template per ticket kind of a project (LUNORA-163); "" means none.
    ``project=None`` (the inbox) gets the defaults."""
    own = project.description_templates if project is not None else {}
    return {
        kind: own.get(kind, DEFAULT_DESCRIPTION_TEMPLATES.get(kind, "")) for kind, _label in Task.KIND_CHOICES
    }


def save_description_templates(user, project_id, values):
    """Store the owner's templates for one project; ``values`` maps kind to text."""
    project = TaskList.objects.get(owner=user, pk=project_id if str(project_id).isdigit() else 0)
    templates = {}
    for kind, label in Task.KIND_CHOICES:
        text = (values.get(kind) or "").replace("\r\n", "\n").strip()
        if len(text) > MAX_DESCRIPTION_TEMPLATE_LENGTH:
            raise ValidationError(
                f"Die Vorlage für {label} ist zu lang (höchstens {MAX_DESCRIPTION_TEMPLATE_LENGTH} Zeichen)."
            )
        templates[kind] = f"{text}\n" if text else ""
    project.description_templates = templates
    project.save(update_fields=["description_templates"])
    return project


def ticket_form_data(user):
    """For the create and edit dialogs: the next key per project and each epic's project, so the
    dialog can say "Wird LUNORA-157" and offer only the chosen project's epics. Also the description
    template per project and kind with {{datum}} & co. filled in (LUNORA-163), "" for the inbox."""
    projects = TaskList.objects.filter(owner=user)
    epics = Task.objects.filter(user=user, kind=Task.KIND_EPIC, task_list__isnull=False, is_done=False)
    values = template_placeholders(user)

    def filled(project):
        return {
            kind: fill_placeholders(text, values) for kind, text in description_templates(project).items()
        }

    return {
        "description_templates": {"": filled(None)} | {project.pk: filled(project) for project in projects},
        "next_keys": {project.pk: f"{project.key}-{project.next_number}" for project in projects},
        "epic_projects": dict(epics.values_list("pk", "task_list_id")),
        "component_projects": dict(
            ProjectComponent.objects.filter(project__owner=user).values_list("pk", "project_id")
        ),
    }


BACKLOG_VIEWS = {"open": "Alle offenen", "mine": "Meine", "overdue": "Überfällig", "done": "Erledigt"}
BACKLOG_GROUPS = {"epic": "Epic", "component": "Komponente"}
BACKLOG_SORTS = {
    "priority": "Priorität",
    "due": "Fälligkeit",
    "key": "Nummer",
    "created": "Neueste",
    "updated": "Zuletzt geändert",
    # Manual order (LUNORA-56): the owner's own ranking in Task.position, set by dragging rows
    # or Alt+Arrow (`ticket_rank` in the tasks view, through move_task).
    "rank": "Manuell (Rang)",
}


def _backlog_order(sort):
    if sort == "due":
        return lambda card: (card["task"].due_at is None, card["task"].due_at, card["task"].number)
    if sort == "key":
        return lambda card: card["task"].number
    if sort == "created":
        return lambda card: -card["task"].created_at.timestamp()
    if sort == "updated":
        return lambda card: -card["task"].updated_at.timestamp()
    if sort == "rank":
        return lambda card: (card["task"].position, card["task"].number or 0)
    return _board_order


def ticket_backlog(user, projects, params):
    """The backlog over ``projects``: in the main ``open`` view, active and planned sprints sit above the
    backlog (tickets without a sprint, grouped by epic) so tickets can be dragged between them."""
    now = timezone.now()
    today = localtime_for_user(now, user).date()
    view = params.get("view") if params.get("view") in BACKLOG_VIEWS else "open"
    sort = params.get("sort") if params.get("sort") in BACKLOG_SORTS else "priority"
    filters = board_filters(user, projects, params)
    base = (
        scope_tickets(user, projects)
        .filter(parent__isnull=True, archived_at__isnull=True)
        .exclude(kind=Task.KIND_EPIC)
    )
    view_filters = {
        "open": Q(is_done=False),
        "mine": mine_filter(user) & Q(is_done=False),
        "overdue": Q(is_done=False, due_at__lt=now),
        "done": Q(is_done=True),
    }
    counts = base.aggregate(
        **{name: Count("pk", filter=condition) for name, condition in view_filters.items()}
    )
    mine_subtasks = scope_tickets(user, projects).filter(
        parent__isnull=False, assignee=user, is_done=False, archived_at__isnull=True
    )
    counts["mine"] += mine_subtasks.count()

    assignable_sprints = list(
        Sprint.objects.filter(owner=user, state__in=(Sprint.STATE_PLANNED, Sprint.STATE_ACTIVE)).order_by(
            "state", "created_at", "id"
        )
    )
    sprint_sections = []
    completed_sprints = []

    if view == "open":
        shown_sprints = list(
            visible_sprints(user, states=[Sprint.STATE_ACTIVE, Sprint.STATE_PLANNED]).order_by(
                "state", "created_at", "id"
            )
        )
        sprint_ids = [s.pk for s in shown_sprints]
        sprint_tickets = (
            filter_tickets(base.filter(sprint_id__in=sprint_ids), filters)
            .select_related(
                "task_list",
                "epic__task_list",
                "component",
                "sprint",
                "release",
                "user__profile",
                "assignee__profile",
            )
            .prefetch_related("labels")
            if sprint_ids
            else Task.objects.none()
        )
        by_sprint = {}
        for ticket in sprint_tickets:
            by_sprint.setdefault(ticket.sprint_id, []).append(ticket_card(ticket, user, now))
        order_fn = _backlog_order(sort)
        mark_blocked([card for cards in by_sprint.values() for card in cards])
        blockers = backlog_blockers(shown_sprints)
        for sprint in shown_sprints:
            rows = sorted(
                by_sprint.get(sprint.pk, []), key=lambda card: (card["task"].is_done, order_fn(card))
            )
            done = sum(1 for card in rows if card["task"].is_done)
            total = len(rows)
            sprint_sections.append(
                {
                    "sprint": sprint,
                    "meta": _sprint_meta(sprint, user, today),
                    "cards": rows,
                    **story_point_sums(card["task"] for card in rows),
                    "done": done,
                    "open": total - done,
                    "total": total,
                    "percent": round(done * 100 / total) if total else 0,
                    "is_owner": sprint.owner_id == user.pk,
                    "blockers": blockers.get(sprint.pk, []),
                    "complete_targets": [s for s in assignable_sprints if s.pk != sprint.pk]
                    if sprint.owner_id == user.pk
                    else [],
                }
            )
        completed_qs = list(
            Sprint.objects.filter(owner=user, state=Sprint.STATE_COMPLETED).order_by("-completed_at", "-id")[
                :20
            ]
        )
        if completed_qs:
            comp_counts = dict(
                Task.objects.filter(sprint__in=completed_qs, parent__isnull=True)
                .exclude(kind=Task.KIND_EPIC)
                .order_by()
                .values_list("sprint_id")
                .annotate(Count("pk"))
            )
            for sprint in completed_qs:
                completed_sprints.append(
                    {
                        "sprint": sprint,
                        "meta": _sprint_meta(sprint, user, today),
                        "total": comp_counts.get(sprint.pk, 0),
                        "completed_label": format_user_date(sprint.completed_at, user)
                        if sprint.completed_at
                        else "",
                    }
                )
        backlog_qs = base.filter(is_done=False, sprint__isnull=True)
    elif view == "mine":
        backlog_qs = (
            scope_tickets(user, projects)
            .filter(
                (Q(parent__isnull=True) & mine_filter(user)) | Q(parent__isnull=False, assignee=user),
                is_done=False,
                archived_at__isnull=True,
            )
            .exclude(kind=Task.KIND_EPIC)
        )
    else:
        backlog_qs = base.filter(view_filters[view])

    tickets = (
        filter_tickets(backlog_qs, filters)
        .select_related(
            "task_list",
            "epic__task_list",
            "component",
            "sprint",
            "release",
            "user__profile",
            "assignee__profile",
        )
        .prefetch_related("labels")
    )
    cards = sorted((ticket_card(ticket, user, now) for ticket in tickets), key=_backlog_order(sort))
    mark_blocked(cards)

    epics = list(
        scope_tickets(user, projects)
        .filter(kind=Task.KIND_EPIC)
        .select_related("task_list")
        .order_by("number")
    )
    progress = {
        row["epic_id"]: row
        for row in scope_tickets(user, projects)
        .filter(epic__isnull=False)
        .order_by()
        .values("epic_id")
        .annotate(total=Count("pk"), done=Count("pk", filter=Q(is_done=True)))
    }
    groups = []
    group_by = "component" if params.get("group") == "component" else "epic"
    if group_by == "component":
        components = list(
            ProjectComponent.objects.filter(project__in=[project.pk for project in projects]).select_related(
                "project"
            )
        )
        for component in [*components, None]:
            rows = [
                card
                for card in cards
                if (card["task"].component_id or None) == (component.pk if component else None)
            ]
            if rows:
                groups.append({"by_component": True, "component": component, "cards": rows})
    for epic in [*epics, None] if group_by == "epic" else []:
        rows = [card for card in cards if (card["task"].epic_id or None) == (epic.pk if epic else None)]
        if not rows:
            continue
        stats = progress.get(epic.pk, {"total": 0, "done": 0}) if epic else None
        groups.append(
            {
                "epic": epic,
                "cards": rows,
                "done": stats["done"] if stats else 0,
                "total": stats["total"] if stats else 0,
            }
        )
    return {
        "view": view,
        "views": [
            {"value": value, "name": name, "count": counts[value]} for value, name in BACKLOG_VIEWS.items()
        ],
        "sort": sort,
        "sorts": BACKLOG_SORTS,
        "group": group_by,
        "groups_offered": BACKLOG_GROUPS,
        "filters": filters,
        "is_filtered": is_filtered(filters),
        "sprints": sprint_sections,
        "completed_sprints": completed_sprints,
        "assignable_sprints": assignable_sprints,
        "groups": groups,
        "count": len(cards),
        "status_choices": Task.STATUS_CHOICES,
        "priority_choices": Task.PRIORITY_CHOICES,
        "story_point_max": Task.STORY_POINT_MAX,
        "epics": [epic for epic in epics if epic.user_id == user.pk and not epic.is_done],
        "components": list(
            ProjectComponent.objects.filter(
                project__in=[project.pk for project in projects if project.owner_id == user.pk]
            ).select_related("project")
        ),
        "labels": list(TaskLabel.objects.filter(owner=user)),
        "releases": list(
            Release.objects.filter(
                task_list__in=[project.pk for project in projects if project.owner_id == user.pk],
                released_at=None,
            ).select_related("task_list")
        ),
    }


ARCHIVE_SORTS = {
    "archived": "Zuletzt archiviert",
    "completed": "Zuletzt erledigt",
    "key": "Nummer",
    "priority": "Priorität",
}


def ticket_archive(user, projects, params):
    """Archived tickets over ``projects``: hidden from the board, searchable and restorable."""
    now = timezone.now()
    sort = params.get("sort") if params.get("sort") in ARCHIVE_SORTS else "archived"
    filters = board_filters(user, projects, params)
    tickets = (
        filter_tickets(
            scope_tickets(user, projects)
            .filter(parent__isnull=True, archived_at__isnull=False)
            .exclude(kind=Task.KIND_EPIC),
            filters,
        )
        .select_related(
            "task_list", "epic__task_list", "component", "sprint", "user__profile", "assignee__profile"
        )
        .prefetch_related("labels")
    )
    cards = [ticket_card(ticket, user, now) for ticket in tickets]
    if sort == "completed":
        cards.sort(key=_done_order)
    elif sort == "key":
        cards.sort(key=lambda card: card["task"].number or 0)
    elif sort == "priority":
        cards.sort(key=_board_order)
    else:
        cards.sort(
            key=lambda card: (
                -(card["task"].archived_at.timestamp() if card["task"].archived_at else 0),
                card["task"].number or 0,
            )
        )
    return {
        "filters": filters,
        "is_filtered": is_filtered(filters),
        "sort": sort,
        "sorts": ARCHIVE_SORTS,
        "cards": cards,
        "count": len(cards),
    }


def bulk_update_tickets(user, ticket_ids, action, value=""):
    """Apply one backlog action to the chosen tickets; returns how many changed.

    ``status`` works on every visible ticket (as on the board); ``epic`` and ``delete`` only on the
    user's own, like editing and deleting one ticket.
    """
    from app.services.tasks import record_ticket_changes, set_task_status, ticket_snapshot
    from app.services.trash import trash_task

    ids = [int(pk) for pk in ticket_ids if str(pk).isdigit()][:200]
    if action in ("watch", "unwatch"):
        from app.services.ticket_watchers import set_watching

        return sum(1 for pk in ids if set_watching(user, pk, action == "watch") is not None)
    if action == "status":
        return sum(1 for pk in ids if set_task_status(user, pk, value) is not None)
    if action == "resolution":
        from app.services.tasks import set_task_resolution

        return sum(1 for pk in ids if set_task_resolution(user, pk, value) is not None)
    own = Task.objects.filter(user=user, pk__in=ids, number__isnull=False).select_related("task_list", "epic")
    if action == "delete":
        return sum(1 for task in list(own) if trash_task(user, task.pk))
    if action == "release":
        release = None
        if value:
            release = Release.objects.filter(
                task_list__owner=user, pk=value if str(value).isdigit() else 0
            ).first()
            if release is None:
                return 0
        changed = 0
        for task in own.filter(parent__isnull=True).select_related("release"):
            if release and release.task_list_id != task.task_list_id:
                continue
            changed += _set_release(task, release, user)
        return changed
    if action == "sprint":
        sprint = None
        if value:
            sprint = Sprint.objects.filter(
                owner=user,
                pk=value if str(value).isdigit() else 0,
                state__in=(Sprint.STATE_PLANNED, Sprint.STATE_ACTIVE),
            ).first()
            if sprint is None:
                return 0
        changed = 0
        for task in own.exclude(kind=Task.KIND_EPIC).filter(parent__isnull=True).select_related("sprint"):
            changed += _set_sprint(task, sprint, user)
        return changed
    if action == "archive":
        changed = 0
        for task in own.exclude(kind=Task.KIND_EPIC).filter(
            parent__isnull=True, is_done=True, archived_at__isnull=True
        ):
            changed += _set_archived(task, True, user)
        return changed
    if action == "unarchive":
        changed = 0
        for task in own.filter(archived_at__isnull=False):
            changed += _set_archived(task, False, user)
        return changed
    if action == "priority":
        if value not in dict(Task.PRIORITY_CHOICES):
            return 0
        changed = 0
        for task in own:
            if task.priority == value:
                continue
            before = ticket_snapshot(task)
            task.priority = value
            task.save(update_fields=["priority", "updated_at"])
            record_ticket_changes(task, before, user, fields=("priority",))
            changed += 1
        return changed
    if action == "points":
        # Story points (LUNORA-95): "" clears the estimate; epics and subtasks carry none.
        value = str(value).strip()
        points = int(value) if value.isdigit() else None
        if value and (points is None or points > Task.STORY_POINT_MAX):
            return 0
        changed = 0
        for task in own.exclude(kind=Task.KIND_EPIC).filter(parent__isnull=True):
            if task.story_points == points:
                continue
            before = ticket_snapshot(task)
            task.story_points = points
            task.save(update_fields=["story_points", "updated_at"])
            record_ticket_changes(task, before, user, fields=("story_points",))
            changed += 1
        return changed
    if action in ("label_add", "label_remove"):
        return _bulk_label(user, own, action == "label_add", value)
    if action == "component":
        return _bulk_component(user, own, value)
    if action == "epic":
        epic = None
        if value:
            epic = Task.objects.filter(
                user=user, kind=Task.KIND_EPIC, pk=value if str(value).isdigit() else 0
            ).first()
            if epic is None:
                return 0
        changed = 0
        for task in own.exclude(kind=Task.KIND_EPIC).filter(parent__isnull=True):
            if epic and epic.task_list_id != task.task_list_id:
                continue
            before = ticket_snapshot(task)
            task.epic = epic
            task.save(update_fields=["epic", "updated_at"])
            record_ticket_changes(task, before, user, fields=("epic",))
            changed += 1
        return changed
    return 0


def _bulk_component(user, own, value):
    """Put the user's own tickets into one component of their project (or none), noted in each history."""
    from app.services.tasks import record_ticket_changes, ticket_snapshot

    component = None
    if value:
        component = ProjectComponent.objects.filter(
            project__owner=user, pk=value if str(value).isdigit() else 0
        ).first()
        if component is None:
            return 0
    changed = 0
    for task in own.select_related("component"):
        if (component and component.project_id != task.task_list_id) or task.component_id == getattr(
            component, "pk", None
        ):
            continue
        before = ticket_snapshot(task)
        task.component = component
        task.save(update_fields=["component", "updated_at"])
        record_ticket_changes(task, before, user, fields=("component",))
        changed += 1
    return changed


def own_component(user, component_id):
    return ProjectComponent.objects.filter(
        project__owner=user, pk=component_id if str(component_id).isdigit() else 0
    ).first()


def save_component(user, project_id, *, name, default_assignee_id=None, component_id=None):
    """Create or rename a component of one of the user's projects (LUNORA-100)."""
    from django.contrib.auth import get_user_model

    project = TaskList.objects.get(owner=user, pk=project_id if str(project_id).isdigit() else 0)
    name = " ".join((name or "").split())[:60]
    if not name:
        raise ValidationError("Die Komponente braucht einen Namen.")
    component = None
    if component_id:
        component = ProjectComponent.objects.get(
            project=project, pk=component_id if str(component_id).isdigit() else 0
        )
    if (
        ProjectComponent.objects.filter(project=project, name__iexact=name)
        .exclude(pk=getattr(component, "pk", None))
        .exists()
    ):
        raise ValidationError(f"Die Komponente „{name}“ gibt es in {project.key} schon.")
    assignee = None
    if str(default_assignee_id or "").isdigit():
        assignee = get_user_model().objects.filter(is_active=True, pk=int(default_assignee_id)).first()
    if component is None:
        return ProjectComponent.objects.create(project=project, name=name, default_assignee=assignee)
    component.name = name
    component.default_assignee = assignee
    component.save(update_fields=["name", "default_assignee"])
    return component


def delete_component(user, component_id):
    """Delete a component; its tickets keep everything else and note the change in their history."""
    from app.services.tasks import record_ticket_changes, ticket_snapshot

    component = own_component(user, component_id)
    if component is None:
        return None
    for task in Task.objects.filter(component=component).select_related("component", "task_list"):
        before = ticket_snapshot(task)
        task.component = None
        task.save(update_fields=["component", "updated_at"])
        record_ticket_changes(task, before, user, fields=("component",))
    component.delete()
    return component


def project_components(user, project):
    """The project's components with their open and total ticket counts, for the overview."""
    return list(
        project.components.select_related("default_assignee__profile").annotate(
            total=Count("tickets", filter=Q(tickets__parent__isnull=True)),
            open=Count("tickets", filter=Q(tickets__parent__isnull=True, tickets__is_done=False)),
        )
    )


def _bulk_label(user, own, add, value):
    """Put one of the user's labels on (or take it off) their own tickets, noted in each history."""
    label = TaskLabel.objects.filter(owner=user, pk=value if str(value).isdigit() else 0).first()
    if label is None:
        return 0
    changed = 0
    for task in own.prefetch_related("labels"):
        names = [item.name for item in task.labels.all()]
        if (label.name in names) == add:
            continue
        if add:
            task.labels.add(label)
            after = sorted([*names, label.name], key=str.lower)
        else:
            task.labels.remove(label)
            after = [name for name in names if name != label.name]
        TicketEvent.objects.create(
            task=task,
            actor=user,
            field="labels",
            old_value=", ".join(names)[:200],
            new_value=", ".join(after)[:200],
        )
        Task.objects.filter(pk=task.pk).update(updated_at=timezone.now())
        changed += 1
    return changed


STATUS_BY_NAME = {name: value for value, name in Task.STATUS_CHOICES}


def _relative_day(day, today):
    """ "heute", "morgen", "in 4 Tagen", "seit 2 Tagen" for a due day."""
    days = (day - today).days
    if days == 0:
        return "heute"
    if days == 1:
        return "morgen"
    if days > 1:
        return f"in {days} Tagen"
    return "seit 1 Tag" if days == -1 else f"seit {-days} Tagen"


def project_overview_extras(user, project, overview):
    """Add to project_overview what the overview page shows on top: stage tiles, who leads each
    epic, what is due soon and the latest history entries."""
    now = timezone.now()
    today = localtime_for_user(now, user).date()
    tickets = project_tickets(user, project)
    soon = (
        tickets.filter(is_done=False, due_at__isnull=False, due_at__lt=now + timedelta(days=7))
        .select_related("task_list", "assignee__profile", "user__profile")
        .order_by("due_at")[:6]
    )
    events = (
        TicketEvent.objects.filter(task__in=tickets)
        .select_related("task__task_list", "actor__profile")
        .order_by("-created_at", "-id")[:8]
    )
    epic_people = {
        epic.pk: _person(epic.assignee or epic.user)
        for epic in tickets.filter(kind=Task.KIND_EPIC).select_related("assignee__profile", "user__profile")
    }
    for epic in overview["epics"]:
        epic["person"] = epic_people.get(epic["task"].pk)
    stage_counts = dict(tickets.order_by().values_list("stage").annotate(Count("pk")))
    overview.update(
        stage_counts=stage_counts,
        review_test=stage_counts.get(Task.STATUS_IN_REVIEW, 0) + stage_counts.get(Task.STATUS_IN_TEST, 0),
        due_soon_items=[
            {
                **ticket_card(ticket, user, now),
                "relative": _relative_day(localtime_for_user(ticket.due_at, user).date(), today),
            }
            for ticket in soon
        ],
        activity_items=[
            {
                "task": event.task,
                "actor": _person(event.actor) if event.actor else None,
                "via_assistant": event.via_assistant,
                "created_at": event.created_at,
                "field": event.field,
                "field_name": EVENT_NAMES.get(event.field, event.field),
                "new": _event_line(event)[2],
                "status": STATUS_BY_NAME.get(event.new_value, "") if event.field == "status" else "",
            }
            for event in events
        ],
    )
    return overview


# Each link kind as read from its two ends (LUNORA-166): (from_task's label, to_task's label).
LINK_KINDS = {
    TicketLink.KIND_BLOCKS: ("blockiert", "wird blockiert von"),
    TicketLink.KIND_DUPLICATES: ("ist Duplikat von", "hat Duplikat"),
    TicketLink.KIND_CAUSES: ("verursacht", "wird verursacht von"),
    TicketLink.KIND_CLONES: ("ist Klon von", "wurde geklont als"),
    TicketLink.KIND_RELATES: ("hängt zusammen mit", "hängt zusammen mit"),
}
# What the "Verknüpfen" form (and the assistant) offers: value -> (stored kind, reversed?, label).
# The "_by" values are stored the other way round. Clones are linked by copying, not by hand.
LINK_OPTIONS = {
    "blocks": (TicketLink.KIND_BLOCKS, False),
    "blocked_by": (TicketLink.KIND_BLOCKS, True),
    "duplicates": (TicketLink.KIND_DUPLICATES, False),
    "duplicated_by": (TicketLink.KIND_DUPLICATES, True),
    "causes": (TicketLink.KIND_CAUSES, False),
    "caused_by": (TicketLink.KIND_CAUSES, True),
    TicketLink.KIND_RELATES: (TicketLink.KIND_RELATES, False),
}
LINK_CHOICES = [
    (value, LINK_KINDS[kind][1 if reverse else 0]) for value, (kind, reverse) in LINK_OPTIONS.items()
]


def link_label(link, task):
    """How ``link`` reads from ``task``'s side."""
    return LINK_KINDS[link.kind][0 if link.from_task_id == task.pk else 1]


LINK_CANDIDATES_MAX = 200


def link_candidates(user, task, linked_ids):
    """Tickets offered in the link combobox: visible, unarchived tickets (not this one, not already
    linked), same project first, open before done, most recently changed first (LUNORA-75)."""
    return list(
        visible_tasks(user)
        .filter(number__isnull=False, task_list__isnull=False, archived_at__isnull=True)
        .exclude(pk__in=[task.pk, *linked_ids])
        .select_related("task_list")
        .annotate(
            same_project=Case(
                When(task_list_id=task.task_list_id, then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            )
        )
        .order_by("same_project", "is_done", "-updated_at")[:LINK_CANDIDATES_MAX]
    )


def ticket_links(task):
    """The ticket's links as seen from it: label, the other ticket, and whether that one still blocks it."""
    links = []
    for link in task.links_out.select_related("to_task__task_list"):
        links.append(
            {"link": link, "label": link_label(link, task), "other": link.to_task, "blocks_this": False}
        )
    for link in task.links_in.select_related("from_task__task_list"):
        links.append(
            {
                "link": link,
                "label": link_label(link, task),
                "other": link.from_task,
                "blocks_this": link.kind == TicketLink.KIND_BLOCKS and not link.from_task.is_done,
            }
        )
    names = dict(Task.STATUS_CHOICES)
    for item in links:
        item["status_name"] = names[item["other"].status]
    # Grouped by label in the order of LINK_KINDS, so "blockiert" comes before "hängt zusammen mit".
    order = {
        name: index for index, name in enumerate(label for pair in LINK_KINDS.values() for label in pair)
    }
    return sorted(links, key=lambda item: (order[item["label"]], item["other"].key))


def label_names(task):
    return sorted((label.name for label in task.labels.all()), key=str.lower)


def record_label_change(task, user, before):
    """A history line for the ticket's labels, when they differ from ``before`` (label_names)."""
    after = label_names(task)
    if after != before:
        TicketEvent.objects.create(
            task=task,
            actor=user,
            field="labels",
            old_value=", ".join(before)[:200],
            new_value=", ".join(after)[:200],
        )


def open_blockers(ticket_ids):
    """{ticket id: ["LUNORA-1", ...]}: the open tickets that still block each of the given ones."""
    blockers = {}
    for link in (
        TicketLink.objects.filter(
            kind=TicketLink.KIND_BLOCKS, to_task__in=ticket_ids, from_task__is_done=False
        )
        .select_related("from_task__task_list")
        .order_by("from_task__task_list__key", "from_task__number")
    ):
        blockers.setdefault(link.to_task_id, []).append(link.from_task.key)
    return blockers


def mark_blocked(cards):
    """Set each card's "blocked" to the keys of its open blockers ("LUNORA-1, LUNORA-2"), "" without any."""
    blockers = open_blockers([card["task"].pk for card in cards])
    for card in cards:
        card["blocked"] = ", ".join(blockers.get(card["task"].pk, []))


def backlog_blockers(sprints):
    """{sprint id: [link, ...]}: what blocks the sprints' open tickets from the backlog, where nobody
    works on it during the sprint; the dialog that starts a sprint points at them."""
    blockers = {}
    for link in (
        TicketLink.objects.filter(
            kind=TicketLink.KIND_BLOCKS,
            to_task__sprint__in=sprints,
            to_task__is_done=False,
            to_task__archived_at__isnull=True,
            from_task__is_done=False,
            from_task__sprint__isnull=True,
        )
        .select_related("from_task__task_list", "to_task__task_list")
        .order_by("to_task__task_list__key", "to_task__number", "from_task__number")
    ):
        blockers.setdefault(link.to_task.sprint_id, []).append(link)
    return blockers


def _record_link(task, actor, *, added="", removed="", via_assistant=False):
    TicketEvent.objects.create(
        task=task,
        actor=actor,
        via_assistant=via_assistant,
        field="link",
        old_value=removed[:200],
        new_value=added[:200],
    )


def add_ticket_link(user, task_id, kind, key, *, via_assistant=False):
    """Link the user's own ticket to the ticket ``key`` they can see. Returns an error text or ""."""
    from app.services.tasks import find_ticket

    task = (
        Task.objects.filter(user=user, pk=task_id, number__isnull=False).select_related("task_list").first()
    )
    other = find_ticket(user, key)
    if task is None:
        return "Ticket nicht gefunden."
    if other is None:
        return f"Ticket „{(key or '').strip()}“ nicht gefunden."
    if other.pk == task.pk:
        return "Ein Ticket kann nicht mit sich selbst verknüpft werden."
    labels = dict(LINK_CHOICES)
    if kind not in labels:
        return "Unbekannte Art der Verknüpfung."
    stored, reverse = LINK_OPTIONS[kind]
    source, target = (other, task) if reverse else (task, other)
    if TicketLink.objects.filter(
        Q(from_task=task, to_task=other) | Q(from_task=other, to_task=task)
    ).exists():
        return f"{task.key} und {other.key} sind schon verknüpft."
    TicketLink.objects.create(from_task=source, to_task=target, kind=stored)
    _record_link(task, user, added=f"{labels[kind]} {other.key}", via_assistant=via_assistant)
    return ""


def delete_ticket_link(user, link_id, *, via_assistant=False):
    """Remove a link the user may change: one of their own tickets is on either side."""
    link = (
        TicketLink.objects.filter(
            Q(from_task__user=user) | Q(to_task__user=user), pk=link_id if str(link_id).isdigit() else 0
        )
        .select_related("from_task__task_list", "to_task__task_list")
        .first()
    )
    if link is None:
        return False
    task, other = (
        (link.from_task, link.to_task)
        if link.from_task.user_id == user.pk
        else (link.to_task, link.from_task)
    )
    label = link_label(link, task)
    link.delete()
    _record_link(task, user, removed=f"{label} {other.key}", via_assistant=via_assistant)
    return True


def _set_release(task, release, actor, *, via_assistant=False):
    from app.services.tasks import record_ticket_changes, ticket_snapshot

    if task.release_id == (release.pk if release else None):
        return 0
    before = ticket_snapshot(task)
    task.release = release
    task.save(update_fields=["release", "updated_at"])
    record_ticket_changes(task, before, actor, via_assistant=via_assistant, fields=("release",))
    return 1


def set_ticket_release(user, task_id, release_id, *, via_assistant=False):
    """Plan the user's own ticket for a release of its project ("" clears it). True when it changed."""
    task = (
        Task.objects.filter(user=user, pk=task_id if str(task_id).isdigit() else 0, parent__isnull=True)
        .exclude(task_list=None)
        .select_related("task_list", "epic__task_list", "release", "assignee")
        .first()
    )
    if task is None:
        return False
    release = None
    if release_id:
        release = task.task_list.releases.filter(pk=release_id if str(release_id).isdigit() else 0).first()
        if release is None:
            return False
    return bool(_set_release(task, release, user, via_assistant=via_assistant))


# Releases page and a ticket's release picker: undated (still planned) ones on top, then the newest
# date first, so the latest release is visible without scrolling (the model's own order is oldest first).
NEWEST_RELEASES_FIRST = (F("release_date").desc(nulls_first=True), "-created_at", "-pk")


def project_releases(user, project):
    """The project's releases, each with its visible tickets, progress and state."""
    now = timezone.now()
    today = localtime_for_user(now, user).date()
    cards = {}
    tickets = (
        project_tickets(user, project)
        .filter(release__isnull=False)
        .select_related("task_list", "epic__task_list", "user__profile", "assignee__profile")
        .prefetch_related("labels")
    )
    for ticket in tickets:
        cards.setdefault(ticket.release_id, []).append(ticket_card(ticket, user, now))
    releases = []
    for release in project.releases.order_by(*NEWEST_RELEASES_FIRST):
        rows = sorted(cards.get(release.pk, []), key=lambda card: (card["task"].is_done, *_board_order(card)))
        done = sum(card["task"].is_done for card in rows)
        if release.released_at:
            state, state_name = "released", "Veröffentlicht"
        elif release.release_date and release.release_date < today:
            state, state_name = "overdue", "Überfällig"
        else:
            state, state_name = "planned", "Geplant"
        releases.append(
            {
                "release": release,
                "cards": rows,
                "done": done,
                "total": len(rows),
                "percent": round(done * 100 / len(rows)) if rows else 0,
                "state": state,
                "state_name": state_name,
                "date_label": format_user_date(release.release_date, user) if release.release_date else "",
            }
        )
        releases[-1]["notes"] = release_notes_markdown(releases[-1])
    return releases


# Release notes group a release's done tickets by type, in this order; open ones come last.
RELEASE_NOTE_GROUPS = (
    ("epic", "Epics"),
    ("story", "Neue Funktionen"),
    ("task", "Aufgaben"),
    ("bug", "Bugfixes"),
    ("subtask", "Unteraufgaben"),
)


def release_notes_markdown(item):
    """Markdown release notes for one entry of `project_releases` (LUNORA-58): a heading with the
    release name and date, the done tickets grouped by type as "- KEY: Titel", then "Noch offen"."""
    release = item["release"]
    heading = f"## {release.name}"
    if release.release_date:
        heading += f" ({release.release_date.isoformat()})"
    lines = [heading]
    done = [card for card in item["cards"] if card["task"].is_done and not card["task"].is_undone_resolution]
    for kind, label in RELEASE_NOTE_GROUPS:
        rows = [card for card in done if card["kind"] == kind]
        if rows:
            lines += ["", f"### {label}", ""] + [
                f"- {card['key']}: {_markdown_line(card['title'])}" for card in rows
            ]
    dropped = [card for card in item["cards"] if card["task"].is_undone_resolution]
    if dropped:
        lines += ["", "### Nicht umgesetzt", ""] + [
            f"- {card['key']}: {_markdown_line(card['title'])} ({card['task'].resolution_label})"
            for card in dropped
        ]
    still_open = [card for card in item["cards"] if not card["task"].is_done]
    if still_open:
        lines += ["", "### Noch offen", ""] + [
            f"- {card['key']}: {_markdown_line(card['title'])} ({card['status_name']})" for card in still_open
        ]
    if not item["cards"]:
        lines += ["", "Noch keine Tickets."]
    return "\n".join(lines) + "\n"


def _markdown_line(text):
    """A title as one Markdown list line: no line breaks, and characters that would start
    formatting or a link escaped."""
    text = " ".join(str(text).split())
    return re.sub(r"([\\`*_\[\]<>#|])", r"\\\1", text)


def save_release(user, project_id, name, release_date=None, release_id=None):
    """Create (or rename and re-date) a release of the user's own project. Returns an error text or ""."""
    project = TaskList.objects.filter(owner=user, pk=project_id if str(project_id).isdigit() else 0).first()
    name = (name or "").strip()[:60]
    if project is None:
        return "Projekt nicht gefunden."
    if not name:
        return "Bitte einen Namen angeben."
    release = project.releases.filter(pk=release_id).first() if str(release_id or "").isdigit() else None
    if project.releases.filter(name__iexact=name).exclude(pk=release.pk if release else None).exists():
        return f"Das Release „{name}“ gibt es schon."
    if release is None:
        Release.objects.create(task_list=project, name=name, release_date=release_date)
    else:
        release.name, release.release_date = name, release_date
        release.save(update_fields=["name", "release_date"])
    return ""


def own_release(user, release_id):
    return Release.objects.filter(
        task_list__owner=user, pk=release_id if str(release_id or "").isdigit() else 0
    ).first()


def _set_sprint(task, sprint, actor, *, via_assistant=False):
    from app.services.tasks import record_ticket_changes, ticket_snapshot

    if task.sprint_id == (sprint.pk if sprint else None):
        return 0
    before = ticket_snapshot(task)
    task.sprint = sprint
    task.save(update_fields=["sprint", "updated_at"])
    record_ticket_changes(task, before, actor, via_assistant=via_assistant, fields=("sprint",))
    return 1


def _set_archived(task, archived, actor, *, via_assistant=False):
    from app.services.tasks import record_ticket_changes, ticket_snapshot

    if bool(task.archived_at) == archived:
        return 0
    before = ticket_snapshot(task)
    task.archived_at = timezone.now() if archived else None
    task.save(update_fields=["archived_at", "updated_at"])
    record_ticket_changes(task, before, actor, via_assistant=via_assistant, fields=("archive",))
    return 1


def rename_sprint_history(sprint, new_name):
    """Carry a sprint's new name into the history of its owner's tickets.

    Sprint history lines hold the sprint's name as text (what the "Verlauf" shows), and the burndown
    and the sprint report find a sprint's tickets through them; without this a renamed sprint lost them.
    """
    old_name = sprint.name
    if not old_name or old_name == new_name:
        return
    events = TicketEvent.objects.filter(field="sprint", task__user_id=sprint.owner_id)
    events.filter(old_value=old_name).update(old_value=new_name[:200])
    events.filter(new_value=old_name).update(new_value=new_name[:200])


def save_sprint(
    user,
    name,
    *,
    goal="",
    start_date=None,
    end_date=None,
    is_infinite=False,
    sprint_id=None,
    start_now=False,
):
    """Create or edit a sprint owned by ``user``. Returns ``(sprint, error)``."""
    name = (name or "").strip()[:80]
    goal = (goal or "").strip()[:500]
    if not name:
        return None, "Bitte einen Sprint-Namen angeben."
    if is_infinite:
        end_date = None
    if start_date and end_date and end_date < start_date:
        return None, "Das Enddatum muss am oder nach dem Startdatum liegen."
    sprint = own_sprint(user, sprint_id) if sprint_id else None
    if (
        Sprint.objects.filter(owner=user, name__iexact=name)
        .exclude(pk=sprint.pk if sprint else None)
        .exists()
    ):
        return None, f"Den Sprint „{name}“ gibt es schon."
    if sprint is None:
        now = timezone.now()
        state = Sprint.STATE_ACTIVE if start_now else Sprint.STATE_PLANNED
        if start_now and start_date is None:
            start_date = localtime_for_user(now, user).date()
        sprint = Sprint.objects.create(
            owner=user,
            name=name,
            goal=goal,
            state=state,
            is_infinite=is_infinite,
            start_date=start_date,
            end_date=end_date,
            started_at=now if start_now else None,
        )
    else:
        rename_sprint_history(sprint, name)
        sprint.name = name
        sprint.goal = goal
        sprint.is_infinite = is_infinite
        sprint.start_date = start_date
        sprint.end_date = end_date
        sprint.save(update_fields=["name", "goal", "is_infinite", "start_date", "end_date"])
    return sprint, ""


def start_sprint(user, sprint_id, *, name=None, goal=None, start_date=None, end_date=None, is_infinite=None):
    """Start a planned sprint owned by ``user``. Returns ``(sprint, error)``."""
    sprint = own_sprint(user, sprint_id)
    if sprint is None or sprint.state != Sprint.STATE_PLANNED:
        return None, "Sprint nicht gefunden oder bereits gestartet."
    if name is not None:
        cleaned = name.strip()[:80]
        if not cleaned:
            return None, "Bitte einen Sprint-Namen angeben."
        if Sprint.objects.filter(owner=user, name__iexact=cleaned).exclude(pk=sprint.pk).exists():
            return None, f"Den Sprint „{cleaned}“ gibt es schon."
        rename_sprint_history(sprint, cleaned)
        sprint.name = cleaned
    if goal is not None:
        sprint.goal = goal.strip()[:500]
    if is_infinite is not None:
        sprint.is_infinite = bool(is_infinite)
    if start_date is not None:
        sprint.start_date = start_date
    if end_date is not None:
        sprint.end_date = end_date
    if sprint.is_infinite:
        sprint.end_date = None
    if sprint.start_date and sprint.end_date and sprint.end_date < sprint.start_date:
        return None, "Das Enddatum muss am oder nach dem Startdatum liegen."
    now = timezone.now()
    if sprint.start_date is None:
        sprint.start_date = localtime_for_user(now, user).date()
    sprint.state = Sprint.STATE_ACTIVE
    sprint.started_at = now
    sprint.save(
        update_fields=["name", "goal", "is_infinite", "start_date", "end_date", "state", "started_at"]
    )
    return sprint, ""


@transaction.atomic
def complete_sprint(user, sprint_id, *, target_sprint_id="", new_sprint=None, via_assistant=False):
    """Complete an active sprint owned by ``user``, moving open tickets to Backlog,
    ``target_sprint_id`` or a newly created follow-up sprint (``new_sprint`` dict, LUNORA-77).

    Returns ``(moved_count, done_count, error)`` — if ``new_sprint`` validation fails, nothing is
    completed or moved.
    """
    sprint = own_sprint(user, sprint_id)
    if sprint is None or sprint.state != Sprint.STATE_ACTIVE:
        return 0, 0, "Aktiver Sprint nicht gefunden."
    target = None
    if new_sprint is not None:
        created, error = save_sprint(
            user,
            new_sprint.get("name"),
            goal=new_sprint.get("goal") or "",
            start_date=new_sprint.get("start_date"),
            end_date=new_sprint.get("end_date"),
            is_infinite=bool(new_sprint.get("is_infinite")),
            start_now=bool(new_sprint.get("start_now", True)),
        )
        if error:
            return 0, 0, error
        target = created
    elif target_sprint_id:
        target = (
            Sprint.objects.filter(
                owner=user,
                pk=target_sprint_id if str(target_sprint_id).isdigit() else 0,
                state__in=(Sprint.STATE_PLANNED, Sprint.STATE_ACTIVE),
            )
            .exclude(pk=sprint.pk)
            .first()
        )
        if target is None:
            return 0, 0, "Ziel-Sprint nicht gefunden."
    sprint.state = Sprint.STATE_COMPLETED
    sprint.completed_at = timezone.now()
    sprint.save(update_fields=["state", "completed_at"])
    done_count = (
        Task.objects.filter(sprint=sprint, parent__isnull=True, is_done=True)
        .exclude(kind=Task.KIND_EPIC)
        .count()
    )
    open_tasks = list(
        Task.objects.filter(sprint=sprint, parent__isnull=True, is_done=False, archived_at__isnull=True)
        .exclude(kind=Task.KIND_EPIC)
        .select_related("task_list", "epic__task_list", "release", "sprint", "assignee")
    )
    moved = sum(_set_sprint(task, target, user, via_assistant=via_assistant) for task in open_tasks)
    return moved, done_count, ""


def delete_sprint(user, sprint_id):
    """Delete a sprint owned by ``user``; its tickets return to the backlog (``SET_NULL``)."""
    sprint = own_sprint(user, sprint_id)
    if sprint is None:
        return None
    name = sprint.name
    sprint.delete()
    return name


def set_ticket_sprint(user, task_id, sprint_id, *, stage=None, via_assistant=False):
    """Assign the user's own top-level ticket to a sprint (or "" for backlog).

    Optional ``stage`` also changes status (used when dropping a backlog card onto a board column).
    """
    from app.services.tasks import set_task_status

    task = (
        Task.objects.filter(
            user=user, pk=task_id if str(task_id).isdigit() else 0, number__isnull=False, parent__isnull=True
        )
        .exclude(kind=Task.KIND_EPIC)
        .select_related("task_list", "epic__task_list", "release", "sprint", "assignee")
        .first()
    )
    if task is None:
        return False
    sprint = None
    if sprint_id:
        sprint = Sprint.objects.filter(
            owner=user,
            pk=sprint_id if str(sprint_id).isdigit() else 0,
            state__in=(Sprint.STATE_PLANNED, Sprint.STATE_ACTIVE),
        ).first()
        if sprint is None:
            return False
    changed = bool(_set_sprint(task, sprint, user, via_assistant=via_assistant))
    if stage and stage in dict(Task.STATUS_CHOICES) and stage != task.status:
        if set_task_status(user, task.pk, stage, via_assistant=via_assistant) is not None:
            changed = True
    return changed


def archive_ticket(user, task_id, *, via_assistant=False):
    """Archive one done ticket owned by ``user``."""
    task = (
        Task.objects.filter(
            user=user,
            pk=task_id if str(task_id).isdigit() else 0,
            number__isnull=False,
            parent__isnull=True,
            is_done=True,
            archived_at__isnull=True,
        )
        .exclude(kind=Task.KIND_EPIC)
        .select_related("task_list", "epic__task_list", "release", "sprint", "assignee")
        .first()
    )
    if task is None:
        return False
    return bool(_set_archived(task, True, user, via_assistant=via_assistant))


def unarchive_ticket(user, task_id, *, via_assistant=False):
    """Restore an archived ticket owned by ``user``."""
    task = (
        Task.objects.filter(
            user=user,
            pk=task_id if str(task_id).isdigit() else 0,
            archived_at__isnull=False,
        )
        .select_related("task_list", "epic__task_list", "release", "sprint", "assignee")
        .first()
    )
    if task is None:
        return False
    return bool(_set_archived(task, False, user, via_assistant=via_assistant))


def archive_done_tickets(user, *, sprint_id=None, project_keys=None, via_assistant=False):
    """Archive all of ``user``'s unarchived done tickets in the given sprint (and optional projects)."""
    qs = (
        Task.objects.filter(
            user=user,
            number__isnull=False,
            parent__isnull=True,
            is_done=True,
            archived_at__isnull=True,
        )
        .exclude(kind=Task.KIND_EPIC)
        .select_related("task_list", "epic__task_list", "release", "sprint", "assignee")
    )
    if sprint_id and str(sprint_id).isdigit():
        qs = qs.filter(sprint_id=int(sprint_id))
    keys = [key.strip().upper() for key in (project_keys or []) if key.strip()]
    if keys:
        qs = qs.filter(task_list__key__in=keys)
    return sum(_set_archived(task, True, user, via_assistant=via_assistant) for task in list(qs))
