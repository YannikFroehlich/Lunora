import re
import secrets
import uuid
import zoneinfo
from datetime import time
from pathlib import Path

from django.conf import settings
from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVectorField
from django.core.validators import MaxValueValidator
from django.db import models, transaction
from django.db.models import Count, Exists, OuterRef, Prefetch, Q, Subquery
from django.utils import timezone

from app.services.chat_files import chat_upload_to
from app.services.dashboard import default_dashboard_layout
from app.services.image_uploads import validate_profile_image_file, validate_project_image_file
from app.services.note_content import document_checklist_counts, empty_note_document
from app.services.note_files import note_upload_to, private_note_storage
from app.services.note_search import refresh_note_search_vectors
from app.services.uml_content import empty_uml_document
from app.services.whiteboard_content import empty_whiteboard_document, whiteboard_plain_text


class AutomationHeartbeat(models.Model):
    """Singleton row (pk 1) the ``run_automations`` process touches after every pass, read by /healthz/.

    Kept in the database rather than the cache, because the local-memory cache isn't shared between
    the web and automation processes in development."""

    finished_at = models.DateTimeField()

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Automatik zuletzt {self.finished_at:%Y-%m-%d %H:%M}"


class SystemSettings(models.Model):
    normal_login_enabled = models.BooleanField(default=True)
    calendar_event_creation_enabled = models.BooleanField(default=True)
    calendar_reminders_enabled = models.BooleanField(default=True)
    calendar_feed_enabled = models.BooleanField(default=True)
    calendar_subscriptions_enabled = models.BooleanField(default=True)
    messages_enabled = models.BooleanField(default=True)
    notes_enabled = models.BooleanField(default=True)
    vacation_planner_enabled = models.BooleanField(default=True)
    weather_enabled = models.BooleanField(default=True)
    dashboard_customization_enabled = models.BooleanField(default=True)
    tasks_enabled = models.BooleanField(default=True)
    tools_enabled = models.BooleanField(default=True)
    note_public_links_enabled = models.BooleanField(default=True)
    docs_enabled = models.BooleanField(default=True)
    # The MCP endpoint for AI assistants (app/services/assistant_access.py); off until an admin opts in.
    assistant_access_enabled = models.BooleanField(default=False)
    # The chat inside Lunora (app/services/ai_chat.py); also needs the Cloudflare AI keys.
    ai_chat_enabled = models.BooleanField(default=True)
    # Ids from app.services.tool_catalog.TOOLS switched off one by one, under the "tools" switch.
    disabled_tools = models.JSONField(default=list, blank=True)
    # Per user, for files they uploaded (see app.services.storage_quota). 0 means no limit.
    user_storage_limit_mb = models.PositiveIntegerField(default=1024)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Systemeinstellung"
        verbose_name_plural = "Systemeinstellungen"

    def save(self, *args, **kwargs):
        # Imported here because system_settings imports this module.
        from app.services.system_settings import forget_cached_system_settings

        self.pk = 1
        super().save(*args, **kwargs)
        forget_cached_system_settings()

    def __str__(self):
        return "Lunora Systemeinstellungen"


# All IANA zones the stdlib knows about, sans the deprecated "posix/"/"right/" aliases. The set
# depends on the platform's zone source (tzdata package on Windows, system database on Linux), so
# Profile.timezone_name takes the callable: migrations then store a reference instead of the list.
_TIMEZONE_CHOICES = [
    (name, name)
    for name in sorted(zoneinfo.available_timezones())
    if not name.startswith(("posix/", "right/"))
]


def timezone_choices():
    return _TIMEZONE_CHOICES


class Profile(models.Model):
    THEME_CHOICES = [
        ("light", "Heller Modus"),
        ("dark", "Dunkler Modus"),
        ("system", "System"),
    ]
    DATE_FORMAT_CHOICES = [
        ("de_numeric", "31.12.2026"),
        ("de_long", "31. Dezember 2026"),
        ("iso", "2026-12-31"),
        ("us_numeric", "12/31/2026"),
    ]
    TIME_FORMAT_CHOICES = [
        ("24h", "24-Stunden"),
        ("12h", "12-Stunden"),
    ]
    CALENDAR_VIEW_CHOICES = [
        ("year", "Jahr"),
        ("month", "Monat"),
        ("week", "Woche"),
        ("three_days", "3 Tage"),
        ("day", "Tag"),
        ("agenda", "Agenda"),
    ]
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile")
    display_name = models.CharField(max_length=120)
    profile_image = models.FileField(
        upload_to="profiles/", blank=True, validators=[validate_profile_image_file]
    )
    theme = models.CharField(max_length=12, choices=THEME_CHOICES, default="light")
    date_format = models.CharField(max_length=24, choices=DATE_FORMAT_CHOICES, default="de_numeric")
    time_format = models.CharField(max_length=12, choices=TIME_FORMAT_CHOICES, default="24h")
    timezone_name = models.CharField(max_length=64, choices=timezone_choices, default="Europe/Berlin")
    # The calendar view last picked with the view switch; /calendar/ without a period opens it.
    calendar_view = models.CharField(max_length=12, choices=CALENDAR_VIEW_CHOICES, default="month")
    # Monday to Sunday, one letter per day: w = work, s = school, f = free (app/services/day_plan.py).
    week_plan = models.CharField(max_length=7, default="wwwwwff")
    # Federal state whose school holidays turn school days into work days (blank = none).
    school_subdivision = models.CharField(max_length=2, blank=True, default="")
    notify_email = models.BooleanField(default=False)
    notify_reminders = models.BooleanField(default=True)
    notify_desktop = models.BooleanField(default=False)
    notification_quiet_hours_enabled = models.BooleanField(default=False)
    notification_quiet_start = models.TimeField(default=time(22, 0))
    notification_quiet_end = models.TimeField(default=time(7, 0))
    weekly_summary = models.BooleanField(default=False)
    analytics_enabled = models.BooleanField(default=True)
    usage_data_enabled = models.BooleanField(default=False)
    note_shortcuts = models.JSONField(default=dict, blank=True)
    # Per-column WIP limits for the ticket board: {"open": 5, "in_progress": 3, ...}.
    ticket_wip_limits = models.JSONField(default=dict, blank=True)
    dashboard_layout = models.JSONField(default=default_dashboard_layout, blank=True)
    weather_default_city = models.CharField(max_length=120, blank=True, default="Bünde,de")
    # Secret for the public iCal subscription URL; null until the user creates a link.
    calendar_feed_token = models.CharField(max_length=64, blank=True, null=True, unique=True)
    # TOTP two-factor login (app/services/two_factor.py); active while totp_enabled_at is set.
    totp_secret = models.CharField(max_length=64, blank=True)
    totp_enabled_at = models.DateTimeField(blank=True, null=True)
    # Last accepted time step, so a code cannot be replayed within its validity window.
    totp_last_step = models.BigIntegerField(blank=True, null=True)
    # SHA-256 hashes of the unused one-time recovery codes.
    totp_recovery_codes = models.JSONField(default=list, blank=True)
    # Set on self-registration until the link from app/services/email_verification.py is opened;
    # login is refused meanwhile. Accounts made by admins or createsuperuser never wait.
    email_confirmation_pending = models.BooleanField(default=False)
    # Stable `sub` of the linked account on the central Keycloak login (app/services/oidc.py).
    oidc_subject = models.CharField(max_length=255, blank=True, null=True, unique=True)
    LOGIN_ALERT_NEW_DEVICE = "new_device"
    LOGIN_ALERT_ALWAYS = "always"
    LOGIN_ALERT_OFF = "off"
    LOGIN_ALERT_CHOICES = [
        (LOGIN_ALERT_NEW_DEVICE, "Nur bei neuem Gerät"),
        (LOGIN_ALERT_ALWAYS, "Bei jeder Anmeldung"),
        (LOGIN_ALERT_OFF, "Nie"),
    ]
    # When a successful sign-in is mailed (app/views/auth_views.py); "new device" = no known-device cookie.
    login_alerts = models.CharField(
        max_length=12, choices=LOGIN_ALERT_CHOICES, default=LOGIN_ALERT_NEW_DEVICE
    )
    # What AI assistants may do through the MCP endpoint, per area: {"shopping": "write"}. Read
    # through assistant_access.area_levels, which fills in each area's default and drops the rest.
    assistant_permissions = models.JSONField(default=dict, blank=True)
    ai_memory_enabled = models.BooleanField(default=True)  # app.services.ai_memory
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def name(self):
        return self.display_name or self.user.get_username()

    def __str__(self):
        return self.name


class UserSession(models.Model):
    """Device metadata for a signed-in session, so users can review and revoke their logins.

    Rows are written by app.middleware.UserSessionMiddleware; the session itself stays in
    Django's session store, and rows whose session is gone are pruned when listed.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="device_sessions"
    )
    session_key = models.CharField(max_length=40, unique=True)
    # Keycloak's session id for an SSO sign-in, so a back-channel logout finds it without decoding.
    oidc_sid = models.CharField(max_length=255, blank=True, db_index=True)
    user_agent = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField()

    class Meta:
        ordering = ["-last_seen_at", "-id"]

    def __str__(self):
        return f"{self.user} – {self.session_key[:8]}"


class Passkey(models.Model):
    """A WebAuthn credential used instead of the TOTP code at the second login step, or to sign in
    without password from the login page.

    Only counts while the profile's TOTP is on (app/services/passkeys.py); the public key is no
    secret, the private one never leaves the user's device.
    """

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="passkeys")
    name = models.CharField(max_length=60)
    # base64url of the credential id (at most 1023 bytes per the WebAuthn spec).
    credential_id = models.CharField(max_length=1366, unique=True)
    public_key = models.TextField()  # PEM SubjectPublicKeyInfo
    sign_count = models.BigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"{self.user} – {self.name}"


class AssistantClient(models.Model):
    """An AI assistant (one Keycloak client, the token's `azp`) that has called Lunora's MCP endpoint
    for this user. Listed under Settings → Sicherheit → KI-Assistenten; while `revoked_at` is set,
    the endpoint refuses that client for this user until they allow it again
    (app/services/assistant_clients.py).
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="assistant_clients"
    )
    client_id = models.CharField(max_length=255)
    first_used_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField()
    revoked_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ["-last_used_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["user", "client_id"], name="unique_assistant_client_per_user"),
        ]

    def __str__(self):
        return f"{self.user} – {self.client_id}"


class WeatherLocation(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="weather_locations"
    )
    query = models.CharField(max_length=120, blank=True)
    lat = models.FloatField(blank=True, null=True)
    lon = models.FloatField(blank=True, null=True)
    name = models.CharField(max_length=120, blank=True)
    details = models.CharField(max_length=120, blank=True)
    label = models.CharField(max_length=200, blank=True)
    is_default = models.BooleanField(default=False)
    order = models.PositiveIntegerField(default=0)
    last_alert_kind = models.CharField(max_length=40, blank=True)
    last_alert_notified_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["order", "id"]

    def __str__(self):
        return self.label or self.name or self.query


class Conversation(models.Model):
    title = models.CharField(max_length=140, blank=True)
    is_group = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="created_conversations",
    )
    participants = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        through="ConversationMember",
        related_name="conversations",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-created_at"]

    def __str__(self):
        return self.title or f"Unterhaltung #{self.pk}"

    @staticmethod
    def initials_for_user(user):
        full_name = (user.get_full_name() or user.get_username() or "?").strip()
        parts = [part for part in full_name.replace("@", " ").replace(".", " ").split() if part]
        if len(parts) >= 2:
            return f"{parts[0][0]}{parts[1][0]}".upper()
        if parts:
            return parts[0][:2].upper()
        return "?"

    @staticmethod
    def display_name_for_user(user):
        profile_name = getattr(getattr(user, "profile", None), "display_name", "")
        return profile_name or user.get_full_name() or user.email or user.get_username()

    def display_title_for(self, user):
        if self.title:
            return self.title
        other_participants = [member.user for member in self.member_rows.all() if member.user_id != user.id]
        if other_participants:
            return ", ".join(
                self.display_name_for_user(member_user) for member_user in other_participants[:3]
            )
        return "Nur du"

    def avatar_for(self, user):
        if self.title:
            return "".join(word[0] for word in self.title.split()[:2]).upper() or "GR"
        if self.is_group:
            return "GR"
        other = next((member.user for member in self.member_rows.all() if member.user_id != user.id), None)
        return self.initials_for_user(other or user)

    @classmethod
    def visible_for(cls, user):
        return (
            cls.objects.filter(member_rows__user=user, member_rows__is_archived=False)
            .prefetch_related(
                Prefetch(
                    "member_rows",
                    queryset=ConversationMember.objects.select_related("user", "user__profile"),
                )
            )
            .distinct()
        )

    @classmethod
    def find_direct_between(cls, first_user, second_user):
        """Find the existing 1:1 conversation between two users, if any.

        Membership is checked via `Exists` subqueries rather than chained `.filter()`
        calls on `member_rows`, because each chained filter on the same reverse relation
        adds its own join, and `Count("member_rows", distinct=True)` would then only
        count rows from the last-added join instead of all of the conversation's members.
        """
        has_first_member = ConversationMember.objects.filter(conversation=OuterRef("pk"), user=first_user)
        has_second_member = ConversationMember.objects.filter(conversation=OuterRef("pk"), user=second_user)
        return (
            cls.objects.filter(is_group=False)
            .annotate(has_first_member=Exists(has_first_member), has_second_member=Exists(has_second_member))
            .filter(has_first_member=True, has_second_member=True)
            .annotate(member_count=Count("member_rows", distinct=True))
            .filter(member_count=2)
            .first()
        )

    def mark_read_for(self, user):
        # Live polling calls this every few seconds; only write when a newer message exists, which
        # keeps unread counts and read receipts identical while sparing a write per idle poll.
        latest_message_at = self.messages.order_by("-created_at").values("created_at")[:1]
        ConversationMember.objects.filter(conversation=self, user=user).filter(
            Q(last_read_at__isnull=True) | Q(last_read_at__lt=Subquery(latest_message_at))
        ).update(last_read_at=timezone.now())


class ConversationMember(models.Model):
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="member_rows")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="conversation_memberships"
    )
    is_archived = models.BooleanField(default=False)
    is_blocked = models.BooleanField(default=False)
    muted_until = models.DateTimeField(blank=True, null=True)
    last_read_at = models.DateTimeField(blank=True, null=True)
    typing_until = models.DateTimeField(blank=True, null=True)
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["joined_at"]
        constraints = [
            models.UniqueConstraint(fields=["conversation", "user"], name="unique_conversation_member"),
        ]

    def __str__(self):
        return f"{self.user} in {self.conversation}"

    @property
    def is_muted(self):
        return bool(self.muted_until and self.muted_until > timezone.now())

    def unread_count(self):
        messages = self.conversation.messages.exclude(sender=self.user)
        if self.last_read_at:
            messages = messages.filter(created_at__gt=self.last_read_at)
        return messages.count()


class ChatMessage(models.Model):
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="messages")
    sender = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="sent_chat_messages"
    )
    body = models.TextField(max_length=4000)
    is_deleted = models.BooleanField(default=False)
    deleted_at = models.DateTimeField(blank=True, null=True)
    is_pinned = models.BooleanField(default=False)
    pinned_at = models.DateTimeField(blank=True, null=True)
    pinned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="pinned_chat_messages",
    )
    reply_to = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="replies",
    )
    # Sent with "Weiterleiten" from another conversation; the original sender is not recorded, so
    # forwarding never reveals who wrote it to people outside that conversation.
    is_forwarded = models.BooleanField(default=False)
    # Group members named with "@Name" (resolved server-side by app.services.chat); they get an
    # inbox notification even while the conversation is muted.
    mentioned_users = models.ManyToManyField(
        settings.AUTH_USER_MODEL, blank=True, related_name="chat_mentions"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    edited_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["conversation", "created_at"]),
            models.Index(fields=["sender", "created_at"]),
            models.Index(fields=["conversation", "is_pinned", "pinned_at"], name="app_chatmes_pin_idx"),
        ]

    @property
    def display_body(self):
        if self.is_deleted:
            return "Diese Nachricht wurde gelöscht."
        return self.body

    def __str__(self):
        return self.display_body[:80]


class ChatMessageReaction(models.Model):
    EMOJI_CHOICES = [
        ("👍", "👍"),
        ("❤️", "❤️"),
        ("😂", "😂"),
        ("😮", "😮"),
        ("😢", "😢"),
        ("🙏", "🙏"),
    ]

    message = models.ForeignKey(ChatMessage, on_delete=models.CASCADE, related_name="reactions")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="chat_message_reactions"
    )
    emoji = models.CharField(max_length=8, choices=EMOJI_CHOICES)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["message", "user"], name="unique_chat_reaction_per_user"),
        ]

    def __str__(self):
        return f"{self.emoji} von {self.user}"


class ChatPoll(models.Model):
    """A poll in a group chat; its message carries the question as body for previews and search."""

    MAX_OPTIONS = 10
    MIN_OPTIONS = 2

    message = models.OneToOneField(ChatMessage, on_delete=models.CASCADE, related_name="poll")
    question = models.CharField(max_length=300)
    allows_multiple = models.BooleanField(default=False)
    closed_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    @property
    def is_closed(self):
        return self.closed_at is not None

    def __str__(self):
        return self.question


class ChatPollOption(models.Model):
    poll = models.ForeignKey(ChatPoll, on_delete=models.CASCADE, related_name="options")
    text = models.CharField(max_length=120)
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "id"]

    def __str__(self):
        return self.text


class ChatPollVote(models.Model):
    poll = models.ForeignKey(ChatPoll, on_delete=models.CASCADE, related_name="votes")
    option = models.ForeignKey(ChatPollOption, on_delete=models.CASCADE, related_name="votes")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="chat_poll_votes"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["option", "user"], name="unique_chat_poll_vote"),
        ]
        indexes = [models.Index(fields=["poll", "user"], name="app_chatpollvote_poll_user")]

    def __str__(self):
        return f"{self.user} → {self.option}"


class ScheduledChatMessage(models.Model):
    """A text message waiting for ``send_at``; it becomes a normal ChatMessage when delivered."""

    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="scheduled_messages"
    )
    sender = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="scheduled_chat_messages"
    )
    body = models.TextField(max_length=4000)
    reply_to = models.ForeignKey(
        ChatMessage, on_delete=models.SET_NULL, blank=True, null=True, related_name="+"
    )
    send_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["send_at", "id"]
        indexes = [
            models.Index(fields=["send_at"], name="app_scheduledchat_send_at"),
            models.Index(fields=["conversation", "send_at"], name="app_scheduledchat_conv"),
        ]

    def __str__(self):
        return self.body[:80]


class ChatMessageAttachment(models.Model):
    KIND_IMAGE = "image"
    KIND_FILE = "file"
    KIND_AUDIO = "audio"
    KIND_CHOICES = [(KIND_IMAGE, "Bild"), (KIND_FILE, "Datei"), (KIND_AUDIO, "Sprachnachricht")]

    message = models.OneToOneField(ChatMessage, on_delete=models.CASCADE, related_name="attachment")
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="chat_attachments",
    )
    file_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    file = models.FileField(storage=private_note_storage, upload_to=chat_upload_to, max_length=500)
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    original_name = models.CharField(max_length=255)
    content_type = models.CharField(max_length=160)
    size = models.PositiveBigIntegerField()
    # Recording length reported by the browser for voice messages; only used as a label.
    duration_seconds = models.PositiveIntegerField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return self.original_name


class CalendarEvent(models.Model):
    CATEGORY_APPOINTMENT = "appointment"
    CATEGORY_MEETING = "meeting"
    CATEGORY_DEADLINE = "deadline"
    CATEGORY_PERSONAL = "personal"
    CATEGORY_OTHER = "other"
    CATEGORY_CHOICES = [
        (CATEGORY_APPOINTMENT, "Termin"),
        (CATEGORY_MEETING, "Meeting"),
        (CATEGORY_DEADLINE, "Deadline"),
        (CATEGORY_PERSONAL, "Privat"),
        (CATEGORY_OTHER, "Sonstiges"),
    ]
    # Reuses the existing tone-* color classes of the calendar UI.
    CATEGORY_TONES = {
        CATEGORY_APPOINTMENT: "blue",
        CATEGORY_MEETING: "violet",
        CATEGORY_DEADLINE: "red",
        CATEGORY_PERSONAL: "green",
        CATEGORY_OTHER: "sand",
    }

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="calendar_events"
    )
    title = models.CharField(max_length=255)
    category = models.CharField(max_length=16, choices=CATEGORY_CHOICES, default=CATEGORY_APPOINTMENT)
    description = models.TextField(blank=True)
    location = models.CharField(max_length=255, blank=True)
    start_at = models.DateTimeField()
    end_at = models.DateTimeField()
    is_all_day = models.BooleanField(default=False)
    # Set on read-only mirrors of an external calendar; such rows are replaced on every sync.
    subscription = models.ForeignKey(
        "CalendarSubscription", on_delete=models.CASCADE, blank=True, null=True, related_name="events"
    )
    # A note the owner linked to this event; the note shows it under "Verknüpft mit".
    note = models.ForeignKey(
        "Note", on_delete=models.SET_NULL, blank=True, null=True, related_name="linked_events"
    )
    # UID of the .ics VEVENT this was imported from, so importing the same file twice skips it.
    import_uid = models.CharField(max_length=255, blank=True, default="", db_index=True)
    # Google's version of a mirrored Google event (import_uid holds its id), sent as If-Match on edits
    # so a change made in Google meanwhile isn't overwritten.
    google_etag = models.CharField(max_length=255, blank=True, default="")
    # Minutes before the start at which the owner and everyone who accepted get reminded (None = off).
    # Kept in sync as CalendarReminder rows by calendar_service.sync_event_reminders.
    reminder_minutes = models.PositiveIntegerField(blank=True, null=True)
    recurrence_id = models.UUIDField(null=True, blank=True, db_index=True)
    recurrence_rule = models.CharField(
        max_length=10,
        blank=True,
        default="",
        choices=[
            ("DAILY", "Täglich"),
            ("WEEKLY", "Wöchentlich"),
            ("MONTHLY", "Monatlich"),
            ("YEARLY", "Jährlich"),
        ],
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["start_at", "title"]

    def __str__(self):
        return self.title


class CalendarEventAttendee(models.Model):
    STATUS_INVITED = "invited"
    STATUS_ACCEPTED = "accepted"
    STATUS_DECLINED = "declined"
    STATUS_CHOICES = [
        (STATUS_INVITED, "Eingeladen"),
        (STATUS_ACCEPTED, "Zugesagt"),
        (STATUS_DECLINED, "Abgesagt"),
    ]

    event = models.ForeignKey(CalendarEvent, on_delete=models.CASCADE, related_name="attendees")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="calendar_invitations"
    )
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_INVITED)
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="+",
    )
    responded_at = models.DateTimeField(blank=True, null=True)
    email_notified_at = models.DateTimeField(blank=True, null=True)
    desktop_notified_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["event", "user"], name="unique_attendee_per_event"),
        ]

    def __str__(self):
        return f"{self.user} @ {self.event}"


class CalendarEventComment(models.Model):
    """A note on one event between its organizer and the people invited to it."""

    event = models.ForeignKey(CalendarEvent, on_delete=models.CASCADE, related_name="comments")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="calendar_event_comments"
    )
    body = models.TextField(max_length=2000)
    created_at = models.DateTimeField(auto_now_add=True)
    edited_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return self.body[:80]


class CalendarReminder(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="calendar_reminders"
    )
    # Set for the automatic reminders of an event ("15 Minuten vorher"); those stay out of the
    # hand-made reminder list and are managed through the event alone.
    event = models.ForeignKey(
        "CalendarEvent", on_delete=models.CASCADE, blank=True, null=True, related_name="reminders"
    )
    title = models.CharField(max_length=180)
    due_at = models.DateTimeField(blank=True, null=True)
    is_done = models.BooleanField(default=False)
    email_notified_at = models.DateTimeField(blank=True, null=True)
    desktop_notified_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["is_done", "-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["event", "user"],
                condition=models.Q(event__isnull=False),
                name="unique_event_reminder_per_user",
            ),
        ]

    def __str__(self):
        return self.title


TASK_COLOR_CHOICES = [
    ("blue", "Blau"),
    ("green", "Grün"),
    ("red", "Rot"),
    ("sand", "Sand"),
    ("violet", "Violett"),
]


class CalendarSubscription(models.Model):
    """An external iCal calendar mirrored read-only into its owner's calendar
    (app.services.calendar_subscriptions)."""

    # Font Awesome solid icons; the value is rendered as a class, so keep it an allowlist.
    ICON_CHOICES = [
        ("fa-rss", "Abo"),
        ("fa-calendar", "Kalender"),
        ("fa-cake-candles", "Geburtstage"),
        ("fa-briefcase", "Arbeit"),
        ("fa-house", "Zuhause"),
        ("fa-users", "Familie"),
        ("fa-graduation-cap", "Lernen"),
        ("fa-futbol", "Sport"),
        ("fa-music", "Musik"),
        ("fa-plane", "Reisen"),
        ("fa-utensils", "Essen"),
        ("fa-heart", "Herz"),
        ("fa-star", "Stern"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="calendar_subscriptions"
    )
    name = models.CharField(max_length=80)
    # A secret address (Google, iCloud, Outlook) reads the whole calendar, so this is a credential
    # like Profile.calendar_feed_token: never log, export or render it, not even to its owner.
    url = models.CharField(max_length=2000)
    # Set for the mirror of a calendar in the user's connected Google account (LUNORA-31): synced
    # through the Google Calendar API instead of `url` (left empty), and its events can be edited
    # and deleted from Lunora (app.services.google_calendar). Removed with the connection.
    google_connection = models.ForeignKey(
        "GoogleCalendarConnection", on_delete=models.CASCADE, blank=True, null=True, related_name="mirrors"
    )
    google_calendar_id = models.CharField(max_length=255, blank=True)
    color = models.CharField(max_length=12, choices=TASK_COLOR_CHOICES, default="blue")
    icon = models.CharField(max_length=32, choices=ICON_CHOICES, default="fa-rss")
    last_attempt_at = models.DateTimeField(blank=True, null=True)
    last_synced_at = models.DateTimeField(blank=True, null=True)
    last_error = models.CharField(max_length=255, blank=True)
    event_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self):
        return self.name


class GoogleCalendarConnection(models.Model):
    """Per-user Google Calendar OAuth2 connection for writing events directly into Google calendars
    (app.services.google_calendar). Tokens are stored Fernet-encrypted and never exported or logged."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="google_calendar_connection"
    )
    account_email = models.EmailField(blank=True, default="")
    refresh_token_encrypted = models.TextField()
    access_token_encrypted = models.TextField(blank=True, default="")
    access_token_expires_at = models.DateTimeField(blank=True, null=True)
    calendars = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Google Calendar ({self.account_email or self.user})"


class AiProviderConnection(models.Model):
    """A user's own AI provider for the chat (app.services.ai_providers, LUNORA-186). The API key is
    stored Fernet-encrypted and never shown, exported or logged."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="ai_provider_connection"
    )
    provider = models.CharField(max_length=20)
    model = models.CharField(max_length=200)
    api_key_encrypted = models.TextField()
    # Requests per day the provider allows for this model; only for the display in the chat (LUNORA-204).
    daily_limit = models.PositiveIntegerField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.provider} ({self.user})"


class AiChat(models.Model):
    """One conversation with the AI chat (app.services.ai_chat). Only its user sees it."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="ai_chats")
    title = models.CharField(max_length=80)
    created_at = models.DateTimeField(auto_now_add=True)
    used_at = models.DateTimeField(default=timezone.now)  # the latest question

    class Meta:
        ordering = ["-used_at", "-pk"]
        indexes = [models.Index(fields=["user", "-used_at"])]

    def __str__(self):
        return f"AI chat {self.pk} ({self.user})"


class AiChatTurn(models.Model):
    """A question and its answer. The row exists before the model is asked, so leaving the page loses
    nothing: without answer and error the answer is still on its way (ai_chat.is_pending)."""

    chat = models.ForeignKey(AiChat, on_delete=models.CASCADE, related_name="turns")
    question = models.TextField(blank=True)
    image_count = models.PositiveSmallIntegerField(default=0)  # the pictures are only in the cache
    answer = models.TextField(blank=True)
    actions = models.JSONField(default=list, blank=True)  # what the tools changed, as Markdown
    error = models.TextField(blank=True)
    asked_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["pk"]

    def __str__(self):
        return f"Turn {self.pk} of AI chat {self.chat_id}"


class AiMemory(models.Model):
    """Something the AI chat remembers about its user in every conversation (app.services.ai_memory)."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="ai_memories")
    text = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["pk"]

    def __str__(self):
        return f"AI memory {self.pk} ({self.user})"


PROJECT_KEY_PATTERN = re.compile(r"^[A-Z][A-Z0-9]{1,9}$")
_KEY_UMLAUTS = str.maketrans({"Ä": "AE", "Ö": "OE", "Ü": "UE", "ß": "SS"})


def suggest_project_key(name):
    """A free project key from a name: "Lunora" -> "LUNORA", "Haus & Hof" -> "HAUSHO" (+2, 3, … if taken)."""
    letters = re.sub(r"[^A-Z0-9]", "", (name or "").upper().translate(_KEY_UMLAUTS)).lstrip("0123456789")
    base = (letters or "P")[:6].ljust(2, "X")
    key, suffix = base, 2
    while TaskList.objects.filter(key=key).exists():
        key = f"{base[: 10 - len(str(suffix))]}{suffix}"
        suffix += 1
    return key


def project_image_upload_to(instance, filename):
    """A random name, so a project's logo URL can't be guessed from its file name."""
    return f"projects/{uuid.uuid4().hex}{Path(filename).suffix.lower()}"


class TaskList(models.Model):
    """A project ("Projekt" in the UI; the model kept its old name). Its tasks are tickets numbered
    per project, shown as ``<key>-<number>`` (``LUNORA-12``); see Task.save and Task.key."""

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="task_lists")
    name = models.CharField(max_length=80)
    # Unique across all users, so a ticket key names exactly one ticket (assistants look them up by it).
    # Fixed once created: changing it would change every ticket key.
    key = models.CharField(max_length=10, unique=True)
    # The number the next ticket of this project gets; only ever counts up.
    next_number = models.PositiveIntegerField(default=1)
    color = models.CharField(max_length=12, choices=TASK_COLOR_CHOICES, default="blue")
    # Optional logo shown instead of the color badge (public media, like profile images).
    image = models.FileField(
        upload_to=project_image_upload_to, blank=True, validators=[validate_project_image_file]
    )
    position = models.PositiveIntegerField(default=0)
    # Description templates per ticket kind (LUNORA-163), e.g. {"bug": "..."}. A kind missing here uses
    # DEFAULT_DESCRIPTION_TEMPLATES in app/services/tickets.py; an empty string switches it off.
    description_templates = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["position", "id"]
        constraints = [
            models.UniqueConstraint(fields=["owner", "name"], name="unique_task_list_name_per_owner"),
        ]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.key:
            self.key = suggest_project_key(self.name)
        super().save(*args, **kwargs)


class Release(models.Model):
    """A version of a project ("Release 1.4"): tickets planned for it, a target date, released or not."""

    task_list = models.ForeignKey(TaskList, on_delete=models.CASCADE, related_name="releases")
    name = models.CharField(max_length=60)
    release_date = models.DateField(blank=True, null=True)
    released_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = [models.F("release_date").asc(nulls_last=True), "name"]
        constraints = [models.UniqueConstraint(fields=["task_list", "name"], name="unique_release_name")]

    def __str__(self):
        return self.name


class ProjectComponent(models.Model):
    """A part of a project ("Frontend", "API", LUNORA-100) that tickets are sorted into; a new ticket
    with a component and no assignee goes to its default assignee (TaskForm.clean)."""

    project = models.ForeignKey(TaskList, on_delete=models.CASCADE, related_name="components")
    name = models.CharField(max_length=60)
    default_assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, blank=True, null=True, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(fields=["project", "name"], name="unique_component_name_per_project")
        ]

    def __str__(self):
        return self.name


class Sprint(models.Model):
    """A Jira-like sprint over the user's tickets: name, goal, timeframe or infinite, and lifecycle state."""

    STATE_PLANNED = "planned"
    STATE_ACTIVE = "active"
    STATE_COMPLETED = "completed"
    STATE_CHOICES = [
        (STATE_PLANNED, "Geplant"),
        (STATE_ACTIVE, "Aktiv"),
        (STATE_COMPLETED, "Abgeschlossen"),
    ]

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="sprints")
    name = models.CharField(max_length=80)
    goal = models.TextField(max_length=500, blank=True, default="")
    state = models.CharField(max_length=12, choices=STATE_CHOICES, default=STATE_PLANNED)
    is_infinite = models.BooleanField(default=False)
    start_date = models.DateField(blank=True, null=True)
    end_date = models.DateField(blank=True, null=True)
    started_at = models.DateTimeField(blank=True, null=True)
    completed_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["owner", "name"], name="unique_sprint_name_per_owner"),
        ]

    @property
    def next_name(self):
        """Suggest the next sprint name by incrementing a trailing number (e.g. 'Sprint 1' -> 'Sprint 2')."""
        match = re.search(r"(\d+)\s*$", self.name or "")
        if match:
            prefix = self.name[: match.start(1)]
            suffix = self.name[match.end(1) :]
            return f"{prefix}{int(match.group(1)) + 1}{suffix}"[:80]
        return f"{self.name} 2"[:80]

    def __str__(self):
        return self.name


class TaskLabel(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="task_labels")
    name = models.CharField(max_length=40)
    color = models.CharField(max_length=12, choices=TASK_COLOR_CHOICES, default="blue")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(fields=["owner", "name"], name="unique_task_label_name_per_owner"),
        ]

    def __str__(self):
        return self.name


class Task(models.Model):
    # Story point estimates (LUNORA-95): any whole number up to STORY_POINT_MAX (LUNORA-117).
    STORY_POINT_MAX = 100
    PRIORITY_NONE = "none"
    PRIORITY_LOW = "low"
    PRIORITY_MEDIUM = "medium"
    PRIORITY_HIGH = "high"
    PRIORITY_CHOICES = [
        (PRIORITY_NONE, "Keine"),
        (PRIORITY_LOW, "Niedrig"),
        (PRIORITY_MEDIUM, "Mittel"),
        (PRIORITY_HIGH, "Hoch"),
    ]

    RECURRENCE_NONE = "none"
    RECURRENCE_CHOICES = [
        (RECURRENCE_NONE, "Keine"),
        ("DAILY", "Täglich"),
        ("WEEKLY", "Wöchentlich"),
        ("MONTHLY", "Monatlich"),
        ("YEARLY", "Jährlich"),
    ]
    RECURRENCE_MAX_INTERVAL = 99

    KIND_EPIC = "epic"
    KIND_STORY = "story"
    KIND_TASK = "task"
    KIND_BUG = "bug"
    KIND_CHOICES = [
        (KIND_EPIC, "Epic"),
        (KIND_STORY, "Story"),
        (KIND_TASK, "Aufgabe"),
        (KIND_BUG, "Bug"),
    ]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="tasks")
    task_list = models.ForeignKey(
        TaskList, on_delete=models.SET_NULL, blank=True, null=True, related_name="tasks"
    )
    parent = models.ForeignKey(
        "self", on_delete=models.CASCADE, blank=True, null=True, related_name="subtasks"
    )
    # Another user responsible for a top-level task: sees it (and its subtasks), may tick it off
    # and gets its due reminders; everything else stays with the owner.
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="assigned_tasks",
    )
    title = models.CharField(max_length=180)
    description = models.TextField(max_length=5000, blank=True, default="")
    # Ticket number inside task_list (the project); set by save(), None for tasks in the inbox.
    number = models.PositiveIntegerField(blank=True, null=True, editable=False)
    kind = models.CharField(max_length=10, choices=KIND_CHOICES, default=KIND_TASK)
    # The epic a story, task or bug belongs to: an epic of the same project (TaskForm.clean).
    epic = models.ForeignKey(
        "self", on_delete=models.SET_NULL, blank=True, null=True, related_name="epic_items"
    )
    # The project release the ticket is planned for (same project; set_ticket_release checks).
    release = models.ForeignKey(
        Release, on_delete=models.SET_NULL, blank=True, null=True, related_name="tickets"
    )
    # The project component (LUNORA-100); same project, checked by TaskForm.clean.
    component = models.ForeignKey(
        ProjectComponent, on_delete=models.SET_NULL, blank=True, null=True, related_name="tickets"
    )
    # The sprint the ticket belongs to; None means the ticket sits in the backlog.
    sprint = models.ForeignKey(
        Sprint, on_delete=models.SET_NULL, blank=True, null=True, related_name="tickets"
    )
    # Set when a finished ticket is archived: hides it from the board and moves it to the archive view.
    archived_at = models.DateTimeField(blank=True, null=True)
    due_at = models.DateTimeField(blank=True, null=True)
    # Where the ticket's bar starts on the project timeline (Jira's start date); optional.
    start_date = models.DateField(blank=True, null=True)
    priority = models.CharField(max_length=10, choices=PRIORITY_CHOICES, default=PRIORITY_NONE, blank=True)
    # The ticket's estimate in story points (LUNORA-95); None means not estimated.
    story_points = models.PositiveSmallIntegerField(
        blank=True, null=True, validators=[MaxValueValidator(STORY_POINT_MAX)]
    )
    recurrence_rule = models.CharField(
        max_length=10, choices=RECURRENCE_CHOICES, default=RECURRENCE_NONE, blank=True
    )
    # Every n-th day/week/month/year of recurrence_rule.
    recurrence_interval = models.PositiveSmallIntegerField(default=1)
    # WEEKLY only: comma-separated date.weekday() numbers ("0,3" = Monday and Thursday); empty
    # means the weekday of the due date.
    recurrence_weekdays = models.CharField(max_length=13, blank=True, default="")
    # Optional end of the series: no occurrence after this date (owner's local time), or after
    # this many, the current one included; each new occurrence carries one less.
    recurrence_until = models.DateField(blank=True, null=True)
    recurrence_count = models.PositiveSmallIntegerField(blank=True, null=True)
    labels = models.ManyToManyField(TaskLabel, blank=True, related_name="tasks")
    # A note the owner linked to this task (or the note whose checklist it came from).
    note = models.ForeignKey(
        "Note", on_delete=models.SET_NULL, blank=True, null=True, related_name="linked_tasks"
    )
    position = models.PositiveIntegerField(default=0)
    is_done = models.BooleanField(default=False)
    # One of STATUS_CHOICES. is_done and is_in_progress follow it (save keeps them in step), so code
    # that only knows open/in progress/done keeps working.
    stage = models.CharField(max_length=12, default="open")
    # Why a done ticket is done (LUNORA-99): "" means plainly done; cleared when it reopens.
    resolution = models.CharField(max_length=20, blank=True, default="")
    # True in every stage between open and done ("In Arbeit", "In Review", "In Test").
    is_in_progress = models.BooleanField(default=False)
    # When the task was last ticked off; None while it isn't done. Set by _apply_task_status.
    completed_at = models.DateTimeField(blank=True, null=True)
    email_notified_at = models.DateTimeField(blank=True, null=True)
    desktop_notified_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    STATUS_OPEN = "open"
    STATUS_IN_PROGRESS = "in_progress"
    STATUS_IN_REVIEW = "in_review"
    STATUS_IN_TEST = "in_test"
    STATUS_DONE = "done"
    STATUS_CHOICES = [
        (STATUS_OPEN, "Offen"),
        (STATUS_IN_PROGRESS, "In Arbeit"),
        (STATUS_IN_REVIEW, "In Review"),
        (STATUS_IN_TEST, "In Test"),
        (STATUS_DONE, "Erledigt"),
    ]
    WORKING_STAGES = {STATUS_IN_PROGRESS, STATUS_IN_REVIEW, STATUS_IN_TEST}
    RESOLUTION_DONE = "done"
    RESOLUTION_DUPLICATE = "duplicate"
    RESOLUTION_WONT_DO = "wont_do"
    RESOLUTION_CANNOT_REPRODUCE = "cannot_reproduce"
    RESOLUTION_CHOICES = [
        (RESOLUTION_DONE, "Erledigt"),
        (RESOLUTION_DUPLICATE, "Duplikat"),
        (RESOLUTION_WONT_DO, "Wird nicht gemacht"),
        (RESOLUTION_CANNOT_REPRODUCE, "Nicht reproduzierbar"),
    ]
    # Done without being done: left out of velocity and the release notes' groups.
    UNDONE_RESOLUTIONS = {RESOLUTION_DUPLICATE, RESOLUTION_WONT_DO, RESOLUTION_CANNOT_REPRODUCE}

    class Meta:
        ordering = ["is_done", "-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["task_list", "number"],
                condition=models.Q(number__isnull=False),
                name="unique_ticket_number_per_project",
            ),
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # The project the row was loaded with, to notice a move (deferred: unknown, so no renumbering).
        self._loaded_task_list_id = self.__dict__.get("task_list_id", ...) if self.pk else None

    def __str__(self):
        return self.title

    @property
    def status(self):
        return self.stage

    @property
    def key(self):
        """``LUNORA-12``, or "" for a task outside a project."""
        if self.number is None or self.task_list_id is None:
            return ""
        return f"{self.task_list.key}-{self.number}"

    @property
    def is_archived(self):
        return self.archived_at is not None

    @property
    def resolution_label(self):
        """The resolution as shown ("Duplikat"); a done ticket without one is plainly "Erledigt"."""
        if not self.is_done:
            return ""
        return dict(self.RESOLUTION_CHOICES).get(self.resolution or self.RESOLUTION_DONE, "Erledigt")

    @property
    def is_undone_resolution(self):
        return self.is_done and self.resolution in self.UNDONE_RESOLUTIONS

    @property
    def display_kind(self):
        return "subtask" if self.parent_id else self.kind

    @property
    def kind_label(self):
        return "Unteraufgabe" if self.parent_id else dict(self.KIND_CHOICES).get(self.kind, "Aufgabe")

    def _sync_stage(self):
        # Writers that only set is_done/is_in_progress (imports, old code) still get a fitting stage.
        if self.is_done:
            self.stage = self.STATUS_DONE
        elif self.stage == self.STATUS_DONE or self.stage not in dict(self.STATUS_CHOICES):
            self.stage = self.STATUS_IN_PROGRESS if self.is_in_progress else self.STATUS_OPEN
        elif self.is_in_progress and self.stage == self.STATUS_OPEN:
            self.stage = self.STATUS_IN_PROGRESS
        self.is_in_progress = self.stage in self.WORKING_STAGES

    def save(self, *args, **kwargs):
        """Every save keeps the stage flags in step and numbers the ticket in its project: a new task
        in a project, or one moved into another project, gets that project's next number (a move
        changes the key, like in Jira); a task taken out of every project loses its number.
        Subtasks always live in their parent's project."""
        self._sync_stage()
        changed = {"stage", "is_in_progress", "is_done"}
        moved = self._loaded_task_list_id is not ... and self.task_list_id != self._loaded_task_list_id
        if self.parent_id and (self.pk is None or moved):
            self.task_list_id = (
                Task.objects.filter(pk=self.parent_id).values_list("task_list_id", flat=True).first()
            )
            moved = self.task_list_id != self._loaded_task_list_id
        with transaction.atomic():
            if self.task_list_id is None:
                if self.number is not None:
                    self.number = None
                    changed.add("number")
                if self.sprint_id is not None:
                    self.sprint_id = None
                    changed.add("sprint")
                if self.archived_at is not None:
                    self.archived_at = None
                    changed.add("archived_at")
            elif moved or self.number is None:
                project = TaskList.objects.select_for_update().only("next_number").get(pk=self.task_list_id)
                self.number = project.next_number
                TaskList.objects.filter(pk=project.pk).update(next_number=models.F("next_number") + 1)
                changed.add("number")
            if kwargs.get("update_fields") is not None:
                kwargs["update_fields"] = {*kwargs["update_fields"], *changed}
            super().save(*args, **kwargs)
            if moved and self.parent_id is None:
                for subtask in self.subtasks.exclude(task_list_id=self.task_list_id):
                    subtask.task_list_id = self.task_list_id
                    subtask.save(update_fields=["task_list"])
        self._loaded_task_list_id = self.task_list_id


class TaskShare(models.Model):
    """A top-level task shared with another user: they see it with its subtasks, may change its
    status and take part in its comments; editing and deleting stay with the owner."""

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="shares")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="task_shares")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["task", "user"], name="unique_task_share_per_user"),
        ]

    def __str__(self):
        return f"{self.task} → {self.user}"


class TaskComment(models.Model):
    """A note between a task's owner and its assignee; only assigned top-level tasks have them."""

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="comments")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="task_comments"
    )
    body = models.TextField(max_length=2000)
    # Written by the author's AI assistant (ticket_comment tool).
    via_assistant = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    edited_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return self.body[:80]


class TaskCommentReaction(models.Model):
    """Emoji reaction on a ticket comment (LUNORA-118)."""

    EMOJI_CHOICES = [
        ("👍", "👍"),
        ("❤️", "❤️"),
        ("🎉", "🎉"),
        ("👀", "👀"),
        ("🚀", "🚀"),
        ("😄", "😄"),
    ]

    comment = models.ForeignKey(TaskComment, on_delete=models.CASCADE, related_name="reactions")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="task_comment_reactions"
    )
    emoji = models.CharField(max_length=8, choices=EMOJI_CHOICES)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["comment", "user", "emoji"],
                name="unique_task_comment_reaction",
            ),
        ]

    def __str__(self):
        return f"{self.emoji} von {self.user}"


class TicketEvent(models.Model):
    """One line of a ticket's history ("Verlauf"): who changed which field from what to what.

    Values are stored as the text shown at the time ("In Arbeit", "Hoch"), so the history stays
    readable after an epic or person is gone. ``field`` "created" marks the ticket's creation.
    """

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="events")
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, blank=True, null=True, related_name="+"
    )
    # Changed through an AI assistant (MCP) on the actor's behalf.
    via_assistant = models.BooleanField(default=False)
    # Changed by a GitHub webhook (LUNORA-102): a merged pull request or a push moved the status.
    via_github = models.BooleanField(default=False)
    field = models.CharField(max_length=20)
    old_value = models.CharField(max_length=200, blank=True, default="")
    new_value = models.CharField(max_length=200, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.field}: {self.old_value} → {self.new_value}"


class TicketLink(models.Model):
    """A link between two tickets, read from ``from_task``: it blocks, duplicates, causes or is a clone
    of ``to_task``, or the two are related (LUNORA-166). Labels for both sides: LINK_KINDS in
    app/services/tickets.py."""

    KIND_BLOCKS = "blocks"
    KIND_RELATES = "relates"
    KIND_DUPLICATES = "duplicates"
    KIND_CAUSES = "causes"
    KIND_CLONES = "clones"
    KIND_CHOICES = [
        (KIND_BLOCKS, "blockiert"),
        (KIND_RELATES, "hängt zusammen mit"),
        (KIND_DUPLICATES, "ist Duplikat von"),
        (KIND_CAUSES, "verursacht"),
        (KIND_CLONES, "ist Klon von"),
    ]

    from_task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="links_out")
    to_task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="links_in")
    kind = models.CharField(max_length=10, choices=KIND_CHOICES, default=KIND_BLOCKS)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["from_task", "to_task"], name="unique_ticket_link"),
            models.CheckConstraint(
                condition=~models.Q(from_task=models.F("to_task")), name="ticket_link_not_self"
            ),
        ]

    def __str__(self):
        return f"{self.from_task_id} {self.kind} {self.to_task_id}"


def ticket_upload_to(instance, filename):
    return f"tickets/{instance.task_id}/{instance.file_id}{Path(filename).suffix.lower()}"


class TicketAttachment(models.Model):
    """A screenshot, log or document attached to a ticket (LUNORA-59). Stored privately and served
    only to people who see the ticket (`ticket_attachment`); see app/services/ticket_files.py."""

    KIND_IMAGE = "image"
    KIND_FILE = "file"
    KIND_CHOICES = [(KIND_IMAGE, "Bild"), (KIND_FILE, "Datei")]

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="attachments")
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="ticket_attachments",
    )
    file_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    file = models.FileField(storage=private_note_storage, upload_to=ticket_upload_to, max_length=500)
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    original_name = models.CharField(max_length=255)
    content_type = models.CharField(max_length=160)
    size = models.PositiveBigIntegerField()
    # Shown under this comment (LUNORA-174); without the comment it stays a plain attachment.
    comment = models.ForeignKey(
        TaskComment, on_delete=models.SET_NULL, blank=True, null=True, related_name="images"
    )
    # Attached by the uploader's AI assistant (ticket_attachment_add).
    via_assistant = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return self.original_name


class ProjectRepository(models.Model):
    """The GitHub repository linked to a project (LUNORA-102). GitHub posts its webhooks to
    ``/integrations/github/<webhook_id>/``, signed with ``webhook_secret`` (a credential: shown only
    to the project owner, never logged or exported); see app/services/github_integration.py."""

    project = models.OneToOneField(TaskList, on_delete=models.CASCADE, related_name="repository")
    full_name = models.CharField(max_length=140)
    webhook_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    webhook_secret = models.CharField(max_length=64)
    # Move the tickets a merge names: into ``test_branch`` -> In Test, into ``release_branch`` -> Erledigt
    # and into the day's release.
    auto_status = models.BooleanField(default=False)
    test_branch = models.CharField(max_length=100, blank=True, default="develop")
    release_branch = models.CharField(max_length=100, blank=True, default="main")
    last_delivery_at = models.DateTimeField(blank=True, null=True)
    last_event = models.CharField(max_length=40, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.full_name


class TicketDevItem(models.Model):
    """A commit, branch or pull request on GitHub that names a ticket's key (LUNORA-102)."""

    KIND_COMMIT = "commit"
    KIND_BRANCH = "branch"
    KIND_PULL = "pull"
    KIND_CHOICES = [(KIND_COMMIT, "Commit"), (KIND_BRANCH, "Branch"), (KIND_PULL, "Pull Request")]
    STATE_OPEN = "open"
    STATE_DRAFT = "draft"
    STATE_MERGED = "merged"
    STATE_CLOSED = "closed"
    STATE_DELETED = "deleted"
    STATE_CHOICES = [
        (STATE_OPEN, "Offen"),
        (STATE_DRAFT, "Entwurf"),
        (STATE_MERGED, "Gemerged"),
        (STATE_CLOSED, "Geschlossen"),
        (STATE_DELETED, "Gelöscht"),
    ]

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="dev_items")
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    # The commit's SHA, the branch name or the pull request's number.
    ref = models.CharField(max_length=200)
    title = models.CharField(max_length=300, blank=True, default="")
    url = models.URLField(max_length=500)
    state = models.CharField(max_length=10, choices=STATE_CHOICES, blank=True, default="")
    branch = models.CharField(max_length=200, blank=True, default="")
    base_branch = models.CharField(max_length=200, blank=True, default="")
    author = models.CharField(max_length=100, blank=True, default="")
    occurred_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    # Pull requests only (LUNORA-152): linked by hand, so the key need not be in it, and unlinked by
    # hand, kept as a hidden row so the next webhook doesn't bring the link back.
    manual = models.BooleanField(default=False)
    dismissed = models.BooleanField(default=False)

    class Meta:
        ordering = ["-occurred_at", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["task", "kind", "ref"], name="unique_ticket_dev_item"),
        ]

    def __str__(self):
        return f"{self.kind} {self.ref}"


class TicketStar(models.Model):
    """A user's starred project or ticket shown in the ticket sidebar flyout (LUNORA-72)."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="ticket_stars")
    project = models.ForeignKey(
        TaskList, on_delete=models.CASCADE, blank=True, null=True, related_name="stars"
    )
    task = models.ForeignKey(Task, on_delete=models.CASCADE, blank=True, null=True, related_name="stars")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "project"],
                condition=models.Q(project__isnull=False),
                name="unique_ticket_star_project",
            ),
            models.UniqueConstraint(
                fields=["user", "task"],
                condition=models.Q(task__isnull=False),
                name="unique_ticket_star_task",
            ),
            models.CheckConstraint(
                condition=(
                    (models.Q(project__isnull=False) & models.Q(task__isnull=True))
                    | (models.Q(project__isnull=True) & models.Q(task__isnull=False))
                ),
                name="ticket_star_exactly_one_target",
            ),
        ]

    def __str__(self):
        return self.project.name if self.project_id else (self.task.key or self.task.title)


class TicketWatcher(models.Model):
    """Someone following a ticket (LUNORA-97). The owner and the assignee follow without a row;
    a row with ``is_watching=False`` is an unsubscribe that automatic watching never undoes."""

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="watchers")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="ticket_watches"
    )
    is_watching = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [models.UniqueConstraint(fields=["task", "user"], name="unique_ticket_watcher")]

    def __str__(self):
        return f"{self.user} → {self.task}"


class SavedTicketFilter(models.Model):
    """A user's named filter combination for the ticket board, backlog and timeline (LUNORA-98)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="saved_ticket_filters"
    )
    name = models.CharField(max_length=80)
    params = models.JSONField(default=dict, blank=True)
    is_default = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_default", "name", "id"]
        constraints = [
            models.UniqueConstraint(fields=["user", "name"], name="unique_saved_ticket_filter_name"),
        ]

    def __str__(self):
        return self.name


class TaskTimeEntry(models.Model):
    """Time a user spent on a task: a running timer (``ended_at`` null, one per user) or a span."""

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="time_entries")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="task_time_entries"
    )
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-started_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["user"], condition=models.Q(ended_at__isnull=True), name="unique_running_time_entry"
            ),
        ]
        indexes = [models.Index(fields=["user", "started_at"], name="app_tasktime_user_started")]

    @property
    def is_running(self):
        return self.ended_at is None

    def duration_seconds(self, now=None):
        end = self.ended_at or now or timezone.now()
        return max(0, int((end - self.started_at).total_seconds()))

    def __str__(self):
        return f"{self.task} · {self.user}"


class TaskTemplate(models.Model):
    """A reusable task with its checklist of subtasks, saved from an existing task."""

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="task_templates"
    )
    title = models.CharField(max_length=180)
    priority = models.CharField(max_length=10, choices=Task.PRIORITY_CHOICES, default=Task.PRIORITY_NONE)
    task_list = models.ForeignKey(
        TaskList, on_delete=models.SET_NULL, blank=True, null=True, related_name="templates"
    )
    labels = models.ManyToManyField(TaskLabel, blank=True, related_name="templates")
    # Subtask titles in creation order; using the template creates them in the same order.
    subtask_titles = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["title", "id"]

    def __str__(self):
        return self.title


class UmlDiagram(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="uml_diagrams")
    title = models.CharField(max_length=120)
    # Validated by app.services.uml_content before every save; never store client JSON directly.
    document = models.JSONField(default=empty_uml_document)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-id"]

    def __str__(self):
        return self.title


class Whiteboard(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="whiteboards")
    title = models.CharField(max_length=120)
    # Validated by app.services.whiteboard_content before every save; never store client JSON directly.
    document = models.JSONField(default=empty_whiteboard_document)
    # The board's text elements, derived from `document` in save() for the global search.
    plain_text = models.TextField(blank=True, default="")
    # Bumped by every save and by every live-editing change (WhiteboardOp); a plain save with a stale
    # base revision is refused with 409.
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-id"]

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        update_fields = kwargs.get("update_fields")
        if update_fields is None or "document" in update_fields:
            self.plain_text = whiteboard_plain_text(self.document)
            if update_fields is not None:
                kwargs["update_fields"] = {*update_fields, "plain_text"}
        super().save(*args, **kwargs)


class WhiteboardOp(models.Model):
    """One change of the live-editing log; ``version`` is the board revision it produced."""

    board = models.ForeignKey(Whiteboard, on_delete=models.CASCADE, related_name="ops")
    version = models.PositiveIntegerField()
    # "<user id>-<tab id>", set by the server; ``seq`` counts that tab's changes so a resent
    # push isn't applied twice.
    client_id = models.CharField(max_length=60)
    seq = models.PositiveIntegerField()
    data = models.JSONField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["board", "version"], name="unique_whiteboard_op_version")
        ]
        indexes = [models.Index(fields=["board", "client_id", "seq"], name="whiteboardop_client_seq_idx")]


class WhiteboardComment(models.Model):
    """A comment pinned to a spot on a whiteboard (x, y in board coordinates). Replies point at
    the thread's first comment through ``parent``; only that first one carries the position and
    whether the thread is done."""

    board = models.ForeignKey(Whiteboard, on_delete=models.CASCADE, related_name="comments")
    parent = models.ForeignKey(
        "self", on_delete=models.CASCADE, null=True, blank=True, related_name="replies"
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="whiteboard_comments"
    )
    body = models.TextField(max_length=2000)
    x = models.FloatField(default=0)
    y = models.FloatField(default=0)
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"{self.board}: {self.body[:40]}"


class WhiteboardShare(models.Model):
    """Someone the owner shares a whiteboard with; members draw and rename like the owner."""

    board = models.ForeignKey(Whiteboard, on_delete=models.CASCADE, related_name="shares")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="shared_whiteboards"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [models.UniqueConstraint(fields=["board", "user"], name="unique_whiteboard_share")]

    def __str__(self):
        return f"{self.board} -> {self.user}"


def whiteboard_upload_to(instance, filename):
    return f"whiteboards/{instance.board_id}/{instance.file_id}{Path(filename).suffix.lower()}"


class WhiteboardImage(models.Model):
    """A picture on a whiteboard, stored privately and served only to the board's members
    (whiteboard_image). Elements of type "image" point at it by `file_id`."""

    board = models.ForeignKey(Whiteboard, on_delete=models.CASCADE, related_name="images")
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="whiteboard_images",
    )
    file_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    file = models.FileField(storage=private_note_storage, upload_to=whiteboard_upload_to, max_length=500)
    content_type = models.CharField(max_length=40)
    size = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)


class RetroBoard(models.Model):
    """A retrospective (app/services/retro.py). Lunora users and guests join through the invite link
    as ``RetroParticipant`` rows; only the owner moves the phases and changes the settings.
    ``updated_at`` is bumped by every change, so open boards poll it."""

    PHASE_COLLECT = "collect"
    PHASE_GROUP = "group"
    PHASE_VOTE = "vote"
    PHASE_DISCUSS = "discuss"
    PHASE_DONE = "done"
    PHASE_CHOICES = [
        (PHASE_COLLECT, "Sammeln"),
        (PHASE_GROUP, "Gruppieren"),
        (PHASE_VOTE, "Abstimmen"),
        (PHASE_DISCUSS, "Besprechen"),
        (PHASE_DONE, "Abschluss"),
    ]

    MODE_COLUMNS = "columns"
    MODE_CANVAS = "canvas"
    MODE_CHOICES = [
        (MODE_COLUMNS, "Spalten"),
        (MODE_CANVAS, "Freie Fläche"),
    ]
    CANVAS_SAILBOAT = "sailboat"
    CANVAS_BALLOON = "balloon"
    CANVAS_STARFISH = "starfish"
    CANVAS_MAD_SAD_GLAD = "mad_sad_glad"
    CANVAS_BLANK = "blank"
    CANVAS_TEMPLATE_CHOICES = [
        (CANVAS_SAILBOAT, "Segelboot"),
        (CANVAS_BALLOON, "Heißluftballon"),
        (CANVAS_STARFISH, "Seestern"),
        (CANVAS_MAD_SAD_GLAD, "Wütend / Traurig / Froh"),
        (CANVAS_BLANK, "Freie Fläche (leer)"),
    ]

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="retro_boards")
    title = models.CharField(max_length=120)
    icebreaker = models.CharField(max_length=240, blank=True, default="")
    mode = models.CharField(max_length=10, choices=MODE_CHOICES, default=MODE_COLUMNS)
    canvas_template = models.CharField(max_length=20, choices=CANVAS_TEMPLATE_CHOICES, blank=True, default="")
    phase = models.CharField(max_length=10, choices=PHASE_CHOICES, default=PHASE_COLLECT)
    # Cards one participant may write across all columns; 0 means no limit.
    max_cards = models.PositiveSmallIntegerField(default=5)
    votes_per_person = models.PositiveSmallIntegerField(default=5)
    votes_per_card = models.PositiveSmallIntegerField(default=3)
    timer_minutes = models.PositiveSmallIntegerField(default=5)
    timer_ends_at = models.DateTimeField(blank=True, null=True)
    anonymous = models.BooleanField(default=True)
    # While collecting, other people's cards show as covered placeholders.
    hide_cards = models.BooleanField(default=True)
    # Until the discussion, only one's own votes are shown.
    hide_votes = models.BooleanField(default=True)
    # The card the owner shows everyone as a popup while discussing.
    presented_card = models.ForeignKey(
        "RetroCard", on_delete=models.SET_NULL, blank=True, null=True, related_name="+"
    )
    # The owner's earlier retro whose actions are reviewed while collecting.
    previous = models.ForeignKey("self", on_delete=models.SET_NULL, blank=True, null=True, related_name="+")
    # Credential of the invite link; never logged, renewed by the owner.
    join_token = models.CharField(max_length=64, unique=True)
    join_enabled = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-id"]

    def __str__(self):
        return self.title


class RetroParticipant(models.Model):
    """A Lunora user (``user``) or a guest known only by ``guest_name`` and their browser session."""

    board = models.ForeignKey(RetroBoard, on_delete=models.CASCADE, related_name="participants")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        blank=True,
        null=True,
        related_name="retro_participations",
    )
    guest_name = models.CharField(max_length=48, blank=True)
    icebreaker_answer = models.CharField(max_length=240, blank=True, default="")
    # "Return on time invested", 1–5, given at the end; shown only as totals, never by name.
    rating = models.PositiveSmallIntegerField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(rating__isnull=True) | models.Q(rating__gte=1, rating__lte=5),
                name="retro_participant_rating_range",
            ),
            models.UniqueConstraint(
                fields=["board", "user"],
                condition=models.Q(user__isnull=False),
                name="unique_retro_participant_user",
            ),
        ]

    def __str__(self):
        return self.guest_name or str(self.user)


class RetroColumn(models.Model):
    TONE_CHOICES = [
        ("green", "Grün"),
        ("red", "Rot"),
        ("sand", "Sand"),
        ("blue", "Blau"),
        ("violet", "Violett"),
    ]

    board = models.ForeignKey(RetroBoard, on_delete=models.CASCADE, related_name="columns")
    title = models.CharField(max_length=60)
    tone = models.CharField(max_length=10, choices=TONE_CHOICES, default="sand")
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "id"]

    def __str__(self):
        return self.title


class RetroCard(models.Model):
    board = models.ForeignKey(RetroBoard, on_delete=models.CASCADE, related_name="cards")
    column = models.ForeignKey(RetroColumn, on_delete=models.CASCADE, related_name="cards")
    author = models.ForeignKey(
        RetroParticipant, on_delete=models.SET_NULL, blank=True, null=True, related_name="cards"
    )
    text = models.CharField(max_length=500)
    # Set when the card is stacked under another one; groups are one level deep.
    group = models.ForeignKey(
        "self", on_delete=models.SET_NULL, blank=True, null=True, related_name="grouped_cards"
    )
    # Ticked off while discussing; only meaningful on a group's top card.
    discussed = models.BooleanField(default=False)
    # Free-canvas coordinates (logical 1600×1000 space) and sticky note color (LUNORA-105).
    pos_x = models.PositiveSmallIntegerField(blank=True, null=True)
    pos_y = models.PositiveSmallIntegerField(blank=True, null=True)
    tone = models.CharField(max_length=10, choices=RetroColumn.TONE_CHOICES, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return self.text[:40]


class RetroVote(models.Model):
    """One dot; a participant may put several on the same card up to ``votes_per_card``."""

    card = models.ForeignKey(RetroCard, on_delete=models.CASCADE, related_name="votes")
    participant = models.ForeignKey(RetroParticipant, on_delete=models.CASCADE, related_name="votes")


class RetroCardReaction(models.Model):
    """Quick emoji reaction on a retro card, toggled per participant and emoji (LUNORA-119)."""

    EMOJI_CHOICES = [
        ("👍", "👍"),
        ("❤️", "❤️"),
        ("🔥", "🔥"),
        ("🎉", "🎉"),
        ("👀", "👀"),
    ]

    card = models.ForeignKey(RetroCard, on_delete=models.CASCADE, related_name="reactions")
    participant = models.ForeignKey(RetroParticipant, on_delete=models.CASCADE, related_name="card_reactions")
    emoji = models.CharField(max_length=8, choices=EMOJI_CHOICES)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["card", "participant", "emoji"],
                name="unique_retro_card_reaction",
            ),
        ]

    def __str__(self):
        return f"{self.emoji} auf {self.card_id}"


class RetroAction(models.Model):
    board = models.ForeignKey(RetroBoard, on_delete=models.CASCADE, related_name="actions")
    title = models.CharField(max_length=300)
    description = models.TextField(max_length=2000, blank=True, default="")
    assignee = models.ForeignKey(
        RetroParticipant, on_delete=models.SET_NULL, blank=True, null=True, related_name="actions"
    )
    # The task a Lunora user made from it ("Als Aufgabe übernehmen"); its state then wins over ``done``.
    task = models.ForeignKey("Task", on_delete=models.SET_NULL, blank=True, null=True, related_name="+")
    done = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return self.title[:40]


VOCABULARY_LANGUAGE_CHOICES = [
    ("de", "Deutsch"),
    ("en", "Englisch"),
    ("fr", "Französisch"),
    ("es", "Spanisch"),
    ("it", "Italienisch"),
    ("la", "Latein"),
    ("nl", "Niederländisch"),
    ("pl", "Polnisch"),
    ("ru", "Russisch"),
    ("tr", "Türkisch"),
    ("", "Andere"),
]


class VocabularyList(models.Model):
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="vocabulary_lists"
    )
    title = models.CharField(max_length=120)
    source_language = models.CharField(
        max_length=8, choices=VOCABULARY_LANGUAGE_CHOICES, default="en", blank=True
    )
    target_language = models.CharField(
        max_length=8, choices=VOCABULARY_LANGUAGE_CHOICES, default="de", blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-id"]

    def __str__(self):
        return self.title


class VocabularyCard(models.Model):
    # Leitner box 1 (new/wrong) … 5 (learned); see app/services/vocabulary.py for the intervals.
    vocabulary_list = models.ForeignKey(VocabularyList, on_delete=models.CASCADE, related_name="cards")
    term = models.CharField(max_length=200)
    translation = models.CharField(max_length=200)
    note = models.CharField(max_length=300, blank=True)
    box = models.PositiveSmallIntegerField(default=1)
    due_at = models.DateTimeField(blank=True, null=True)
    correct_count = models.PositiveIntegerField(default=0)
    wrong_count = models.PositiveIntegerField(default=0)
    last_reviewed_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"{self.term} – {self.translation}"


class VocabularyListShare(models.Model):
    # Read-only: recipients copy a shared list to practice it, because Leitner progress lives on the cards.
    vocabulary_list = models.ForeignKey(VocabularyList, on_delete=models.CASCADE, related_name="shares")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="shared_vocabulary_lists"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["vocabulary_list", "user"], name="unique_vocabulary_share"),
        ]

    def __str__(self):
        return f"{self.user} – {self.vocabulary_list}"


class Habit(models.Model):
    CADENCE_DAILY = "daily"
    CADENCE_WEEKLY = "weekly"
    CADENCE_CHOICES = [
        (CADENCE_DAILY, "Täglich"),
        (CADENCE_WEEKLY, "Wöchentlich"),
    ]
    # The shared .tone-* palette from base.css.
    COLOR_CHOICES = [
        ("sand", "Sand"),
        ("blue", "Blau"),
        ("green", "Grün"),
        ("violet", "Violett"),
        ("red", "Rosé"),
    ]

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="habits")
    title = models.CharField(max_length=120)
    cadence = models.CharField(max_length=10, choices=CADENCE_CHOICES, default=CADENCE_DAILY)
    color = models.CharField(max_length=10, choices=COLOR_CHOICES, default="green")
    # Owner's local time; still open then (daily: today, weekly: on Sunday) means one inbox reminder.
    reminder_time = models.TimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return self.title


class HabitCheck(models.Model):
    # One row per day the habit was done; weekly habits count any check in the ISO week.
    habit = models.ForeignKey(Habit, on_delete=models.CASCADE, related_name="checks")
    date = models.DateField()

    class Meta:
        ordering = ["-date"]
        constraints = [
            models.UniqueConstraint(fields=["habit", "date"], name="unique_habit_check_per_day"),
        ]

    def __str__(self):
        return f"{self.habit} – {self.date}"


class Bookmark(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="bookmarks")
    title = models.CharField(max_length=80)
    # Only http(s) URLs, enforced by BookmarkForm; templates render it as a plain link.
    url = models.URLField(max_length=500)
    # The page's own description, read once when the bookmark is added (or refreshed on request).
    description = models.CharField(max_length=300, blank=True)
    # Lower-case tags separated by single spaces, normalized by app.services.bookmarks.normalize_tags.
    tags = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    # The automations' link check (app.services.bookmarks.check_due_links): when the page was last
    # requested, and since when it hasn't answered (null while it does).
    checked_at = models.DateTimeField(null=True, blank=True)
    unreachable_since = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return self.title

    @property
    def tag_list(self):
        return self.tags.split()


class SavedSearch(models.Model):
    """A global search query kept as a chip on the search page."""

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="saved_searches"
    )
    query = models.CharField(max_length=200)
    # A SEARCH_AREAS key, or "" for all areas.
    area = models.CharField(max_length=20, blank=True)
    # With `notify` on, the automations compare the hits with `known_hits` (keys of the hits seen so
    # far, see app.services.saved_searches.check_saved_searches) and report new ones in the inbox.
    notify = models.BooleanField(default=False)
    known_hits = models.JSONField(default=list, blank=True)
    checked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["owner", "query", "area"], name="unique_saved_search"),
        ]

    def __str__(self):
        return self.query


class Countdown(models.Model):
    """A date the dashboard counts down to ("Noch 12 Tage bis …")."""

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="countdowns")
    title = models.CharField(max_length=80)
    date = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date", "id"]

    def __str__(self):
        return f"{self.title} ({self.date})"


class Recipe(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="recipes")
    title = models.CharField(max_length=120)
    servings = models.PositiveSmallIntegerField(blank=True, null=True)
    # One ingredient per line ("200 g Mehl"); a line ending in ":" heads a group. See app/services/recipes.py.
    ingredients = models.TextField(blank=True)
    instructions = models.TextField(blank=True)
    # The page an imported recipe came from (http/https only, checked by safe_fetch.normalize_url).
    source_url = models.URLField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["title", "id"]

    def __str__(self):
        return self.title


class MealPlanEntry(models.Model):
    """One recipe planned for one day of the owner's meal plan; a day may hold several."""

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="meal_plan_entries"
    )
    recipe = models.ForeignKey(Recipe, on_delete=models.CASCADE, related_name="plan_entries")
    date = models.DateField()
    # Portions to cook that day; null means the recipe's own number.
    servings = models.PositiveSmallIntegerField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date", "created_at", "id"]
        indexes = [models.Index(fields=["owner", "date"], name="app_mealplan_owner_date")]

    def __str__(self):
        return f"{self.date}: {self.recipe}"


class WishList(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="wish_lists")
    title = models.CharField(max_length=120)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["title", "id"]

    def __str__(self):
        return self.title


class WishListItem(models.Model):
    """A shop product on a wish list; the details are read from its page (app/services/wishlist.py)
    and can be corrected by hand when the shop doesn't answer."""

    PRIORITY_HIGH = "high"
    PRIORITY_NORMAL = "normal"
    PRIORITY_LOW = "low"
    PRIORITY_CHOICES = [
        (PRIORITY_HIGH, "Muss haben"),
        (PRIORITY_NORMAL, "Normal"),
        (PRIORITY_LOW, "Wäre schön"),
    ]

    wish_list = models.ForeignKey(WishList, on_delete=models.CASCADE, related_name="items")
    # The product page without tracking parameters; Amazon links are cut down to /dp/<ASIN>.
    url = models.URLField(max_length=500)
    # Amazon only; other shops' items are told apart by their address.
    asin = models.CharField(max_length=10, blank=True)
    title = models.CharField(max_length=300)
    price = models.DecimalField(max_digits=10, decimal_places=2, blank=True, null=True)
    currency = models.CharField(max_length=3, default="€")
    quantity = models.PositiveSmallIntegerField(default=1)
    # The shop's picture; browsers get it only through wish_item_image, never from the shop.
    image_url = models.URLField(max_length=500, blank=True)
    rating = models.DecimalField(max_digits=2, decimal_places=1, blank=True, null=True)
    review_count = models.PositiveIntegerField(blank=True, null=True)
    availability = models.CharField(max_length=120, blank=True)
    priority = models.CharField(max_length=6, choices=PRIORITY_CHOICES, default=PRIORITY_NORMAL)
    # Price alert: the owner is told when a price check finds the price at or below this.
    target_price = models.DecimalField(max_digits=10, decimal_places=2, blank=True, null=True)
    fetched_at = models.DateTimeField(blank=True, null=True)
    # Last automatic price check, failed or not, so a shop that keeps refusing isn't asked every pass.
    price_checked_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return self.title


class WishListItemPricePoint(models.Model):
    """One recorded price of an item, oldest first; the first point is the price when it was added."""

    item = models.ForeignKey(WishListItem, on_delete=models.CASCADE, related_name="price_points")
    price = models.DecimalField(max_digits=10, decimal_places=2)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["recorded_at", "id"]


class WishListShare(models.Model):
    """Read access to a wish list for another user, who may reserve its items as gifts."""

    wish_list = models.ForeignKey(WishList, on_delete=models.CASCADE, related_name="shares")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="shared_wish_lists"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [models.UniqueConstraint(fields=["wish_list", "user"], name="unique_wish_list_share")]


class WishListReservation(models.Model):
    """A list member's promise to give an item. Never shown to the list's owner, so the gift stays a
    surprise; the other members see that the item is taken."""

    item = models.OneToOneField(WishListItem, on_delete=models.CASCADE, related_name="reservation")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="wish_reservations"
    )
    created_at = models.DateTimeField(auto_now_add=True)


class Contract(models.Model):
    """A contract or subscription with its cost and notice period (app/services/contracts.py)."""

    INTERVAL_WEEKLY = "weekly"
    INTERVAL_MONTHLY = "monthly"
    INTERVAL_QUARTERLY = "quarterly"
    INTERVAL_HALF_YEARLY = "halfyearly"
    INTERVAL_YEARLY = "yearly"
    INTERVAL_CHOICES = [
        (INTERVAL_WEEKLY, "pro Woche"),
        (INTERVAL_MONTHLY, "pro Monat"),
        (INTERVAL_QUARTERLY, "pro Quartal"),
        (INTERVAL_HALF_YEARLY, "pro Halbjahr"),
        (INTERVAL_YEARLY, "pro Jahr"),
    ]
    CATEGORY_CHOICES = [
        ("streaming", "Streaming & Medien"),
        ("phone", "Handy & Internet"),
        ("insurance", "Versicherung"),
        ("energy", "Strom & Gas"),
        ("housing", "Wohnen"),
        ("mobility", "Mobilität"),
        ("fitness", "Sport & Freizeit"),
        ("software", "Software & Apps"),
        ("other", "Sonstiges"),
    ]

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="contracts")
    name = models.CharField(max_length=120)
    provider = models.CharField(max_length=120, blank=True)
    category = models.CharField(max_length=12, choices=CATEGORY_CHOICES, default="other")
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    interval = models.CharField(max_length=10, choices=INTERVAL_CHOICES, default=INTERVAL_MONTHLY)
    start_date = models.DateField()
    # Minimum term in months; null = no minimum term (cancellable any time with the notice period).
    term_months = models.PositiveSmallIntegerField(blank=True, null=True)
    # How long the contract extends itself after the (minimum) term, in months.
    renewal_months = models.PositiveSmallIntegerField(default=1)
    notice_days = models.PositiveSmallIntegerField(default=30)
    # Days before the cancellation deadline when the inbox reminder comes.
    remind_days = models.PositiveSmallIntegerField(default=14)
    cancelled_on = models.DateField(blank=True, null=True)
    notes = models.TextField(blank=True, max_length=1000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self):
        return self.name


def contract_upload_to(instance, filename):
    return f"contracts/{instance.contract_id}/{instance.file_id}{Path(filename).suffix.lower()}"


class ContractFile(models.Model):
    """A PDF or picture on a contract (LUNORA-207), stored privately and served only to the contract's
    owner (`contract_file`); see app/services/contract_files.py."""

    contract = models.ForeignKey(Contract, on_delete=models.CASCADE, related_name="files")
    # Always the contract's owner; the storage limit counts every upload by this field.
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="contract_files"
    )
    file_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    file = models.FileField(storage=private_note_storage, upload_to=contract_upload_to, max_length=500)
    original_name = models.CharField(max_length=255)
    content_type = models.CharField(max_length=40)
    size = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return self.original_name


class Contact(models.Model):
    """An address book entry with an optional birthday (app/services/contacts.py).

    The birthday is day and month plus an optional year, because people often know only the date."""

    REMIND_CHOICES = [(0, "Am Tag"), (1, "1 Tag vorher"), (3, "3 Tage vorher"), (7, "1 Woche vorher")]

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="contacts")
    name = models.CharField(max_length=120)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    address = models.TextField(blank=True, max_length=300)
    birth_day = models.PositiveSmallIntegerField(blank=True, null=True)
    birth_month = models.PositiveSmallIntegerField(blank=True, null=True)
    birth_year = models.PositiveSmallIntegerField(blank=True, null=True)
    # Days before the birthday when the inbox reminder comes; null = no reminder.
    remind_days = models.PositiveSmallIntegerField(blank=True, null=True, default=0, choices=REMIND_CHOICES)
    notes = models.TextField(blank=True, max_length=1000)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "id"]
        indexes = [models.Index(fields=["birth_month", "birth_day"], name="contact_birthday_idx")]

    def __str__(self):
        return self.name


class Loan(models.Model):
    """Something the owner lent to someone or borrowed from someone (app/services/loans.py).
    The person is plain text (suggested from the contacts), so deleting a contact keeps the loan."""

    DIRECTION_LENT = "lent"
    DIRECTION_BORROWED = "borrowed"
    DIRECTION_CHOICES = [(DIRECTION_LENT, "Verliehen"), (DIRECTION_BORROWED, "Geliehen")]

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="loans")
    direction = models.CharField(max_length=8, choices=DIRECTION_CHOICES, default=DIRECTION_LENT)
    item = models.CharField(max_length=120)
    person = models.CharField(max_length=120)
    lent_on = models.DateField()
    # The inbox reminder comes on this day while the loan is open; null = no return date.
    due_on = models.DateField(blank=True, null=True)
    returned_on = models.DateField(blank=True, null=True)
    notes = models.TextField(blank=True, max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-lent_on", "-id"]

    def __str__(self):
        return self.item


class ShoppingItem(models.Model):
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="shopping_items"
    )
    name = models.CharField(max_length=120)
    quantity = models.CharField(max_length=40, blank=True)
    is_done = models.BooleanField(default=False)
    # Set once the item was scanned, so the next scan of that barcode finds it exactly.
    barcode = models.CharField(max_length=14, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return self.name


class ShoppingListShare(models.Model):
    """Someone the owner shares their shopping list with; members add, tick and delete like the owner."""

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="shopping_list_shares"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="shared_shopping_lists"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [models.UniqueConstraint(fields=["owner", "user"], name="unique_shopping_list_share")]

    def __str__(self):
        return f"{self.owner} → {self.user}"


class ExpenseGroup(models.Model):
    """People sharing costs. Every member has the same rights; see app/services/expenses.py."""

    name = models.CharField(max_length=120)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, blank=True, null=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self):
        return self.name


class ExpenseGroupMember(models.Model):
    group = models.ForeignKey(ExpenseGroup, on_delete=models.CASCADE, related_name="members")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="expense_memberships"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [models.UniqueConstraint(fields=["group", "user"], name="unique_expense_group_member")]

    def __str__(self):
        return f"{self.group} · {self.user}"


class Expense(models.Model):
    """Paid by one person, owed in `shares`. A settlement ("Ausgleich") is an expense paid by the
    debtor with the creditor as the only share. People are SET_NULL, so a deleted account leaves
    the others' balances as they were."""

    CATEGORY_CHOICES = [
        ("groceries", "Lebensmittel"),
        ("household", "Haushalt"),
        ("housing", "Miete & Nebenkosten"),
        ("transport", "Mobilität"),
        ("leisure", "Freizeit & Essen gehen"),
        ("travel", "Reisen"),
        ("other", "Sonstiges"),
    ]
    CATEGORY_ICONS = {
        "groceries": "fa-basket-shopping",
        "household": "fa-broom",
        "housing": "fa-house",
        "transport": "fa-car",
        "leisure": "fa-champagne-glasses",
        "travel": "fa-plane",
        "other": "fa-tag",
    }

    group = models.ForeignKey(ExpenseGroup, on_delete=models.CASCADE, related_name="expenses")
    title = models.CharField(max_length=120)
    # Settlements keep the default; the monthly overview leaves them out anyway.
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, default="other")
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    paid_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, blank=True, null=True, related_name="+"
    )
    spent_on = models.DateField()
    is_settlement = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, blank=True, null=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-spent_on", "-created_at", "-id"]

    def __str__(self):
        return f"{self.title} ({self.amount})"


class ExpenseShare(models.Model):
    expense = models.ForeignKey(Expense, on_delete=models.CASCADE, related_name="shares")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, blank=True, null=True, related_name="+"
    )
    amount = models.DecimalField(max_digits=10, decimal_places=2)

    class Meta:
        ordering = ["id"]


class RecurringExpense(models.Model):
    """A monthly expense of a group, added on `next_on` by post_due_recurring_expenses.

    `weights` maps user ids to the split ({"3": "1", "5": "1"} is equal), so equal splits,
    shares and fixed amounts all split the same way: in proportion.
    """

    group = models.ForeignKey(ExpenseGroup, on_delete=models.CASCADE, related_name="recurring_expenses")
    title = models.CharField(max_length=120)
    category = models.CharField(max_length=20, choices=Expense.CATEGORY_CHOICES, default="other")
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    paid_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, blank=True, null=True, related_name="+"
    )
    weights = models.JSONField(default=dict)
    # Kept apart from next_on, so a rule for the 31st returns to the 31st after a short month.
    day_of_month = models.PositiveSmallIntegerField()
    next_on = models.DateField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, blank=True, null=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["next_on", "id"]

    def __str__(self):
        return f"{self.title} ({self.amount}, monatlich)"


class ShoppingProduct(models.Model):
    """A product its owner scanned once, from Open Food Facts or named by hand.

    Later scans of the barcode read it from here without asking Open Food Facts again.
    """

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="shopping_products"
    )
    barcode = models.CharField(max_length=14)
    name = models.CharField(max_length=120)
    brand = models.CharField(max_length=80, blank=True)
    package = models.CharField(max_length=40, blank=True)
    nutri_score = models.CharField(max_length=1, blank=True)
    # Per 100 g/ml, keyed like app.services.shopping_products.NUTRIENTS.
    nutrition = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(fields=["owner", "barcode"], name="unique_shopping_product_barcode")
        ]

    def __str__(self):
        return self.name


class AuditLogEntry(models.Model):
    """Security and administration events for the superuser-only audit log on /administration/.

    ``actor_label`` keeps who it was after the account is gone; entries are purged after
    ``app.services.audit_log.AUDIT_LOG_RETENTION``.
    """

    ACTION_LOGIN = "login"
    ACTION_LOGIN_FAILED = "login_failed"
    ACTION_TWO_FACTOR_FAILED = "two_factor_failed"
    ACTION_LOGOUT = "logout"
    ACTION_REGISTER = "register"
    ACTION_PASSWORD_RESET = "password_reset"
    ACTION_PASSWORD_CHANGED = "password_changed"
    ACTION_TWO_FACTOR_ENABLED = "two_factor_enabled"
    ACTION_TWO_FACTOR_DISABLED = "two_factor_disabled"
    ACTION_RECOVERY_CODES = "recovery_codes"
    ACTION_PASSKEY_ADDED = "passkey_added"
    ACTION_PASSKEY_REMOVED = "passkey_removed"
    ACTION_SESSIONS_REVOKED = "sessions_revoked"
    ACTION_CALENDAR_FEED = "calendar_feed"
    ACTION_DATA_EXPORT = "data_export"
    ACTION_ACCOUNT_DELETED = "account_deleted"
    ACTION_SETTINGS_CHANGED = "settings_changed"
    ACTION_FORCE_LOGOUT = "force_logout"
    ACTION_ASSISTANT_CALL = "assistant_call"
    ACTION_ASSISTANT_REVOKED = "assistant_revoked"
    ACTION_ASSISTANT_ALLOWED = "assistant_allowed"
    ACTION_GITHUB_WEBHOOK = "github_webhook"
    ACTION_CHOICES = [
        (ACTION_LOGIN, "Anmeldung"),
        (ACTION_LOGIN_FAILED, "Fehlgeschlagene Anmeldung"),
        (ACTION_TWO_FACTOR_FAILED, "Falscher 2FA-Code"),
        (ACTION_LOGOUT, "Abmeldung"),
        (ACTION_REGISTER, "Registrierung"),
        (ACTION_PASSWORD_RESET, "Passwort zurückgesetzt"),
        (ACTION_PASSWORD_CHANGED, "Passwort geändert"),
        (ACTION_TWO_FACTOR_ENABLED, "2FA aktiviert"),
        (ACTION_TWO_FACTOR_DISABLED, "2FA deaktiviert"),
        (ACTION_RECOVERY_CODES, "Neue Wiederherstellungscodes"),
        (ACTION_PASSKEY_ADDED, "Passkey hinzugefügt"),
        (ACTION_PASSKEY_REMOVED, "Passkey entfernt"),
        (ACTION_SESSIONS_REVOKED, "Geräte abgemeldet"),
        (ACTION_CALENDAR_FEED, "Kalender-Abo geändert"),
        (ACTION_DATA_EXPORT, "Datenexport"),
        (ACTION_ACCOUNT_DELETED, "Konto gelöscht"),
        (ACTION_SETTINGS_CHANGED, "Systemeinstellungen geändert"),
        (ACTION_FORCE_LOGOUT, "Alle Sitzungen beendet"),
        (ACTION_ASSISTANT_CALL, "Änderung durch KI-Assistent"),
        (ACTION_ASSISTANT_REVOKED, "KI-Assistent getrennt"),
        (ACTION_ASSISTANT_ALLOWED, "KI-Assistent wieder zugelassen"),
        (ACTION_GITHUB_WEBHOOK, "GitHub-Verknüpfung geändert"),
    ]

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="audit_log_entries",
    )
    actor_label = models.CharField(max_length=254, blank=True)
    action = models.CharField(max_length=24, choices=ACTION_CHOICES)
    summary = models.CharField(max_length=300, blank=True)
    ip_address = models.GenericIPAddressField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["action", "-created_at"], name="app_auditlog_action_idx")]

    def __str__(self):
        return f"{self.get_action_display()} · {self.actor_label}"


class UserNotification(models.Model):
    KIND_CALENDAR_REMINDER = "calendar_reminder"
    KIND_TASK_DUE = "task_due"
    KIND_EVENT_INVITATION = "event_invitation"
    KIND_NOTE_MENTION = "note_mention"
    KIND_NOTE_COMMENT = "note_comment"
    KIND_NOTE_SHARE = "note_share"
    KIND_VOCABULARY_SHARE = "vocabulary_share"
    KIND_WEATHER_ALERT = "weather_alert"
    KIND_TASK_ASSIGNMENT = "task_assignment"
    KIND_HABIT_REMINDER = "habit_reminder"
    KIND_TASK_COMMENT = "task_comment"
    KIND_TASK_MENTION = "task_mention"
    KIND_TASK_RETURNED = "task_returned"
    KIND_TASK_SHARE = "task_share"
    KIND_CHAT_MENTION = "chat_mention"
    KIND_EVENT_COMMENT = "event_comment"
    KIND_SHOPPING_SHARE = "shopping_share"
    KIND_EXPENSE_GROUP = "expense_group"
    KIND_WHITEBOARD_SHARE = "whiteboard_share"
    KIND_WHITEBOARD_COMMENT = "whiteboard_comment"
    KIND_NOTE_FOLDER_SHARE = "note_folder_share"
    KIND_WISH_LIST_SHARE = "wish_list_share"
    KIND_NOTE_REMINDER = "note_reminder"
    KIND_CONTRACT_DEADLINE = "contract_deadline"
    KIND_WISH_PRICE_ALERT = "wish_price_alert"
    KIND_SECURITY_ALERT = "security_alert"
    KIND_SAVED_SEARCH = "saved_search"
    KIND_BIRTHDAY = "birthday"
    KIND_LOAN_DUE = "loan_due"
    KIND_TICKET_WATCH = "ticket_watch"
    KIND_CHOICES = [
        (KIND_CALENDAR_REMINDER, "Kalendererinnerung"),
        (KIND_TASK_DUE, "Fällige Aufgabe"),
        (KIND_EVENT_INVITATION, "Termineinladung"),
        (KIND_NOTE_MENTION, "Notizerwähnung"),
        (KIND_NOTE_COMMENT, "Notizkommentar"),
        (KIND_NOTE_SHARE, "Notizfreigabe"),
        (KIND_VOCABULARY_SHARE, "Vokabelfreigabe"),
        (KIND_WEATHER_ALERT, "Wetterwarnung"),
        (KIND_TASK_ASSIGNMENT, "Aufgabenzuweisung"),
        (KIND_HABIT_REMINDER, "Gewohnheitserinnerung"),
        (KIND_TASK_COMMENT, "Aufgabenkommentar"),
        (KIND_TASK_MENTION, "Ticket-Erwähnung"),
        (KIND_TASK_RETURNED, "Zurückgegebene Aufgabe"),
        (KIND_TASK_SHARE, "Geteilte Aufgabe"),
        (KIND_CHAT_MENTION, "Chat-Erwähnung"),
        (KIND_EVENT_COMMENT, "Terminkommentar"),
        (KIND_SHOPPING_SHARE, "Geteilter Einkaufszettel"),
        (KIND_EXPENSE_GROUP, "Geteilte Ausgaben"),
        (KIND_WHITEBOARD_SHARE, "Geteiltes Whiteboard"),
        (KIND_WHITEBOARD_COMMENT, "Whiteboard-Kommentar"),
        (KIND_NOTE_FOLDER_SHARE, "Geteilter Notizordner"),
        (KIND_WISH_LIST_SHARE, "Geteilte Wunschliste"),
        (KIND_NOTE_REMINDER, "Notizerinnerung"),
        (KIND_CONTRACT_DEADLINE, "Kündigungsfrist"),
        (KIND_WISH_PRICE_ALERT, "Preisalarm"),
        (KIND_SECURITY_ALERT, "Sicherheitswarnung"),
        (KIND_SAVED_SEARCH, "Neue Suchtreffer"),
        (KIND_BIRTHDAY, "Geburtstag"),
        (KIND_LOAN_DUE, "Rückgabe fällig"),
        (KIND_TICKET_WATCH, "Beobachtetes Ticket"),
    ]

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="+",
    )
    kind = models.CharField(max_length=24, choices=KIND_CHOICES)
    title = models.CharField(max_length=300)
    body = models.CharField(max_length=500, blank=True)
    url = models.CharField(max_length=500, blank=True)
    source_key = models.CharField(max_length=180)
    read_at = models.DateTimeField(blank=True, null=True)
    email_notified_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["recipient", "source_key"],
                name="unique_user_notification_source",
            ),
        ]
        indexes = [
            models.Index(
                fields=["recipient", "read_at", "-created_at"],
                name="notification_inbox_idx",
            ),
        ]

    @property
    def is_read(self):
        return self.read_at is not None

    def __str__(self):
        return self.title


class NotificationPreference(models.Model):
    CATEGORY_CALENDAR = "calendar"
    CATEGORY_TASKS = "tasks"
    CATEGORY_NOTES = "notes"
    CATEGORY_WEATHER = "weather"
    CATEGORY_TOOLS = "tools"
    CATEGORY_MESSAGES = "messages"
    CATEGORY_CHOICES = [
        (CATEGORY_CALENDAR, "Kalender"),
        (CATEGORY_TASKS, "Aufgaben"),
        (CATEGORY_NOTES, "Notizen"),
        (CATEGORY_WEATHER, "Wetter"),
        (CATEGORY_TOOLS, "Werkzeuge"),
        (CATEGORY_MESSAGES, "Nachrichten"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notification_preferences",
    )
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES)
    inbox_enabled = models.BooleanField(default=True)
    email_enabled = models.BooleanField(default=True)
    web_push_enabled = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["user_id", "category"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "category"],
                name="unique_notification_preference",
            ),
        ]

    def __str__(self):
        return f"{self.user} – {self.get_category_display()}"


class WebPushSubscription(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="web_push_subscriptions",
    )
    endpoint = models.TextField()
    endpoint_hash = models.CharField(max_length=64, unique=True, editable=False)
    p256dh = models.CharField(max_length=512)
    auth = models.CharField(max_length=256)
    user_agent = models.CharField(max_length=500, blank=True)
    last_success_at = models.DateTimeField(blank=True, null=True)
    failure_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-id"]

    def __str__(self):
        return f"Web Push für {self.user}"


class WebPushDelivery(models.Model):
    subscription = models.ForeignKey(
        WebPushSubscription,
        on_delete=models.CASCADE,
        related_name="deliveries",
    )
    notification = models.ForeignKey(
        UserNotification,
        on_delete=models.CASCADE,
        related_name="web_push_deliveries",
    )
    attempt_count = models.PositiveSmallIntegerField(default=0)
    last_status_code = models.PositiveSmallIntegerField(blank=True, null=True)
    attempted_at = models.DateTimeField(blank=True, null=True)
    delivered_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["subscription", "notification"],
                name="unique_web_push_delivery",
            ),
        ]
        indexes = [
            models.Index(
                fields=["delivered_at", "created_at"],
                name="web_push_pending_idx",
            ),
        ]

    def __str__(self):
        return f"Push-Zustellung {self.pk or 'neu'}"


class WeeklySummaryDelivery(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="weekly_summaries"
    )
    week_start = models.DateField()
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-week_start", "-sent_at"]
        constraints = [
            models.UniqueConstraint(fields=["user", "week_start"], name="unique_weekly_summary_per_user"),
        ]

    def __str__(self):
        return f"{self.user} – Woche ab {self.week_start:%d.%m.%Y}"


class VacationYear(models.Model):
    SUBDIVISION_CHOICES = [
        ("BB", "Brandenburg"),
        ("BE", "Berlin"),
        ("BW", "Baden-Württemberg"),
        ("BY", "Bayern"),
        ("HB", "Bremen"),
        ("HE", "Hessen"),
        ("HH", "Hamburg"),
        ("MV", "Mecklenburg-Vorpommern"),
        ("NI", "Niedersachsen"),
        ("NW", "Nordrhein-Westfalen"),
        ("RP", "Rheinland-Pfalz"),
        ("SH", "Schleswig-Holstein"),
        ("SL", "Saarland"),
        ("SN", "Sachsen"),
        ("ST", "Sachsen-Anhalt"),
        ("TH", "Thüringen"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="vacation_years"
    )
    year = models.PositiveSmallIntegerField()
    allowance_days = models.DecimalField(max_digits=5, decimal_places=1)
    subdivision = models.CharField(max_length=2, choices=SUBDIVISION_CHOICES, default="NW")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-year"]
        constraints = [
            models.UniqueConstraint(fields=["user", "year"], name="unique_vacation_year_per_user"),
        ]

    def __str__(self):
        return f"{self.user} – Urlaub {self.year}"


class VacationPeriod(models.Model):
    TARIFURLAUB = "tarifurlaub"
    SONDERURLAUB = "sonderurlaub"
    UEBERSTUNDENABBAU = "ueberstundenabbau"
    TYPE_CHOICES = [
        (TARIFURLAUB, "Tarifurlaub"),
        (SONDERURLAUB, "Sonderurlaub"),
        (UEBERSTUNDENABBAU, "Überstundenabbau"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="vacation_periods"
    )
    name = models.CharField(max_length=160, choices=TYPE_CHOICES, default=TARIFURLAUB)
    start_date = models.DateField()
    end_date = models.DateField()
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["start_date", "name", "id"]
        indexes = [
            models.Index(fields=["user", "start_date", "end_date"], name="app_vacperiod_user_range_idx"),
        ]

    def __str__(self):
        return self.get_name_display()


class OfficialHoliday(models.Model):
    subdivision = models.CharField(max_length=2, choices=VacationYear.SUBDIVISION_CHOICES)
    date = models.DateField()
    name = models.CharField(max_length=160)
    day_value = models.DecimalField(max_digits=2, decimal_places=1, default=1)
    active = models.BooleanField(default=True)
    source = models.CharField(max_length=80, default="holidays")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["date", "name"]
        constraints = [
            models.UniqueConstraint(fields=["subdivision", "date", "name"], name="unique_official_holiday"),
        ]

    def __str__(self):
        return f"{self.name} ({self.subdivision}, {self.date:%d.%m.%Y})"


class CustomHoliday(models.Model):
    vacation_year = models.ForeignKey(VacationYear, on_delete=models.CASCADE, related_name="custom_holidays")
    date = models.DateField()
    name = models.CharField(max_length=160)
    day_value = models.DecimalField(max_digits=2, decimal_places=1, default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["date", "name"]
        constraints = [
            models.UniqueConstraint(fields=["vacation_year", "date", "name"], name="unique_custom_holiday"),
        ]

    def __str__(self):
        return self.name


class HolidayOverride(models.Model):
    vacation_year = models.ForeignKey(
        VacationYear, on_delete=models.CASCADE, related_name="holiday_overrides"
    )
    official_holiday = models.ForeignKey(
        OfficialHoliday, on_delete=models.CASCADE, related_name="user_overrides"
    )
    name = models.CharField(max_length=160, blank=True)
    day_value = models.DecimalField(max_digits=2, decimal_places=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["official_holiday__date", "official_holiday__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["vacation_year", "official_holiday"], name="unique_holiday_override"
            ),
        ]

    def __str__(self):
        return self.name or self.official_holiday.name


class SchoolHoliday(models.Model):
    """School holidays of a federal state from the OpenHolidays API, shared by every user of that
    state and refreshed by run_automations (app/services/school_holidays.py)."""

    subdivision = models.CharField(max_length=2, choices=VacationYear.SUBDIVISION_CHOICES)
    start_date = models.DateField()
    end_date = models.DateField()
    name = models.CharField(max_length=160)
    fetched_at = models.DateTimeField()

    class Meta:
        ordering = ["start_date", "id"]
        indexes = [
            models.Index(
                fields=["subdivision", "start_date", "end_date"], name="app_schoolhol_sub_range_idx"
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.subdivision}, {self.start_date:%d.%m.%Y}–{self.end_date:%d.%m.%Y})"


class DayPlanException(models.Model):
    """Days from start_date to end_date that differ from Profile.week_plan (block teaching, a
    Saturday shift); the newest exception wins where several overlap. School holidays only turn
    school days into work days and leave every other day as it is."""

    KIND_WORK = "w"
    KIND_SCHOOL = "s"
    KIND_FREE = "f"
    KIND_SCHOOL_HOLIDAYS = "h"
    # The kinds a weekday of Profile.week_plan can have.
    DAY_CHOICES = [(KIND_WORK, "Arbeit"), (KIND_SCHOOL, "Schule"), (KIND_FREE, "Frei")]
    KIND_CHOICES = [*DAY_CHOICES, (KIND_SCHOOL_HOLIDAYS, "Ferien")]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="day_plan_exceptions"
    )
    start_date = models.DateField()
    end_date = models.DateField()
    kind = models.CharField(max_length=1, choices=KIND_CHOICES)
    note = models.CharField(max_length=160, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["start_date", "id"]
        indexes = [
            models.Index(fields=["user", "start_date", "end_date"], name="app_dayplanexc_user_range_idx"),
        ]

    def __str__(self):
        return f"{self.get_kind_display()} {self.start_date:%d.%m.%Y}–{self.end_date:%d.%m.%Y}"


class Note(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="owned_notes")
    title = models.CharField(max_length=200, default="Unbenannte Notiz")
    document = models.JSONField(default=empty_note_document)
    plain_text = models.TextField(blank=True)
    # Checklist progress (taskItem nodes), derived from ``document`` in save() for the note list.
    checklist_done = models.PositiveIntegerField(default=0)
    checklist_total = models.PositiveIntegerField(default=0)
    # Weighted title/plain_text tsvector for the ranked search (app/services/note_search.py).
    # Only filled on PostgreSQL, by save(); stays NULL on SQLite, which searches by substring.
    search_vector = SearchVectorField(blank=True, null=True, editable=False)
    revision = models.PositiveIntegerField(default=1)
    # Number of live-editing steps (NoteStep) already contained in ``document``; see note_collab.py.
    collab_version = models.PositiveIntegerField(default=0)
    last_edited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="last_edited_notes",
    )
    deleted_at = models.DateTimeField(blank=True, null=True)
    # Secret of the read-only public link (/s/notes/<token>/); null while the note isn't public.
    # The token is the only credential, so it stays out of logs, exports and copies.
    public_token = models.CharField(max_length=64, blank=True, null=True, unique=True)
    # The day of a daily note (app/services/daily_notes.py); null for every other note.
    daily_date = models.DateField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-id"]
        indexes = [
            models.Index(fields=["owner", "deleted_at", "updated_at"], name="app_note_owner_state_idx"),
            # Created on PostgreSQL only (see migration 0071); SQLite has no GIN.
            GinIndex(fields=["search_vector"], name="app_note_search_vector_gin"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "daily_date"],
                condition=models.Q(daily_date__isnull=False),
                name="unique_daily_note_per_owner",
            )
        ]

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        # Every path that writes ``document`` (editor save, restore, conflict copy, import)
        # goes through here, so the derived checklist counts can't drift from the document.
        update_fields = kwargs.get("update_fields")
        if update_fields is None or "document" in update_fields:
            self.checklist_done, self.checklist_total = document_checklist_counts(self.document)
            if update_fields is not None:
                kwargs["update_fields"] = {*update_fields, "checklist_done", "checklist_total"}
        super().save(*args, **kwargs)
        if update_fields is None or {"title", "plain_text"} & set(update_fields):
            refresh_note_search_vectors([self.pk], using=kwargs.get("using") or self._state.db or "default")


class NoteTemplate(models.Model):
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="note_templates"
    )
    name = models.CharField(max_length=100)
    document = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(fields=["owner", "name"], name="unique_note_template_name_per_owner"),
        ]

    def __str__(self):
        return self.name


class NoteFolder(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="note_folders")
    parent = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        blank=True,
        null=True,
        related_name="children",
    )
    name = models.CharField(max_length=100)
    position = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "id"]
        indexes = [
            models.Index(fields=["owner", "parent", "name"], name="app_notefolder_tree_idx"),
        ]

    def __str__(self):
        return self.name


class NoteReminder(models.Model):
    """ "Erinnere mich an diese Notiz": one per note and person (owner or someone it is shared with),
    turned into an inbox row once due and then deleted (materialize_due_note_reminders)."""

    note = models.ForeignKey(Note, on_delete=models.CASCADE, related_name="reminders")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="note_reminders"
    )
    remind_at = models.DateTimeField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["note", "user"], name="unique_note_reminder")]


class NoteLink(models.Model):
    source_note = models.ForeignKey(Note, on_delete=models.CASCADE, related_name="outgoing_links")
    target_note = models.ForeignKey(Note, on_delete=models.CASCADE, related_name="incoming_links")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["source_note", "target_note"], name="unique_note_link"),
        ]

    def __str__(self):
        return f"{self.source_note_id} -> {self.target_note_id}"


class NoteShare(models.Model):
    ROLE_READER = "reader"
    ROLE_EDITOR = "editor"
    ROLE_CHOICES = [(ROLE_READER, "Leser"), (ROLE_EDITOR, "Bearbeiter")]

    note = models.ForeignKey(Note, on_delete=models.CASCADE, related_name="shares")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="shared_notes")
    role = models.CharField(max_length=10, choices=ROLE_CHOICES, default=ROLE_READER)
    # The shared folder this share comes from (app/services/note_folder_shares.py), which adds and
    # removes it as notes move; null for a share made by hand, which folder sharing never touches.
    via_folder = models.ForeignKey(
        "NoteFolder", on_delete=models.CASCADE, blank=True, null=True, related_name="+"
    )
    first_opened_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["note", "user"], name="unique_note_share_per_user"),
        ]

    def __str__(self):
        return f"{self.user} – {self.note} ({self.role})"


class NoteTag(models.Model):
    """A tag one person put on a note. Like folders and colors it is per viewer: everyone a note is
    shared with tags it their own way. Stored lowercase without "#"."""

    note = models.ForeignKey(Note, on_delete=models.CASCADE, related_name="tags")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="note_tags")
    name = models.CharField(max_length=30)

    class Meta:
        ordering = ["name", "id"]
        constraints = [models.UniqueConstraint(fields=["note", "user", "name"], name="unique_note_tag")]
        indexes = [models.Index(fields=["user", "name"], name="app_notetag_user_name_idx")]

    def __str__(self):
        return f"#{self.name}"


class NoteFolderShare(models.Model):
    """A folder its owner shares with someone (app/services/note_folder_shares.py).

    The owner's notes in the folder or its subfolders are shared with the member in the member's
    role and appear in ``mirror``, a folder of the member's own. An editor's own notes in that
    mirror are shared back with the owner and the other members."""

    folder = models.ForeignKey(NoteFolder, on_delete=models.CASCADE, related_name="shares")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="shared_note_folders"
    )
    role = models.CharField(max_length=10, choices=NoteShare.ROLE_CHOICES, default=NoteShare.ROLE_READER)
    mirror = models.OneToOneField(
        NoteFolder, on_delete=models.SET_NULL, blank=True, null=True, related_name="mirror_of"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [models.UniqueConstraint(fields=["folder", "user"], name="unique_note_folder_share")]

    def __str__(self):
        return f"{self.folder} -> {self.user} ({self.role})"


class NoteUserState(models.Model):
    COLOR_CHOICES = [
        ("", "Keine"),
        ("blue", "Blau"),
        ("green", "Grün"),
        ("red", "Rot"),
        ("sand", "Sand"),
        ("violet", "Violett"),
    ]
    ICON_CHOICES = [
        ("", "Kein Icon"),
        ("star", "Stern"),
        ("flag", "Flagge"),
        ("lightbulb", "Idee"),
        ("bookmark", "Lesezeichen"),
        ("rocket", "Rakete"),
        ("heart", "Herz"),
        ("circle-exclamation", "Achtung"),
        ("circle-check", "Erledigt"),
        ("book", "Buch"),
        ("briefcase", "Arbeit"),
        ("house", "Privat"),
        ("code", "Code"),
    ]

    note = models.ForeignKey(Note, on_delete=models.CASCADE, related_name="user_states")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="note_states")
    folder = models.ForeignKey(
        NoteFolder,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="note_states",
    )
    position = models.PositiveIntegerField(default=0)
    is_pinned = models.BooleanField(default=False)
    pinned_at = models.DateTimeField(blank=True, null=True)
    is_archived = models.BooleanField(default=False)
    archived_at = models.DateTimeField(blank=True, null=True)
    color = models.CharField(max_length=12, choices=COLOR_CHOICES, default="", blank=True)
    icon = models.CharField(max_length=24, choices=ICON_CHOICES, default="", blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["note", "user"], name="unique_note_state_per_user"),
        ]


class NoteViewerPresence(models.Model):
    note = models.ForeignKey(Note, on_delete=models.CASCADE, related_name="viewer_presence")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="note_presence")
    present_until = models.DateTimeField()
    # Typed in the note since the previous ping; shown to the others as "bearbeitet gerade".
    is_editing = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["note", "user"], name="unique_note_presence_per_user"),
        ]
        indexes = [
            models.Index(fields=["note", "present_until"], name="notepresence_note_until_idx"),
        ]


class NoteStep(models.Model):
    """One ProseMirror step of the live-editing log; ``version`` numbers the steps per note."""

    note = models.ForeignKey(Note, on_delete=models.CASCADE, related_name="collab_steps")
    version = models.PositiveIntegerField()
    # "<user id>-<tab id>", set by the server so nobody can pass steps off as someone else's.
    client_id = models.CharField(max_length=60)
    data = models.JSONField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["note", "version"], name="unique_note_step_version"),
        ]


class NoteAttachment(models.Model):
    KIND_IMAGE = "image"
    KIND_FILE = "file"
    KIND_CHOICES = [(KIND_IMAGE, "Bild"), (KIND_FILE, "Datei")]

    note = models.ForeignKey(Note, on_delete=models.CASCADE, related_name="attachments")
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="note_attachments",
    )
    file_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    file = models.FileField(storage=private_note_storage, upload_to=note_upload_to, max_length=500)
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    original_name = models.CharField(max_length=255)
    content_type = models.CharField(max_length=160)
    size = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return self.original_name


class NoteVersion(models.Model):
    REASON_AUTOSAVE = "autosave"
    REASON_RESTORE = "restore"
    REASON_CONFLICT = "conflict"
    REASON_CHOICES = [
        (REASON_AUTOSAVE, "Automatisch"),
        (REASON_RESTORE, "Vor Wiederherstellung"),
        (REASON_CONFLICT, "Vor Überschreiben"),
    ]

    note = models.ForeignKey(Note, on_delete=models.CASCADE, related_name="versions")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="note_versions",
    )
    source_revision = models.PositiveIntegerField()
    title = models.CharField(max_length=200)
    document = models.JSONField()
    reason = models.CharField(max_length=12, choices=REASON_CHOICES, default=REASON_AUTOSAVE)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["note", "created_at"], name="app_notever_note_time_idx")]

    def __str__(self):
        return f"{self.note} – Revision {self.source_revision}"


class NoteCommentThread(models.Model):
    note = models.ForeignKey(Note, on_delete=models.CASCADE, related_name="comment_threads")
    thread_id = models.UUIDField(unique=True)
    anchor_text = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="+",
    )
    is_resolved = models.BooleanField(default=False)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="+",
    )
    resolved_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return self.anchor_text[:60] or str(self.thread_id)


class NoteComment(models.Model):
    thread = models.ForeignKey(NoteCommentThread, on_delete=models.CASCADE, related_name="comments")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="+",
    )
    body = models.TextField(max_length=2000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return self.body[:60]


class NoteActivityNotification(models.Model):
    KIND_MENTION = "mention"
    KIND_COMMENT = "comment"
    KIND_CHOICES = [
        (KIND_MENTION, "Erwähnung"),
        (KIND_COMMENT, "Kommentar"),
    ]

    note = models.ForeignKey(Note, on_delete=models.CASCADE, related_name="activity_notifications")
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="note_activity_notifications",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="+",
    )
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    excerpt = models.CharField(max_length=200, blank=True)
    email_notified_at = models.DateTimeField(blank=True, null=True)
    desktop_notified_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.get_kind_display()} für {self.recipient}"


class TrashedItem(models.Model):
    """Something deleted (a task with its subtasks, events, a habit, a wish list, a whiteboard ...), kept
    as a Django serializer snapshot so it can be restored for TRASH_RETENTION. item_count is the
    number shown next to it (tasks, events, ticked days, cards, items). The live rows are really deleted, so no query
    on tasks or events needs a trash filter; app/services/trash.py restores and purges."""

    KIND_TASK = "task"
    KIND_EVENT = "event"
    KIND_HABIT = "habit"
    KIND_VOCABULARY = "vocabulary"
    KIND_RECIPE = "recipe"
    KIND_CONTRACT = "contract"
    KIND_CONTACT = "contact"
    KIND_LOAN = "loan"
    KIND_BOOKMARK = "bookmark"
    KIND_WISH_LIST = "wishlist"
    KIND_RETRO = "retro"
    KIND_UML = "uml"
    KIND_WHITEBOARD = "whiteboard"
    KIND_CHOICES = [
        (KIND_TASK, "Aufgabe"),
        (KIND_EVENT, "Termin"),
        (KIND_HABIT, "Gewohnheit"),
        (KIND_VOCABULARY, "Vokabelliste"),
        (KIND_RECIPE, "Rezept"),
        (KIND_CONTRACT, "Vertrag"),
        (KIND_CONTACT, "Kontakt"),
        (KIND_LOAN, "Ausleihe"),
        (KIND_BOOKMARK, "Lesezeichen"),
        (KIND_WISH_LIST, "Wunschliste"),
        (KIND_RETRO, "Retro"),
        (KIND_UML, "UML-Diagramm"),
        (KIND_WHITEBOARD, "Whiteboard"),
    ]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="trashed_items")
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    title = models.CharField(max_length=255)
    item_count = models.PositiveIntegerField(default=1)
    payload = models.JSONField(default=list)
    deleted_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-deleted_at", "-id"]
        indexes = [models.Index(fields=["user", "deleted_at"], name="app_trash_user_deleted")]

    def __str__(self):
        return f"{self.get_kind_display()} „{self.title}“ im Papierkorb"


def _poker_token():
    return secrets.token_urlsafe(24)


class PokerSession(models.Model):
    """A Planning Poker estimation session with optional guest access via invite link (LUNORA-126)."""

    DECK_FIBONACCI = "fibonacci"
    DECK_MODIFIED = "modified"
    DECK_TSHIRT = "tshirt"
    DECK_CHOICES = [
        (DECK_FIBONACCI, "Fibonacci (0, 1, 2, 3, 5, 8, 13, 21, ?, ☕)"),
        (DECK_MODIFIED, "Modifiziert (0, 0.5, 1, 2, 3, 5, 8, 13, 20, 40, 100, ?, ☕)"),
        (DECK_TSHIRT, "T-Shirt-Größen (XS, S, M, L, XL, XXL, ?, ☕)"),
    ]

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="poker_sessions"
    )
    title = models.CharField(max_length=120)
    deck = models.CharField(max_length=16, choices=DECK_CHOICES, default=DECK_FIBONACCI)
    project = models.ForeignKey(
        TaskList, on_delete=models.SET_NULL, blank=True, null=True, related_name="poker_sessions"
    )
    join_token = models.CharField(max_length=48, unique=True, default=_poker_token)
    active_round = models.ForeignKey(
        "PokerRound", on_delete=models.SET_NULL, blank=True, null=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-id"]

    def __str__(self):
        return self.title


class PokerParticipant(models.Model):
    """A signed-in user or guest taking part in a Planning Poker session."""

    session = models.ForeignKey(PokerSession, on_delete=models.CASCADE, related_name="participants")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        blank=True,
        null=True,
        related_name="poker_participations",
    )
    guest_token = models.CharField(max_length=48, blank=True, default="")
    guest_name = models.CharField(max_length=60, blank=True, default="")
    is_spectator = models.BooleanField(default=False)
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["joined_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["session", "user"],
                condition=Q(user__isnull=False),
                name="unique_poker_user_participant",
            ),
        ]

    def __str__(self):
        return self.guest_name or (self.user.username if self.user_id else f"Gast #{self.pk}")


class PokerRound(models.Model):
    """One estimation round in a Planning Poker session, optionally linked to a Lunora ticket."""

    STATE_VOTING = "voting"
    STATE_REVEALED = "revealed"
    STATE_CHOICES = [
        (STATE_VOTING, "Abstimmung läuft"),
        (STATE_REVEALED, "Aufgedeckt"),
    ]

    session = models.ForeignKey(PokerSession, on_delete=models.CASCADE, related_name="rounds")
    task = models.ForeignKey(
        Task, on_delete=models.SET_NULL, blank=True, null=True, related_name="poker_rounds"
    )
    title = models.CharField(max_length=180)
    description = models.TextField(blank=True, default="")
    state = models.CharField(max_length=12, choices=STATE_CHOICES, default=STATE_VOTING)
    final_estimate = models.CharField(max_length=16, blank=True, default="")
    applied_story_points = models.PositiveSmallIntegerField(blank=True, null=True)
    position = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "id"]

    def __str__(self):
        return self.title


class PokerVote(models.Model):
    """A single hidden or revealed card vote cast by a participant in a Planning Poker round."""

    round = models.ForeignKey(PokerRound, on_delete=models.CASCADE, related_name="votes")
    participant = models.ForeignKey(PokerParticipant, on_delete=models.CASCADE, related_name="votes")
    value = models.CharField(max_length=16)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["round", "participant"], name="unique_poker_vote_per_round"),
        ]

    def __str__(self):
        return f"{self.participant}: {self.value}"


class DocSpace(models.Model):
    """A documentation space (/docs/, LUNORA-179): a tree of pages about one project, or about
    anything else when ``task_list`` is empty."""

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="doc_spaces")
    # Every user keeps their own space for a project, also for one they only work in.
    task_list = models.ForeignKey(
        TaskList, on_delete=models.SET_NULL, blank=True, null=True, related_name="doc_spaces"
    )
    name = models.CharField(max_length=80)
    description = models.CharField(max_length=200, blank=True)
    color = models.CharField(max_length=12, choices=TASK_COLOR_CHOICES, default="blue")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(fields=["owner", "task_list"], name="unique_doc_space_per_project"),
        ]

    def __str__(self):
        return self.name


class DocPage(models.Model):
    """The place of a note in a documentation space. Title, text, versions, attachments, comments,
    shares and the trash all belong to the note; this row only adds the tree and the tickets."""

    space = models.ForeignKey(DocSpace, on_delete=models.CASCADE, related_name="pages")
    note = models.OneToOneField(Note, on_delete=models.CASCADE, related_name="doc_page")
    parent = models.ForeignKey(
        "self", on_delete=models.SET_NULL, blank=True, null=True, related_name="children"
    )
    position = models.PositiveIntegerField(default=0)
    # The release this page is the changelog of.
    release = models.ForeignKey(
        Release, on_delete=models.SET_NULL, blank=True, null=True, related_name="doc_pages"
    )
    tickets = models.ManyToManyField(Task, through="DocPageTicket", related_name="doc_pages")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["position", "id"]

    def __str__(self):
        return self.note.title


class DocPageTicket(models.Model):
    """A documentation page linked to a ticket (a model of its own so the ticket trash can keep it)."""

    page = models.ForeignKey(DocPage, on_delete=models.CASCADE, related_name="ticket_links")
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="doc_links")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [models.UniqueConstraint(fields=["page", "task"], name="unique_doc_page_ticket")]

    def __str__(self):
        return f"{self.page_id} – {self.task_id}"
