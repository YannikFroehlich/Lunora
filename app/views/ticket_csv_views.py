"""CSV export and import of tickets (LUNORA-103); the work is in app/services/ticket_csv.py."""

from django.contrib import messages as django_messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from app.models import TaskList
from app.services import ticket_csv
from app.services.system_settings import disabled_feature_response, feature_enabled
from app.services.throttle import count_hit
from app.services.tickets import ticket_scope
from app.views.tickets_views import ticket_shell_context


@login_required
@require_GET
@never_cache
def ticket_export_csv(request):
    """/tickets/export.csv: the backlog's tickets with its scope, view and filters as a CSV file."""
    if not feature_enabled("tasks"):
        return disabled_feature_response(request, "tasks")
    scope = ticket_scope(request.user, request.GET)
    content = ticket_csv.export_tickets(request.user, scope["shown"], request.GET)
    name = scope["single"].key if scope["single"] else "alle"
    response = HttpResponse(content, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = (
        f'attachment; filename="tickets-{name}-{timezone.localdate().isoformat()}.csv"'
    )
    return response


@login_required
def ticket_import(request):
    """/tickets/import/: upload a CSV into one of the user's projects, map its columns, check every
    row and create all of them or none. The file travels between the steps as text in the form."""
    if not feature_enabled("tasks"):
        return disabled_feature_response(request, "tasks")
    projects = list(TaskList.objects.filter(owner=request.user))
    project = next(
        (
            item
            for item in projects
            if str(item.pk) == (request.POST.get("project") or request.GET.get("project"))
        ),
        None,
    )
    context = {
        **ticket_shell_context(request, project, "import"),
        "import_projects": projects,
        "import_project": project,
        "import_fields": ticket_csv.IMPORT_FIELDS,
        "max_rows": ticket_csv.MAX_ROWS,
        "max_kb": ticket_csv.MAX_BYTES // 1024,
    }
    if request.method != "POST":
        return render(request, "app/tickets/import.html", context)

    if project is None:
        django_messages.error(request, "Wähle eines deiner Projekte.")
        return render(request, "app/tickets/import.html", context)
    if count_hit(f"ticket-import:{request.user.pk}", 3600) > ticket_csv.IMPORT_HITS_PER_HOUR:
        django_messages.error(request, "Zu viele Importe in kurzer Zeit. Versuch es später noch einmal.")
        return render(request, "app/tickets/import.html", context)
    upload = request.FILES.get("file")
    try:
        if upload is not None:
            if upload.size > ticket_csv.MAX_BYTES:
                raise ValidationError(f"Die Datei ist zu groß (höchstens {ticket_csv.MAX_BYTES // 1024} KB).")
            text = ticket_csv.decode_csv(upload.read())
        else:
            text = ticket_csv.decode_csv(request.POST.get("csv_text", ""))
        header, rows = ticket_csv.read_csv(text)
    except ValidationError as error:
        django_messages.error(request, " ".join(error.messages))
        return render(request, "app/tickets/import.html", context)
    if upload is not None:
        mapping = ticket_csv.guess_mapping(header)
    else:
        mapping = [
            value if (value := request.POST.get(f"map_{index}", "")) in ticket_csv.IMPORT_FIELDS else ""
            for index in range(len(header))
        ]
    problems = ticket_csv.mapping_errors(mapping)
    preview = [] if problems else ticket_csv.preview_import(request.user, project, header, rows, mapping)
    error_count = sum(1 for item in preview if item["errors"])
    if request.POST.get("step") == "import" and preview and not error_count:
        created = ticket_csv.import_tickets(request.user, project, preview)
        django_messages.success(
            request, f"{len(created)} Ticket{'' if len(created) == 1 else 's'} in {project.key} importiert."
        )
        return redirect(f"{reverse('tickets_backlog')}?project={project.key}")
    shown_fields = [field for field in ticket_csv.IMPORT_FIELDS if field and field in mapping]
    context.update(
        csv_text=text,
        columns=[
            {"index": index, "heading": heading or f"Spalte {index + 1}", "field": mapping[index]}
            for index, heading in enumerate(header)
        ],
        problems=problems,
        preview=[
            {
                "line": item["line"],
                "cells": [item["values"].get(field, "") for field in shown_fields],
                "errors": item["errors"],
            }
            for item in preview
        ],
        shown_fields=[ticket_csv.IMPORT_FIELDS[field] for field in shown_fields],
        error_count=error_count,
        row_count=len(rows),
    )
    return render(request, "app/tickets/import.html", context)
