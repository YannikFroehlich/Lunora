from django.contrib import messages as django_messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from app.forms import DocPageForm, DocSpaceForm
from app.models import DocPage, DocSpace, NoteTemplate
from app.services import doc_summary, docs
from app.services.ai_text import provider_label
from app.services.notes import (
    can_edit_note,
    create_note_template,
    delete_note_template,
    display_name,
    list_note_templates,
    note_title,
    rename_note_template,
)
from app.services.system_settings import disabled_feature_response, feature_enabled
from app.services.tasks import find_ticket
from app.services.tickets import visible_projects
from app.services.user_preferences import format_user_datetime
from app.views.navigation import local_return_to, posted_id


def _shell_context(request, *, space=None, page=None):
    """What every documentation page needs: the sidebar and the "Neue Seite" dialog. ``space`` is
    only given to its owner, who sees its tree."""
    location = f"page-{page.pk}" if space and page else f"space-{space.pk}" if space else None
    return {
        "active_page": "docs",
        "spaces": docs.own_spaces(request.user),
        "space": space,
        "tree": docs.page_tree(space, page) if space else [],
        "page_form": DocPageForm(user=request.user, initial={"location": location}),
        "space_form": DocSpaceForm(auto_id="id_new_space_%s"),
    }


@login_required
@require_GET
def docs_home(request):
    if not feature_enabled("docs"):
        return disabled_feature_response(request, "docs")
    context = _shell_context(request)
    context.update(
        recent_pages=docs.recent_pages(request.user),
        shared_pages=[
            {
                "page": page,
                "title": note_title(page.note),
                "meta": f"von {display_name(page.note.owner)}",
                "updated_label": format_user_datetime(page.note.updated_at, request.user),
            }
            for page in docs.shared_pages(request.user)
        ],
        own_templates=list_note_templates(request.user),
        open_projects=docs.projects_without_space(request.user) if feature_enabled("tasks") else [],
    )
    return render(request, "app/docs/home.html", context)


@login_required
@require_GET
def doc_space(request, space_id):
    if not feature_enabled("docs"):
        return disabled_feature_response(request, "docs")
    space = get_object_or_404(DocSpace.objects.select_related("task_list"), owner=request.user, pk=space_id)
    context = _shell_context(request, space=space)
    context.update(
        edit_form=DocSpaceForm(instance=space, auto_id="id_edit_space_%s"),
        page_rows=[
            {
                "page": page,
                "title": title,
                "depth": depth,
                "updated_label": format_user_datetime(page.note.updated_at, request.user),
            }
            for page, title, depth in docs.flat_tree(context["tree"])
        ],
        trashed_pages=docs.trashed_pages(space),
    )
    return render(request, "app/docs/space.html", context)


@login_required
@require_GET
def doc_page(request, page_id):
    if not feature_enabled("docs"):
        return disabled_feature_response(request, "docs")
    try:
        page = docs.get_page(request.user, page_id)
    except DocPage.DoesNotExist as error:
        raise Http404("Diese Seite gibt es nicht.") from error
    is_own = page.space.owner_id == request.user.pk
    # The editor comes back here after moving the page to the trash.
    if page.note.deleted_at is not None:
        django_messages.info(request, f"„{note_title(page.note)}“ liegt im Papierkorb des Bereichs.")
        return redirect("doc_space", page.space_id)
    context = _shell_context(request, space=page.space if is_own else None, page=page)
    context.update(
        page=page,
        title=note_title(page.note),
        rendered=docs.render_page(request.user, page),
        is_own=is_own,
        can_edit=can_edit_note(page.note, request.user),
        editor_name=display_name(page.note.last_edited_by or page.note.owner),
        updated_label=format_user_datetime(page.note.updated_at, request.user),
        summary_provider=provider_label(request.user),
        summary=doc_summary.page_summary(request.user, page),
        linked_tickets=docs.linked_tickets(request.user, page) if feature_enabled("tasks") else [],
    )
    if is_own:
        context.update(
            ancestors=[{"page": item, "title": note_title(item.note)} for item in docs.ancestors(page)],
            move_choices=docs.location_choices(request.user, without=page),
            current_location=f"page-{page.parent_id}" if page.parent_id else f"space-{page.space_id}",
        )
    return render(request, "app/docs/page.html", context)


# ---- Changes: every form posts to docs_action with its form_name ---------------------------------


def _own_page(request):
    return get_object_or_404(
        DocPage.objects.select_related("space", "note"),
        space__owner=request.user,
        pk=posted_id(request, "page_id"),
    )


def _own_space(request):
    return get_object_or_404(DocSpace, owner=request.user, pk=posted_id(request, "space_id"))


def _posted_ticket(request):
    """The ticket named by a form's `ticket` field, or None when the form has none."""
    key = request.POST.get("ticket", "").strip()
    if not key or not feature_enabled("tasks"):
        return None
    ticket = find_ticket(request.user, key)
    if ticket is None:
        raise ValidationError(f"Das Ticket „{key[:40]}“ gibt es nicht oder du siehst es nicht.")
    return ticket


def _form_error(form):
    return " ".join(error for errors in form.errors.values() for error in errors)


def _space_save(request):
    instance = _own_space(request) if request.POST.get("space_id") else DocSpace(owner=request.user)
    form = DocSpaceForm(request.POST, instance=instance)
    if not form.is_valid():
        raise ValidationError(_form_error(form))
    space = form.save()
    django_messages.success(request, f"Bereich „{space.name}“ gespeichert.")
    return redirect("doc_space", space.pk)


def _space_for_project(request):
    project = get_object_or_404(visible_projects(request.user), pk=posted_id(request, "project_id"))
    return redirect("doc_space", docs.space_for_project(request.user, project).pk)


def _space_delete(request):
    space = _own_space(request)
    # The pages' notes stay and turn up in the notes area, so this never deletes any text.
    has_pages = space.pages.filter(note__deleted_at__isnull=True).exists()
    space.delete()
    kept = " Seine Seiten findest du jetzt in deinen Notizen." if has_pages else ""
    django_messages.success(request, f"Bereich „{space.name}“ gelöscht.{kept}")
    return redirect("docs_home")


def _page_create(request):
    form = DocPageForm(request.POST, user=request.user)
    if not form.is_valid():
        raise ValidationError(_form_error(form))
    data = form.cleaned_data
    # The field is only there for changelogs; what it still holds after picking another template is moot.
    release = data["release"] if data["template"] == "changelog" else None
    if release and (existing := docs.changelog_page(request.user, release)):
        django_messages.info(request, f"Den Changelog zu {release.name} gibt es schon.")
        return redirect("doc_page", existing.pk)
    page = docs.create_page(
        request.user,
        title=data["title"],
        location=data["location"],
        template=data["template"],
        release=release,
        ticket=_posted_ticket(request),
    )
    # A changelog is complete as it is; every other page gets written next.
    return redirect("doc_page", page.pk) if release else redirect("note_detail", page.note_id)


def _page_move(request):
    page = docs.move_page(request.user, _own_page(request), request.POST.get("location"))
    django_messages.success(request, f"„{note_title(page.note)}“ verschoben.")
    return redirect("doc_page", page.pk)


def _page_shift(request):
    page = _own_page(request)
    if page.note.deleted_at is None:
        docs.shift_page(page, -1 if request.POST.get("direction") == "up" else 1)
    return redirect("doc_page", page.pk)


def _page_trash(request):
    page = _own_page(request)
    docs.trash_page(request.user, page)
    django_messages.success(
        request, f"„{note_title(page.note)}“ liegt jetzt im Papierkorb. Unterseiten bleiben erhalten."
    )
    return redirect("doc_space", page.space_id)


def _page_restore(request):
    page = _own_page(request)
    docs.restore_page(request.user, page)
    django_messages.success(request, f"„{note_title(page.note)}“ wiederhergestellt.")
    return redirect("doc_page", page.pk)


def _readable_page(request):
    """Reading is enough here: the page may be one shared with the user."""
    try:
        page = docs.get_page(request.user, posted_id(request, "page_id"))
    except DocPage.DoesNotExist as error:
        raise Http404("Diese Seite gibt es nicht.") from error
    if page.note.deleted_at is not None:
        raise Http404("Diese Seite liegt im Papierkorb.")
    return page


def _page_summarize(request):
    page = _readable_page(request)
    try:
        doc_summary.summarize_page(request.user, page)
    except ValidationError as error:
        django_messages.error(request, " ".join(error.messages))
    return redirect("doc_page", page.pk)


def _summary_discard(request):
    page = _readable_page(request)
    doc_summary.discard_summary(request.user, page)
    return redirect("doc_page", page.pk)


def _template_save(request):
    page = _readable_page(request)
    template = create_note_template(request.user, page.note_id, name=request.POST.get("name"))
    django_messages.success(
        request, f"Vorlage „{template.name}“ gespeichert. Du findest sie unter „Neue Seite“."
    )
    return redirect("doc_page", page.pk)


def _template_rename(request):
    try:
        rename_note_template(request.user, posted_id(request, "template_id"), name=request.POST.get("name"))
    except NoteTemplate.DoesNotExist as error:
        raise Http404("Diese Vorlage gibt es nicht.") from error
    django_messages.success(request, "Vorlage umbenannt.")
    return redirect("docs_home")


def _template_delete(request):
    try:
        delete_note_template(request.user, posted_id(request, "template_id"))
    except NoteTemplate.DoesNotExist as error:
        raise Http404("Diese Vorlage gibt es nicht.") from error
    django_messages.success(request, "Vorlage gelöscht. Seiten daraus bleiben, wie sie sind.")
    return redirect("docs_home")


def _ticket_link(request):
    page, ticket = _own_page(request), _posted_ticket(request)
    if ticket is None:
        raise ValidationError("Bitte gib ein Ticket an, zum Beispiel LUNORA-12.")
    docs.link_ticket(page, ticket)
    return redirect("doc_page", page.pk)


def _ticket_unlink(request):
    page = _own_page(request)
    docs.unlink_ticket(page, posted_id(request, "task_id"))
    return redirect("doc_page", page.pk)


ACTIONS = {
    "space_save": _space_save,
    "space_for_project": _space_for_project,
    "space_delete": _space_delete,
    "page_create": _page_create,
    "page_move": _page_move,
    "page_shift": _page_shift,
    "page_trash": _page_trash,
    "page_restore": _page_restore,
    "page_summarize": _page_summarize,
    "summary_discard": _summary_discard,
    "template_save": _template_save,
    "template_rename": _template_rename,
    "template_delete": _template_delete,
    "ticket_link": _ticket_link,
    "ticket_unlink": _ticket_unlink,
}
# Forms that also stand on the ticket page and lead back there.
RETURNING_ACTIONS = {"ticket_link", "ticket_unlink"}


@login_required
@require_POST
def docs_action(request):
    if not feature_enabled("docs"):
        return disabled_feature_response(request, "docs")
    form_name = request.POST.get("form_name")
    if form_name not in ACTIONS:
        raise Http404("Unbekannte Aktion.")
    return_to = local_return_to(request)
    try:
        response = ACTIONS[form_name](request)
    except (ValidationError, PermissionDenied) as error:
        django_messages.error(request, " ".join(getattr(error, "messages", None) or [str(error)]))
        return redirect(return_to or reverse("docs_home"))
    return redirect(return_to) if return_to and form_name in RETURNING_ACTIONS else response
