"""Files attached to tickets (LUNORA-59): screenshots, logs and documents.

Stored like note attachments under PRIVATE_MEDIA_ROOT and served only through the access-checked
`ticket_attachment` view. Whoever sees a ticket may attach files and open them; the uploader and
the ticket's owner may delete them. A trashed ticket keeps its files on disk until the trash item
is gone for good (emptied, expired or the account deleted); restoring brings the rows back.
"""

import contextvars
import io
import uuid
from contextlib import contextmanager
from functools import partial
from pathlib import Path

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.template.defaultfilters import filesizeformat
from PIL import ExifTags, Image, ImageOps

from app.models import ContractFile, TicketAttachment, TicketEvent, WhiteboardImage
from app.services.image_uploads import shrink_to_jpeg
from app.services.note_files import (
    DOCUMENT_CONTENT_TYPES,
    IMAGE_EXTENSIONS,
    NOTE_ATTACHMENT_MAX_BYTES,
    NOTE_IMAGE_ACCEPT,
    NOTE_IMAGE_MAX_BYTES,
    NOTE_IMAGE_MAX_HEIGHT,
    NOTE_IMAGE_MAX_WIDTH,
    _read_upload,
    validate_note_upload,
)
from app.services.notes import display_name
from app.services.storage_quota import ensure_storage_available
from app.services.tasks import visible_tasks

TICKET_ATTACHMENT_MAX_COUNT = 20
TICKET_TOTAL_ATTACHMENT_BYTES = 50 * 1024 * 1024
# Logs on top of what notes take; checked as plain text.
TEXT_EXTENSIONS = {".log": {"text/plain", "text/x-log"}, ".json": {"application/json", "text/plain"}}
TICKET_FILE_ACCEPT = f"{NOTE_IMAGE_ACCEPT},.pdf,.txt,.md,.csv,.log,.json,.docx,.xlsx,.pptx"
IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
DOWNLOAD_TYPES = {
    **{ext: sorted(types)[0] for ext, types in DOCUMENT_CONTENT_TYPES.items()},
    ".md": "text/markdown",
}

# What an AI assistant gets unchanged; anything larger is shrunk first (Claude scales down above 2576 px).
ASSISTANT_IMAGE_MAX_EDGE = 2000
ASSISTANT_IMAGE_MAX_BYTES = 1024 * 1024

# While set, deleted attachment rows keep their files (the trash still needs them).
_keep_files = contextvars.ContextVar("keep_ticket_attachment_files", default=False)


@contextmanager
def keep_attachment_files():
    token = _keep_files.set(True)
    try:
        yield
    finally:
        _keep_files.reset(token)


def attachment_deleted(sender, instance, **kwargs):
    """post_delete: remove the file once the deletion has committed, unless the row only went
    into the trash."""
    if _keep_files.get() or not instance.file:
        return
    storage, name = instance.file.storage, instance.file.name
    transaction.on_commit(lambda: storage.delete(name))


def trashed_item_deleted(sender, instance, **kwargs):
    """post_delete of a TrashedItem: its ticket files, contract files and whiteboard pictures go too,
    except those whose rows came back (a restore deletes the item after re-inserting them)."""
    for model in (TicketAttachment, ContractFile, WhiteboardImage):
        names = {
            entry["fields"]["file"]
            for entry in instance.payload or []
            if entry.get("model") == model._meta.label_lower and entry.get("fields", {}).get("file")
        }
        if names:
            transaction.on_commit(partial(_delete_unused_files, model, names))


def _delete_unused_files(model, names):
    storage = model._meta.get_field("file").storage
    for name in names - set(model.objects.filter(file__in=names).values_list("file", flat=True)):
        storage.delete(name)


def connect_signals():
    from django.db.models.signals import post_delete

    from app.models import TrashedItem

    post_delete.connect(attachment_deleted, sender=TicketAttachment, dispatch_uid="ticket_attachment_file")
    post_delete.connect(attachment_deleted, sender=ContractFile, dispatch_uid="contract_file")
    post_delete.connect(
        trashed_item_deleted, sender=TrashedItem, dispatch_uid="trashed_ticket_attachment_files"
    )


def validate_ticket_upload(upload):
    """Check one upload and return its kind ("image" or "file")."""
    if not upload:
        raise ValidationError("Bitte wähle eine Datei aus.")
    extension = Path(getattr(upload, "name", "")).suffix.lower()
    if extension in IMAGE_EXTENSIONS:
        validate_note_upload(upload, kind=TicketAttachment.KIND_IMAGE)
        return TicketAttachment.KIND_IMAGE
    if extension in TEXT_EXTENSIONS:
        content_type = (getattr(upload, "content_type", "") or "").lower()
        if content_type and content_type not in TEXT_EXTENSIONS[extension] | {"application/octet-stream"}:
            raise ValidationError("Dateiendung und gemeldeter Dateityp passen nicht zusammen.")
        if b"\x00" in _read_upload(upload, NOTE_ATTACHMENT_MAX_BYTES):
            raise ValidationError("Die Textdatei enthält ungültige Binärdaten.")
        return TicketAttachment.KIND_FILE
    if extension not in DOCUMENT_CONTENT_TYPES:
        raise ValidationError(
            "Erlaubt sind Bilder (JPG, PNG, WebP), PDF, TXT, Markdown, CSV, Logs, JSON, DOCX, XLSX und PPTX."
        )
    validate_note_upload(upload, kind=TicketAttachment.KIND_FILE)
    return TicketAttachment.KIND_FILE


def _display_name(upload):
    """The upload's file name without any directory part a crafted name might carry."""
    return Path(str(getattr(upload, "name", "")).replace("\\", "/")).name or "datei"


def _record(task, actor, *, added="", removed="", via_assistant=False):
    from app.services.ticket_watchers import notify_field_changes

    TicketEvent.objects.create(
        task=task,
        actor=actor,
        field="attachment",
        old_value=removed[:200],
        new_value=added[:200],
        via_assistant=via_assistant,
    )
    notify_field_changes(task, actor, [("attachment", removed, added)])


@transaction.atomic
def add_ticket_attachments(user, task_id, uploads, *, via_assistant=False, comment=None):
    """Attach the uploads to a ticket the user sees. All or none: returns an error text or "".

    `comment` (one of the ticket's comments) shows them under it; `via_assistant` marks an AI upload."""
    task = visible_tasks(user).filter(pk=task_id if str(task_id).isdigit() else 0).first()
    if task is None:
        return "Ticket nicht gefunden."
    uploads = [upload for upload in uploads if upload]
    if not uploads:
        return "Bitte wähle eine Datei aus."
    existing = task.attachments.aggregate(total=Sum("size"))["total"] or 0
    if task.attachments.count() + len(uploads) > TICKET_ATTACHMENT_MAX_COUNT:
        return f"Ein Ticket kann höchstens {TICKET_ATTACHMENT_MAX_COUNT} Anhänge haben."
    incoming = sum(getattr(upload, "size", 0) or 0 for upload in uploads)
    if existing + incoming > TICKET_TOTAL_ATTACHMENT_BYTES:
        return f"Die Anhänge eines Tickets dürfen zusammen höchstens {filesizeformat(TICKET_TOTAL_ATTACHMENT_BYTES)} groß sein."
    try:
        ensure_storage_available(user, incoming)
    except ValidationError as error:
        return error.messages[0]
    kinds = []
    for upload in uploads:
        try:
            kinds.append(validate_ticket_upload(upload))
        except ValidationError as error:
            return f"{_display_name(upload)}: {error.messages[0]}"
    for upload, kind in zip(uploads, kinds, strict=True):
        attachment = TicketAttachment(
            task=task,
            uploaded_by=user,
            kind=kind,
            original_name=_display_name(upload)[:255],
            content_type=(getattr(upload, "content_type", "") or "application/octet-stream")[:160],
            size=upload.size,
            comment=comment,
            via_assistant=via_assistant,
        )
        attachment.file.save(attachment.original_name, upload, save=False)
        attachment.save()
        _record(task, user, added=attachment.original_name, via_assistant=via_assistant)
    return ""


def find_visible_attachment(user, file_id):
    try:
        file_id = uuid.UUID(str(file_id))
    except ValueError:
        return None
    return (
        TicketAttachment.objects.select_related("task")
        .filter(file_id=file_id, task__in=visible_tasks(user))
        .first()
    )


@transaction.atomic
def delete_ticket_attachment(user, file_id, *, via_assistant=False):
    """Delete an attachment the user uploaded or that sits on their own ticket. Returns True if done."""
    attachment = find_visible_attachment(user, file_id)
    if attachment is None or user.pk not in (attachment.uploaded_by_id, attachment.task.user_id):
        return False
    _record(attachment.task, user, removed=attachment.original_name, via_assistant=via_assistant)
    attachment.delete()
    return True


def attachment_content_type(attachment):
    """The type the file is served as, from its extension, never from what the browser said."""
    extension = Path(attachment.original_name).suffix.lower()
    if attachment.kind == TicketAttachment.KIND_IMAGE:
        return IMAGE_TYPES.get(extension, "application/octet-stream")
    if extension in TEXT_EXTENSIONS:
        return "text/plain; charset=utf-8"
    return DOWNLOAD_TYPES.get(extension, "application/octet-stream")


def assistant_image(attachment):
    """(bytes, MIME type) of an attached picture for an AI assistant; ValidationError if unusable.

    The picture is always decoded once: a broken one would make the assistant's whole request fail."""
    if attachment.size > NOTE_IMAGE_MAX_BYTES:
        raise ValidationError(f"Das Bild ist größer als {filesizeformat(NOTE_IMAGE_MAX_BYTES)}.")
    try:
        with attachment.file.open("rb") as handle:
            data = handle.read()
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as image:
            if image.width > NOTE_IMAGE_MAX_WIDTH or image.height > NOTE_IMAGE_MAX_HEIGHT:
                raise ValidationError("Das Bild hat zu viele Pixel.")
            image.load()
            if (
                image.format in ("JPEG", "PNG", "WEBP")  # not MPO, some phones' two-picture JPEG
                and len(data) <= ASSISTANT_IMAGE_MAX_BYTES
                and max(image.size) <= ASSISTANT_IMAGE_MAX_EDGE
                and image.getexif().get(ExifTags.Base.Orientation, 1) == 1
            ):
                return data, Image.MIME[image.format]
            # RGBA first: Pillow shrinks palette pictures without smoothing, which ruins small text.
            upright = ImageOps.exif_transpose(image).convert("RGBA")
            return shrink_to_jpeg(upright, ASSISTANT_IMAGE_MAX_EDGE), "image/jpeg"
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
        raise ValidationError("Das Bild konnte nicht gelesen werden.") from error


def ticket_attachments(user, task):
    """The ticket page's list: each attachment with its links and whether the viewer may delete it."""
    return [
        {
            "attachment": attachment,
            "is_image": attachment.kind == TicketAttachment.KIND_IMAGE,
            "size_label": filesizeformat(attachment.size),
            "can_delete": user.pk in (attachment.uploaded_by_id, task.user_id),
            "uploader": display_name(attachment.uploaded_by) if attachment.uploaded_by_id else "",
            "via_assistant": attachment.via_assistant,
        }
        for attachment in task.attachments.select_related("uploaded_by__profile")
    ]
