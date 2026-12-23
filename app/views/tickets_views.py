import json

from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.text import slugify
from django.views.decorators.http import require_GET, require_POST

from app.forms import TaskForm, TaskLabelForm, TaskListForm, inline_ticket_form
from app.models import (
    TASK_COLOR_CHOICES,
    ProjectRepository,
    SavedTicketFilter,
    Sprint,
    Task,
    TaskLabel,
    TaskTemplate,
    TicketAttachment,
    TicketStar,
)
from app.services import docs
from app.services.file_responses import attachment_response
from app.services.github_integration import WEBHOOK_EVENTS
from app.services.notes import display_name
from app.services.system_settings import disabled_feature_response, feature_enabled
from app.services.tasks import find_project, find_ticket, project_overview
from app.services.ticket_files import (
    TICKET_FILE_ACCEPT,
    attachment_content_type,
    find_visible_attachment,
    ticket_attachments,
)
from app.services.ticket_markdown import (
    render_ticket_markdown,
    toggle_checklist_item,
    visible_ticket_map,
)
from app.services.tickets import (
    BACKLOG_PAGE_SIZE,
    board_active_sprint,
    board_backlog_page,
    board_filters,
    description_templates,
    find_sprint,
    link_candidates,
    project_components,
    project_overview_extras,
    project_releases,
    saved_filter_query_string,
    scope_chips,
    sprint_report,
    starred_items,
    ticket_archive,
    ticket_backlog,
    ticket_board,
    ticket_form_data,
    ticket_links,
    ticket_page_context,
    ticket_projects_context,
    ticket_scope,
    ticket_sidebar,
    ticket_timeline,
    toggle_comment_reaction,
)
from app.services.user_preferences import format_user_datetime

PROJECT_TABS = ("overview", "releases")
# A project's own board, backlog and timeline became the shared ones, filtered to it.
SHARED_VIEWS = {
    "board": "tickets_home",
    "backlog": "tickets_backlog",
    "timeline": "tickets_timeline",
    "archive": "tickets_archive",
}


def ticket_shell_context(request, project, active, base_url="", current_params=None):
    """What every ticket page needs: the sidebar and the "Ticket erstellen" dialog."""
    create_form = TaskForm(
        user=request.user,
        auto_id="id_new_%s",
        initial={"task_list": project.pk if project and project.owner_id == request.user.pk else None},
    )
    create_form.fields["title"].widget.attrs["placeholder"] = (
        "Was ist zu tun? z. B. „Login reparieren Freitag !hoch“"
    )
    create_form.fields["description"].widget.attrs["rows"] = 10
    return {
        "active_page": "tasks",
        "project": project,
        "sidebar": ticket_sidebar(
            request.user, project, active, base_url or reverse("tickets_home"), current_params
        ),
        "create_form": create_form,
        "create_sprints": list(
            Sprint.objects.filter(
                owner=request.user,
                state__in=(Sprint.STATE_PLANNED, Sprint.STATE_ACTIVE),
            ).order_by("state", "created_at", "id")
        ),
        "ticket_form_data": ticket_form_data(request.user),
        "stage_choices": TaskForm.STAGE_CHOICES,
        "resolution_choices": Task.RESOLUTION_CHOICES,
        "project_color_choices": TASK_COLOR_CHOICES,
        "ticket_labels": list(TaskLabel.objects.filter(owner=request.user)),
        "ticket_label_form": TaskLabelForm(auto_id="id_ticket_label_%s"),
        "ticket_templates": list(
            TaskTemplate.objects.filter(owner=request.user)
            .select_related("task_list")
            .prefetch_related("labels")
        ),
    }


@login_required
def tickets_home(request, view="board"):
    """/tickets/ (the board), /tickets/backlog/ and /tickets/timeline/: every project's tickets in one
    view, narrowed to some projects with ?project=KEY."""
    if not feature_enabled("tasks"):
        return disabled_feature_response(request, "tasks")
    default_filter = (
        SavedTicketFilter.objects.filter(user=request.user, is_default=True).first()
        if view == "board"
        else None
    )
    if view == "board" and not request.GET and default_filter is not None:
        default_query = saved_filter_query_string(default_filter.params)
        if default_query:
            return redirect(f"{request.path}?{default_query}")
    scope = ticket_scope(request.user, request.GET)
    projects = scope["shown"]
    active = view
    if view == "backlog" and request.GET.get("view") in ("mine", "overdue", "done"):
        active = request.GET["view"]
    shell = ticket_shell_context(request, scope["single"], active, request.path, request.GET)
    context = {
        **shell,
        "scope": scope,
        "scope_chips": scope_chips(scope, request.GET, has_default_filter=default_filter is not None),
        "own_projects": [project for project in projects if project.owner_id == request.user.pk],
        "show_project": scope["single"] is None,
        "show_saved_filters": view in ("board", "backlog", "timeline"),
        "saved_filters": shell["sidebar"]["saved_filters"],
    }
    if view == "backlog":
        context["backlog"] = ticket_backlog(request.user, projects, request.GET)
        return render(request, "app/tickets/backlog.html", context)
    if view == "archive":
        context["archive"] = ticket_archive(request.user, projects, request.GET)
        return render(request, "app/tickets/archive.html", context)
    if view == "timeline":
        context["timeline"] = ticket_timeline(request.user, projects, request.GET)
        context["status_choices"] = Task.STATUS_CHOICES
        return render(request, "app/tickets/timeline.html", context)
    grouped = request.GET.get("group") == "project" and len(projects) > 1
    toggled = request.GET.copy()
    if grouped:
        toggled.pop("group")
    else:
        toggled["group"] = "project"
    show_covers = request.GET.get("covers") != "0"
    covers_query = request.GET.copy()
    if show_covers:
        covers_query["covers"] = "0"
    else:
        covers_query.pop("covers", None)
    context.update(
        board=ticket_board(request.user, projects, request.GET, grouped=grouped),
        board_return=request.get_full_path(),
        backlog_url=reverse("ticket_board_backlog") + (f"?{request.GET.urlencode()}" if request.GET else ""),
        grouped=grouped,
        group_url=f"?{toggled.urlencode()}",
        show_covers=show_covers,
        covers_url=f"?{covers_query.urlencode()}" if covers_query else request.path,
    )
    return render(request, "app/tickets/board.html", context)


# Query parameters of the drawer's own requests, left out of the board URL its forms return to.
BACKLOG_DRAWER_PARAMS = ("offset", "limit", "search")
# Longer than any description (5000) or comment (2000) needs.
MARKDOWN_PREVIEW_LIMIT = 10000


@login_required
@require_POST
def ticket_markdown_preview(request):
    """/tickets/markdown/preview/: the editor's "Vorschau" tab (LUNORA-112). Renders the posted
    ``text`` with the same Markdown renderer as descriptions and comments, ticket keys linked for
    what this user sees; it stores nothing."""
    if not feature_enabled("tasks"):
        return disabled_feature_response(request, "tasks", json_response=True)
    text = (request.POST.get("text") or "")[:MARKDOWN_PREVIEW_LIMIT]
    html = render_ticket_markdown(text, ticket_map=visible_ticket_map(request.user, [text]))
    response = JsonResponse({"html": str(html)})
    response["Cache-Control"] = "no-store"
    return response


@login_required
@require_POST
def ticket_checklist_toggle(request, key):
    """/browse/<key>/checklist/: toggle one Markdown checklist item in a ticket's description (LUNORA-133)."""
    if not feature_enabled("tasks"):
        return disabled_feature_response(request, "tasks", json_response=True)
    task = find_ticket(request.user, key)
    if task is None:
        return JsonResponse({"error": "Ticket nicht gefunden."}, status=404)
    if task.user_id != request.user.pk:
        return JsonResponse({"error": "Keine Berechtigung."}, status=403)
    payload = {}
    if request.content_type and "application/json" in request.content_type:
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            return JsonResponse({"error": "Ungültiges JSON."}, status=400)
        if not isinstance(payload, dict):
            return JsonResponse({"error": "Ungültiges JSON."}, status=400)
    else:
        payload = request.POST
    raw_index = payload.get("index")
    try:
        item_index = int(raw_index)
    except (TypeError, ValueError):
        return JsonResponse({"error": "Ungültiger Checklisten-Index."}, status=400)
    raw_checked = payload.get("checked")
    if isinstance(raw_checked, bool):
        checked = raw_checked
    elif isinstance(raw_checked, str) and raw_checked.lower() in ("true", "false", "1", "0"):
        checked = raw_checked.lower() in ("true", "1")
    else:
        checked = None
    try:
        new_text, new_checked, done, total = toggle_checklist_item(
            task.description, item_index, checked=checked
        )
    except IndexError:
        return JsonResponse({"error": "Checklisten-Eintrag nicht gefunden."}, status=404)
    if new_text != task.description:
        task.description = new_text
        task.save(update_fields=["description"])
    response = JsonResponse(
        {
            "ok": True,
            "index": item_index,
            "checked": new_checked,
            "done": done,
            "total": total,
            "description": new_text,
        }
    )
    response["Cache-Control"] = "no-store"
    return response


@login_required
@require_GET
def ticket_board_backlog(request):
    """/tickets/board/backlog/: more rows of the board's backlog drawer (LUNORA-93) as an HTML fragment,
    for the board's filters plus ``offset``, ``limit`` and the drawer's ``search``. tickets.js fetches
    it while the drawer is scrolled and when its search changes; it changes nothing (soft-page
    prefetching may call it)."""
    if not feature_enabled("tasks"):
        return disabled_feature_response(request, "tasks")
    scope = ticket_scope(request.user, request.GET)
    projects = scope["shown"]
    active_sprint, _active = board_active_sprint(request.user, request.GET)
    filters = board_filters(request.user, projects, request.GET)

    def number(name, default):
        value = request.GET.get(name) or ""
        return int(value) if value.isdigit() else default

    backlog = board_backlog_page(
        request.user,
        projects,
        filters,
        offset=number("offset", 0),
        limit=number("limit", BACKLOG_PAGE_SIZE),
        search=(request.GET.get("search") or "")[:100],
    )
    board_params = request.GET.copy()
    for name in BACKLOG_DRAWER_PARAMS:
        board_params.pop(name, None)
    board_query = board_params.urlencode()
    response = render(
        request,
        "app/tickets/partials/board_backlog_items.html",
        {
            "backlog": backlog,
            "active_sprint": active_sprint,
            "show_project": scope["single"] is None,
            "board_return": reverse("tickets_home") + (f"?{board_query}" if board_query else ""),
            "backlog_url": reverse("ticket_board_backlog") + (f"?{board_query}" if board_query else ""),
        },
    )
    response["Cache-Control"] = "private, no-store"
    return response


@login_required
def ticket_starred(request):
    """/tickets/starred/: all starred projects and tickets of the signed-in user (LUNORA-72)."""
    if not feature_enabled("tasks"):
        return disabled_feature_response(request, "tasks")
    items = starred_items(request.user)
    context = {
        **ticket_shell_context(request, None, "starred"),
        "starred_projects": [item for item in items if item["kind"] == "project"],
        "starred_tickets": [item for item in items if item["kind"] == "ticket"],
    }
    return render(request, "app/tickets/starred.html", context)


@login_required
def ticket_projects(request):
    """/tickets/projects/: every project the user sees, plus the form to create one (posted to the
    tasks view)."""
    if not feature_enabled("tasks"):
        return disabled_feature_response(request, "tasks")
    context = ticket_projects_context(request.user)
    context.update(ticket_shell_context(request, None, "projects"), task_list_form=TaskListForm())
    return render(request, "app/tickets/home.html", context)


def release_notes_download(releases, release_id):
    """?notes=<release id> on the releases page: that release's notes as a Markdown file."""
    item = next((item for item in releases if str(item["release"].pk) == release_id), None)
    if item is None:
        raise Http404("Dieses Release gibt es nicht.")
    filename = f"release-notes-{slugify(item['release'].name) or item['release'].pk}.md"
    response = HttpResponse(item["notes"], content_type="text/markdown; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


@login_required
def ticket_project(request, key, tab="overview"):
    """A project's own pages: summary (/tickets/LUNORA/) and releases."""
    if not feature_enabled("tasks"):
        return disabled_feature_response(request, "tasks")
    if tab not in PROJECT_TABS and tab not in SHARED_VIEWS:
        raise Http404
    project = find_project(request.user, key)
    if project is None:
        raise Http404("Dieses Projekt gibt es nicht oder du siehst es nicht.")
    if tab in SHARED_VIEWS:
        query = request.GET.copy()
        query.setlist("project", [project.key])
        return redirect(f"{reverse(SHARED_VIEWS[tab])}?{query.urlencode()}")
    if key != project.key:
        return redirect(request.get_full_path().replace(f"/{key}/", f"/{project.key}/", 1))
    context = {
        **ticket_shell_context(request, project, tab),
        "tab": tab,
        "project_is_starred": TicketStar.objects.filter(user=request.user, project=project).exists(),
    }
    if tab == "releases":
        context["releases"] = project_releases(request.user, project)
        if "notes" in request.GET:
            return release_notes_download(context["releases"], request.GET["notes"])
        # The notes as the ticket pages render Markdown (LUNORA-112), shown under "Release-Notes ansehen".
        ticket_map = visible_ticket_map(request.user, [item["notes"] for item in context["releases"]])
        for item in context["releases"]:
            item["notes_html"] = render_ticket_markdown(item["notes"], ticket_map=ticket_map)
        if feature_enabled("docs") and project.owner_id == request.user.pk:
            context["doc_location"] = docs.project_location(request.user, project)
        return render(request, "app/tickets/releases.html", context)
    context["overview"] = project_overview_extras(
        request.user, project, project_overview(request.user, project)
    )
    context["components"] = project_components(request.user, project)
    if project.owner_id == request.user.pk:
        repository = ProjectRepository.objects.filter(project=project).first()
        context["github"] = {
            "repository": repository,
            "webhook_url": request.build_absolute_uri(reverse("github_webhook", args=[repository.webhook_id]))
            if repository
            else "",
            "events": WEBHOOK_EVENTS,
            "last_delivery": format_user_datetime(repository.last_delivery_at, request.user)
            if repository and repository.last_delivery_at
            else "",
        }
        context["description_templates"] = [
            (kind, label, text)
            for (kind, label), text in zip(
                Task.KIND_CHOICES, description_templates(project).values(), strict=True
            )
        ]
        context["component_people"] = [
            (person.pk, display_name(person))
            for person in TaskForm(user=request.user).fields["assignee"].queryset
        ]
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
    if feature_enabled("docs"):
        context.update(docs.ticket_docs_context(request.user, task))
    context["attachments"] = ticket_attachments(request.user, task)
    context["attachment_accept"] = TICKET_FILE_ACCEPT
    if context["can_edit"]:
        context["edit_form"] = TaskForm(instance=task, user=request.user, auto_id="id_edit_%s")
        context["inline_form"] = inline_ticket_form(task, request.user)
        if not task.parent_id:
            context["subtask_form"] = TaskForm(
                user=request.user,
                initial={"assignee": task.assignee_id},
                auto_id="id_subtask_%s",
            )
    return render(request, "app/tickets/ticket.html", context)


@login_required
@require_GET
def ticket_link_candidates(request, key):
    """The link combobox's options, fetched on first focus instead of with every page (LUNORA-162)."""
    if not feature_enabled("tasks"):
        return disabled_feature_response(request, "tasks")
    task = find_ticket(request.user, key)
    if task is None:
        raise Http404("Dieses Ticket gibt es nicht oder du siehst es nicht.")
    linked = [item["other"].pk for item in ticket_links(task)]
    return render(
        request,
        "app/tickets/partials/ticket_link_options.html",
        {"link_candidates": link_candidates(request.user, task, linked)},
    )


@login_required
@require_GET
def ticket_drawer(request, key):
    """Lightweight HTML fragment for the board/backlog slide-over ticket drawer (LUNORA-134)."""
    if not feature_enabled("tasks"):
        return disabled_feature_response(request, "tasks")
    task = find_ticket(request.user, key)
    if task is None:
        raise Http404("Dieses Ticket gibt es nicht oder du siehst es nicht.")
    raw_return = (request.GET.get("return_to") or "").strip()
    if raw_return and url_has_allowed_host_and_scheme(
        raw_return, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return_to = raw_return
    else:
        return_to = reverse("tickets_home")
    context = ticket_page_context(request.user, task, activity="comments")
    context["drawer_return_to"] = return_to
    context["attachments"] = ticket_attachments(request.user, task)
    context["attachment_accept"] = TICKET_FILE_ACCEPT
    if context["can_edit"]:
        context["inline_form"] = inline_ticket_form(task, request.user)
    return render(request, "app/tickets/partials/ticket_drawer_body.html", context)


@login_required
@require_POST
def ticket_comment_reaction(request, key, comment_id):
    """Toggle an emoji reaction on a visible ticket comment (LUNORA-118)."""
    is_fetch = request.headers.get("X-Requested-With") == "fetch" or "application/json" in (
        request.headers.get("Accept") or ""
    )
    if not feature_enabled("tasks"):
        return disabled_feature_response(request, "tasks", json_response=is_fetch)
    task = find_ticket(request.user, key)
    if task is None:
        if is_fetch:
            return JsonResponse({"error": "Ticket nicht gefunden."}, status=404)
        raise Http404("Dieses Ticket gibt es nicht oder du siehst es nicht.")
    emoji = (request.POST.get("emoji") or "").strip()
    result = toggle_comment_reaction(request.user, task, comment_id, emoji)
    if result is None:
        if is_fetch:
            return JsonResponse({"error": "Ungültige Reaktion oder Kommentar nicht gefunden."}, status=400)
        return redirect("ticket_detail", task.key)
    reacted, summary = result
    if is_fetch:
        return JsonResponse(
            {
                "ok": True,
                "comment_id": comment_id,
                "emoji": emoji,
                "reacted": reacted,
                "reactions": summary,
            }
        )
    return redirect(f"{reverse('ticket_detail', args=[task.key])}#ticket-activity")


@login_required
@require_GET
def ticket_attachment(request, file_id, disposition):
    """A ticket's attached file, for whoever sees the ticket. Only pictures open inline."""
    if not feature_enabled("tasks"):
        return disabled_feature_response(request, "tasks")
    attachment = find_visible_attachment(request.user, file_id)
    if attachment is None or disposition not in ("inline", "download"):
        raise Http404("Diesen Anhang gibt es nicht oder du siehst ihn nicht.")
    if attachment.kind != TicketAttachment.KIND_IMAGE:
        disposition = "download"
    return attachment_response(
        request, attachment, disposition, content_type=attachment_content_type(attachment)
    )


@login_required
def ticket_sprint_report(request, sprint_id):
    """/tickets/sprints/<id>/: a sprint looked back on (done, carried over, burndown, velocity)."""
    if not feature_enabled("tasks"):
        return disabled_feature_response(request, "tasks")
    sprint = find_sprint(request.user, sprint_id)
    if sprint is None:
        raise Http404("Diesen Sprint gibt es nicht oder du siehst ihn nicht.")
    report = sprint_report(request.user, sprint, points=request.GET.get("unit") == "points")
    context = {
        **ticket_shell_context(request, None, "backlog"),
        "report": report,
        # The burndown partial reads the board's names.
        "report_board": {"burndown": report["burndown"], "active_sprint": sprint},
        "report_sections": [
            {"id": "done", "title": "Erledigt", "cards": report["done"]},
            {"id": "moved", "title": "Verschoben", "cards": report["moved"]},
            {"id": "open", "title": "Noch offen", "cards": report["still_open"]},
        ],
    }
    return render(request, "app/tickets/sprint_report.html", context)
