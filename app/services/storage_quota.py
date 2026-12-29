"""Per-user limit for uploaded files, set on the administration page.

A file counts for whoever uploaded it, so a note's attachments can belong to several people.
Profile images stay out (one small file per user), and so does text stored in the database.
"""

from collections import Counter

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.template.defaultfilters import filesizeformat

from app.models import ChatMessageAttachment, ContractFile, NoteAttachment, TicketAttachment, WhiteboardImage
from app.services.system_settings import get_system_settings

BYTES_PER_MB = 1024 * 1024


def _total_size(queryset):
    return queryset.aggregate(total=Sum("size"))["total"] or 0


UPLOAD_MODELS = (NoteAttachment, ChatMessageAttachment, WhiteboardImage, TicketAttachment, ContractFile)


def user_storage_used(user):
    return sum(_total_size(model.objects.filter(uploaded_by=user)) for model in UPLOAD_MODELS)


def total_storage_used():
    return sum(_total_size(model.objects.all()) for model in UPLOAD_MODELS)


def top_storage_users(count=10):
    """The accounts using the most storage: [{"user", "used"}], largest first."""
    totals = Counter()
    for model in UPLOAD_MODELS:
        rows = model.objects.exclude(uploaded_by=None).values_list("uploaded_by").annotate(total=Sum("size"))
        totals.update(dict(rows))
    top = totals.most_common(count)
    users = get_user_model().objects.in_bulk([user_id for user_id, _used in top])
    return [{"user": users[user_id], "used": used} for user_id, used in top]


def user_storage_limit():
    """The limit in bytes, or None when it is switched off."""
    return get_system_settings().user_storage_limit_mb * BYTES_PER_MB or None


def ensure_storage_available(user, incoming_bytes):
    """Raise ValidationError unless ``user`` may store ``incoming_bytes`` more.

    Call it for every path that writes a new file for a user, copies included, inside the same
    transaction as the write: there it locks the user's row, so parallel uploads of one user wait
    for each other instead of all passing the check against the same total. Outside a transaction
    (form validation) it is only an early check.
    """
    limit = user_storage_limit()
    if not incoming_bytes or limit is None:
        return
    if transaction.get_connection().in_atomic_block:
        get_user_model().objects.select_for_update().filter(pk=user.pk).first()
    used = user_storage_used(user)
    if used + incoming_bytes > limit:
        raise ValidationError(
            f"Dein Speicher reicht dafür nicht: {filesizeformat(used)} von {filesizeformat(limit)} "
            "belegt. Lösche nicht mehr benötigte Notizen oder Nachrichten mit Anhängen."
        )


def storage_summary(user):
    used = user_storage_used(user)
    limit = user_storage_limit()
    return {
        "used": used,
        "limit": limit,
        "percent": min(round(used * 100 / limit), 100) if limit else 0,
    }
