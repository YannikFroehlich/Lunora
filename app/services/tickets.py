"""The ticket area's shared parts: which projects a user sees, the sidebar and the start page.

Projects are ``TaskList`` rows and tickets are numbered ``Task`` rows (see app/services/tasks.py);
the area is called "Tickets" in the UI, the models kept their old names.
"""

from datetime import timedelta
from urllib.parse import urlencode

from django.db.models import Count, Q
from django.utils import timezone

from app.models import Conversation, Release, Task, TaskLabel, TaskList, TicketEvent, TicketLink
from app.services.notes import display_name
from app.services.tasks import TICKET_KEY_PATTERN, TRACKED_FIELDS, ticket_context, visible_tasks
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
SCOPE_KEEPS = ("group", "view", "sort", "scale", "start")


def scope_chips(scope, params):
    """The project chips above the board, backlog and timeline: each links to the same page with that
    project added to or taken out of the picked ones."""
    picked = [project.key for project in scope["picked"]]
    kept = [(name, params.get(name)) for name in SCOPE_KEEPS if params.get(name)]

    def query(keys):
        return "?" + urlencode([*[("project", key) for key in keys], *kept])

    return {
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
        + [(name, value) for name, value in kept if name == "group"],
        "reset_url": query(picked),
        "query": urlencode([("project", key) for key in picked]),
    }


def mine_filter(user):
    """Tickets the user works on: assigned to them, or their own without an assignee."""
    return Q(assignee=user) | Q(user=user, assignee__isnull=True)


def ticket_sidebar(user, project, active, base_url=""):
    """The sidebar on every ticket page: the views with counts over all projects, every project with its
    open tickets (a link filters ``base_url``, the board by default), and the Eingang.

    ``project`` is the one in focus (picked alone or the page's own); it shows its overview and releases."""
    tickets = (
        visible_tasks(user).filter(number__isnull=False, parent__isnull=True).exclude(kind=Task.KIND_EPIC)
    )
    counts = tickets.aggregate(
        mine=Count("pk", filter=mine_filter(user) & Q(is_done=False)),
        overdue=Count("pk", filter=Q(is_done=False, due_at__lt=timezone.now())),
        done=Count("pk", filter=Q(is_done=True)),
    )
    counts["inbox"] = (
        visible_tasks(user).filter(task_list__isnull=True, parent__isnull=True, is_done=False).count()
    )
    open_counts = dict(
        tickets.filter(is_done=False).order_by().values_list("task_list_id").annotate(Count("pk"))
    )
    projects = list(visible_projects(user))
    for item in projects:
        item.open_count = open_counts.get(item.pk, 0)
    return {
        "project": project,
        "active": active,
        "counts": counts,
        "projects": projects,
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


BOARD_STAGES = [(value, name) for value, name in Task.STATUS_CHOICES if value != Task.STATUS_DONE]
PRIORITY_RANK = {Task.PRIORITY_HIGH: 0, Task.PRIORITY_MEDIUM: 1, Task.PRIORITY_LOW: 2, Task.PRIORITY_NONE: 3}


def _person(user):
    return {"id": user.pk, "name": display_name(user), "initials": Conversation.initials_for_user(user)}


ASSISTANT_PERSON = {"id": None, "name": "Claude", "initials": "KI", "is_assistant": True}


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
        "priority": ticket.priority if ticket.priority != Task.PRIORITY_NONE else "",
        "priority_label": ticket.get_priority_display(),
        "epic": ticket.epic,
        "due_label": format_user_date(ticket.due_at, user) if ticket.due_at else "",
        "is_overdue": bool(ticket.due_at and not ticket.is_done and ticket.due_at < now),
        "person": ASSISTANT_PERSON if ticket.assistant_assigned else _person(worker),
        "labels": list(ticket.labels.all()),
    }


def board_filters(user, projects, params):
    """The board's and backlog's filters from the query string, with the choices they offer."""
    tickets = scope_tickets(user, projects).select_related("user__profile", "assignee__profile")
    people = {}
    for ticket in tickets:
        worker = ticket.assignee or ticket.user
        people.setdefault(worker.pk, worker)
    return {
        "q": (params.get("q") or "").strip()[:100],
        "person": params.get("person") or "",
        "epic": params.get("epic") or "",
        "kind": params.get("kind") or "",
        "label": params.get("label") or "",
        "people": [_person(person) for person in people.values()],
        "epics": tickets.filter(kind=Task.KIND_EPIC).order_by("number"),
        "kinds": [(value, name) for value, name in Task.KIND_CHOICES if value != Task.KIND_EPIC],
        "labels": TaskLabel.objects.filter(tasks__in=tickets).distinct(),
    }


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
    if filters["epic"].isdigit():
        tickets = tickets.filter(epic_id=int(filters["epic"]))
    if filters["kind"] in dict(Task.KIND_CHOICES):
        tickets = tickets.filter(kind=filters["kind"])
    if filters["label"].isdigit():
        tickets = tickets.filter(labels__id=int(filters["label"]))
    return tickets


def _board_order(card):
    ticket = card["task"]
    return (PRIORITY_RANK.get(ticket.priority, 3), ticket.due_at is None, ticket.due_at, ticket.number)


def ticket_board(user, projects, params, *, grouped=False):
    """The board over ``projects``: one column per open stage (epics and subtasks stay off it), done
    ones only counted. ``grouped`` also splits the columns into one lane per project."""
    now = timezone.now()
    filters = board_filters(user, projects, params)
    tickets = (
        filter_tickets(scope_tickets(user, projects), filters)
        .filter(parent__isnull=True)
        .exclude(kind=Task.KIND_EPIC)
        .select_related("task_list", "epic", "user__profile", "assignee__profile")
        .prefetch_related("labels")
    )
    columns = {value: [] for value, _name in BOARD_STAGES}
    done = 0
    blocked = blocked_ticket_ids(tickets)
    for ticket in tickets:
        if ticket.is_done:
            done += 1
        else:
            columns[ticket.status].append({**ticket_card(ticket, user, now), "blocked": ticket.pk in blocked})
    week_start = localtime_for_user(now, user).date() - timedelta(days=6)
    for cards in columns.values():
        cards.sort(key=_board_order)
    lanes = []
    if grouped:
        for project in projects:
            cells = [
                {
                    "status": value,
                    "name": name,
                    "cards": [card for card in columns[value] if card["task"].task_list_id == project.pk],
                }
                for value, name in BOARD_STAGES
            ]
            lanes.append(
                {"project": project, "cells": cells, "count": sum(len(cell["cards"]) for cell in cells)}
            )
    return {
        "filters": filters,
        "lanes": lanes,
        "status_choices": Task.STATUS_CHOICES,
        "is_filtered": any(filters[key] for key in ("q", "person", "epic", "kind", "label")),
        "columns": [{"status": value, "name": name, "cards": columns[value]} for value, name in BOARD_STAGES],
        "open_count": sum(len(cards) for cards in columns.values()),
        "overdue_count": sum(card["is_overdue"] for cards in columns.values() for card in cards),
        "done_count": done,
        "done_this_week": tickets.filter(is_done=True, completed_at__date__gte=week_start).count(),
    }


EVENT_NAMES = {**TRACKED_FIELDS, "link": "Verknüpfungen"}


def _event_line(event):
    """One history entry as text: what changed, from what, to what."""
    if event.field == "created":
        return "hat das Ticket erstellt", "", ""
    name = EVENT_NAMES.get(event.field, event.field)
    if event.field == "description":
        return "hat die Beschreibung geändert", "", ""
    return f"hat {name} geändert", event.old_value or "–", event.new_value or "–"


def ticket_page_context(user, task, *, activity="comments"):
    """Everything the ticket page shows on top of ticket_context: people, labels, subtask progress,
    and the activity tab (comments, history or the user's own tracked time)."""
    from app.services.time_tracking import format_duration, running_entry

    now = timezone.now()
    context = ticket_context(user, task)
    subtasks = context["subtasks"]
    entries = list(task.time_entries.filter(user=user).order_by("-started_at"))
    total = sum(entry.duration_seconds(now) for entry in entries)
    running = running_entry(user)
    events = list(task.events.select_related("actor__profile"))
    context.update(
        links=ticket_links(task),
        project_releases=list(task.task_list.releases.all()) if task.task_list_id else [],
        link_choices=LINK_CHOICES,
        activity=activity if activity in ("comments", "history", "time") else "comments",
        card=ticket_card(task, user, now),
        reporter=_person(task.user),
        worker=ASSISTANT_PERSON
        if task.assistant_assigned
        else (_person(task.assignee) if task.assignee_id else None),
        labels=list(task.labels.all()),
        subtasks_done=sum(1 for row in subtasks if row["is_done"]),
        can_comment=task.parent_id is None,
        comment_items=[
            {
                "comment": comment,
                "author": _person(comment.author),
                "time_label": format_user_datetime(comment.created_at, user),
                "is_own": comment.author_id == user.pk,
            }
            for comment in task.comments.select_related("author__profile")
        ],
        history=[
            {
                "actor": _person(event.actor) if event.actor else None,
                "via_assistant": event.via_assistant,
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
    )
    return context


def ticket_form_data(user):
    """For the create and edit dialogs: the next key per project and each epic's project, so the
    dialog can say "Wird LUNORA-157" and offer only the chosen project's epics."""
    projects = TaskList.objects.filter(owner=user)
    epics = Task.objects.filter(user=user, kind=Task.KIND_EPIC, task_list__isnull=False, is_done=False)
    return {
        "next_keys": {project.pk: f"{project.key}-{project.next_number}" for project in projects},
        "epic_projects": dict(epics.values_list("pk", "task_list_id")),
    }


BACKLOG_VIEWS = {"open": "Alle offenen", "mine": "Meine", "overdue": "Überfällig", "done": "Erledigt"}
BACKLOG_SORTS = {
    "priority": "Priorität",
    "due": "Fälligkeit",
    "key": "Nummer",
    "created": "Neueste",
    "updated": "Zuletzt geändert",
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
    return _board_order


def ticket_backlog(user, projects, params):
    """The backlog over ``projects``: their tickets (no epics or subtasks) of one view, grouped by epic."""
    now = timezone.now()
    view = params.get("view") if params.get("view") in BACKLOG_VIEWS else "open"
    sort = params.get("sort") if params.get("sort") in BACKLOG_SORTS else "priority"
    filters = board_filters(user, projects, params)
    base = scope_tickets(user, projects).filter(parent__isnull=True).exclude(kind=Task.KIND_EPIC)
    view_filters = {
        "open": Q(is_done=False),
        "mine": mine_filter(user) & Q(is_done=False),
        "overdue": Q(is_done=False, due_at__lt=now),
        "done": Q(is_done=True),
    }
    counts = base.aggregate(
        **{name: Count("pk", filter=condition) for name, condition in view_filters.items()}
    )
    tickets = (
        filter_tickets(base.filter(view_filters[view]), filters)
        .select_related("task_list", "epic__task_list", "user__profile", "assignee__profile")
        .prefetch_related("labels")
    )
    cards = sorted((ticket_card(ticket, user, now) for ticket in tickets), key=_backlog_order(sort))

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
    for epic in [*epics, None]:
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
        "filters": filters,
        "is_filtered": any(filters[key] for key in ("q", "person", "epic", "kind", "label")),
        "groups": groups,
        "count": len(cards),
        "status_choices": Task.STATUS_CHOICES,
        "epics": [epic for epic in epics if epic.user_id == user.pk and not epic.is_done],
        "releases": list(
            Release.objects.filter(
                task_list__in=[project.pk for project in projects if project.owner_id == user.pk],
                released_at=None,
            ).select_related("task_list")
        ),
    }


def bulk_update_tickets(user, ticket_ids, action, value=""):
    """Apply one backlog action to the chosen tickets; returns how many changed.

    ``status`` works on every visible ticket (as on the board); ``epic`` and ``delete`` only on the
    user's own, like editing and deleting one ticket.
    """
    from app.services.tasks import record_ticket_changes, set_task_status, ticket_snapshot
    from app.services.trash import trash_task

    ids = [int(pk) for pk in ticket_ids if str(pk).isdigit()][:200]
    if action == "status":
        return sum(1 for pk in ids if set_task_status(user, pk, value) is not None)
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


# What the "Verknüpfen" form offers on a ticket: (value, label). "blocked_by" is stored the other way round.
LINK_CHOICES = [
    ("blocks", "blockiert"),
    ("blocked_by", "wird blockiert von"),
    (TicketLink.KIND_RELATES, "hängt zusammen mit"),
]


def ticket_links(task):
    """The ticket's links as seen from it: label, the other ticket, and whether that one still blocks it."""
    links = []
    for link in task.links_out.select_related("to_task__task_list"):
        label = "blockiert" if link.kind == TicketLink.KIND_BLOCKS else "hängt zusammen mit"
        links.append({"link": link, "label": label, "other": link.to_task, "blocks_this": False})
    for link in task.links_in.select_related("from_task__task_list"):
        blocks = link.kind == TicketLink.KIND_BLOCKS
        links.append(
            {
                "link": link,
                "label": "wird blockiert von" if blocks else "hängt zusammen mit",
                "other": link.from_task,
                "blocks_this": blocks and not link.from_task.is_done,
            }
        )
    names = dict(Task.STATUS_CHOICES)
    for item in links:
        item["status_name"] = names[item["other"].status]
    order = {name: index for index, (_value, name) in enumerate(LINK_CHOICES)}
    return sorted(links, key=lambda item: (order[item["label"]], item["other"].key))


def blocked_ticket_ids(tickets):
    """Ids of the given tickets that an open ticket still blocks (for the "blockiert" mark on cards)."""
    return set(
        TicketLink.objects.filter(
            kind=TicketLink.KIND_BLOCKS, to_task__in=tickets, from_task__is_done=False
        ).values_list("to_task_id", flat=True)
    )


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
    source, target = (other, task) if kind == "blocked_by" else (task, other)
    stored = TicketLink.KIND_RELATES if kind == TicketLink.KIND_RELATES else TicketLink.KIND_BLOCKS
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
    label = "hängt zusammen mit"
    if link.kind == TicketLink.KIND_BLOCKS:
        label = "blockiert" if task.pk == link.from_task_id else "wird blockiert von"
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
    for release in project.releases.all():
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
    return releases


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


def set_ticket_assistant(user, task_id, assigned, *, via_assistant=False):
    """Hand the user's own open ticket to their AI assistant, or take it back. True when it changed."""
    from app.services.tasks import record_ticket_changes, ticket_snapshot

    task = (
        Task.objects.filter(user=user, pk=task_id if str(task_id).isdigit() else 0, number__isnull=False)
        .select_related("task_list", "epic__task_list", "release", "assignee")
        .first()
    )
    if task is None or task.assistant_assigned == assigned:
        return False
    before = ticket_snapshot(task)
    task.assistant_assigned = assigned
    task.save(update_fields=["assistant_assigned", "updated_at"])
    record_ticket_changes(task, before, user, via_assistant=via_assistant, fields=("assistant",))
    return True
