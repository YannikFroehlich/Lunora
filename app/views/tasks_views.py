from datetime import date
from urllib.parse import urlparse

from django.contrib import messages as django_messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import HttpResponse, QueryDict
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import content_disposition_header

from app.forms import (
    INLINE_TICKET_FIELDS,
    TaskForm,
    TaskLabelForm,
    TaskListForm,
    TaskRescheduleForm,
    TaskTemplateUseForm,
    TaskTimeEntryForm,
    task_form_data,
)
from app.models import AuditLogEntry, ProjectComponent, ProjectRepository, Task, TaskLabel, TaskList
from app.services import audit_log, github_integration
from app.services.notes import display_name
from app.services.notifications import (
    materialize_task_assignment_notifications,
    materialize_task_comment_notification,
    materialize_task_return_notification,
    materialize_task_share_notifications,
    sync_task_mention_notifications,
)
from app.services.system_settings import disabled_feature_response, feature_enabled
from app.services.tasks import (
    add_task_comment,
    create_task_from_template,
    create_task_label,
    create_task_list,
    delete_task_comment,
    delete_task_label,
    delete_task_list,
    delete_task_template,
    duplicate_ticket,
    edit_task_comment,
    get_tasks_context,
    leave_task_share,
    move_task,
    move_task_list,
    rearm_task_reminders,
    record_ticket_changes,
    record_ticket_created,
    rename_task_list,
    reschedule_task,
    return_task,
    save_task_template,
    set_task_status,
    shift_ticket_dates,
    ticket_snapshot,
    toggle_task,
    visible_tasks,
)
from app.services.ticket_files import add_ticket_attachments, delete_ticket_attachment
from app.services.ticket_summary import summarize_ticket
from app.services.ticket_watchers import set_watching
from app.services.tickets import (
    WIP_STAGES,
    add_ticket_link,
    archive_done_tickets,
    archive_ticket,
    bulk_update_tickets,
    complete_sprint,
    delete_component,
    delete_sprint,
    delete_ticket_filter,
    delete_ticket_link,
    label_names,
    own_release,
    own_sprint,
    record_label_change,
    save_component,
    save_description_templates,
    save_release,
    save_sprint,
    save_ticket_filter,
    save_wip_limits,
    set_ticket_release,
    set_ticket_sprint,
    start_sprint,
    toggle_default_ticket_filter,
    toggle_ticket_star,
    unarchive_ticket,
)
from app.services.time_tracking import (
    add_manual_entry,
    annotate_task_items,
    delete_entry,
    month_start_for,
    running_timer_context,
    stop_timer,
    time_report,
    time_report_csv,
    toggle_timer,
    week_start_for,
)
from app.services.trash import trash_task
from app.services.user_preferences import format_user_datetime
from app.views.navigation import local_return_to
from app.views.tickets_views import ticket_shell_context
from app.views.trash_views import trashed_message


@login_required
def tasks(request):
    if not feature_enabled("tasks"):
        return disabled_feature_response(request, "tasks")

    # Old links into a project on this page (?project=<id>&layout=board) open the board or backlog of it.
    if request.method == "GET" and request.GET.get("project", "").isdigit():
        project = TaskList.objects.filter(owner=request.user, pk=request.GET["project"]).first()
        if project:
            url_name = "tickets_home" if request.GET.get("layout") == "board" else "tickets_backlog"
            return redirect(f"{reverse(url_name)}?project={project.key}")

    form_name = request.POST.get("form_name") if request.method == "POST" else None
    task_form = TaskForm(user=request.user)
    edit_form = None
    editing_task_id = None

    if form_name == "task_add":
        task_form = TaskForm(request.POST, user=request.user)
        if task_form.is_valid():
            task = task_form.save(commit=False)
            task.user = request.user
            # A partial POST (e.g. the inline "add subtask" quick form) omits these
            # optional selects entirely, which ModelForm cleans to "" rather than the
            # model's "none" default — normalize so both mean the same thing in the DB.
            task.priority = task.priority or Task.PRIORITY_NONE
            task.recurrence_rule = task.recurrence_rule or Task.RECURRENCE_NONE
            # "+ Ticket erstellen" in a board column starts the ticket in that column and active sprint.
            if request.POST.get("stage") in (Task.STATUS_OPEN, *Task.WORKING_STAGES):
                task.stage = request.POST["stage"]
            if (
                task.task_list_id
                and task.parent_id is None
                and task.kind != Task.KIND_EPIC
                and request.POST.get("sprint_id")
            ):
                sprint = own_sprint(request.user, request.POST.get("sprint_id"))
                if sprint and sprint.state in (sprint.STATE_PLANNED, sprint.STATE_ACTIVE):
                    task.sprint = sprint
            task.save()
            task_form.save_m2m()
            record_ticket_created(task, request.user)
            materialize_task_assignment_notifications([task])
            materialize_task_share_notifications(task_form.save_shares(task))
            if task.description:
                sync_task_mention_notifications(task, request.user, task.description)
            django_messages.success(
                request,
                _created_message(task, task_form.quick_add_result, request.user),
                extra_tags=f"ticket-open-{task.key}" if task.key else "",
            )
            # The command palette adds tasks from any page and wants to stay there.
            return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "task_timer":
        task = visible_tasks(request.user).filter(pk=_positive_int(request.POST.get("task_id"))).first()
        if task is None:
            django_messages.error(request, "Dieses Ticket wurde nicht gefunden.")
        else:
            try:
                result = toggle_timer(request.user, task)
            except ValueError as error:
                django_messages.error(request, str(error))
            else:
                django_messages.success(
                    request, f"Timer für „{task.title}“ {'gestartet' if result == 'started' else 'gestoppt'}."
                )
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "task_toggle":
        toggle_task(request.user, request.POST.get("task_id"), request.POST.get("is_done") == "on")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "task_status":
        # The board's columns (and their move buttons): open, in progress or done.
        if (
            set_task_status(request.user, request.POST.get("task_id") or 0, request.POST.get("status"))
            is None
        ):
            django_messages.error(request, "Status konnte nicht geändert werden.")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "release_save":
        try:
            release_date = date.fromisoformat(request.POST.get("release_date") or "")
        except ValueError:
            release_date = None
        error = save_release(
            request.user,
            request.POST.get("task_list_id"),
            request.POST.get("name"),
            release_date,
            request.POST.get("release_id"),
        )
        if error:
            django_messages.error(request, error)
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name in ("release_toggle", "release_delete"):
        release = own_release(request.user, request.POST.get("release_id"))
        if release and form_name == "release_delete":
            release.delete()
            django_messages.success(request, f"Release „{release.name}“ gelöscht.")
        elif release:
            release.released_at = None if release.released_at else timezone.now()
            release.save(update_fields=["released_at"])
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "ticket_dates":

        def days(name):
            value = request.POST.get(name) or "0"
            return max(-3650, min(3650, int(value))) if value.lstrip("-").isdigit() else 0

        task = shift_ticket_dates(
            request.user, request.POST.get("task_id"), move_days=days("move_days"), end_days=days("end_days")
        )
        if task is None:
            django_messages.error(request, "Die Daten konnten nicht verschoben werden.")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "ticket_release":
        set_ticket_release(request.user, request.POST.get("task_id"), request.POST.get("release_id"))
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "ticket_sprint":
        set_ticket_sprint(
            request.user,
            request.POST.get("task_id"),
            request.POST.get("sprint_id") or "",
            stage=request.POST.get("stage") or None,
        )
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "ticket_star_toggle":
        toggle_ticket_star(
            request.user,
            project_id=request.POST.get("project_id"),
            task_id=request.POST.get("task_id"),
        )
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "ticket_watch":
        set_watching(request.user, request.POST.get("task_id"), request.POST.get("watching") == "1")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "ticket_filter_save":
        target = local_return_to(request) or ""
        query_params = QueryDict(urlparse(target).query)
        saved, error = save_ticket_filter(
            request.user,
            name=request.POST.get("name"),
            params=query_params,
            is_default=bool(request.POST.get("is_default")),
        )
        if error:
            django_messages.error(request, error)
        else:
            django_messages.success(request, f"Filter „{saved.name}“ gespeichert.")
        return redirect(target or request.get_full_path())
    elif form_name == "ticket_filter_rename":
        saved, error = save_ticket_filter(
            request.user,
            name=request.POST.get("name"),
            is_default=bool(request.POST.get("is_default")),
            filter_id=_positive_int(request.POST.get("filter_id")) or 0,
        )
        if error:
            django_messages.error(request, error)
        else:
            django_messages.success(request, f"Filter „{saved.name}“ aktualisiert.")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "ticket_filter_default":
        saved = toggle_default_ticket_filter(request.user, _positive_int(request.POST.get("filter_id")) or 0)
        if saved is None:
            django_messages.error(request, "Dieser Filter wurde nicht gefunden.")
        elif saved.is_default:
            django_messages.success(request, f"„{saved.name}“ ist jetzt die Standardansicht des Boards.")
        else:
            django_messages.success(request, f"„{saved.name}“ ist nicht mehr die Standardansicht.")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "ticket_filter_delete":
        if delete_ticket_filter(request.user, _positive_int(request.POST.get("filter_id")) or 0):
            django_messages.success(request, "Filter gelöscht.")
        else:
            django_messages.error(request, "Dieser Filter wurde nicht gefunden.")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "ticket_archive":
        if archive_ticket(request.user, request.POST.get("task_id")):
            django_messages.success(request, "Ticket archiviert.")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "ticket_unarchive":
        if unarchive_ticket(request.user, request.POST.get("task_id")):
            django_messages.success(request, "Ticket aus dem Archiv wiederhergestellt.")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "tickets_archive_done":
        count = archive_done_tickets(
            request.user,
            sprint_id=request.POST.get("sprint_id"),
            project_keys=request.POST.getlist("project"),
        )
        if count:
            django_messages.success(
                request,
                f"{count} erledigte{'s' if count == 1 else ''} Ticket{'' if count == 1 else 's'} archiviert.",
            )
        else:
            django_messages.error(request, "Keine erledigten Tickets zum Archivieren gefunden.")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "sprint_save":
        sprint, error = save_sprint(
            request.user,
            request.POST.get("name"),
            goal=request.POST.get("goal") or "",
            start_date=_iso_date(request.POST.get("start_date")),
            end_date=_iso_date(request.POST.get("end_date")),
            is_infinite=request.POST.get("is_infinite") == "on",
            sprint_id=request.POST.get("sprint_id") or None,
            start_now=request.POST.get("start_now") == "on",
        )
        if error:
            django_messages.error(request, error)
        elif sprint:
            action = (
                "aktualisiert"
                if request.POST.get("sprint_id")
                else ("gestartet" if sprint.state == sprint.STATE_ACTIVE else "angelegt")
            )
            django_messages.success(request, f"Sprint „{sprint.name}“ {action}.")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "sprint_start":
        sprint, error = start_sprint(
            request.user,
            request.POST.get("sprint_id"),
            name=request.POST.get("name"),
            goal=request.POST.get("goal"),
            start_date=_iso_date(request.POST.get("start_date")) if "start_date" in request.POST else None,
            end_date=_iso_date(request.POST.get("end_date")) if "end_date" in request.POST else None,
            is_infinite=(request.POST.get("is_infinite") == "on")
            if "is_infinite_present" in request.POST
            else None,
        )
        if error:
            django_messages.error(request, error)
        elif sprint:
            django_messages.success(request, f"Sprint „{sprint.name}“ gestartet.")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "sprint_complete":
        target_id = request.POST.get("target_sprint_id") or ""
        new_sprint = None
        if target_id == "__new__":
            target_id = ""
            new_sprint = {
                "name": request.POST.get("new_sprint_name"),
                "goal": request.POST.get("new_sprint_goal") or "",
                "start_date": _iso_date(request.POST.get("new_sprint_start_date")),
                "end_date": _iso_date(request.POST.get("new_sprint_end_date")),
                "is_infinite": request.POST.get("new_sprint_is_infinite") == "on",
                "start_now": request.POST.get("new_sprint_start_now") == "on",
            }
        moved, done_count, error = complete_sprint(
            request.user,
            request.POST.get("sprint_id"),
            target_sprint_id=target_id,
            new_sprint=new_sprint,
        )
        if error:
            django_messages.error(request, error)
        else:
            extra = f" · {moved} offene{'s' if moved == 1 else ''} verschoben" if moved else ""
            django_messages.success(request, f"Sprint abgeschlossen ({done_count} erledigt{extra}).")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "sprint_delete":
        name = delete_sprint(request.user, request.POST.get("sprint_id"))
        if name:
            django_messages.success(
                request, f"Sprint „{name}“ gelöscht. Seine Tickets liegen wieder im Backlog."
            )
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "ticket_wip_limits":
        raw = {stage: request.POST.get(f"wip_{stage}", "") for stage, _name in WIP_STAGES}
        _limits, error = save_wip_limits(request.user, raw)
        if error:
            django_messages.error(request, error)
        else:
            django_messages.success(request, "WIP-Limits gespeichert.")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "ticket_link_add":
        error = add_ticket_link(
            request.user,
            request.POST.get("task_id"),
            request.POST.get("link_kind"),
            request.POST.get("link_key"),
        )
        if error:
            django_messages.error(request, error)
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "ticket_link_delete":
        delete_ticket_link(request.user, request.POST.get("link_id"))
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "ticket_pull_link":
        try:
            item = github_integration.link_pull_request(
                request.user, request.POST.get("task_id"), request.POST.get("pull")
            )
            if not item.state:
                django_messages.info(
                    request,
                    f"PR #{item.ref} verknüpft. GitHub hat Titel und Status nicht verraten, "
                    "sie kommen mit der nächsten Änderung am PR.",
                )
        except ValidationError as error:
            django_messages.error(request, " ".join(error.messages))
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "ticket_pull_unlink":
        github_integration.unlink_pull_request(
            request.user, request.POST.get("task_id"), request.POST.get("pull")
        )
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "ticket_attachment_add":
        error = add_ticket_attachments(
            request.user, request.POST.get("task_id"), request.FILES.getlist("attachments")
        )
        if error:
            django_messages.error(request, error)
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "ticket_attachment_delete":
        if delete_ticket_attachment(request.user, request.POST.get("file_id")):
            django_messages.success(request, "Anhang gelöscht.")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "task_bulk":
        # The backlog's bulk bar: one action for every ticked ticket.
        action = request.POST.get("bulk_action")
        # Adding and removing a label share one label field.
        field = "label" if action in ("label_add", "label_remove") else action
        value = request.POST.get(f"bulk_{field}", "")
        changed = bulk_update_tickets(request.user, request.POST.getlist("task_ids"), action, value)
        if changed:
            django_messages.success(request, f"{changed} Ticket{'' if changed == 1 else 's'} geändert.")
        else:
            django_messages.error(request, "Keine Tickets geändert.")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "task_share_leave":
        task = leave_task_share(request.user, request.POST.get("task_id") or 0)
        if task is not None:
            django_messages.success(request, f"„{task.title}“ wird nicht mehr mit dir geteilt.")
        return redirect(request.get_full_path())
    elif form_name == "task_reschedule":
        # Sent by dropping a task onto another day (or time slot) in the calendar.
        reschedule_form = TaskRescheduleForm(request.POST)
        if not reschedule_form.is_valid() or not reschedule_task(
            request.user,
            reschedule_form.cleaned_data["task_id"],
            due_date=reschedule_form.cleaned_data["due_date"],
            due_time=reschedule_form.cleaned_data["due_time"],
        ):
            django_messages.error(request, "Ticket konnte nicht verschoben werden.")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "task_comment":
        try:
            comment = add_task_comment(
                request.user, request.POST.get("task_id") or 0, request.POST.get("body")
            )
        except ValidationError as error:
            django_messages.error(request, " ".join(error.messages))
        else:
            if comment is None:
                django_messages.error(request, "Dieses Ticket kann nicht kommentiert werden.")
            else:
                mentioned_ids = sync_task_mention_notifications(
                    comment.task, request.user, comment.body, comment=comment
                )
                materialize_task_comment_notification(comment, exclude_user_ids=mentioned_ids)
                # Back to the ticket page, or reopen the conversation that was just written in.
                return redirect(
                    local_return_to(request) or f"{request.get_full_path()}#task-comments-{comment.task_id}"
                )
        return redirect(request.get_full_path())
    elif form_name == "ticket_summarize":
        # LUNORA-172, LUNORA-187: an AI summary or next steps, posted as a comment marked as the assistant's.
        task = (
            visible_tasks(request.user)
            .filter(pk=_positive_int(request.POST.get("task_id")), number__isnull=False)
            .first()
        )
        if task is not None:
            try:
                summary = summarize_ticket(request.user, task, request.POST.get("kind") or "ticket")
            except ValidationError as error:
                django_messages.error(request, " ".join(error.messages))
            else:
                add_task_comment(request.user, task.pk, summary, via_assistant=True)
                django_messages.success(request, "Antwort der KI als Kommentar gespeichert.")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name in ("task_comment_edit", "task_comment_delete"):
        comment_id = request.POST.get("comment_id") or 0
        try:
            if form_name == "task_comment_edit":
                comment = edit_task_comment(request.user, comment_id, request.POST.get("body"))
                if comment is not None:
                    sync_task_mention_notifications(comment.task, request.user, comment.body, comment=comment)
                task_id = comment.task_id if comment else None
            else:
                task_id = delete_task_comment(request.user, comment_id)
        except ValidationError as error:
            django_messages.error(request, " ".join(error.messages))
            return redirect(local_return_to(request) or request.get_full_path())
        if task_id is None:
            django_messages.error(request, "Dieser Kommentar kann nicht geändert werden.")
            return redirect(local_return_to(request) or request.get_full_path())
        return redirect(local_return_to(request) or f"{request.get_full_path()}#task-comments-{task_id}")
    elif form_name == "task_return":
        task = return_task(request.user, request.POST.get("task_id") or 0)
        if task is None:
            django_messages.error(request, "Dieses Ticket kann nicht zurückgegeben werden.")
        else:
            materialize_task_return_notification(
                task, request.user, (request.POST.get("reason") or "").strip()
            )
            django_messages.success(request, f"„{task.title}“ an {display_name(task.user)} zurückgegeben.")
        return redirect(request.get_full_path())
    elif form_name == "task_template_save":
        try:
            template = save_task_template(request.user, request.POST.get("task_id") or 0)
        except ValidationError as error:
            django_messages.error(request, " ".join(error.messages))
        else:
            if template:
                django_messages.success(request, f"Vorlage „{template.title}“ gespeichert.")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "task_template_use":
        use_form = TaskTemplateUseForm(request.POST)
        task = (
            create_task_from_template(
                request.user,
                use_form.cleaned_data["template_id"],
                due_at=use_form.cleaned_data["due_at"],
                task_list_id=request.POST.get("task_list_id") or None,
            )
            if use_form.is_valid()
            else None
        )
        if task is None:
            django_messages.error(request, "Ticket konnte nicht aus der Vorlage erstellt werden.")
        else:
            django_messages.success(request, f"Ticket „{task.title}“ aus Vorlage erstellt.")
            if task.key and request.POST.get("open_ticket") == "1":
                return redirect("ticket_detail", task.key)
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "task_template_delete":
        if delete_task_template(request.user, request.POST.get("template_id") or 0):
            django_messages.success(request, "Vorlage gelöscht.")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "ticket_duplicate":
        clone = duplicate_ticket(
            request.user,
            request.POST.get("task_id") or 0,
            include_subtasks=request.POST.get("include_subtasks") != "0",
        )
        if clone is None:
            django_messages.error(request, "Ticket konnte nicht dupliziert werden.")
            return redirect(local_return_to(request) or request.get_full_path())
        django_messages.success(request, f"Ticket {clone.key or clone.title} als Kopie erstellt.")
        if clone.key:
            return redirect("ticket_detail", clone.key)
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "task_delete":
        if item := trash_task(request.user, request.POST.get("task_id") or 0):
            trashed_message(request, item, "Ticket in den Papierkorb gelegt.")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "task_edit":
        editing_task_id = request.POST.get("task_id")
        task = Task.objects.filter(user=request.user, pk=editing_task_id).first()
        if task is None:
            django_messages.error(request, "Ticket konnte nicht bearbeitet werden.")
            return redirect(request.get_full_path())
        before = (task.due_at, ticket_snapshot(task))
        edit_form = TaskForm(request.POST, instance=task, user=request.user, auto_id="id_edit_%s")
        if edit_form.is_valid():
            _save_task_edit(request, edit_form, *before)
            django_messages.success(request, "Ticket aktualisiert.")
            # Opened from a ticket page (/tasks/?edit=…&back=…): go back there.
            return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "ticket_field":
        # One field changed in the ticket page's details: validated and saved like the edit dialog.
        field = request.POST.get("field")
        task = Task.objects.filter(user=request.user, pk=request.POST.get("task_id") or 0).first()
        if task is None or field not in INLINE_TICKET_FIELDS:
            django_messages.error(request, "Das ließ sich nicht ändern.")
            return redirect(local_return_to(request) or request.get_full_path())
        before = (task.due_at, ticket_snapshot(task))
        labels_before = label_names(task)
        data = task_form_data(task, request.user)
        data.setlist(field, request.POST.getlist(field))
        field_form = TaskForm(data, instance=task, user=request.user)
        if field_form.is_valid():
            record_label_change(_save_task_edit(request, field_form, *before), request.user, labels_before)
        else:
            django_messages.error(
                request, " ".join(error for errors in field_form.errors.values() for error in errors)
            )
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "task_list_add":
        list_form = TaskListForm(request.POST, request.FILES)
        if list_form.is_valid():
            try:
                project = create_task_list(
                    request.user,
                    name=list_form.cleaned_data["name"],
                    color=list_form.cleaned_data["color"],
                    key=list_form.cleaned_data["key"],
                    image=list_form.cleaned_data.get("image"),
                    repository=list_form.cleaned_data["repository"],
                )
                audit_log.record(
                    AuditLogEntry.ACTION_GITHUB_WEBHOOK,
                    request,
                    summary=f"Projekt {project.key} mit {project.repository.full_name} verknüpft",
                )
                django_messages.success(request, f"Projekt {project.key} erstellt.")
                # Its overview says what is still missing: the webhook.
                return redirect("ticket_project", key=project.key)
            except ValidationError as error:
                django_messages.error(request, " ".join(error.messages))
        else:
            django_messages.error(
                request,
                "Der Projektname darf nicht leer sein."
                if "name" in list_form.errors
                else " ".join(list_form.errors.get("image", [])) or "Das Projekt ließ sich nicht anlegen.",
            )
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "task_list_rename":
        try:
            rename_task_list(
                request.user,
                request.POST.get("task_list_id"),
                name=request.POST.get("name"),
                color=request.POST.get("color"),
                image=request.FILES.get("image"),
                remove_image=request.POST.get("remove_image") == "1",
            )
        except TaskList.DoesNotExist:
            pass
        except ValidationError as error:
            django_messages.error(request, " ".join(error.messages))
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "task_list_delete":
        try:
            delete_task_list(request.user, request.POST.get("task_list_id"))
            django_messages.success(request, "Projekt gelöscht.")
        except TaskList.DoesNotExist:
            pass
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name in ("project_github_save", "project_github_secret"):
        return _project_github_action(request, form_name)
    elif form_name == "project_component_save":
        try:
            component = save_component(
                request.user,
                request.POST.get("task_list_id"),
                name=request.POST.get("name"),
                default_assignee_id=request.POST.get("default_assignee"),
                component_id=request.POST.get("component_id"),
            )
            django_messages.success(request, f"Komponente „{component.name}“ gespeichert.")
        except (TaskList.DoesNotExist, ProjectComponent.DoesNotExist):
            django_messages.error(request, "Die Komponente ließ sich nicht speichern.")
        except ValidationError as error:
            django_messages.error(request, " ".join(error.messages))
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "project_templates_save":
        try:
            project = save_description_templates(
                request.user,
                request.POST.get("task_list_id"),
                {kind: request.POST.get(f"template_{kind}") for kind, _label in Task.KIND_CHOICES},
            )
            django_messages.success(request, f"Beschreibungsvorlagen für {project.key} gespeichert.")
        except TaskList.DoesNotExist:
            pass
        except ValidationError as error:
            django_messages.error(request, " ".join(error.messages))
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "project_component_delete":
        if component := delete_component(request.user, request.POST.get("component_id")):
            django_messages.success(request, f"Komponente „{component.name}“ gelöscht.")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "task_label_add":
        label_form = TaskLabelForm(request.POST)
        if label_form.is_valid():
            try:
                create_task_label(
                    request.user,
                    name=label_form.cleaned_data["name"],
                    color=label_form.cleaned_data["color"],
                )
                django_messages.success(request, "Label erstellt.")
            except ValidationError as error:
                django_messages.error(request, " ".join(error.messages))
        else:
            django_messages.error(request, "Der Labelname darf nicht leer sein.")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "task_label_delete":
        try:
            delete_task_label(request.user, request.POST.get("task_label_id"))
            django_messages.success(request, "Label gelöscht.")
        except TaskLabel.DoesNotExist:
            pass
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "task_reorder":
        try:
            move_task(
                request.user,
                task_id=request.POST.get("task_id"),
                target_id=request.POST.get("target_id"),
                placement=request.POST.get("placement"),
            )
        except (Task.DoesNotExist, ValidationError):
            pass
        return redirect(f"{request.path}?sort=manual")
    elif form_name == "ticket_rank":
        # The backlog's manual order: one own ticket before or after another (LUNORA-56).
        try:
            move_task(
                request.user,
                task_id=request.POST.get("task_id"),
                target_id=request.POST.get("target_id"),
                placement=request.POST.get("placement"),
            )
        except (Task.DoesNotExist, ValidationError, ValueError):
            django_messages.error(request, "Die Reihenfolge konnte nicht geändert werden.")
        return redirect(local_return_to(request) or request.get_full_path())
    elif form_name == "task_list_reorder":
        try:
            move_task_list(
                request.user,
                task_list_id=request.POST.get("task_list_id"),
                target_id=request.POST.get("target_id"),
                placement=request.POST.get("placement"),
            )
        except (TaskList.DoesNotExist, ValidationError):
            pass
        return redirect(request.get_full_path())

    sort = request.GET.get("sort")
    context = {**ticket_shell_context(request, None, "inbox"), **get_tasks_context(request.user, sort=sort)}
    annotate_task_items(context["tasks"], request.user)
    context["running_timer"] = running_timer_context(request.user)
    context["sort"] = sort
    context["task_form"] = task_form
    context["task_list_form"] = TaskListForm()
    context["task_label_form"] = TaskLabelForm()
    # Shares the page with the add form, so its fields get their own ids for <label for>.
    context["edit_form"] = edit_form or TaskForm(user=request.user, auto_id="id_edit_%s")
    # Editing keeps the title as typed, so the quick-add example belongs to the add form only.
    context["edit_form"].fields["title"].widget.attrs["placeholder"] = "Titel des Tickets"
    context["editing_task_id"] = editing_task_id
    return render(request, "app/tasks.html", context)


@login_required
def task_time_report(request):
    """Weekly (``?week=``) or monthly (``?month=``) time report, with manual entries and CSV download."""
    if not feature_enabled("tasks"):
        return disabled_feature_response(request, "tasks")

    entry_form = TaskTimeEntryForm(user=request.user)
    if request.method == "POST":
        form_name = request.POST.get("form_name")
        if form_name == "time_entry_add":
            entry_form = TaskTimeEntryForm(request.POST, user=request.user)
            if entry_form.is_valid():
                try:
                    add_manual_entry(
                        request.user,
                        entry_form.cleaned_data["task"],
                        entry_form.cleaned_data["day"],
                        entry_form.cleaned_data["minutes"],
                    )
                except ValueError as error:
                    entry_form.add_error(None, str(error))
                else:
                    django_messages.success(request, "Zeit nachgetragen.")
                    return redirect(request.get_full_path())
        elif form_name == "time_entry_delete":
            if delete_entry(request.user, _positive_int(request.POST.get("entry_id"))):
                django_messages.success(request, "Eintrag gelöscht.")
            return redirect(request.get_full_path())
        elif form_name == "timer_stop":
            stop_timer(request.user)
            return redirect(request.get_full_path())

    if "month" in request.GET:
        report = time_report(request.user, "month", month_start_for(request.GET["month"], request.user))
    else:
        report = time_report(request.user, "week", week_start_for(request.GET.get("week"), request.user))
    if request.GET.get("format") == "csv":
        response = HttpResponse(time_report_csv(report), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = content_disposition_header(
            True, f"lunora-zeiten-{report['value']}.csv"
        )
        return response
    return render(
        request,
        "app/tasks_time.html",
        {
            "active_page": "tasks",
            "report": report,
            "entry_form": entry_form,
            "running_timer": running_timer_context(request.user),
        },
    )


def _save_task_edit(request, form, previous_due_at, before):
    """Save a valid TaskForm for an existing ticket: reminders, history, assignment and share notices."""
    edited_task = form.save(commit=False)
    rearm_task_reminders(edited_task, previous_due_at)
    edited_task.priority = edited_task.priority or Task.PRIORITY_NONE
    edited_task.recurrence_rule = edited_task.recurrence_rule or Task.RECURRENCE_NONE
    edited_task.save()
    form.save_m2m()
    record_ticket_changes(edited_task, before, request.user)
    materialize_task_assignment_notifications([edited_task])
    materialize_task_share_notifications(form.save_shares(edited_task))
    sync_task_mention_notifications(edited_task, request.user, edited_task.description)
    return edited_task


def _iso_date(value):
    try:
        return date.fromisoformat((value or "").strip())
    except ValueError:
        return None


def _positive_int(value):
    try:
        value = int(value)
    except (TypeError, ValueError):
        return 0
    return max(value, 0)


def _created_message(task, quick_add_result, user):
    """Confirm a new task; when its title was read as quick-add text, say what was recognized."""
    prefix = f"Ticket {task.key}" if task.key else f"Ticket „{task.title}“"
    if quick_add_result is None:
        return f"{prefix} erstellt."
    details = []
    if task.due_at:
        details.append(f"fällig {format_user_datetime(task.due_at, user)}")
    if quick_add_result.priority:
        details.append(f"Priorität {task.get_priority_display()}")
    details.extend(f"#{label.name}" for label in quick_add_result.labels)
    title_part = f" „{task.title}“" if task.key else ""
    return f"{prefix}{title_part} erstellt – {' · '.join(details)}."


def _project_github_action(request, form_name):
    """Link or change a project's GitHub repository, or renew its webhook secret (LUNORA-102)."""
    project_id = request.POST.get("task_list_id")
    back = redirect(local_return_to(request) or request.get_full_path())
    try:
        if form_name == "project_github_save":
            repository, created = github_integration.save_repository(
                request.user,
                project_id,
                full_name=request.POST.get("full_name"),
                auto_status=request.POST.get("auto_status") == "1",
                test_branch=request.POST.get("test_branch"),
                release_branch=request.POST.get("release_branch"),
            )
            summary = f"Projekt {repository.project.key} mit {repository.full_name} verknüpft"
            django_messages.success(
                request,
                "Repository verknüpft. Lege jetzt den Webhook auf GitHub an."
                if created
                else "GitHub-Einstellungen gespeichert.",
            )
            if created:
                audit_log.record(AuditLogEntry.ACTION_GITHUB_WEBHOOK, request, summary=summary)
        else:
            repository = github_integration.regenerate_secret(request.user, project_id)
            audit_log.record(
                AuditLogEntry.ACTION_GITHUB_WEBHOOK,
                request,
                summary=f"Webhook-Secret für {repository.project.key} neu erzeugt",
            )
            django_messages.success(request, "Neues Secret erzeugt. Trage es auch auf GitHub ein.")
    except (TaskList.DoesNotExist, ProjectRepository.DoesNotExist, ValueError):
        pass
    except ValidationError as error:
        django_messages.error(request, " ".join(error.messages))
    return back
