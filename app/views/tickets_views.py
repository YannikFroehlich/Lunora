from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse

from app.forms import TaskListForm
from app.services.system_settings import disabled_feature_response, feature_enabled
from app.services.tasks import find_project, project_overview, project_timeline
from app.services.tickets import project_board, ticket_sidebar, tickets_home_context

PROJECT_TABS = ("overview", "timeline", "board", "backlog")


@login_required
def tickets_home(request):
    """/tickets/: every project the user sees, plus the form to create one (posted to the tasks view)."""
    if not feature_enabled("tasks"):
        return disabled_feature_response(request, "tasks")
    context = tickets_home_context(request.user)
    context.update(
        active_page="tasks",
        sidebar=ticket_sidebar(request.user, None, "projects"),
        task_list_form=TaskListForm(),
    )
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
    if tab == "backlog":
        # ponytail: the old tasks page still draws the list until the backlog lands.
        return redirect(f"{reverse('tasks')}?project={project.pk}&layout=list")
    context = {
        "active_page": "tasks",
        "project": project,
        "tab": tab,
        "sidebar": ticket_sidebar(request.user, project, tab),
    }
    if tab == "board":
        context["board"] = project_board(request.user, project, request.GET)
        return render(request, "app/tickets/board.html", context)
    if tab == "timeline":
        context["timeline"] = project_timeline(request.user, project, request.GET.get("month"))
    else:
        context["overview"] = project_overview(request.user, project)
    return render(request, "app/tickets/project.html", context)
