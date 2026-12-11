"""The ticket area's shared parts: which projects a user sees, the sidebar and the start page.

Projects are ``TaskList`` rows and tickets are numbered ``Task`` rows (see app/services/tasks.py);
the area is called "Tickets" in the UI, the models kept their old names.
"""

from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone

from app.models import Conversation, Task, TaskLabel, TaskList
from app.services.notes import display_name
from app.services.tasks import TICKET_KEY_PATTERN, visible_tasks
from app.services.user_preferences import format_user_date, localtime_for_user


def visible_projects(user):
    """Projects the user owns or sees a ticket of, in the owner's order."""
    return TaskList.objects.filter(Q(owner=user) | Q(pk__in=visible_tasks(user).values("task_list_id")))


def project_tickets(user, project):
    """The project's tickets (numbered tasks, subtasks included) the user may see."""
    return visible_tasks(user).filter(task_list=project, number__isnull=False)


def mine_filter(user):
    """Tickets the user works on: assigned to them, or their own without an assignee."""
    return Q(assignee=user) | Q(user=user, assignee__isnull=True)


def ticket_sidebar(user, project, active):
    """The sidebar on every ticket page: views of ``project`` (or none) with counts, and all projects."""
    counts = {}
    if project is not None:
        counts = project_tickets(user, project).aggregate(
            mine=Count("pk", filter=mine_filter(user) & Q(is_done=False)),
            overdue=Count("pk", filter=Q(is_done=False, due_at__lt=timezone.now())),
            done=Count("pk", filter=Q(is_done=True)),
        )
    return {
        "project": project,
        "active": active,
        "counts": counts,
        "projects": list(visible_projects(user)),
    }


def tickets_home_context(user):
    """The start page: one card per project with its open tickets and progress."""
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
    return {
        "cards": cards,
        "inbox_open": visible_tasks(user)
        .filter(task_list__isnull=True, parent__isnull=True, is_done=False)
        .count(),
    }


BOARD_STAGES = [(value, name) for value, name in Task.STATUS_CHOICES if value != Task.STATUS_DONE]
PRIORITY_RANK = {Task.PRIORITY_HIGH: 0, Task.PRIORITY_MEDIUM: 1, Task.PRIORITY_LOW: 2, Task.PRIORITY_NONE: 3}


def _person(user):
    return {"id": user.pk, "name": display_name(user), "initials": Conversation.initials_for_user(user)}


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
        "person": _person(worker),
        "labels": list(ticket.labels.all()),
    }


def board_filters(user, project, params):
    """The board's and backlog's filters from the query string, with the choices they offer."""
    tickets = project_tickets(user, project).select_related("user__profile", "assignee__profile")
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


def project_board(user, project, params):
    """The board: one column per open stage (epics and subtasks stay off it), done ones only counted."""
    now = timezone.now()
    filters = board_filters(user, project, params)
    tickets = (
        filter_tickets(project_tickets(user, project), filters)
        .filter(parent__isnull=True)
        .exclude(kind=Task.KIND_EPIC)
        .select_related("task_list", "epic", "user__profile", "assignee__profile")
        .prefetch_related("labels")
    )
    columns = {value: [] for value, _name in BOARD_STAGES}
    done = 0
    for ticket in tickets:
        if ticket.is_done:
            done += 1
        else:
            columns[ticket.status].append(ticket_card(ticket, user, now))
    week_start = localtime_for_user(now, user).date() - timedelta(days=6)
    return {
        "filters": filters,
        "status_choices": Task.STATUS_CHOICES,
        "is_filtered": any(filters[key] for key in ("q", "person", "epic", "kind", "label")),
        "columns": [
            {"status": value, "name": name, "cards": sorted(columns[value], key=_board_order)}
            for value, name in BOARD_STAGES
        ],
        "open_count": sum(len(cards) for cards in columns.values()),
        "overdue_count": sum(card["is_overdue"] for cards in columns.values() for card in cards),
        "done_count": done,
        "done_this_week": tickets.filter(is_done=True, completed_at__date__gte=week_start).count(),
    }
