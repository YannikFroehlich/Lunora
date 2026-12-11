"""The ticket area's shared parts: which projects a user sees, the sidebar and the start page.

Projects are ``TaskList`` rows and tickets are numbered ``Task`` rows (see app/services/tasks.py);
the area is called "Tickets" in the UI, the models kept their old names.
"""

from django.db.models import Count, Q
from django.utils import timezone

from app.models import TaskList
from app.services.tasks import visible_tasks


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
