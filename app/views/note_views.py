import json
import re
from io import BytesIO

from django.contrib import messages as django_messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from app.forms import NoteReminderForm
from app.models import (
    DocPage,
    Note,
    NoteAttachment,
    NoteCommentThread,
    NoteFolder,
    NoteTemplate,
    NoteUserState,
    NoteVersion,
    Profile,
)
from app.services.article_import import import_article
from app.services.chat_files import audio_content_type
from app.services.daily_notes import open_daily_note
from app.services.docx_import import import_docx_upload
from app.services.file_responses import attachment_response
from app.services.linked_notes import note_linked_items
from app.services.note_collab import sync_note
from app.services.note_content import NOTE_TEMPLATE_LABELS, NOTE_TEMPLATES, is_audio_name
from app.services.note_docx import CONTENT_TYPE as DOCX_CONTENT_TYPE
from app.services.note_docx import note_docx_filename, render_note_docx
from app.services.note_files import NOTE_FILE_ACCEPT, NOTE_IMAGE_ACCEPT
from app.services.note_folder_shares import (
    end_folder_share,
    folder_share_labels,
    folder_share_page,
    set_folder_share_role,
    share_folder,
)
from app.services.note_html import render_note_html, render_note_slides
from app.services.note_markdown import note_markdown_filename, render_note_markdown
from app.services.note_pdf import note_pdf_filename, render_note_pdf
from app.services.note_search import search_notes
from app.services.notes import (
    NoteConflictError,
    accessible_notes,
    add_comment_reply,
    bulk_move_notes_to_folder,
    bulk_set_notes_state,
    clear_note_presence,
    clear_note_reminder,
    create_attachment,
    create_comment_thread,
    create_note,
    create_note_folder,
    create_note_template,
    delete_comment_thread,
    delete_note_folder,
    delete_note_template,
    diff_note_version,
    display_name,
    duplicate_note,
    filter_by_tags,
    get_accessible_note,
    get_public_note,
    list_comment_threads,
    list_note_templates,
    mark_shared_note_opened,
    move_note_tree_item,
    note_accessible_user_ids,
    note_link_graph,
    note_public_path,
    note_reminder_for,
    note_tags_by_note,
    ping_note_presence,
    remove_note_share,
    rename_note_folder,
    restore_note_version,
    save_note,
    serialize_note,
    serialize_note_folder,
    serialize_note_template,
    serialize_version,
    set_comment_thread_resolved,
    set_note_folder,
    set_note_public_link,
    set_note_reminder,
    set_note_style,
    set_note_tags,
    set_personal_state,
    set_trash_state,
    share_note,
    split_tag_filters,
    user_tag_names,
)
from app.services.safe_fetch import FetchError
from app.services.system_settings import disabled_feature_response, feature_enabled
from app.services.tasks import create_tasks_from_checklist
from app.services.user_preferences import format_user_datetime, localtime_for_user
from app.services.vocabulary import cards_from_note
from app.views.navigation import posted_id

# Every action of COMMAND_DEFAULTS in frontend/notes.js: the shortcut dialog always sends all of them,
# so one missing here refuses every save (NotesTests.test_shortcut_actions_mirror_the_editor).
SHORTCUT_ACTIONS = {
    "save",
    "undo",
    "redo",
    "bold",
    "italic",
    "underline",
    "strike",
    "link",
    "paragraph",
    "heading1",
    "heading2",
    "heading3",
    "alignLeft",
    "alignCenter",
    "alignRight",
    "alignJustify",
    "bulletList",
    "orderedList",
    "taskList",
    "taskDueDate",
    "indent",
    "outdent",
    "fontFamily",
    "fontSize",
    "textColor",
    "highlight",
    "blockColor",
    "cellColor",
    "clearCellColor",
    "lineHeight",
    "image",
    "attachment",
    "horizontalRule",
    "insertMath",
    "insertTable",
    "addRowBefore",
    "addRowAfter",
    "addColumnBefore",
    "addColumnAfter",
    "deleteRow",
    "deleteColumn",
    "deleteTable",
    "mergeCells",
    "splitCell",
    "clearFormat",
    "newNote",
    "focusSearch",
    "pin",
    "archive",
    "style",
    "duplicate",
    "trash",
    "share",
    "versions",
    "authors",
    "exportPdf",
    "exportMarkdown",
    "exportWord",
    "saveAsTemplate",
    "shortcutSettings",
    "outline",
    "comments",
    "addComment",
    "print",
    "codeBlock",
    "subscript",
    "superscript",
    "insertFormField",
    "toggleHeaderRow",
    "toggleHeaderColumn",
    "present",
    "reminder",
    "checklistTasks",
    "insertCallout",
    "insertDetails",
    "recordVoice",
    "flashcards",
    "focusMode",
}
RESERVED_SHORTCUTS = {"Mod+W", "Mod+T", "Mod+N", "Mod+L", "Mod+R", "Mod+Shift+N"}
SHORTCUT_RE = re.compile(r"^(?=.{3,40}$)(?=.*(?:Mod|Ctrl|Alt|Shift)\+)[A-Za-z0-9+\[\]\\\-.,;/=]+$")


def _json_body(request):
    try:
        return json.loads(request.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValidationError("Die Anfrage enthält ungültiges JSON.") from error


def _error_response(error, *, status=400):
    if isinstance(error, ValidationError):
        message = "; ".join(error.messages)
    else:
        message = str(error)
    return JsonResponse({"ok": False, "error": message}, status=status)


def _feature_guard(request, *, json_response=False):
    if feature_enabled("notes"):
        return None
    return disabled_feature_response(request, "notes", json_response=json_response)


def _optional_positive_int(value, label):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValidationError(f"{label} ist ungültig.")
    try:
        result = int(value)
    except (TypeError, ValueError) as error:
        raise ValidationError(f"{label} ist ungültig.") from error
    if result <= 0:
        raise ValidationError(f"{label} ist ungültig.")
    return result


def _build_note_navigation(user, note_items, selected_folder_id=None, *, custom_order=True):
    folders = list(NoteFolder.objects.filter(owner=user).values("id", "name", "parent_id", "position"))
    share_labels = folder_share_labels(user)
    nodes = {
        item["id"]: {
            "kind": "folder",
            "id": item["id"],
            "name": item["name"],
            "parent_id": item["parent_id"],
            "position": item["position"],
            "items": [],
            "child_folders": [],
            "contains_selected": False,
            "share_label": share_labels.get(item["id"], ""),
        }
        for item in folders
    }
    tree_items = []
    for node in nodes.values():
        parent = nodes.get(node["parent_id"])
        if parent and parent is not node:
            parent["items"].append(node)
            parent["child_folders"].append(node)
        else:
            tree_items.append(node)

    for rank, note in enumerate(note_items):
        note["kind"] = "note"
        note["view_rank"] = rank
        folder = nodes.get(note.get("folder_id"))
        if folder:
            folder["items"].append(note)
        else:
            tree_items.append(note)

    def tree_sort_key(item):
        if custom_order:
            position = item.get("position")
            return (
                position if position is not None else 2**31,
                0 if item["kind"] == "note" else 1,
                item["id"],
            )
        if item["kind"] == "note":
            return (0, item["view_rank"], item["id"])
        return (1, item["name"].casefold(), item["id"])

    tree_items.sort(key=tree_sort_key)
    for node in nodes.values():
        node["items"].sort(key=tree_sort_key)
        node["child_folders"].sort(key=lambda item: (item["name"].casefold(), item["id"]))

    current_id = selected_folder_id
    visited = set()
    while current_id in nodes and current_id not in visited:
        visited.add(current_id)
        nodes[current_id]["contains_selected"] = True
        current_id = nodes[current_id]["parent_id"]

    options = []
    traversed = set()

    def visit(node, depth):
        if node["id"] in traversed:
            return
        traversed.add(node["id"])
        options.append({"id": node["id"], "label": f"{'— ' * depth}{node['name']}"})
        for child in node["child_folders"]:
            visit(child, depth + 1)

    root_folders = [item for item in tree_items if item["kind"] == "folder"]
    root_folders.sort(key=lambda item: (item["name"].casefold(), item["id"]))
    for root in root_folders:
        visit(root, 0)
    for node in nodes.values():
        if node["id"] not in traversed:
            if node not in tree_items:
                tree_items.append(node)
            visit(node, 0)
    return tree_items, options


@login_required
def note_folder_share(request, folder_id):
    disabled = _feature_guard(request)
    if disabled:
        return disabled
    try:
        context = folder_share_page(request.user, folder_id)
    except NoteFolder.DoesNotExist as error:
        raise Http404 from error
    folder = context["folder"]

    form_name = request.POST.get("form_name") if request.method == "POST" else None
    if form_name == "folder_leave" and context["incoming"]:
        end_folder_share(context["incoming"])
        django_messages.success(request, f"Du hast den Ordner „{folder.name}“ verlassen.")
        return redirect("notes")
    if form_name == "folder_share":
        error = share_folder(
            request.user, folder.pk, request.POST.get("identifier", "")[:254], request.POST.get("role", "")
        )
        if error:
            django_messages.error(request, error)
        else:
            django_messages.success(request, "Der Ordner ist jetzt geteilt.")
    elif form_name == "folder_share_role":
        set_folder_share_role(request.user, posted_id(request, "share_id"), request.POST.get("role", ""))
    elif form_name == "folder_unshare":
        share = folder.shares.filter(pk=posted_id(request, "share_id")).first()
        if share:
            end_folder_share(share)
    if form_name:
        return redirect("note_folder_share", folder_id=folder.pk)
    return render(request, "app/note_folder_share.html", {**context, "active_page": "notes"})


@login_required
def note_graph(request):
    disabled = _feature_guard(request)
    if disabled:
        return disabled
    return render(
        request, "app/note_graph.html", {"active_page": "notes", "graph": note_link_graph(request.user)}
    )


@login_required
@require_http_methods(["GET"])
def note_today(request):
    """Opens today's daily note, creating it first."""
    disabled = _feature_guard(request)
    if disabled:
        return disabled
    note = open_daily_note(request.user, localtime_for_user(timezone.now(), request.user).date())
    url = reverse("note_detail", args=[note.pk])
    return redirect(f"{url}?status=trash" if note.deleted_at else url)


@login_required
@require_http_methods(["GET"])
def note_present(request, note_id):
    """The note as full-screen slides; headings of level 1 and 2 and horizontal rules start a slide."""
    disabled = _feature_guard(request)
    if disabled:
        return disabled
    try:
        note = get_accessible_note(request.user, note_id)
    except Note.DoesNotExist as error:
        raise Http404 from error

    def attachment_url(attachment, disposition):
        return reverse("note_attachment_download", args=[attachment.file_id, disposition])

    title_slide, slides = render_note_slides(note, attachment_url=attachment_url)
    context = {
        "active_page": "notes",
        "note": note,
        "title_slide": title_slide,
        "slides": slides,
        "has_math": "data-latex" in title_slide or any("data-latex" in slide for slide in slides),
    }
    return render(request, "app/note_present.html", context)


@login_required
@require_http_methods(["POST"])
def note_reminder(request, note_id):
    """Sets or clears the signed-in user's reminder for a note (the note page's bell dialog)."""
    disabled = _feature_guard(request)
    if disabled:
        return disabled
    try:
        if request.POST.get("form_name") == "note_reminder_clear":
            get_accessible_note(request.user, note_id)
            clear_note_reminder(request.user, note_id)
            django_messages.success(request, "Erinnerung entfernt.")
        else:
            form = NoteReminderForm(request.POST)
            if not form.is_valid():
                raise ValidationError("Bitte wähle Datum und Uhrzeit.")
            reminder = set_note_reminder(request.user, note_id, form.cleaned_data["remind_at"])
            label = format_user_datetime(reminder.remind_at, request.user)
            django_messages.success(request, f"Erinnerung am {label} gesetzt.")
    except Note.DoesNotExist as error:
        raise Http404 from error
    except ValidationError as error:
        django_messages.error(request, " ".join(error.messages))
    return redirect("note_detail", note_id=note_id)


@login_required
def notes(request, note_id=None):
    disabled = _feature_guard(request)
    if disabled:
        return disabled

    query = request.GET.get("q", "").strip()
    status = request.GET.get("status", "all")
    scope = request.GET.get("scope", "all")
    sort = request.GET.get("sort", "custom")
    # Manual tree ordering says nothing about a filtered result set, so a search
    # ranks by relevance instead. An explicit sort choice still wins.
    if query and sort == "custom":
        sort = "relevance"
    elif sort == "relevance" and not query:
        sort = "custom"

    queryset = accessible_notes(request.user, include_deleted=status == "trash")
    if status == "trash":
        queryset = queryset.filter(owner=request.user, deleted_at__isnull=False)
    else:
        queryset = queryset.filter(deleted_at__isnull=True)
        # Documentation pages have their own tree under /docs/; only the trash is shared.
        if feature_enabled("docs"):
            queryset = queryset.filter(doc_page__isnull=True)
        if status == "pinned":
            queryset = queryset.filter(state_is_pinned=True, state_is_archived=False)
        elif status == "archived":
            queryset = queryset.filter(state_is_archived=True)
        else:
            queryset = queryset.filter(state_is_archived=False)
    if scope == "shared":
        queryset = queryset.exclude(owner=request.user)
    elif scope == "owned":
        queryset = queryset.filter(owner=request.user)
    tag_filters, text_query = split_tag_filters(query)
    queryset = filter_by_tags(queryset, request.user, tag_filters)
    if query:
        queryset = search_notes(queryset, text_query)
    order_map = {
        "custom": ("state_position", "id"),
        "created": ("-created_at", "-id"),
        "relevance": ("-search_rank", "-updated_at", "-id"),
        "title": ("title", "id"),
        "updated": ("-state_is_pinned", "-updated_at", "-id"),
    }
    # ponytail: the sidebar is one draggable folder tree, so it needs every note and paging would split
    # folders. Load folder contents on demand if accounts ever reach many thousands of notes.
    note_list = list(
        queryset.defer("document", "search_vector").order_by(*order_map.get(sort, order_map["custom"]))
    )

    selected_note = None
    if note_id:
        try:
            selected_note = get_accessible_note(
                request.user,
                note_id,
                allow_deleted=status == "trash",
            )
        except Note.DoesNotExist:
            return redirect("notes")
    note_reminder = None
    if selected_note:
        mark_shared_note_opened(request.user, selected_note)
        reminder = note_reminder_for(request.user, selected_note)
        if reminder:
            note_reminder = {
                "label": format_user_datetime(reminder.remind_at, request.user),
                "value": localtime_for_user(reminder.remind_at, request.user).strftime("%Y-%m-%dT%H:%M"),
            }

    doc_page = (
        DocPage.objects.filter(note=selected_note).first()
        if selected_note and feature_enabled("docs")
        else None
    )
    tags = note_tags_by_note(request.user, [note.pk for note in note_list])
    for note in note_list:
        note.viewer_tags = tags.get(note.pk, [])
    note_items = [serialize_note(note, request.user, include_document=False) for note in note_list]
    selected_note_data = serialize_note(selected_note, request.user) if selected_note else None
    tree_items, folder_options = _build_note_navigation(
        request.user,
        note_items,
        selected_note_data.get("folder_id") if selected_note_data else None,
        custom_order=sort == "custom",
    )
    context = {
        "active_page": "notes",
        "doc_page": doc_page,
        "note_items": note_items,
        "tree_items": tree_items,
        "folder_options": folder_options,
        "selected_note_data": selected_note_data,
        "linked_items": note_linked_items(selected_note, request.user) if selected_note else [],
        "query": query,
        "current_status": status,
        "current_scope": scope,
        "current_sort": sort,
        "note_image_accept": NOTE_IMAGE_ACCEPT,
        "note_file_accept": NOTE_FILE_ACCEPT,
        "note_templates": [{"key": key, "label": NOTE_TEMPLATE_LABELS[key]} for key in NOTE_TEMPLATES],
        "custom_note_templates": [serialize_note_template(t) for t in list_note_templates(request.user)],
        "shortcut_overrides": getattr(getattr(request.user, "profile", None), "note_shortcuts", {}),
        "note_color_choices": NoteUserState.COLOR_CHOICES,
        "note_icon_choices": NoteUserState.ICON_CHOICES,
        "tag_options": user_tag_names(request.user),
        "active_tags": tag_filters,
        "note_reminder": note_reminder,
        "reminder_min": localtime_for_user(timezone.now(), request.user).strftime("%Y-%m-%dT%H:%M"),
    }
    return render(request, "app/notes.html", context)


def _note_export(request, note_id, render, filename, content_type):
    disabled = _feature_guard(request)
    if disabled:
        return disabled
    try:
        note = get_accessible_note(request.user, note_id, allow_deleted=True)
    except Note.DoesNotExist:
        raise Http404("Notiz nicht gefunden.") from None
    response = FileResponse(
        render(note), as_attachment=True, filename=filename(note), content_type=content_type
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
@require_http_methods(["GET"])
def note_pdf_export(request, note_id):
    return _note_export(request, note_id, render_note_pdf, note_pdf_filename, "application/pdf")


@login_required
@require_http_methods(["GET"])
def note_markdown_export(request, note_id):
    return _note_export(
        request,
        note_id,
        lambda note: BytesIO(render_note_markdown(note).encode("utf-8")),
        note_markdown_filename,
        "text/markdown; charset=utf-8",
    )


@login_required
@require_http_methods(["GET"])
def note_docx_export(request, note_id):
    return _note_export(request, note_id, render_note_docx, note_docx_filename, DOCX_CONTENT_TYPE)


@login_required
@require_http_methods(["POST"])
def note_create_api(request):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    try:
        payload = _json_body(request)
        folder_id = _optional_positive_int(payload.get("folder_id"), "Der Ordner")
        custom_template_id = _optional_positive_int(payload.get("custom_template_id"), "Die Vorlage")
        if custom_template_id is not None:
            note = create_note(
                request.user,
                title=payload.get("title"),
                custom_template_id=custom_template_id,
                folder_id=folder_id,
            )
        else:
            template = payload.get("template", "blank")
            if template not in NOTE_TEMPLATES:
                raise ValidationError("Unbekannte Vorlage.")
            note = create_note(
                request.user,
                title=payload.get("title", "Unbenannte Notiz"),
                template=template,
                folder_id=folder_id,
            )
        return JsonResponse({"ok": True, "note": serialize_note(note, request.user)}, status=201)
    except NoteFolder.DoesNotExist:
        return _error_response("Ordner nicht gefunden.", status=404)
    except NoteTemplate.DoesNotExist:
        return _error_response("Vorlage nicht gefunden.", status=404)
    except ValidationError as error:
        return _error_response(error)


@login_required
@require_http_methods(["POST"])
def note_import(request):
    """Create a note from an uploaded Word file and open it."""
    disabled = _feature_guard(request)
    if disabled:
        return disabled
    upload = request.FILES.get("file")
    if upload is None or not upload.name.lower().endswith(".docx"):
        django_messages.error(request, "Bitte wähle eine Word-Datei (.docx) aus.")
        return redirect("notes")
    try:
        folder_id = _optional_positive_int(request.POST.get("folder_id"), "Der Ordner")
        note, skipped_images = import_docx_upload(request.user, upload, folder_id=folder_id)
    except NoteFolder.DoesNotExist:
        django_messages.error(request, "Ordner nicht gefunden.")
        return redirect("notes")
    except ValidationError as error:
        django_messages.error(request, f"„{upload.name}“: {' '.join(error.messages)}")
        return redirect("notes")
    if skipped_images:
        django_messages.warning(request, f"{skipped_images} Bild(er) konnten nicht übernommen werden.")
    return redirect("note_detail", note_id=note.id)


@login_required
@require_http_methods(["POST"])
def note_article_import(request):
    """Create a note from the article at a web address and open it."""
    disabled = _feature_guard(request)
    if disabled:
        return disabled
    try:
        folder_id = _optional_positive_int(request.POST.get("folder_id"), "Der Ordner")
        note = import_article(request.user, request.POST.get("url", ""), folder_id=folder_id)
    except NoteFolder.DoesNotExist:
        django_messages.error(request, "Ordner nicht gefunden.")
        return redirect("notes")
    except FetchError as error:
        django_messages.error(request, str(error))
        return redirect("notes")
    except ValidationError as error:
        django_messages.error(request, " ".join(error.messages))
        return redirect("notes")
    return redirect("note_detail", note_id=note.id)


@login_required
@require_http_methods(["POST"])
def note_template_create_api(request):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    try:
        payload = _json_body(request)
        note_id = _optional_positive_int(payload.get("note_id"), "Die Notiz")
        if note_id is None:
            raise ValidationError("Es wurde keine Notiz angegeben.")
        template = create_note_template(request.user, note_id, name=payload.get("name"))
        return JsonResponse({"ok": True, "template": serialize_note_template(template)}, status=201)
    except Note.DoesNotExist:
        return _error_response("Notiz nicht gefunden.", status=404)
    except ValidationError as error:
        return _error_response(error)


@login_required
@require_http_methods(["DELETE"])
def note_template_detail_api(request, template_id):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    try:
        delete_note_template(request.user, template_id)
        return JsonResponse({"ok": True})
    except NoteTemplate.DoesNotExist:
        return _error_response("Vorlage nicht gefunden.", status=404)


@login_required
@require_http_methods(["POST"])
def note_folders_api(request):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    try:
        payload = _json_body(request)
        parent_id = _optional_positive_int(payload.get("parent_id"), "Der übergeordnete Ordner")
        folder = create_note_folder(request.user, name=payload.get("name"), parent_id=parent_id)
        return JsonResponse({"ok": True, "folder": serialize_note_folder(folder)}, status=201)
    except NoteFolder.DoesNotExist:
        return _error_response("Ordner nicht gefunden.", status=404)
    except ValidationError as error:
        return _error_response(error)


@login_required
@require_http_methods(["PATCH", "DELETE"])
def note_folder_detail_api(request, folder_id):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    try:
        if request.method == "DELETE":
            delete_note_folder(request.user, folder_id)
            return JsonResponse({"ok": True})
        payload = _json_body(request)
        folder = rename_note_folder(request.user, folder_id, name=payload.get("name"))
        return JsonResponse({"ok": True, "folder": serialize_note_folder(folder)})
    except NoteFolder.DoesNotExist:
        return _error_response("Ordner nicht gefunden.", status=404)
    except ValidationError as error:
        return _error_response(error)


@login_required
@require_http_methods(["PATCH"])
def note_folder_assignment_api(request, note_id):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    try:
        payload = _json_body(request)
        folder_id = _optional_positive_int(payload.get("folder_id"), "Der Ordner")
        note = set_note_folder(request.user, note_id, folder_id)
        return JsonResponse({"ok": True, "note": serialize_note(note, request.user)})
    except Note.DoesNotExist:
        return _error_response("Notiz nicht gefunden.", status=404)
    except NoteFolder.DoesNotExist:
        return _error_response("Ordner nicht gefunden.", status=404)
    except ValidationError as error:
        return _error_response(error)


@login_required
@require_http_methods(["PATCH"])
def note_tree_move_api(request):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    try:
        payload = _json_body(request)
        item_type = payload.get("item_type")
        target_type = payload.get("target_type")
        item_id = _optional_positive_int(payload.get("item_id"), "Das Element")
        target_id = _optional_positive_int(payload.get("target_id"), "Das Verschiebeziel")
        if item_id is None:
            raise ValidationError("Das Element ist ungültig.")
        item = move_note_tree_item(
            request.user,
            item_type=item_type,
            item_id=item_id,
            placement=payload.get("placement"),
            target_type=target_type,
            target_id=target_id,
        )
        serialized = (
            serialize_note(item, request.user) if item_type == "note" else serialize_note_folder(item)
        )
        return JsonResponse({"ok": True, "item_type": item_type, "item": serialized})
    except Note.DoesNotExist:
        return _error_response("Notiz nicht gefunden.", status=404)
    except NoteFolder.DoesNotExist:
        return _error_response("Ordner nicht gefunden.", status=404)
    except (PermissionDenied, ValidationError) as error:
        return _error_response(error, status=403 if isinstance(error, PermissionDenied) else 400)


@login_required
@require_http_methods(["GET", "PATCH"])
def note_detail_api(request, note_id):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    try:
        if request.method == "GET":
            note = get_accessible_note(request.user, note_id, allow_deleted=True)
            return JsonResponse({"ok": True, "note": serialize_note(note, request.user)})
        payload = _json_body(request)
        note = save_note(
            request.user,
            note_id,
            title=payload.get("title"),
            document=payload.get("document"),
            base_revision=int(payload.get("base_revision", 0)),
            conflict_resolution=bool(payload.get("conflict_resolution")),
            collab_version=_optional_collab_version(payload.get("collab_version")),
        )
        return JsonResponse({"ok": True, "note": serialize_note(note, request.user)})
    except NoteConflictError as error:
        return JsonResponse(
            {"ok": False, "error": "revision_conflict", "note": serialize_note(error.note, request.user)},
            status=409,
        )
    except Note.DoesNotExist:
        return _error_response("Notiz nicht gefunden.", status=404)
    except PermissionDenied as error:
        return _error_response(error, status=403)
    except (ValidationError, TypeError, ValueError) as error:
        return _error_response(error)


@login_required
@require_http_methods(["POST"])
def note_action_api(request, note_id):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    try:
        payload = _json_body(request)
        action = payload.get("action")
        if action in {"pin", "unpin", "archive", "unarchive"}:
            note = set_personal_state(request.user, note_id, action=action)
            return JsonResponse({"ok": True, "note": serialize_note(note, request.user)})
        if action == "style":
            note = set_note_style(request.user, note_id, color=payload.get("color"), icon=payload.get("icon"))
            return JsonResponse({"ok": True, "note": serialize_note(note, request.user)})
        if action == "tags":
            note = set_note_tags(request.user, note_id, payload.get("tags"))
            return JsonResponse({"ok": True, "note": serialize_note(note, request.user)})
        if action in {"trash", "restore", "purge"}:
            note = set_trash_state(request.user, note_id, action=action)
            return JsonResponse({"ok": True, "deleted": note is None})
        if action == "duplicate":
            note = duplicate_note(
                request.user,
                note_id,
                title=payload.get("title"),
                document=payload.get("document"),
                version_id=payload.get("version_id"),
            )
            return JsonResponse({"ok": True, "note": serialize_note(note, request.user)}, status=201)
        if action == "checklist_tasks":
            if not feature_enabled("tasks"):
                raise ValidationError("Tickets sind gerade abgeschaltet.")
            note = get_accessible_note(request.user, note_id)
            created, skipped = create_tasks_from_checklist(request.user, note)
            return JsonResponse({"ok": True, "created": created, "skipped": skipped})
        if action == "flashcards":
            if not feature_enabled("tool_vocabulary"):
                raise ValidationError("Der Vokabeltrainer ist gerade abgeschaltet.")
            note = get_accessible_note(request.user, note_id)
            vocabulary_list, added = cards_from_note(request.user, note)
            if vocabulary_list is None:
                raise ValidationError(
                    "Keine Karteikarten gefunden. Schreib Zeilen wie „Frage :: Antwort“ in die Notiz."
                )
            url = reverse("vocabulary_list_detail", args=[vocabulary_list.pk])
            return JsonResponse({"ok": True, "added": added, "url": url})
        raise ValidationError("Unbekannte Notizaktion.")
    except Note.DoesNotExist:
        return _error_response("Notiz nicht gefunden.", status=404)
    except PermissionDenied as error:
        return _error_response(error, status=403)
    except ValidationError as error:
        return _error_response(error)


@login_required
@require_http_methods(["POST"])
def note_bulk_action_api(request):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    try:
        payload = _json_body(request)
        raw_ids = payload.get("note_ids")
        if not isinstance(raw_ids, list) or not raw_ids:
            raise ValidationError("Es wurden keine Notizen ausgewählt.")
        if len(raw_ids) > 200:
            raise ValidationError("Es können höchstens 200 Notizen auf einmal bearbeitet werden.")
        note_ids = [_optional_positive_int(value, "Die Notiz") for value in raw_ids]
        if any(value is None for value in note_ids):
            raise ValidationError("Ungültige Notiz-ID.")

        action = payload.get("action")
        if action == "move_folder":
            folder_id = _optional_positive_int(payload.get("folder_id"), "Der Ordner")
            updated_ids, skipped_ids = bulk_move_notes_to_folder(request.user, note_ids, folder_id)
        elif action in {"pin", "unpin", "archive", "unarchive", "trash", "restore", "purge"}:
            updated_ids, skipped_ids = bulk_set_notes_state(request.user, note_ids, action=action)
        else:
            raise ValidationError("Unbekannte Notizaktion.")
        return JsonResponse({"ok": True, "updated_ids": updated_ids, "skipped_ids": skipped_ids})
    except NoteFolder.DoesNotExist:
        return _error_response("Ordner nicht gefunden.", status=404)
    except ValidationError as error:
        return _error_response(error)


@login_required
@require_http_methods(["GET", "POST"])
def note_shares_api(request, note_id):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    try:
        note = get_accessible_note(request.user, note_id)
        if note.owner_id != request.user.id:
            raise PermissionDenied("Nur der Eigentümer darf Freigaben verwalten.")
        if request.method == "POST":
            payload = _json_body(request)
            share_note(request.user, note_id, payload.get("user_id"), payload.get("role"))
            note = get_accessible_note(request.user, note_id)
        return JsonResponse({"ok": True, "shares": serialize_note(note, request.user)["shares"]})
    except Note.DoesNotExist:
        return _error_response("Notiz nicht gefunden.", status=404)
    except PermissionDenied as error:
        return _error_response(error, status=403)
    except ValidationError as error:
        return _error_response(error)


@login_required
@require_http_methods(["DELETE"])
def note_share_delete_api(request, note_id, user_id):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    try:
        remove_note_share(request.user, note_id, user_id)
        return JsonResponse({"ok": True})
    except Note.DoesNotExist:
        return _error_response("Notiz nicht gefunden.", status=404)
    except PermissionDenied as error:
        return _error_response(error, status=403)


@login_required
@require_http_methods(["GET"])
def note_share_candidates_api(request):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    query = request.GET.get("q", "").strip()
    if len(query) < 2:
        return JsonResponse({"ok": True, "users": []})
    users = (
        get_user_model()
        .objects.filter(is_active=True)
        .exclude(pk=request.user.id)
        .filter(Q(first_name__icontains=query) | Q(username__icontains=query) | Q(email__icontains=query))
        .select_related("profile")[:10]
    )
    return JsonResponse(
        {
            "ok": True,
            "users": [{"id": user.id, "name": display_name(user), "email": user.email} for user in users],
        }
    )


@login_required
@require_http_methods(["GET"])
def note_mention_candidates_api(request, note_id):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    try:
        note = get_accessible_note(request.user, note_id)
    except Note.DoesNotExist:
        return _error_response("Notiz nicht gefunden.", status=404)

    query = request.GET.get("q", "").strip()
    users = (
        get_user_model()
        .objects.filter(is_active=True, pk__in=note_accessible_user_ids(note))
        .exclude(pk=request.user.id)
        .select_related("profile")
    )
    if query:
        users = users.filter(
            Q(first_name__icontains=query) | Q(username__icontains=query) | Q(email__icontains=query)
        )
    return JsonResponse(
        {
            "ok": True,
            "users": [{"id": user.id, "name": display_name(user)} for user in users[:10]],
        }
    )


@login_required
@require_http_methods(["GET"])
def note_link_candidates_api(request, note_id):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    try:
        get_accessible_note(request.user, note_id)
    except Note.DoesNotExist:
        return _error_response("Notiz nicht gefunden.", status=404)

    query = request.GET.get("q", "").strip()
    notes_queryset = accessible_notes(request.user).filter(deleted_at__isnull=True).exclude(pk=note_id)
    if query:
        notes_queryset = notes_queryset.filter(title__icontains=query)
    return JsonResponse(
        {
            "ok": True,
            "notes": [
                {"id": note.id, "title": note.title} for note in notes_queryset.order_by("-updated_at")[:10]
            ],
        }
    )


@login_required
@require_http_methods(["GET", "POST"])
def note_comments_api(request, note_id):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    try:
        note = get_accessible_note(request.user, note_id)
        if request.method == "POST":
            payload = _json_body(request)
            create_comment_thread(
                request.user,
                note_id,
                thread_id=payload.get("thread_id"),
                anchor_text=payload.get("anchor_text", ""),
                body=payload.get("body"),
            )
        return JsonResponse({"ok": True, "threads": list_comment_threads(note)})
    except Note.DoesNotExist:
        return _error_response("Notiz nicht gefunden.", status=404)
    except PermissionDenied as error:
        return _error_response(error, status=403)
    except ValidationError as error:
        return _error_response(error)


@login_required
@require_http_methods(["POST"])
def note_presence_api(request, note_id):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    try:
        note = get_accessible_note(request.user, note_id, allow_deleted=True)
    except Note.DoesNotExist:
        return _error_response("Notiz nicht gefunden.", status=404)
    if request.GET.get("leave") == "1":
        clear_note_presence(note, request.user)
        return JsonResponse({"ok": True})
    return JsonResponse(
        {
            "ok": True,
            "viewers": ping_note_presence(note, request.user, editing=request.GET.get("editing") == "1"),
            "revision": note.revision,
        }
    )


def _optional_collab_version(value):
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValidationError("Der Bearbeitungsstand ist ungültig.")
    return value


@login_required
@require_http_methods(["POST"])
def note_collab_api(request, note_id):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    try:
        payload = _json_body(request)
        if not isinstance(payload, dict):
            raise ValidationError("Die Anfrage ist ungültig.")
        result = sync_note(
            request.user,
            note_id,
            version=payload.get("version"),
            tab=payload.get("tab"),
            steps=payload.get("steps"),
            selection=payload.get("selection"),
        )
    except Note.DoesNotExist:
        return _error_response("Notiz nicht gefunden.", status=404)
    except PermissionDenied as error:
        return _error_response(error, status=403)
    except ValidationError as error:
        return _error_response(error)
    response = JsonResponse({"ok": True, **result})
    response["Cache-Control"] = "no-store"
    return response


@login_required
@require_http_methods(["POST", "DELETE"])
def note_comment_thread_api(request, note_id, thread_id):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    try:
        if request.method == "DELETE":
            delete_comment_thread(request.user, note_id, thread_id)
            return JsonResponse({"ok": True})

        payload = _json_body(request)
        action = payload.get("action")
        if action == "reply":
            add_comment_reply(request.user, note_id, thread_id, payload.get("body"))
        elif action == "resolve":
            set_comment_thread_resolved(request.user, note_id, thread_id, True)
        elif action == "reopen":
            set_comment_thread_resolved(request.user, note_id, thread_id, False)
        else:
            raise ValidationError("Unbekannte Kommentaraktion.")
        note = get_accessible_note(request.user, note_id)
        return JsonResponse({"ok": True, "threads": list_comment_threads(note)})
    except (Note.DoesNotExist, NoteCommentThread.DoesNotExist):
        return _error_response("Kommentar nicht gefunden.", status=404)
    except PermissionDenied as error:
        return _error_response(error, status=403)
    except ValidationError as error:
        return _error_response(error)


@login_required
@require_http_methods(["POST"])
def note_attachment_upload_api(request, note_id):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    try:
        upload = request.FILES.get("file")
        kind = request.POST.get("kind", "file")
        if kind not in {NoteAttachment.KIND_IMAGE, NoteAttachment.KIND_FILE}:
            raise ValidationError("Der Upload-Typ ist ungültig.")
        attachment = create_attachment(request.user, note_id, upload, kind=kind)
        return JsonResponse(
            {
                "ok": True,
                "attachment": {
                    "id": str(attachment.file_id),
                    "name": attachment.original_name,
                    "size": attachment.size,
                    "kind": attachment.kind,
                    "url": f"/notes/attachments/{attachment.file_id}/{'inline' if kind == 'image' else 'download'}/",
                },
            },
            status=201,
        )
    except Note.DoesNotExist:
        return _error_response("Notiz nicht gefunden.", status=404)
    except PermissionDenied as error:
        return _error_response(error, status=403)
    except ValidationError as error:
        return _error_response(error)


@login_required
@require_http_methods(["GET"])
def note_attachment_download(request, file_id, disposition):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    attachment = NoteAttachment.objects.select_related("note").filter(file_id=file_id).first()
    if not attachment or disposition not in {"inline", "download"}:
        return _error_response("Datei nicht gefunden.", status=404)
    try:
        get_accessible_note(request.user, attachment.note_id)
    except Note.DoesNotExist:
        return _error_response("Datei nicht gefunden.", status=404)
    return _attachment_response(request, attachment, disposition)


def _attachment_response(request, attachment, disposition):
    # Voice notes get their audio type from the extension, never from what the browser reported.
    content_type = (
        audio_content_type(attachment.original_name) if is_audio_name(attachment.original_name) else None
    )
    return attachment_response(request, attachment, disposition, content_type=content_type)


@login_required
@require_http_methods(["POST", "DELETE"])
def note_public_link_api(request, note_id):
    """POST turns the read-only public link on (`{"rotate": true}` replaces it), DELETE turns it off."""
    disabled = _feature_guard(request, json_response=True) or _public_links_guard(request, json_response=True)
    if disabled:
        return disabled
    try:
        payload = _json_body(request) if request.method == "POST" else {}
        note = set_note_public_link(
            request.user,
            note_id,
            enabled=request.method == "POST",
            rotate=payload.get("rotate") is True,
        )
        return JsonResponse({"ok": True, "public_path": note_public_path(note)})
    except Note.DoesNotExist:
        return _error_response("Notiz nicht gefunden.", status=404)
    except PermissionDenied as error:
        return _error_response(error, status=403)
    except ValidationError as error:
        return _error_response(error)


def _public_links_guard(request, *, json_response=False):
    if feature_enabled("note_public_links"):
        return None
    return disabled_feature_response(request, "note_public_links", json_response=json_response)


def _public_response(response):
    # The token in the address is the only credential: keep it out of other sites' referrers, search
    # engines and shared caches. "same-origin" rather than "no-referrer", which would send `Origin: null`
    # and fail the CSRF check of same-origin forms on the page (e.g. logging out).
    response["Referrer-Policy"] = "same-origin"
    response["X-Robots-Tag"] = "noindex, nofollow"
    response["Cache-Control"] = "private, no-cache"
    return response


@require_http_methods(["GET"])
def note_public(request, token):
    """Read-only page of a note shared by public link; no login, the secret token is the credential."""
    disabled = _feature_guard(request) or _public_links_guard(request)
    if disabled:
        return disabled
    note = get_public_note(token)
    if note is None:
        raise Http404

    def attachment_url(attachment, disposition):
        return reverse("note_public_attachment", args=[token, attachment.file_id, disposition])

    note_body = render_note_html(note, attachment_url=attachment_url)
    context = {
        "active_page": "note_public",
        "note": note,
        "note_body": note_body,
        "updated_label": format_user_datetime(note.updated_at, note.owner),
        "editor_name": display_name(note.last_edited_by or note.owner),
        # KaTeX and its stylesheet only load for notes that contain formulas.
        "has_math": "data-latex" in note_body,
    }
    return _public_response(render(request, "app/note_public.html", context))


@require_http_methods(["GET"])
def note_public_attachment(request, token, file_id, disposition):
    disabled = _feature_guard(request) or _public_links_guard(request)
    if disabled:
        return disabled
    note = get_public_note(token)
    attachment = note.attachments.filter(file_id=file_id).first() if note else None
    if attachment is None or disposition not in {"inline", "download"}:
        raise Http404
    return _public_response(_attachment_response(request, attachment, disposition))


@login_required
@require_http_methods(["GET"])
def note_versions_api(request, note_id):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    try:
        note = get_accessible_note(request.user, note_id)
        return JsonResponse(
            {"ok": True, "versions": [serialize_version(item) for item in note.versions.all()[:100]]}
        )
    except Note.DoesNotExist:
        return _error_response("Notiz nicht gefunden.", status=404)


@login_required
@require_http_methods(["GET"])
def note_version_diff_api(request, note_id, version_id):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    try:
        return JsonResponse({"ok": True, **diff_note_version(request.user, note_id, version_id)})
    except (Note.DoesNotExist, NoteVersion.DoesNotExist):
        return _error_response("Notiz oder Version nicht gefunden.", status=404)


@login_required
@require_http_methods(["POST"])
def note_version_restore_api(request, note_id, version_id):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    try:
        payload = _json_body(request)
        note = restore_note_version(
            request.user,
            note_id,
            version_id,
            base_revision=int(payload.get("base_revision", 0)),
        )
        return JsonResponse({"ok": True, "note": serialize_note(note, request.user)})
    except NoteConflictError as error:
        return JsonResponse(
            {"ok": False, "error": "revision_conflict", "note": serialize_note(error.note, request.user)},
            status=409,
        )
    except (Note.DoesNotExist, NoteVersion.DoesNotExist):
        return _error_response("Notiz oder Version nicht gefunden.", status=404)
    except PermissionDenied as error:
        return _error_response(error, status=403)
    except (ValidationError, TypeError, ValueError) as error:
        return _error_response(error)


@login_required
@require_http_methods(["GET", "PATCH"])
def note_shortcuts_api(request):
    disabled = _feature_guard(request, json_response=True)
    if disabled:
        return disabled
    profile, _created = Profile.objects.get_or_create(
        user=request.user,
        defaults={"display_name": request.user.first_name or request.user.get_username()},
    )
    if request.method == "GET":
        return JsonResponse({"ok": True, "shortcuts": profile.note_shortcuts})
    try:
        payload = _json_body(request)
        shortcuts = payload.get("shortcuts", {})
        if not isinstance(shortcuts, dict) or set(shortcuts) - SHORTCUT_ACTIONS:
            raise ValidationError("Die Shortcut-Konfiguration enthält unbekannte Aktionen.")
        clean = {}
        used = set()
        for action, value in shortcuts.items():
            shortcut = str(value).strip()
            if not shortcut:
                clean[action] = ""
                continue
            if not SHORTCUT_RE.fullmatch(shortcut) or shortcut in RESERVED_SHORTCUTS:
                raise ValidationError(f"Der Shortcut für „{action}“ ist nicht erlaubt.")
            folded = shortcut.casefold()
            if folded in used:
                raise ValidationError("Ein Shortcut darf nicht doppelt vergeben werden.")
            used.add(folded)
            clean[action] = shortcut
        profile.note_shortcuts = clean
        profile.save(update_fields=["note_shortcuts", "updated_at"])
        return JsonResponse({"ok": True, "shortcuts": clean})
    except ValidationError as error:
        return _error_response(error)
