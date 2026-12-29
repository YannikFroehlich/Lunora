import copy
import difflib
import re
import secrets
import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.db.models import (
    BooleanField,
    Case,
    CharField,
    Exists,
    IntegerField,
    Max,
    OuterRef,
    Q,
    Subquery,
    Sum,
    Value,
    When,
)
from django.urls import reverse
from django.utils import timezone

from app.models import (
    Conversation,
    Note,
    NoteActivityNotification,
    NoteAttachment,
    NoteComment,
    NoteCommentThread,
    NoteFolder,
    NoteLink,
    NoteReminder,
    NoteShare,
    NoteTag,
    NoteTemplate,
    NoteUserState,
    NoteVersion,
    NoteViewerPresence,
)
from app.services.note_content import (
    NOTE_TEMPLATES,
    document_plain_text,
    empty_note_document,
    extract_mention_user_ids,
    validate_note_document,
)
from app.services.note_files import NOTE_TOTAL_ATTACHMENT_BYTES
from app.services.storage_quota import ensure_storage_available
from app.services.user_preferences import (
    format_user_date,
    format_user_datetime,
    format_user_time,
    get_user_weekday_name,
    localtime_for_user,
)

VERSION_INTERVAL = timedelta(minutes=5)
VERSION_RETENTION = timedelta(days=90)
VERSION_LIMIT = 100
TRASH_RETENTION = timedelta(days=30)
FOLDER_MAX_DEPTH = 12
TREE_POSITION_STEP = 1000
MAX_NOTE_TEMPLATES = 30
# Steps kept behind the stored snapshot, so a briefly lagging editor can still catch up.
COLLAB_STEP_HISTORY = 1000


class NoteConflictError(Exception):
    def __init__(self, note):
        self.note = note
        super().__init__("Die Notiz wurde zwischenzeitlich geändert.")


def display_name(user):
    profile_name = getattr(getattr(user, "profile", None), "display_name", "")
    return profile_name or user.get_full_name() or user.email or user.get_username()


def note_permission(note, user):
    if note.owner_id == user.id:
        return "owner"
    share = next((item for item in note.shares.all() if item.user_id == user.id), None)
    return share.role if share else None


NOTE_PRESENCE_TTL_SECONDS = 40


def _profile_image_url(user):
    profile = getattr(user, "profile", None)
    profile_image = getattr(profile, "profile_image", None)
    if not profile_image:
        return ""
    try:
        return profile_image.url
    except ValueError:
        return ""


def list_note_presence(note, *, exclude_user=None):
    accessible_user_ids = note_accessible_user_ids(note)
    rows = NoteViewerPresence.objects.filter(note=note, present_until__gte=timezone.now()).select_related(
        "user", "user__profile"
    )
    if exclude_user is not None:
        rows = rows.exclude(user_id=exclude_user.id)
    return [
        {
            "user_id": row.user_id,
            "name": display_name(row.user),
            "initials": Conversation.initials_for_user(row.user),
            "avatar_url": _profile_image_url(row.user),
            "editing": row.is_editing,
        }
        for row in rows
        if row.user_id in accessible_user_ids
    ]


def ping_note_presence(note, user, *, editing=False):
    now = timezone.now()
    NoteViewerPresence.objects.update_or_create(
        note=note,
        user=user,
        defaults={
            "present_until": now + timedelta(seconds=NOTE_PRESENCE_TTL_SECONDS),
            # Readers can't type, whatever their client claims.
            "is_editing": editing and can_edit_note(note, user),
        },
    )
    NoteViewerPresence.objects.filter(note=note, present_until__lt=now).delete()
    return list_note_presence(note, exclude_user=user)


def clear_note_presence(note, user):
    NoteViewerPresence.objects.filter(note=note, user=user).delete()


def can_edit_note(note, user):
    return note_permission(note, user) in {"owner", NoteShare.ROLE_EDITOR}


def accessible_notes(user, *, include_deleted=False):
    queryset = (
        Note.objects.filter(Q(owner=user) | Q(shares__user=user))
        .select_related("owner", "owner__profile", "last_edited_by", "last_edited_by__profile")
        .prefetch_related("shares__user", "shares__user__profile")
        .distinct()
    )
    if include_deleted:
        queryset = queryset.filter(Q(deleted_at__isnull=True) | Q(owner=user))
    else:
        queryset = queryset.filter(deleted_at__isnull=True)
    state_query = NoteUserState.objects.filter(note_id=OuterRef("pk"), user=user)
    return queryset.annotate(
        state_is_pinned=Exists(state_query.filter(is_pinned=True)),
        state_is_archived=Exists(state_query.filter(is_archived=True)),
        state_folder_id=Subquery(state_query.values("folder_id")[:1], output_field=IntegerField()),
        state_position=Subquery(state_query.values("position")[:1], output_field=IntegerField()),
        state_color=Subquery(state_query.values("color")[:1], output_field=CharField()),
        state_icon=Subquery(state_query.values("icon")[:1], output_field=CharField()),
        is_shared_with_user=Case(
            When(owner=user, then=Value(False)),
            default=Value(True),
            output_field=BooleanField(),
        ),
        has_unseen_share=Exists(
            NoteShare.objects.filter(note_id=OuterRef("pk"), user=user, first_opened_at__isnull=True)
        ),
    )


def readable_note_ids(user, note_ids):
    """The subset of `note_ids` that `user` may open."""
    note_ids = {note_id for note_id in note_ids if note_id}
    if not note_ids:
        return set()
    return set(accessible_notes(user).filter(pk__in=note_ids).values_list("id", flat=True))


def note_title(note):
    return note.title or "Unbenannte Notiz"


def _accessible_note_queryset(user, note_id, *, for_update=False):
    # Exists instead of joining shares: the join needed DISTINCT, which PostgreSQL rejects together
    # with FOR UPDATE. of=("self",) keeps the lock off the nullable last_edited_by outer join.
    queryset = (
        Note.objects.select_related("owner", "owner__profile", "last_edited_by", "last_edited_by__profile")
        .prefetch_related("shares__user", "shares__user__profile")
        .filter(pk=note_id)
        .filter(Q(owner=user) | Exists(NoteShare.objects.filter(note_id=OuterRef("pk"), user=user)))
    )
    if for_update:
        queryset = queryset.select_for_update(of=("self",))
    return queryset


def get_accessible_note(user, note_id, *, allow_deleted=False, for_update=False):
    note = _accessible_note_queryset(user, note_id, for_update=for_update).first()
    if not note or (note.deleted_at and (not allow_deleted or note.owner_id != user.id)):
        raise Note.DoesNotExist
    return note


def get_note_state(note, user):
    state, _created = NoteUserState.objects.get_or_create(
        note=note,
        user=user,
        defaults={"position": _next_tree_position(user, None)},
    )
    return state


def _sync_folder_shares(note):
    from app.services.note_folder_shares import sync_note_shares

    sync_note_shares(note)


def _next_tree_position(user, folder_id):
    folder_max = (
        NoteFolder.objects.filter(owner=user, parent_id=folder_id).aggregate(value=Max("position"))["value"]
        or 0
    )
    note_max = (
        NoteUserState.objects.filter(user=user, folder_id=folder_id).aggregate(value=Max("position"))["value"]
        or 0
    )
    return max(folder_max, note_max) + TREE_POSITION_STEP


def _clean_folder_name(name):
    clean_name = str(name or "").strip()
    if not clean_name:
        raise ValidationError("Der Ordnername darf nicht leer sein.")
    if len(clean_name) > 100:
        raise ValidationError("Der Ordnername darf maximal 100 Zeichen lang sein.")
    return clean_name


def get_note_folder(user, folder_id, *, for_update=False):
    queryset = NoteFolder.objects.filter(owner=user)
    if for_update:
        queryset = queryset.select_for_update()
    folder = queryset.filter(pk=folder_id).first()
    if not folder:
        raise NoteFolder.DoesNotExist
    return folder


def _folder_depth(folder):
    depth = 0
    seen = set()
    current = folder
    while current:
        if current.id in seen or current.owner_id != folder.owner_id:
            raise ValidationError("Die Ordnerstruktur ist ungültig.")
        seen.add(current.id)
        depth += 1
        current = current.parent
    return depth


def _validate_unique_folder_name(user, parent_id, name, *, exclude_id=None):
    queryset = NoteFolder.objects.filter(owner=user, parent_id=parent_id, name__iexact=name)
    if exclude_id is not None:
        queryset = queryset.exclude(pk=exclude_id)
    if queryset.exists():
        raise ValidationError("In diesem Ordner gibt es bereits einen Ordner mit diesem Namen.")


@transaction.atomic
def create_note_folder(user, *, name, parent_id=None):
    clean_name = _clean_folder_name(name)
    parent = get_note_folder(user, parent_id, for_update=True) if parent_id is not None else None
    if parent and _folder_depth(parent) >= FOLDER_MAX_DEPTH:
        raise ValidationError(f"Ordner dürfen höchstens {FOLDER_MAX_DEPTH} Ebenen tief verschachtelt werden.")
    _validate_unique_folder_name(user, parent.id if parent else None, clean_name)
    return NoteFolder.objects.create(
        owner=user,
        parent=parent,
        name=clean_name,
        position=_next_tree_position(user, parent.id if parent else None),
    )


@transaction.atomic
def rename_note_folder(user, folder_id, *, name):
    folder = get_note_folder(user, folder_id, for_update=True)
    clean_name = _clean_folder_name(name)
    _validate_unique_folder_name(user, folder.parent_id, clean_name, exclude_id=folder.id)
    if folder.name != clean_name:
        folder.name = clean_name
        folder.save(update_fields=["name", "updated_at"])
    return folder


@transaction.atomic
def delete_note_folder(user, folder_id):
    from app.services.note_folder_shares import end_shares_of_deleted_folder

    folder = get_note_folder(user, folder_id, for_update=True)
    end_shares_of_deleted_folder(folder)
    parent_id = folder.parent_id
    siblings = _tree_container_items(user, parent_id)
    contents = _tree_container_items(user, folder.id)
    folder_index = next(
        (
            index
            for index, item in enumerate(siblings)
            if item["type"] == "folder" and item["id"] == folder.id
        ),
        len(siblings),
    )
    siblings = [item for item in siblings if not (item["type"] == "folder" and item["id"] == folder.id)]
    siblings[folder_index:folder_index] = contents
    _reindex_tree_container(siblings, parent_id)
    folder.delete()


def serialize_note_folder(folder):
    return {"id": folder.id, "name": folder.name, "parent_id": folder.parent_id, "position": folder.position}


@transaction.atomic
def set_note_folder(user, note_id, folder_id):
    note = get_accessible_note(user, note_id, allow_deleted=True, for_update=True)
    folder = get_note_folder(user, folder_id, for_update=True) if folder_id is not None else None
    state = get_note_state(note, user)
    if state.folder_id != (folder.id if folder else None):
        state.folder = folder
        state.position = _next_tree_position(user, folder.id if folder else None)
        state.save(update_fields=["folder", "position"])
        if note.owner_id == user.id:
            _sync_folder_shares(note)
    return note


def bulk_move_notes_to_folder(user, note_ids, folder_id):
    updated_ids = []
    skipped_ids = []
    for note_id in note_ids:
        try:
            set_note_folder(user, note_id, folder_id)
        except Note.DoesNotExist:
            skipped_ids.append(note_id)
            continue
        updated_ids.append(note_id)
    return updated_ids, skipped_ids


def _tree_container_items(user, folder_id, *, exclude=None):
    folder_queryset = NoteFolder.objects.select_for_update().filter(owner=user, parent_id=folder_id)
    state_queryset = NoteUserState.objects.select_for_update().filter(user=user, folder_id=folder_id)
    items = [
        {"type": "folder", "id": folder.id, "position": folder.position, "object": folder}
        for folder in folder_queryset
        if exclude != ("folder", folder.id)
    ]
    items.extend(
        {"type": "note", "id": state.note_id, "position": state.position, "object": state}
        for state in state_queryset
        if exclude != ("note", state.note_id)
    )
    return sorted(items, key=lambda item: (item["position"], 0 if item["type"] == "note" else 1, item["id"]))


def _reindex_tree_container(items, folder_id):
    folders = []
    states = []
    for index, item in enumerate(items, start=1):
        position = index * TREE_POSITION_STEP
        item["position"] = position
        item["object"].position = position
        if item["type"] == "folder":
            item["object"].parent_id = folder_id
            folders.append(item["object"])
        else:
            item["object"].folder_id = folder_id
            states.append(item["object"])
    if folders:
        NoteFolder.objects.bulk_update(folders, ["parent", "position"])
    if states:
        NoteUserState.objects.bulk_update(states, ["folder", "position"])


def _validate_folder_move_destination(folder, destination):
    current = destination
    visited = set()
    while current:
        if current.id == folder.id:
            raise ValidationError(
                "Ein Ordner kann nicht in sich selbst oder einen Unterordner verschoben werden."
            )
        if current.id in visited:
            raise ValidationError("Die Ordnerstruktur ist ungültig.")
        visited.add(current.id)
        current = current.parent


@transaction.atomic
def move_note_tree_item(user, *, item_type, item_id, placement, target_type=None, target_id=None):
    if item_type not in {"note", "folder"}:
        raise ValidationError("Dieses Element kann nicht verschoben werden.")
    if placement not in {"before", "after", "inside", "root"}:
        raise ValidationError("Das Verschiebeziel ist ungültig.")

    if item_type == "folder":
        moved_folder = get_note_folder(user, item_id, for_update=True)
        moved_note = None
        moved_object = moved_folder
    else:
        moved_note = get_accessible_note(user, item_id, for_update=True)
        moved_folder = None
        moved_object = get_note_state(moved_note, user)
        moved_object = NoteUserState.objects.select_for_update().get(pk=moved_object.pk)

    if placement == "root":
        destination = None
        destination_id = None
        target_key = None
    elif placement == "inside":
        if target_type != "folder" or target_id is None:
            raise ValidationError("Elemente können nur in einen Ordner verschoben werden.")
        destination = get_note_folder(user, target_id, for_update=True)
        destination_id = destination.id
        target_key = None
    else:
        if target_type not in {"note", "folder"} or target_id is None:
            raise ValidationError("Das Verschiebeziel ist ungültig.")
        if target_type == item_type and target_id == item_id:
            return moved_note or moved_folder
        if target_type == "folder":
            target = get_note_folder(user, target_id, for_update=True)
            destination_id = target.parent_id
        else:
            target_note = get_accessible_note(user, target_id, for_update=True)
            target_state = get_note_state(target_note, user)
            target_state = NoteUserState.objects.select_for_update().get(pk=target_state.pk)
            destination_id = target_state.folder_id
        destination = get_note_folder(user, destination_id, for_update=True) if destination_id else None
        target_key = (target_type, target_id)

    if moved_folder:
        _validate_folder_move_destination(moved_folder, destination)

    items = _tree_container_items(user, destination_id, exclude=(item_type, item_id))
    insertion_index = len(items)
    if target_key:
        try:
            target_index = next(
                index for index, item in enumerate(items) if (item["type"], item["id"]) == target_key
            )
        except StopIteration as error:
            raise ValidationError("Das Verschiebeziel ist nicht mehr vorhanden.") from error
        insertion_index = target_index if placement == "before" else target_index + 1

    items.insert(
        insertion_index,
        {"type": item_type, "id": item_id, "position": 0, "object": moved_object},
    )
    _reindex_tree_container(items, destination_id)
    from app.services.note_folder_shares import sync_folder_tree

    if moved_folder:
        sync_folder_tree(user.id, moved_folder.id)
    elif moved_note.owner_id == user.id:
        _sync_folder_shares(moved_note)
    return moved_note or moved_folder


# "{{datum}}" and friends in a template, replaced when a note is created from it.
PLACEHOLDER_RE = re.compile(r"\{\{\s*(\w+)\s*\}\}")


def template_placeholders(user):
    now = localtime_for_user(timezone.now(), user)
    return {
        "datum": format_user_date(now, user),
        "wochentag": get_user_weekday_name(now, user),
        "uhrzeit": format_user_time(now, user),
        "kw": str(now.isocalendar().week),
        "jahr": str(now.year),
    }


def fill_placeholders(text, values):
    """`text` with every known {{placeholder}} replaced (case-insensitive); unknown ones stay."""
    return PLACEHOLDER_RE.sub(lambda match: values.get(match.group(1).lower(), match.group(0)), text)


def _fill_document_placeholders(node, values):
    if node.get("type") == "text" and "{{" in node.get("text", ""):
        node["text"] = fill_placeholders(node["text"], values)
    for child in node.get("content") or []:
        _fill_document_placeholders(child, values)


def create_note(user, *, title=None, template="blank", custom_template_id=None, folder_id=None):
    folder = get_note_folder(user, folder_id) if folder_id is not None else None
    values = template_placeholders(user)
    if custom_template_id is not None:
        custom_template = NoteTemplate.objects.get(owner=user, pk=custom_template_id)
        document = copy.deepcopy(custom_template.document)
        # A note from an own template is named after it, so "Wochenbericht KW {{kw}}" works.
        title = fill_placeholders(title or custom_template.name, values)
    else:
        document = NOTE_TEMPLATES.get(template, empty_note_document)()
    title = (title or "Unbenannte Notiz")[:200]
    values["titel"] = title
    _fill_document_placeholders(document, values)
    validate_note_document(document)
    note = Note.objects.create(
        owner=user,
        title=title,
        document=document,
        plain_text=document_plain_text(document),
        last_edited_by=user,
    )
    NoteUserState.objects.create(
        note=note,
        user=user,
        folder=folder,
        position=_next_tree_position(user, folder.id if folder else None),
    )
    if folder:
        _sync_folder_shares(note)
    return note


MAX_TAGS_PER_NOTE = 10
TAG_RE = re.compile(r"^[\w-]{1,30}$")
# "#tag" in a search: notes the searching user tagged that way.
TAG_FILTER_RE = re.compile(r"(?:^|\s)#([\w-]{1,30})(?=\s|$)")


def clean_note_tags(values):
    """Lowercase tags without "#", each a word of letters, digits, "-" or "_"; duplicates dropped."""
    if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
        raise ValidationError("Die Tags sind ungültig.")
    tags = list(
        dict.fromkeys(value.strip().lstrip("#").lower() for value in values if value.strip().lstrip("#"))
    )
    if any(not TAG_RE.fullmatch(tag) for tag in tags):
        raise ValidationError(
            "Tags bestehen aus Buchstaben, Ziffern, „-“ oder „_“ und sind höchstens 30 Zeichen lang."
        )
    if len(tags) > MAX_TAGS_PER_NOTE:
        raise ValidationError(f"Eine Notiz kann höchstens {MAX_TAGS_PER_NOTE} Tags haben.")
    return tags


@transaction.atomic
def set_note_tags(user, note_id, values):
    note = get_accessible_note(user, note_id)
    tags = clean_note_tags(values)
    NoteTag.objects.filter(note=note, user=user).exclude(name__in=tags).delete()
    existing = set(NoteTag.objects.filter(note=note, user=user).values_list("name", flat=True))
    NoteTag.objects.bulk_create(
        NoteTag(note=note, user=user, name=tag) for tag in tags if tag not in existing
    )
    return note


def note_tags_by_note(user, note_ids):
    tags = {}
    for note_id, name in NoteTag.objects.filter(user=user, note_id__in=note_ids).values_list(
        "note_id", "name"
    ):
        tags.setdefault(note_id, []).append(name)
    return tags


def user_tag_names(user):
    return list(NoteTag.objects.filter(user=user).values_list("name", flat=True).distinct().order_by("name"))


def split_tag_filters(raw_query):
    """("#arbeit plan" →) (["arbeit"], "plan"): the tags to filter by and the rest of the search."""
    query = str(raw_query or "")
    tags = list(dict.fromkeys(tag.lower() for tag in TAG_FILTER_RE.findall(query)))
    return tags, TAG_FILTER_RE.sub(" ", query).strip()


def filter_by_tags(queryset, user, tags):
    for tag in tags:
        queryset = queryset.filter(
            Exists(NoteTag.objects.filter(note_id=OuterRef("pk"), user=user, name=tag))
        )
    return queryset


def serialize_note(note, user, *, include_document=True):
    permission = note_permission(note, user)
    if hasattr(note, "state_is_pinned"):
        is_pinned = note.state_is_pinned
        is_archived = note.state_is_archived
        folder_id = note.state_folder_id
        position = note.state_position
        color = note.state_color or ""
        icon = note.state_icon or ""
    else:
        state = get_note_state(note, user)
        is_pinned = state.is_pinned
        is_archived = state.is_archived
        folder_id = state.folder_id
        position = state.position
        color = state.color
        icon = state.icon
    payload = {
        "id": note.id,
        "title": note.title,
        "plain_text": note.plain_text,
        "preview": note.plain_text[:180],
        "checklist_done": note.checklist_done,
        "checklist_total": note.checklist_total,
        "revision": note.revision,
        "collab_version": note.collab_version,
        "viewer_id": user.id,
        "permission": permission,
        "can_edit": permission in {"owner", NoteShare.ROLE_EDITOR},
        "can_manage": permission == "owner",
        "is_pinned": is_pinned,
        "is_archived": is_archived,
        "color": color,
        "icon": icon,
        "folder_id": folder_id,
        "position": position,
        "is_deleted": bool(note.deleted_at),
        "has_unseen_share": bool(getattr(note, "has_unseen_share", False)),
        "deleted_at": note.deleted_at.isoformat() if note.deleted_at else None,
        "created_at": note.created_at.isoformat(),
        "updated_at": note.updated_at.isoformat(),
        "updated_by": display_name(note.last_edited_by) if note.last_edited_by else display_name(note.owner),
        "owner": {"id": note.owner_id, "name": display_name(note.owner)},
        # The notes list sets viewer_tags for all notes at once; anything else asks here.
        "tags": (
            note.viewer_tags
            if hasattr(note, "viewer_tags")
            else list(NoteTag.objects.filter(note=note, user=user).values_list("name", flat=True))
        ),
    }
    if include_document:
        payload["document"] = note.document
        payload["shares"] = [
            {
                "user_id": share.user_id,
                "name": display_name(share.user),
                "email": share.user.email,
                "role": share.role,
            }
            for share in note.shares.all()
        ]
        payload["backlinks"] = get_note_backlinks(note, user)
        if permission == "owner":
            payload["public_path"] = note_public_path(note)
    return payload


def collab_head(note):
    """Version of the newest live-editing step of a note (its stored version without any)."""
    newest = note.collab_steps.aggregate(newest=Max("version"))["newest"] or 0
    return max(note.collab_version, newest)


def _reset_collab(note):
    """A write that didn't come from the step log starts a new one; open editors reload."""
    note.collab_version = collab_head(note) + 1
    note.collab_steps.all().delete()


@transaction.atomic
def save_note(
    user, note_id, *, title, document, base_revision, conflict_resolution=False, collab_version=None
):
    """Store a note. ``collab_version`` marks a snapshot of the live-editing log at that
    version: every editor computes the same document from the same steps, so such saves
    skip the revision check, and one older than the stored snapshot only keeps its title."""
    note = get_accessible_note(user, note_id, for_update=True)
    if not can_edit_note(note, user):
        raise PermissionDenied("Du darfst diese Notiz nicht bearbeiten.")
    if collab_version is None and note.revision != base_revision:
        raise NoteConflictError(note)
    if collab_version is not None and collab_version > collab_head(note):
        raise ValidationError("Dieser Bearbeitungsstand ist dem Server unbekannt.")

    clean_title = str(title or "").strip()
    if not clean_title:
        clean_title = "Unbenannte Notiz"
    if len(clean_title) > 200:
        raise ValidationError("Der Titel darf maximal 200 Zeichen lang sein.")
    if collab_version is not None and collab_version < note.collab_version:
        if clean_title != note.title:
            note.title = clean_title
            note.revision += 1
            note.last_edited_by = user
            note.updated_at = timezone.now()
            note.save(update_fields=["title", "revision", "last_edited_by", "updated_at"])
        return note
    validated = validate_note_document(document)
    attachment_ids = validated["attachments"]
    mention_ids = validated["mentions"]
    comment_thread_ids = validated["comment_threads"]
    note_link_ids = validated["note_links"]
    _validate_attachment_references(note, attachment_ids)
    _validate_mention_references(note, mention_ids)
    _validate_comment_thread_references(note, comment_thread_ids)
    # Links someone else added stay valid even when this editor can't open their target.
    _validate_note_link_references(
        user, note_link_ids - set(note.outgoing_links.values_list("target_note_id", flat=True))
    )
    # Live-edited mentions notify when their step arrives (note_collab.py), by their author.
    if collab_version is None:
        new_mention_ids = mention_ids - extract_mention_user_ids(note.document) - {user.id}
    else:
        new_mention_ids = set()

    if conflict_resolution:
        _create_version(note, user, NoteVersion.REASON_CONFLICT)
    else:
        _create_interval_version(note, user)

    note.title = clean_title
    note.document = document
    note.plain_text = document_plain_text(document)
    note.revision += 1
    note.last_edited_by = user
    note.updated_at = timezone.now()
    if collab_version is None:
        _reset_collab(note)
    else:
        note.collab_version = collab_version
        note.collab_steps.filter(version__lte=collab_version - COLLAB_STEP_HISTORY).delete()
    note.save(
        update_fields=[
            "title",
            "document",
            "plain_text",
            "revision",
            "collab_version",
            "last_edited_by",
            "updated_at",
        ]
    )
    _set_note_links(note, note_link_ids)
    prune_note_versions(note)
    if new_mention_ids:
        _create_note_activity_notifications(
            note, user, new_mention_ids, NoteActivityNotification.KIND_MENTION
        )
    return note


def _validate_attachment_references(note, attachment_ids):
    if not attachment_ids:
        return
    found = {
        str(value).lower()
        for value in note.attachments.filter(file_id__in=attachment_ids).values_list("file_id", flat=True)
    }
    if found != set(attachment_ids):
        raise ValidationError("Die Notiz verweist auf eine fremde oder nicht vorhandene Datei.")


def _validate_comment_thread_references(note, thread_ids):
    if not thread_ids:
        return
    found = {
        str(value).lower()
        for value in note.comment_threads.filter(thread_id__in=thread_ids).values_list("thread_id", flat=True)
    }
    if found != set(thread_ids):
        raise ValidationError("Die Notiz verweist auf einen unbekannten Kommentarbezug.")


def note_accessible_user_ids(note):
    return {note.owner_id} | {share.user_id for share in note.shares.all()}


def _validate_mention_references(note, mentioned_user_ids):
    if not mentioned_user_ids:
        return
    if not set(mentioned_user_ids) <= note_accessible_user_ids(note):
        raise ValidationError("Du kannst nur Personen erwähnen, die diese Notiz bereits sehen dürfen.")


def _validate_note_link_references(user, linked_note_ids):
    if not linked_note_ids:
        return
    accessible_ids = set(accessible_notes(user).filter(pk__in=linked_note_ids).values_list("id", flat=True))
    if not set(linked_note_ids) <= accessible_ids:
        raise ValidationError("Du kannst nur auf Notizen verlinken, auf die du selbst Zugriff hast.")


def _set_note_links(note, target_ids):
    NoteLink.objects.filter(source_note=note).exclude(target_note_id__in=target_ids).delete()
    existing_ids = set(note.outgoing_links.values_list("target_note_id", flat=True))
    NoteLink.objects.bulk_create(
        [
            NoteLink(source_note=note, target_note_id=target_id)
            for target_id in target_ids
            if target_id not in existing_ids
        ]
    )


def get_note_backlinks(note, user):
    source_ids = NoteLink.objects.filter(target_note=note).values_list("source_note_id", flat=True)
    notes = accessible_notes(user).filter(pk__in=source_ids).order_by("-updated_at", "-id")
    return [{"id": item.id, "title": item.title} for item in notes]


# ponytail: the graph page lays nodes out with an O(n²) force simulation in the browser, so it gets
# the best-connected notes only; cluster or page it server-side if accounts outgrow this.
MAX_GRAPH_NOTES = 400


def note_link_graph(user):
    """Nodes and edges of the note-link graph the user may see: every non-trashed accessible note
    (best-connected first, capped at MAX_GRAPH_NOTES) and the NoteLink rows between two of them,
    so a link to a note the user can't open never shows up."""
    notes = list(
        accessible_notes(user)
        .prefetch_related(None)
        .values("id", "title", "state_color", "state_is_archived")
    )
    note_ids = {note["id"] for note in notes}
    # Undirected: two notes linking each other are one connection.
    edges = sorted(
        {
            (min(source, target), max(source, target))
            for source, target in NoteLink.objects.filter(source_note_id__in=note_ids).values_list(
                "source_note_id", "target_note_id"
            )
            if target in note_ids and target != source
        }
    )
    degree = dict.fromkeys(note_ids, 0)
    for source, target in edges:
        degree[source] += 1
        degree[target] += 1
    notes.sort(key=lambda note: (-degree[note["id"]], (note["title"] or "").lower(), note["id"]))
    kept = notes[:MAX_GRAPH_NOTES]
    kept_ids = {note["id"] for note in kept}
    return {
        "nodes": [
            {
                "id": note["id"],
                "title": note["title"] or "Unbenannte Notiz",
                "url": reverse("note_detail", args=[note["id"]]),
                "color": note["state_color"] or "",
                "archived": note["state_is_archived"],
                "degree": degree[note["id"]],
            }
            for note in kept
        ],
        "edges": [[source, target] for source, target in edges if source in kept_ids and target in kept_ids],
        "truncated": len(notes) > len(kept),
    }


def _create_note_activity_notifications(note, actor, recipient_ids, kind):
    excerpt = note.plain_text[:200]
    notification_rows = NoteActivityNotification.objects.bulk_create(
        [
            NoteActivityNotification(
                note=note, recipient_id=recipient_id, actor=actor, kind=kind, excerpt=excerpt
            )
            for recipient_id in recipient_ids
            if recipient_id != actor.id
        ]
    )
    from app.services.notifications import materialize_note_activity_notifications

    materialize_note_activity_notifications(notification_rows)


def _create_interval_version(note, user):
    latest = note.versions.order_by("-created_at").first()
    if latest and latest.created_at > timezone.now() - VERSION_INTERVAL:
        return None
    return _create_version(note, user, NoteVersion.REASON_AUTOSAVE)


def _create_version(note, user, reason):
    return NoteVersion.objects.create(
        note=note,
        created_by=user,
        source_revision=note.revision,
        title=note.title,
        document=copy.deepcopy(note.document),
        reason=reason,
    )


def prune_note_versions(note):
    cutoff = timezone.now() - VERSION_RETENTION
    note.versions.filter(created_at__lt=cutoff).delete()
    stale_ids = list(note.versions.order_by("-created_at").values_list("id", flat=True)[VERSION_LIMIT:])
    if stale_ids:
        NoteVersion.objects.filter(id__in=stale_ids).delete()
    referenced_ids = _document_attachment_ids(note.document)
    for version_document in note.versions.values_list("document", flat=True):
        referenced_ids.update(_document_attachment_ids(version_document))
    orphan_cutoff = timezone.now() - timedelta(hours=1)
    for attachment in note.attachments.filter(created_at__lt=orphan_cutoff).exclude(
        file_id__in=referenced_ids
    ):
        attachment.file.delete(save=False)
        attachment.delete()


@transaction.atomic
def restore_note_version(user, note_id, version_id, *, base_revision):
    note = get_accessible_note(user, note_id, for_update=True)
    if not can_edit_note(note, user):
        raise PermissionDenied("Du darfst diese Version nicht wiederherstellen.")
    if note.revision != base_revision:
        raise NoteConflictError(note)
    version = note.versions.filter(pk=version_id).first()
    if not version:
        raise NoteVersion.DoesNotExist
    validated = validate_note_document(version.document)
    _create_version(note, user, NoteVersion.REASON_RESTORE)
    note.title = version.title
    note.document = copy.deepcopy(version.document)
    note.plain_text = document_plain_text(note.document)
    note.revision += 1
    note.last_edited_by = user
    note.updated_at = timezone.now()
    _reset_collab(note)
    note.save(
        update_fields=[
            "title",
            "document",
            "plain_text",
            "revision",
            "collab_version",
            "last_edited_by",
            "updated_at",
        ]
    )
    _set_note_links(note, validated["note_links"])
    prune_note_versions(note)
    return note


def serialize_version(version):
    return {
        "id": version.id,
        "revision": version.source_revision,
        "title": version.title,
        "preview": document_plain_text(version.document)[:180],
        "created_at": version.created_at.isoformat(),
        "created_by": display_name(version.created_by) if version.created_by else "Unbekannt",
        "reason": version.reason,
    }


_DIFF_TOKEN_RE = re.compile(r"\s+|\S+")


def diff_note_version(user, note_id, version_id):
    """Word-level diff between a stored version and the note's current content."""
    note = get_accessible_note(user, note_id)
    version = note.versions.filter(pk=version_id).first()
    if not version:
        raise NoteVersion.DoesNotExist
    old_tokens = _DIFF_TOKEN_RE.findall(document_plain_text(version.document))
    new_tokens = _DIFF_TOKEN_RE.findall(note.plain_text)
    matcher = difflib.SequenceMatcher(a=old_tokens, b=new_tokens, autojunk=False)
    segments = []
    added_words = removed_words = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            segments.append({"type": "equal", "text": "".join(new_tokens[j1:j2])})
            continue
        if tag in ("delete", "replace"):
            removed = old_tokens[i1:i2]
            segments.append({"type": "delete", "text": "".join(removed)})
            removed_words += sum(1 for token in removed if token.strip())
        if tag in ("insert", "replace"):
            inserted = new_tokens[j1:j2]
            segments.append({"type": "insert", "text": "".join(inserted)})
            added_words += sum(1 for token in inserted if token.strip())
    return {
        "version": serialize_version(version),
        "current_title": note.title,
        "segments": segments,
        "added_words": added_words,
        "removed_words": removed_words,
    }


@transaction.atomic
def set_personal_state(user, note_id, *, action):
    note = get_accessible_note(user, note_id, allow_deleted=True, for_update=True)
    state = get_note_state(note, user)
    now = timezone.now()
    if action == "pin":
        state.is_pinned = True
        state.pinned_at = now
    elif action == "unpin":
        state.is_pinned = False
        state.pinned_at = None
    elif action == "archive":
        state.is_archived = True
        state.archived_at = now
    elif action == "unarchive":
        state.is_archived = False
        state.archived_at = None
    else:
        raise ValidationError("Unbekannte Notizaktion.")
    state.save(update_fields=["is_pinned", "pinned_at", "is_archived", "archived_at"])
    return note


@transaction.atomic
def set_note_style(user, note_id, *, color, icon):
    valid_colors = dict(NoteUserState.COLOR_CHOICES)
    valid_icons = dict(NoteUserState.ICON_CHOICES)
    color = color or ""
    icon = icon or ""
    if color not in valid_colors:
        raise ValidationError("Unbekannte Notizfarbe.")
    if icon not in valid_icons:
        raise ValidationError("Unbekanntes Notiz-Icon.")
    note = get_accessible_note(user, note_id, allow_deleted=True, for_update=True)
    state = get_note_state(note, user)
    state.color = color
    state.icon = icon
    state.save(update_fields=["color", "icon"])
    return note


@transaction.atomic
def set_trash_state(user, note_id, *, action):
    note = get_accessible_note(user, note_id, allow_deleted=True, for_update=True)
    if note.owner_id != user.id:
        raise PermissionDenied("Nur der Eigentümer darf diese Notiz löschen.")
    if action == "trash":
        note.deleted_at = timezone.now()
    elif action == "restore":
        note.deleted_at = None
    elif action == "purge":
        _delete_note_files(note)
        note.delete()
        return None
    else:
        raise ValidationError("Unbekannte Papierkorbaktion.")
    note.save(update_fields=["deleted_at"])
    return note


def bulk_set_notes_state(user, note_ids, *, action):
    updated_ids = []
    skipped_ids = []
    for note_id in note_ids:
        try:
            if action in {"pin", "unpin", "archive", "unarchive"}:
                set_personal_state(user, note_id, action=action)
            else:
                set_trash_state(user, note_id, action=action)
        except (Note.DoesNotExist, PermissionDenied):
            skipped_ids.append(note_id)
            continue
        updated_ids.append(note_id)
    return updated_ids, skipped_ids


@transaction.atomic
def duplicate_note(user, note_id, *, title=None, document=None, version_id=None):
    """Copy a note with its files; with a version_id its older version from the history instead."""
    source = get_accessible_note(user, note_id)
    if version_id is not None:
        version = source.versions.filter(pk=version_id).first() if isinstance(version_id, int) else None
        if version is None:
            raise ValidationError("Diese Version gibt es nicht mehr.")
        document = version.document
        title = f"{version.title} (Version vom {format_user_datetime(version.created_at, user)})"
    source_state = get_note_state(source, user)
    source_document = document if document is not None else source.document
    validated = validate_note_document(source_document)
    attachment_ids = validated["attachments"]
    _validate_attachment_references(source, attachment_ids)
    copied_bytes = source.attachments.filter(file_id__in=attachment_ids).aggregate(total=Sum("size"))["total"]
    ensure_storage_available(user, copied_bytes)
    target = create_note(
        user,
        title=(title or f"{source.title} (Kopie)")[:200],
        folder_id=source_state.folder_id,
    )
    id_map = {}
    for attachment in source.attachments.filter(file_id__in=attachment_ids):
        with attachment.file.open("rb") as file_handle:
            target_attachment = NoteAttachment(
                note=target,
                uploaded_by=user,
                kind=attachment.kind,
                original_name=attachment.original_name,
                content_type=attachment.content_type,
                size=attachment.size,
            )
            target_attachment.file.save(
                attachment.original_name,
                ContentFile(file_handle.read()),
                save=False,
            )
            target_attachment.save()
            id_map[str(attachment.file_id).lower()] = str(target_attachment.file_id)
    target.document = _strip_comment_marks(_rewrite_attachment_ids(copy.deepcopy(source_document), id_map))
    target.plain_text = document_plain_text(target.document)
    target.last_edited_by = user
    target.save(update_fields=["document", "plain_text", "last_edited_by", "updated_at"])
    _set_note_links(target, validated["note_links"])
    return target


def _rewrite_attachment_ids(node, id_map):
    attrs = node.get("attrs") or {}
    if "attachmentId" in attrs:
        attrs["attachmentId"] = id_map.get(str(attrs["attachmentId"]).lower(), attrs["attachmentId"])
    for child in node.get("content") or []:
        _rewrite_attachment_ids(child, id_map)
    return node


def _strip_comment_marks(node):
    """A duplicated note starts without the source note's comment threads, so any
    commentThread marks would otherwise dangle and fail validation on the next save."""
    marks = node.get("marks")
    if marks:
        node["marks"] = [mark for mark in marks if mark.get("type") != "commentThread"]
    for child in node.get("content") or []:
        _strip_comment_marks(child)
    return node


def _strip_template_hazards(node):
    """A saved template must stand alone: comment threads, mentions of a specific
    person, links to a specific note, and attachments all belong to the source note
    and would either dangle or repeat unexpectedly every time the template is reused,
    so they are dropped (mentions/links keep their visible label as plain text), as are
    the authors of its text."""
    node_type = node.get("type")
    if node_type == "mention":
        label = (node.get("attrs") or {}).get("label", "")
        return {"type": "text", "text": f"@{label}"} if label else None
    if node_type == "noteLink":
        label = (node.get("attrs") or {}).get("label", "")
        return {"type": "text", "text": label} if label else None
    if node_type in {"noteImage", "noteAttachment"}:
        return None
    marks = node.get("marks")
    if marks:
        node["marks"] = [mark for mark in marks if mark.get("type") not in {"commentThread", "author"}]
    content = node.get("content")
    if content:
        node["content"] = [
            stripped for child in content if (stripped := _strip_template_hazards(child)) is not None
        ]
    return node


def serialize_note_template(template):
    return {"id": template.id, "name": template.name}


def list_note_templates(user):
    return NoteTemplate.objects.filter(owner=user)


def _clean_template_name(name):
    clean_name = str(name or "").strip()
    if not clean_name:
        raise ValidationError("Der Vorlagenname darf nicht leer sein.")
    if len(clean_name) > 100:
        raise ValidationError("Der Vorlagenname darf maximal 100 Zeichen lang sein.")
    return clean_name


def create_note_template(user, note_id, *, name):
    clean_name = _clean_template_name(name)
    if NoteTemplate.objects.filter(owner=user).count() >= MAX_NOTE_TEMPLATES:
        raise ValidationError(f"Es sind maximal {MAX_NOTE_TEMPLATES} eigene Vorlagen erlaubt.")
    note = get_accessible_note(user, note_id)
    document = _strip_template_hazards(copy.deepcopy(note.document))
    try:
        with transaction.atomic():
            return NoteTemplate.objects.create(owner=user, name=clean_name, document=document)
    except IntegrityError as error:
        raise ValidationError("Es gibt bereits eine Vorlage mit diesem Namen.") from error


def rename_note_template(user, template_id, *, name):
    template = NoteTemplate.objects.get(owner=user, pk=template_id)
    template.name = _clean_template_name(name)
    try:
        with transaction.atomic():
            template.save(update_fields=["name"])
    except IntegrityError as error:
        raise ValidationError("Es gibt bereits eine Vorlage mit diesem Namen.") from error
    return template


def delete_note_template(user, template_id):
    deleted, _ = NoteTemplate.objects.filter(owner=user, pk=template_id).delete()
    if not deleted:
        raise NoteTemplate.DoesNotExist


def _document_attachment_ids(document):
    found = set()

    def visit(node):
        attachment_id = (node.get("attrs") or {}).get("attachmentId")
        if attachment_id:
            found.add(str(attachment_id).lower())
        for child in node.get("content") or []:
            visit(child)

    if isinstance(document, dict):
        visit(document)
    return found


@transaction.atomic
def create_attachment(user, note_id, upload, *, kind):
    note = get_accessible_note(user, note_id)
    if not can_edit_note(note, user):
        raise PermissionDenied("Du darfst keine Dateien zu dieser Notiz hinzufügen.")
    current_size = note.attachments.aggregate(total=Sum("size"))["total"] or 0
    if current_size + (getattr(upload, "size", 0) or 0) > NOTE_TOTAL_ATTACHMENT_BYTES:
        raise ValidationError("Eine Notiz darf insgesamt höchstens 100 MB Dateien enthalten.")
    ensure_storage_available(user, getattr(upload, "size", 0))
    from app.services.note_files import validate_note_upload

    validate_note_upload(upload, kind=kind)
    attachment = NoteAttachment(
        note=note,
        uploaded_by=user,
        kind=kind,
        original_name=str(upload.name)[:255],
        content_type=(getattr(upload, "content_type", "") or "application/octet-stream")[:160],
        size=upload.size,
    )
    attachment.file.save(attachment.original_name, upload, save=False)
    attachment.save()
    return attachment


def mark_shared_note_opened(user, note):
    if note.owner_id != user.id:
        NoteShare.objects.filter(note=note, user=user, first_opened_at__isnull=True).update(
            first_opened_at=timezone.now()
        )


def share_note(owner, note_id, target_user_id, role):
    note = get_accessible_note(owner, note_id)
    if note.owner_id != owner.id:
        raise PermissionDenied("Nur der Eigentümer darf Freigaben verwalten.")
    if role not in {NoteShare.ROLE_READER, NoteShare.ROLE_EDITOR}:
        raise ValidationError("Die Freigaberolle ist ungültig.")
    target = get_user_model().objects.filter(pk=target_user_id, is_active=True).first()
    if not target or target.id == owner.id:
        raise ValidationError("Der ausgewählte Benutzer ist ungültig.")
    share, created = NoteShare.objects.get_or_create(note=note, user=target, defaults={"role": role})
    # Shared by hand now, so moving the note out of a shared folder no longer takes it away.
    if not created and (share.role != role or share.via_folder_id):
        share.role = role
        share.via_folder = None
        share.save(update_fields=["role", "via_folder"])
    NoteUserState.objects.get_or_create(note=note, user=target)
    if created:
        from app.services.notifications import materialize_note_share_notifications

        materialize_note_share_notifications([share])
    return share


def remove_note_share(owner, note_id, target_user_id):
    note = get_accessible_note(owner, note_id)
    if note.owner_id != owner.id:
        raise PermissionDenied("Nur der Eigentümer darf Freigaben verwalten.")
    NoteShare.objects.filter(note=note, user_id=target_user_id).delete()
    NoteUserState.objects.filter(note=note, user_id=target_user_id).delete()


def set_note_public_link(owner, note_id, *, enabled, rotate=False):
    """Turn the note's read-only public link on (keeping an existing link unless `rotate` asks for a
    new one, which makes the old address stop working) or off. Only the owner manages it."""
    # A note in the trash can still have its link turned off, just not on.
    note = get_accessible_note(owner, note_id, allow_deleted=True)
    if note.owner_id != owner.id:
        raise PermissionDenied("Nur der Eigentümer darf den öffentlichen Link verwalten.")
    if enabled and note.deleted_at:
        raise ValidationError("Notizen im Papierkorb können nicht öffentlich geteilt werden.")
    if not enabled:
        note.public_token = None
    elif rotate or not note.public_token:
        note.public_token = secrets.token_urlsafe(32)
    # .update() keeps updated_at, so sharing doesn't count as an edit of the note.
    Note.objects.filter(pk=note.pk).update(public_token=note.public_token)
    return note


def get_public_note(token):
    """The note behind a public link, or None: unknown token, note in the trash or owner deactivated."""
    if not token:
        return None
    return (
        Note.objects.select_related("owner", "owner__profile", "last_edited_by", "last_edited_by__profile")
        .filter(public_token=token, deleted_at__isnull=True, owner__is_active=True)
        .first()
    )


def note_public_path(note):
    return reverse("note_public", args=[note.public_token]) if note.public_token else None


def purge_expired_notes(*, now=None):
    current_time = now or timezone.now()
    for active_note in Note.objects.filter(deleted_at__isnull=True).iterator():
        prune_note_versions(active_note)
    cutoff = current_time - TRASH_RETENTION
    notes = list(Note.objects.filter(deleted_at__lte=cutoff))
    for note in notes:
        _delete_note_files(note)
        note.delete()
    return len(notes)


def serialize_comment_thread(thread):
    return {
        "thread_id": str(thread.thread_id),
        "anchor_text": thread.anchor_text,
        "is_resolved": thread.is_resolved,
        "resolved_by": display_name(thread.resolved_by) if thread.resolved_by else None,
        "created_at": thread.created_at.isoformat(),
        "comments": [
            {
                "id": comment.id,
                "author": display_name(comment.author) if comment.author else "Unbekannt",
                "author_id": comment.author_id,
                "body": comment.body,
                "created_at": comment.created_at.isoformat(),
            }
            for comment in thread.comments.all()
        ],
    }


def list_comment_threads(note):
    threads = note.comment_threads.select_related(
        "created_by", "created_by__profile", "resolved_by", "resolved_by__profile"
    ).prefetch_related("comments__author", "comments__author__profile")
    return [serialize_comment_thread(thread) for thread in threads]


def _get_note_comment_thread(note, thread_id):
    thread = note.comment_threads.filter(thread_id=thread_id).first()
    if not thread:
        raise NoteCommentThread.DoesNotExist
    return thread


def create_comment_thread(user, note_id, *, thread_id, anchor_text, body):
    note = get_accessible_note(user, note_id)
    clean_body = str(body or "").strip()
    if not clean_body:
        raise ValidationError("Bitte gib einen Kommentar ein.")
    if len(clean_body) > 2000:
        raise ValidationError("Der Kommentar ist zu lang.")
    try:
        parsed_thread_id = uuid.UUID(str(thread_id))
    except (ValueError, TypeError, AttributeError) as error:
        raise ValidationError("Der Kommentarbezug ist ungültig.") from error

    thread = NoteCommentThread.objects.create(
        note=note,
        thread_id=parsed_thread_id,
        anchor_text=str(anchor_text or "").strip()[:200],
        created_by=user,
    )
    NoteComment.objects.create(thread=thread, author=user, body=clean_body)
    recipients = note_accessible_user_ids(note) - {user.id}
    if recipients:
        _create_note_activity_notifications(note, user, recipients, NoteActivityNotification.KIND_COMMENT)
    return thread


def add_comment_reply(user, note_id, thread_id, body):
    note = get_accessible_note(user, note_id)
    thread = _get_note_comment_thread(note, thread_id)
    clean_body = str(body or "").strip()
    if not clean_body:
        raise ValidationError("Bitte gib einen Kommentar ein.")
    if len(clean_body) > 2000:
        raise ValidationError("Der Kommentar ist zu lang.")
    NoteComment.objects.create(thread=thread, author=user, body=clean_body)
    recipients = note_accessible_user_ids(note) - {user.id}
    if recipients:
        _create_note_activity_notifications(note, user, recipients, NoteActivityNotification.KIND_COMMENT)
    return thread


def set_comment_thread_resolved(user, note_id, thread_id, resolved):
    note = get_accessible_note(user, note_id)
    thread = _get_note_comment_thread(note, thread_id)
    thread.is_resolved = bool(resolved)
    thread.resolved_by = user if resolved else None
    thread.resolved_at = timezone.now() if resolved else None
    thread.save(update_fields=["is_resolved", "resolved_by", "resolved_at"])
    return thread


def delete_comment_thread(user, note_id, thread_id):
    note = get_accessible_note(user, note_id)
    thread = _get_note_comment_thread(note, thread_id)
    if thread.created_by_id != user.id and note.owner_id != user.id:
        raise PermissionDenied(
            "Nur die Ersteller*in oder die Notiz-Eigentümer*in darf diesen Kommentar löschen."
        )
    thread.delete()


def _delete_note_files(note):
    for attachment in note.attachments.all():
        if attachment.file:
            attachment.file.delete(save=False)


def note_reminder_for(user, note):
    return NoteReminder.objects.filter(note=note, user=user).first()


def set_note_reminder(user, note_id, remind_at):
    """One reminder per note and person, replaced when set again; only for notes the user can open."""
    note = get_accessible_note(user, note_id)
    if remind_at <= timezone.now():
        raise ValidationError("Die Erinnerung muss in der Zukunft liegen.")
    reminder, _ = NoteReminder.objects.update_or_create(
        note=note, user=user, defaults={"remind_at": remind_at}
    )
    return reminder


def clear_note_reminder(user, note_id):
    NoteReminder.objects.filter(note_id=note_id, user=user).delete()
