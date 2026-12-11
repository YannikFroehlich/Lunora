from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import redirect, render

from app.forms import TaskForm, TaskListForm
from app.models import TASK_COLOR_CHOICES, Task
from app.services.system_settings import disabled_feature_response, feature_enabled
from app.services.tasks import find_project, find_ticket, project_overview, project_timeline
from app.services.tickets import (
    project_backlog,
    project_board,
    project_overview_extras,
    project_releases,
    ticket_form_data,
    ticket_page_context,
    ticket_sidebar,
    tickets_home_context,
)

PROJECT_TABS = ("overview", "timeline", "board", "backlog", "releases")


def ticket_shell_context(request, project, active):
    """What every ticket page needs: the sidebar and the "Ticket erstellen" dialog."""
    create_form = TaskForm(
        user=request.user,
        auto_id="id_new_%s",
        initial={"task_list": project.pk if project and project.owner_id == request.user.pk else None},
    )
    create_form.fields["title"].widget.attrs["placeholder"] = (
        "Was ist zu tun? z. B. „Login reparieren Freitag !hoch“"
    )
    return {
        "active_page": "tasks",
        "project": project,
        "sidebar": ticket_sidebar(request.user, project, active),
        "create_form": create_form,
        "ticket_form_data": ticket_form_data(request.user),
        "stage_choices": TaskForm.STAGE_CHOICES,
        "project_color_choices": TASK_COLOR_CHOICES,
    }


@login_required
def tickets_home(request):
    """/tickets/: every project the user sees, plus the form to create one (posted to the tasks view)."""
    if not feature_enabled("tasks"):
        return disabled_feature_response(request, "tasks")
    context = tickets_home_context(request.user)
    context.update(ticket_shell_context(request, None, "projects"), task_list_form=TaskListForm())
    return render(request, "app/tickets/home.html", context)


@login_required
def ticket_project(request, key, tab="overview"):
    """A project's pages: summary (/tickets/LUNORA/), board, backlog and timeline."""
    if not feature_enabled("tasks"):
        return disabled_feature_response(request, "tasks")
    if tab not in PROJECT_TABS:
        raise Http404
    project = find_project(request.user, key)
    if project is None:
        raise Http404("Dieses Projekt gibt es nicht oder du siehst es nicht.")
    if key != project.key:
        return redirect(request.get_full_path().replace(f"/{key}/", f"/{project.key}/", 1))
    active = (
        request.GET.get("view")
        if tab == "backlog" and request.GET.get("view") in ("mine", "overdue", "done")
        else tab
    )
    context = {**ticket_shell_context(request, project, active), "tab": tab}
    if tab == "backlog":
        context["backlog"] = project_backlog(request.user, project, request.GET)
        return render(request, "app/tickets/backlog.html", context)
    if tab == "releases":
        context["releases"] = project_releases(request.user, project)
        return render(request, "app/tickets/releases.html", context)
    if tab == "board":
        context["board"] = project_board(request.user, project, request.GET)
        return render(request, "app/tickets/board.html", context)
    if tab == "timeline":
        context["timeline"] = project_timeline(
            request.user,
            project,
            request.GET.get("start") or request.GET.get("month"),
            request.GET.get("scale"),
        )
        context["status_choices"] = Task.STATUS_CHOICES
        return render(request, "app/tickets/timeline.html", context)
    context["overview"] = project_overview_extras(
        request.user, project, project_overview(request.user, project)
    )
    return render(request, "app/tickets/overview.html", context)


@login_required
def ticket_detail(request, key):
    """One ticket by its key (/browse/LUNORA-12/), like Jira. Its forms post to the tasks view."""
    if not feature_enabled("tasks"):
        return disabled_feature_response(request, "tasks")
    task = find_ticket(request.user, key)
    if task is None:
        raise Http404("Dieses Ticket gibt es nicht oder du siehst es nicht.")
    if key != task.key:
        return redirect("ticket_detail", task.key)
    context = ticket_shell_context(request, task.task_list, "ticket")
    context.update(ticket_page_context(request.user, task, activity=request.GET.get("activity")))
    if context["can_edit"]:
        context["edit_form"] = TaskForm(instance=task, user=request.user, auto_id="id_edit_%s")
    return render(request, "app/tickets/ticket.html", context)
