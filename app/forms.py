import uuid
from datetime import datetime, time, timedelta
from decimal import Decimal

from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm, UsernameField
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.files.storage import default_storage
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from app.models import (
    Bookmark,
    CalendarEvent,
    CalendarEventAttendee,
    CalendarReminder,
    CalendarSubscription,
    ChatMessage,
    ChatPoll,
    ChatPollOption,
    Contact,
    Contract,
    Conversation,
    Countdown,
    CustomHoliday,
    DayPlanException,
    DocSpace,
    Expense,
    Habit,
    HolidayOverride,
    Loan,
    Note,
    NotificationPreference,
    Profile,
    ProjectComponent,
    Recipe,
    Release,
    RetroBoard,
    ShoppingItem,
    SystemSettings,
    Task,
    TaskLabel,
    TaskList,
    VacationPeriod,
    VacationYear,
    VocabularyCard,
    VocabularyList,
    WishList,
    WishListItem,
)
from app.services import audit_log, docs, oidc, ticket_icons
from app.services.assistant_permissions import AREAS, area_choices, area_levels, set_area_levels
from app.services.bookmarks import normalize_tags
from app.services.calendar_service import (
    AVAILABILITY_MAX_SPAN,
    AVAILABILITY_MAX_USERS,
    EVENT_REMINDER_CHOICES,
    SERIES_SCOPE_CHOICES,
    SERIES_SCOPE_FOLLOWING,
    SERIES_SCOPE_THIS,
    expand_manual_recurrence,
    series_scope_events,
    sync_event_reminders,
)
from app.services.calendar_subscriptions import MAX_SUBSCRIPTIONS, SubscriptionError, normalize_url
from app.services.chat import SCHEDULE_MAX_AHEAD, SCHEDULE_MIN_LEAD
from app.services.chat_files import CHAT_VOICE_MAX_SECONDS, validate_chat_upload
from app.services.contacts import clean_birthday
from app.services.expenses import euro
from app.services.google_calendar import LUNORA_TARGET, target_calendar_choices
from app.services.habits import WEEKDAY_SHORT
from app.services.image_uploads import PROFILE_IMAGE_ACCEPT, validate_profile_image_file
from app.services.linked_notes import linkable_notes
from app.services.notes import display_name, note_title
from app.services.notification_preferences import CATEGORY_DEFINITIONS
from app.services.quick_add import parse_quick_add
from app.services.retro import previous_choices
from app.services.storage_quota import ensure_storage_available
from app.services.tasks import DEFAULT_DUE_TIME, update_task_shares
from app.services.throttle import count_hit
from app.services.time_tracking import MANUAL_ENTRY_MAX_MINUTES, trackable_tasks
from app.services.tool_catalog import TOOLS
from app.services.user_preferences import get_user_zoneinfo, localtime_for_user

LOGIN_ATTEMPT_LIMIT = 5
LOGIN_ATTEMPT_LOCKOUT_SECONDS = 15 * 60
# Per client across all accounts; high enough for many people behind one address.
LOGIN_CLIENT_ATTEMPT_LIMIT = 50
LOGIN_LOCKED_MESSAGE = (
    "Zu viele fehlgeschlagene Anmeldeversuche. Bitte warte einige Minuten und versuche es erneut."
)


def _person_option_attrs(user):
    """Data attributes for the custom person-picker dropdown (LUNORA-76)."""
    name = display_name(user)
    profile = getattr(user, "profile", None)
    image = getattr(profile, "profile_image", None)
    try:
        avatar_url = image.url if image else ""
    except ValueError:
        avatar_url = ""
    subtitle = f"@{user.username}" if user.username else ""
    if not subtitle and user.email and user.email != name:
        subtitle = user.email
    return {
        "data-person-name": name,
        "data-person-initials": Conversation.initials_for_user(user),
        "data-person-avatar": avatar_url,
        "data-person-subtitle": subtitle,
    }


class _PersonSelectMixin:
    """Progressive-enhancement <select> carrying avatar, name and handle per option."""

    def __init__(self, attrs=None, choices=()):
        merged = {"data-person-select": "", "data-yf-native": ""}
        if attrs:
            merged.update(attrs)
        super().__init__(attrs=merged, choices=choices)

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex=subindex, attrs=attrs)
        person = getattr(value, "instance", None)
        if person is not None:
            option["attrs"].update(_person_option_attrs(person))
        return option


class PersonSelect(_PersonSelectMixin, forms.Select):
    pass


class IconSelect(forms.Select):
    """A <select> whose options carry a ticket icon or color mark (LUNORA-82); YFComponents' select
    dropdown shows them (LUNORA-92). icon_kind is one of ticket_icons.ICON_KINDS."""

    def __init__(self, icon_kind, attrs=None, choices=()):
        if icon_kind not in ticket_icons.ICON_KINDS:
            raise ValueError(f"Unknown icon kind: {icon_kind}")
        self.icon_kind = icon_kind
        merged = {"data-icon-select": icon_kind}
        if attrs:
            merged.update(attrs)
        super().__init__(attrs=merged, choices=choices)

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex=subindex, attrs=attrs)
        option["attrs"].update(ticket_icons.option_icon_attrs(self.icon_kind, value))
        return option


class PersonSelectMultiple(_PersonSelectMixin, forms.SelectMultiple):
    pass


def _login_attempt_cache_key(identifier):
    return f"login-attempts:{identifier.strip().casefold()}"


class EmailLoginForm(AuthenticationForm):
    username = UsernameField(
        label="E-Mail oder Benutzername",
        widget=forms.TextInput(
            attrs={
                "autofocus": True,
                "autocomplete": "username",
                "placeholder": "you@example.com oder Benutzername",
            }
        ),
    )

    def clean(self):
        """Throttle repeated failed logins per resolved identifier and per client.

        Keyed on the resolved username (not the raw input) so alternating between
        an account's e-mail and username doesn't reset the attempt count. The client
        limit runs before the password hash, so unknown names can't burn CPU unchecked.
        Both need a shared cache to hold across WSGI workers (Redis in production).
        """
        client_ip = audit_log.client_ip(self.request)
        client_key = f"login-client:{client_ip}" if client_ip else None
        if client_key and cache.get(client_key, 0) >= LOGIN_CLIENT_ATTEMPT_LIMIT:
            raise forms.ValidationError(LOGIN_LOCKED_MESSAGE, code="login_locked")

        raw_identifier = self.cleaned_data.get("username")
        resolved_identifier = self._resolve_username(raw_identifier) if raw_identifier else None
        if resolved_identifier:
            self.cleaned_data["username"] = resolved_identifier
            cache_key = _login_attempt_cache_key(resolved_identifier)
            if cache.get(cache_key, 0) >= LOGIN_ATTEMPT_LIMIT:
                raise forms.ValidationError(LOGIN_LOCKED_MESSAGE, code="login_locked")

        try:
            cleaned_data = super().clean()
        except forms.ValidationError:
            if client_key:
                count_hit(client_key, LOGIN_ATTEMPT_LOCKOUT_SECONDS)
            if resolved_identifier:
                count_hit(_login_attempt_cache_key(resolved_identifier), LOGIN_ATTEMPT_LOCKOUT_SECONDS)
            raise

        if resolved_identifier:
            cache.delete(_login_attempt_cache_key(resolved_identifier))
        return cleaned_data

    def _resolve_username(self, identifier):
        identifier = identifier.strip()
        usernames = list(
            User.objects.filter(Q(username__iexact=identifier) | Q(email__iexact=identifier))
            .values_list("username", flat=True)
            .distinct()[:2]
        )
        if len(usernames) == 1:
            return usernames[0]
        return identifier

    def confirm_login_allowed(self, user):
        from app.services import email_verification
        from app.services.system_settings import user_can_login

        super().confirm_login_allowed(user)
        if not user_can_login(user):
            raise forms.ValidationError(
                "Der Login ist vorübergehend deaktiviert.",
                code="login_disabled",
            )
        from app.services import oidc

        if not oidc.local_login_allowed(user):
            raise forms.ValidationError("Bitte melde dich mit deinem yfserver-Konto an.", code="oidc_only")
        # Only reached with the right password, so this doesn't reveal which addresses have accounts.
        if email_verification.is_pending(user):
            email_verification.resend_confirmation_email(self.request, user)
            raise forms.ValidationError(
                "Bitte bestätige zuerst deine E-Mail-Adresse. Wir haben dir den Link noch einmal geschickt.",
                code="email_unconfirmed",
            )


class SystemSettingsForm(forms.ModelForm):
    class Meta:
        model = SystemSettings
        fields = [
            "normal_login_enabled",
            "calendar_event_creation_enabled",
            "calendar_reminders_enabled",
            "calendar_feed_enabled",
            "calendar_subscriptions_enabled",
            "messages_enabled",
            "notes_enabled",
            "vacation_planner_enabled",
            "weather_enabled",
            "dashboard_customization_enabled",
            "tasks_enabled",
            "tools_enabled",
            "note_public_links_enabled",
            "docs_enabled",
            "assistant_access_enabled",
            "ai_chat_enabled",
        ]
        labels = {
            "normal_login_enabled": "Login und Registrierung für Nutzer",
            "calendar_event_creation_enabled": "Kalender: eigene Termine erstellen",
            "calendar_reminders_enabled": "Kalender: Erinnerungen",
            "calendar_feed_enabled": "Kalender: Abo-Link für Google & Co.",
            "calendar_subscriptions_enabled": "Kalender: externe Kalender per iCal-Adresse abonnieren",
            "messages_enabled": "Nachrichten",
            "notes_enabled": "Notizen",
            "vacation_planner_enabled": "Urlaubsplaner",
            "weather_enabled": "Wetter",
            "dashboard_customization_enabled": "Dashboard anpassen",
            "tasks_enabled": "Tickets",
            "tools_enabled": "Werkzeuge (Gewohnheiten, Einkaufszettel, Rezepte, Ausgaben, Fokus-Timer, UML, Whiteboard, Vokabeln)",
            "note_public_links_enabled": "Notizen: öffentliche Links zum Lesen ohne Anmeldung",
            "docs_enabled": "Doku (braucht die Notizen)",
            "assistant_access_enabled": "KI-Assistenten (Claude, Gemini) dürfen per MCP auf Lunora zugreifen, soweit jeder Nutzer es erlaubt",
            "ai_chat_enabled": "KI-Chat in Lunora (Cloudflare Workers AI)",
        }
        widgets = {
            "normal_login_enabled": forms.CheckboxInput(),
            "calendar_event_creation_enabled": forms.CheckboxInput(),
            "calendar_reminders_enabled": forms.CheckboxInput(),
            "calendar_feed_enabled": forms.CheckboxInput(),
            "calendar_subscriptions_enabled": forms.CheckboxInput(),
            "messages_enabled": forms.CheckboxInput(),
            "notes_enabled": forms.CheckboxInput(),
            "vacation_planner_enabled": forms.CheckboxInput(),
            "weather_enabled": forms.CheckboxInput(),
            "dashboard_customization_enabled": forms.CheckboxInput(),
            "tasks_enabled": forms.CheckboxInput(),
            "tools_enabled": forms.CheckboxInput(),
            "note_public_links_enabled": forms.CheckboxInput(),
            "docs_enabled": forms.CheckboxInput(),
            "assistant_access_enabled": forms.CheckboxInput(),
            "ai_chat_enabled": forms.CheckboxInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # One switch per tool, stored as the list of switched-off ids (SystemSettings.disabled_tools).
        disabled = set(self.instance.disabled_tools or ())
        for tool in TOOLS:
            self.fields[f"tool_{tool['id']}"] = forms.BooleanField(
                label=f"Werkzeug: {tool['title']}",
                required=False,
                widget=forms.CheckboxInput(),
            )
            self.initial.setdefault(f"tool_{tool['id']}", tool["id"] not in disabled)
        # With OIDC_ONLY registration lives in Keycloak; the switch then only gates the sign-in.
        if oidc.oidc_only():
            self.fields["normal_login_enabled"].label = "Login für Nutzer (Admins kommen immer rein)"

    # The administration page shows the switches in these groups; the tools get their own grid.
    SWITCH_GROUPS = (
        ("Zugang", "fa-right-to-bracket", ("normal_login_enabled", "assistant_access_enabled")),
        (
            "Kalender & Planung",
            "fa-calendar-days",
            (
                "calendar_event_creation_enabled",
                "calendar_reminders_enabled",
                "calendar_feed_enabled",
                "calendar_subscriptions_enabled",
                "vacation_planner_enabled",
            ),
        ),
        (
            "Bereiche",
            "fa-table-cells-large",
            (
                "notes_enabled",
                "note_public_links_enabled",
                "docs_enabled",
                "tasks_enabled",
                "messages_enabled",
                "ai_chat_enabled",
                "weather_enabled",
                "dashboard_customization_enabled",
            ),
        ),
    )

    # Inside a titled group the long labels (kept for the audit log) read shorter, with a hint below.
    SHORT_LABELS = {
        "assistant_access_enabled": (
            "KI-Assistenten",
            "Claude, Gemini & Co. per MCP, soweit jeder Nutzer es erlaubt",
        ),
        "ai_chat_enabled": ("KI-Chat", "Braucht die Cloudflare-Zugangsdaten auf dem Server"),
        "calendar_event_creation_enabled": ("Eigene Termine erstellen", ""),
        "calendar_reminders_enabled": ("Erinnerungen", ""),
        "calendar_feed_enabled": ("Abo-Link", "Für Google Kalender, Outlook & Co."),
        "calendar_subscriptions_enabled": ("Externe Kalender", "Per iCal-Adresse abonnieren"),
        "docs_enabled": ("Doku", "Seiten zu Projekten und Tickets, braucht die Notizen"),
        "note_public_links_enabled": ("Öffentliche Notiz-Links", "Lesen ohne Anmeldung"),
        "tools_enabled": ("Alle Werkzeuge", "Aus schaltet jedes Werkzeug ab, egal wie es unten steht"),
    }

    def _line(self, name):
        title, hint = self.SHORT_LABELS.get(name, (self.fields[name].label, ""))
        return {"field": self[name], "title": title, "hint": hint}

    def switch_groups(self):
        return [
            {"title": title, "icon": icon, "lines": [self._line(name) for name in names]}
            for title, icon, names in self.SWITCH_GROUPS
        ]

    def tools_line(self):
        return self._line("tools_enabled")

    def tool_switches(self):
        return [{"field": self[f"tool_{tool['id']}"], "tool": tool} for tool in TOOLS]

    def save(self, commit=True):
        self.instance.disabled_tools = [
            tool["id"] for tool in TOOLS if not self.cleaned_data.get(f"tool_{tool['id']}")
        ]
        return super().save(commit=commit)


def _clean_half_step_days(value, *, field_label):
    if value is None:
        return value
    decimal_value = Decimal(value)
    if decimal_value < 0:
        raise forms.ValidationError(f"{field_label} darf nicht negativ sein.")
    if decimal_value * 2 != int(decimal_value * 2):
        raise forms.ValidationError(f"{field_label} darf nur ganze oder halbe Tage enthalten.")
    return decimal_value


class VacationYearForm(forms.ModelForm):
    class Meta:
        model = VacationYear
        fields = ["allowance_days", "subdivision"]
        labels = {
            "allowance_days": "Urlaubstage pro Jahr",
            "subdivision": "Bundesland",
        }
        widgets = {
            "allowance_days": forms.NumberInput(attrs={"min": "0", "step": "0.5", "inputmode": "decimal"}),
            "subdivision": forms.Select(),
        }

    def clean_allowance_days(self):
        return _clean_half_step_days(self.cleaned_data.get("allowance_days"), field_label="Urlaubstage")


class VacationPeriodForm(forms.ModelForm):
    class Meta:
        model = VacationPeriod
        fields = ["name", "start_date", "end_date", "notes"]
        labels = {
            "name": "Urlaubsart",
            "start_date": "Startdatum",
            "end_date": "Enddatum",
            "notes": "Hinweise",
        }
        widgets = {
            "name": forms.Select(),
            "start_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "end_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "notes": forms.Textarea(attrs={"placeholder": "Optional", "rows": 3}),
        }

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_notes(self):
        return self.cleaned_data.get("notes", "").strip()

    def clean(self):
        cleaned_data = super().clean()
        start_date = cleaned_data.get("start_date")
        end_date = cleaned_data.get("end_date")
        if start_date and end_date and end_date < start_date:
            self.add_error("end_date", "Das Enddatum muss am oder nach dem Startdatum liegen.")
        if start_date and end_date and (end_date - start_date).days > 730:
            self.add_error("end_date", "Ein Urlaub darf höchstens zwei Jahre umfassen.")
        return cleaned_data


WEEK_PLAN_DAYS = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]


class WeekPlanForm(forms.Form):
    """Profile.week_plan as one select per weekday."""

    def __init__(self, *args, profile, **kwargs):
        super().__init__(*args, auto_id="week_plan_%s", **kwargs)
        self.profile = profile
        plan = profile.week_plan if len(profile.week_plan) == 7 else "wwwwwff"
        for index, label in enumerate(WEEK_PLAN_DAYS):
            self.fields[f"day_{index}"] = forms.ChoiceField(
                label=label, choices=DayPlanException.DAY_CHOICES, initial=plan[index]
            )
        # Until a state is picked, suggest the one from the vacation planner.
        suggested = profile.school_subdivision or (
            VacationYear.objects.filter(user=profile.user)
            .order_by("-year")
            .values_list("subdivision", flat=True)
            .first()
            or ""
        )
        self.fields["school_subdivision"] = forms.ChoiceField(
            label="Schulferien aus Bundesland",
            choices=[("", "Keine, nur eigene Ausnahmen"), *VacationYear.SUBDIVISION_CHOICES],
            initial=suggested,
            required=False,
        )

    def save(self):
        self.profile.week_plan = "".join(self.cleaned_data[f"day_{index}"] for index in range(7))
        self.profile.school_subdivision = self.cleaned_data["school_subdivision"]
        self.profile.save(update_fields=["week_plan", "school_subdivision"])
        return self.profile


class DayPlanExceptionForm(forms.ModelForm):
    class Meta:
        model = DayPlanException
        fields = ["kind", "start_date", "end_date", "note"]
        labels = {"kind": "Art", "start_date": "Von", "end_date": "Bis", "note": "Notiz"}
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "end_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "note": forms.TextInput(attrs={"placeholder": "Optional, z. B. Blockunterricht, Herbstferien"}),
        }

    def __init__(self, *args, user, **kwargs):
        kwargs.setdefault("auto_id", "day_plan_%s")
        super().__init__(*args, **kwargs)
        self.user = user
        # No empty "---------" choice: school days are the usual reason for an exception.
        self.fields["kind"].choices = DayPlanException.KIND_CHOICES
        self.fields["kind"].initial = DayPlanException.KIND_SCHOOL

    def clean_note(self):
        return self.cleaned_data.get("note", "").strip()

    def clean(self):
        cleaned_data = super().clean()
        start_date = cleaned_data.get("start_date")
        end_date = cleaned_data.get("end_date")
        if start_date and end_date and end_date < start_date:
            self.add_error("end_date", "„Bis“ muss am oder nach „Von“ liegen.")
        if start_date and end_date and (end_date - start_date).days > 730:
            self.add_error("end_date", "Ein Zeitraum darf höchstens zwei Jahre umfassen.")
        return cleaned_data

    def save(self, commit=True):
        self.instance.user = self.user
        return super().save(commit=commit)


class CustomHolidayForm(forms.ModelForm):
    is_half_day = forms.BooleanField(label="Halber Feiertag", required=False)

    class Meta:
        model = CustomHoliday
        fields = ["date", "name", "is_half_day"]
        labels = {
            "date": "Datum",
            "name": "Name",
        }
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "name": forms.TextInput(attrs={"placeholder": "z. B. Betriebsruhe", "autocomplete": "off"}),
        }

    def __init__(self, *args, **kwargs):
        # Rendered next to the vacation period form, which also has a "name" field.
        kwargs.setdefault("auto_id", "id_holiday_%s")
        super().__init__(*args, **kwargs)

    def clean_name(self):
        return self.cleaned_data["name"].strip()

    def save(self, commit=True):
        holiday = super().save(commit=False)
        holiday.day_value = Decimal("0.5") if self.cleaned_data.get("is_half_day") else Decimal("1.0")
        if commit:
            holiday.save()
        return holiday


class HolidayOverrideForm(forms.ModelForm):
    day_value = forms.ChoiceField(
        label="Wertung",
        choices=[
            ("1.0", "Ganzer Feiertag"),
            ("0.5", "Halber Feiertag"),
            ("0.0", "Deaktiviert"),
        ],
    )

    class Meta:
        model = HolidayOverride
        fields = ["name", "day_value"]
        labels = {
            "name": "Name",
        }
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "Optionaler eigener Name", "autocomplete": "off"}),
        }

    def clean_name(self):
        return self.cleaned_data.get("name", "").strip()

    def clean_day_value(self):
        return Decimal(self.cleaned_data["day_value"])


class RegistrationForm(UserCreationForm):
    name = forms.CharField(
        label="Name", max_length=120, widget=forms.TextInput(attrs={"placeholder": "Dein Name"})
    )
    email = forms.EmailField(
        label="E-Mail", widget=forms.EmailInput(attrs={"placeholder": "you@example.com"})
    )

    class Meta:
        model = User
        fields = ["name", "email", "password1", "password2"]

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if (
            User.objects.filter(username__iexact=email).exists()
            or User.objects.filter(email__iexact=email).exists()
        ):
            raise forms.ValidationError("Diese E-Mail-Adresse ist bereits registriert.")
        return email

    def save(self, commit=True):
        user = super().save(commit=False)
        name = self.cleaned_data["name"].strip()
        email = self.cleaned_data["email"].strip().lower()
        user.username = email
        user.email = email
        user.first_name = name
        if commit:
            user.save()
            Profile.objects.create(user=user, display_name=name, email_confirmation_pending=True)
        return user


class PublicContactForm(forms.Form):
    """Public contact form, linked from the legal notice on yfserver.de."""

    name = forms.CharField(
        label="Name", max_length=100, widget=forms.TextInput(attrs={"autocomplete": "name"})
    )
    email = forms.EmailField(
        label="E-Mail", max_length=200, widget=forms.EmailInput(attrs={"autocomplete": "email"})
    )
    message = forms.CharField(
        label="Nachricht", min_length=10, max_length=5000, widget=forms.Textarea(attrs={"rows": 7})
    )


class ProfileForm(forms.ModelForm):
    class Meta:
        model = Profile
        fields = ["display_name", "profile_image"]
        labels = {
            "display_name": "Name",
            "profile_image": "Profilbild",
        }
        widgets = {
            "display_name": forms.TextInput(attrs={"placeholder": "Dein Name"}),
            "profile_image": forms.ClearableFileInput(attrs={"accept": PROFILE_IMAGE_ACCEPT}),
        }

    def clean_profile_image(self):
        image = self.cleaned_data.get("profile_image")
        if image and hasattr(image, "content_type"):
            try:
                validate_profile_image_file(image)
            except forms.ValidationError:
                raise
            except Exception as error:
                raise forms.ValidationError("Das Profilbild konnte nicht geprüft werden.") from error
        return image

    def save(self, commit=True):
        old_image_name = ""
        if self.instance.pk:
            old_image_name = (
                Profile.objects.filter(pk=self.instance.pk).values_list("profile_image", flat=True).first()
                or ""
            )

        profile = super().save(commit=commit)
        new_image_name = getattr(profile.profile_image, "name", "") or ""

        if commit and old_image_name and old_image_name != new_image_name:
            default_storage.delete(old_image_name)

        return profile


class AppearanceForm(forms.ModelForm):
    class Meta:
        model = Profile
        fields = ["theme"]
        widgets = {"theme": forms.RadioSelect()}


class RegionPreferencesForm(forms.ModelForm):
    FIELD_FALLBACKS = {
        "date_format": "de_numeric",
        "time_format": "24h",
        "timezone_name": "Europe/Berlin",
    }

    class Meta:
        model = Profile
        fields = ["date_format", "time_format", "timezone_name"]
        labels = {
            "date_format": "Datumsformat",
            "time_format": "Zeitformat",
            "timezone_name": "Zeitzone",
        }
        widgets = {
            "date_format": forms.Select(attrs={"class": "region-select"}),
            "time_format": forms.Select(attrs={"class": "region-select"}),
            "timezone_name": forms.Select(attrs={"class": "region-select"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field_name in self.FIELD_FALLBACKS:
            self.fields[field_name].required = False

    def _clean_optional_region_field(self, field_name):
        value = self.cleaned_data.get(field_name)
        if value:
            return value
        return getattr(self.instance, field_name, "") or self.FIELD_FALLBACKS[field_name]

    def clean_date_format(self):
        return self._clean_optional_region_field("date_format")

    def clean_time_format(self):
        return self._clean_optional_region_field("time_format")

    def clean_timezone_name(self):
        return self._clean_optional_region_field("timezone_name")


class NotificationPreferencesForm(forms.ModelForm):
    class Meta:
        model = Profile
        fields = [
            "notify_email",
            "notify_reminders",
            "notify_desktop",
            "notification_quiet_hours_enabled",
            "notification_quiet_start",
            "notification_quiet_end",
            "weekly_summary",
        ]
        labels = {
            "notify_email": "E-Mail Benachrichtigungen",
            "notify_reminders": "Erinnerungen",
            "notify_desktop": "Web-Push-Zustellung",
            "notification_quiet_hours_enabled": "Web-Push-Ruhezeit",
            "notification_quiet_start": "Beginn",
            "notification_quiet_end": "Ende",
            "weekly_summary": "Wöchentliche Zusammenfassung",
        }
        widgets = {
            "notify_email": forms.CheckboxInput(),
            "notify_reminders": forms.CheckboxInput(),
            "notify_desktop": forms.CheckboxInput(),
            "notification_quiet_hours_enabled": forms.CheckboxInput(),
            "notification_quiet_start": forms.TimeInput(
                format="%H:%M",
                attrs={"type": "time"},
            ),
            "notification_quiet_end": forms.TimeInput(
                format="%H:%M",
                attrs={"type": "time"},
            ),
            "weekly_summary": forms.CheckboxInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field_name in [
            "notify_email",
            "notify_reminders",
            "notify_desktop",
            "notification_quiet_hours_enabled",
            "weekly_summary",
        ]:
            self.fields[field_name].required = False
        self.fields["notification_quiet_start"].required = False
        self.fields["notification_quiet_end"].required = False

    def clean_notification_quiet_start(self):
        return (
            self.cleaned_data.get("notification_quiet_start")
            or self.instance.notification_quiet_start
            or time(22, 0)
        )

    def clean_notification_quiet_end(self):
        return (
            self.cleaned_data.get("notification_quiet_end")
            or self.instance.notification_quiet_end
            or time(7, 0)
        )

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get("notification_quiet_hours_enabled") and cleaned_data.get(
            "notification_quiet_start"
        ) == cleaned_data.get("notification_quiet_end"):
            self.add_error(
                "notification_quiet_end",
                "Beginn und Ende der Ruhezeit müssen unterschiedlich sein.",
            )
        return cleaned_data


class WeatherPreferencesForm(forms.ModelForm):
    class Meta:
        model = Profile
        fields = ["weather_default_city"]
        labels = {"weather_default_city": "Standard-Wetterort"}
        widgets = {
            "weather_default_city": forms.TextInput(
                attrs={
                    "placeholder": "z. B. Bünde,de",
                    "autocomplete": "address-level2",
                }
            ),
        }

    def clean_weather_default_city(self):
        return self.cleaned_data.get("weather_default_city", "").strip()


class AssistantPermissionsForm(forms.Form):
    """One choice per area of assistant_permissions.AREAS: what AI assistants may do there."""

    def __init__(self, *args, profile, **kwargs):
        super().__init__(*args, auto_id="assistant_%s", **kwargs)
        self.profile = profile
        levels = area_levels(profile)
        for area, spec in AREAS.items():
            self.fields[area] = forms.ChoiceField(
                label=spec["label"], choices=area_choices(area), initial=levels[area]
            )

    def save(self):
        set_area_levels(self.profile, {**area_levels(self.profile), **self.cleaned_data})


class LoginAlertsForm(forms.ModelForm):
    class Meta:
        model = Profile
        fields = ["login_alerts"]
        labels = {"login_alerts": "E-Mail bei Anmeldung"}


class NotificationCategoryPreferencesForm(forms.Form):
    CHANNELS = (
        ("inbox", "Inbox", "inbox_enabled"),
        ("email", "E-Mail", "email_enabled"),
        ("web_push", "Web Push", "web_push_enabled"),
    )

    def __init__(self, *args, user, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        saved_preferences = {
            preference.category: preference for preference in NotificationPreference.objects.filter(user=user)
        }
        self.category_rows = []
        for category in CATEGORY_DEFINITIONS:
            preference = saved_preferences.get(category["key"])
            channel_fields = []
            for channel_key, channel_label, model_field in self.CHANNELS:
                field_name = f"notification_{category['key']}_{channel_key}"
                self.fields[field_name] = forms.BooleanField(
                    label=f"{category['label']}: {channel_label}",
                    required=False,
                    initial=getattr(preference, model_field, True),
                )
                channel_fields.append(
                    {
                        "key": channel_key,
                        "label": channel_label,
                        "field": self[field_name],
                    }
                )
            self.category_rows.append({**category, "channels": channel_fields})

    @property
    def matrix_present(self):
        return not self.is_bound or self.data.get("notification_matrix_present") == "1"

    def save(self):
        if not self.is_valid() or not self.matrix_present:
            return
        for category in CATEGORY_DEFINITIONS:
            values = {
                model_field: self.cleaned_data[f"notification_{category['key']}_{channel_key}"]
                for channel_key, _channel_label, model_field in self.CHANNELS
            }
            NotificationPreference.objects.update_or_create(
                user=self.user,
                category=category["key"],
                defaults=values,
            )


class StorageLimitForm(forms.ModelForm):
    class Meta:
        model = SystemSettings
        fields = ["user_storage_limit_mb"]
        labels = {"user_storage_limit_mb": "Speicherlimit pro Nutzer (MB)"}
        help_texts = {
            "user_storage_limit_mb": "0 bedeutet kein Limit. Liegt jemand schon darüber, bleiben seine "
            "Dateien erhalten, neue Uploads werden aber abgelehnt."
        }


class MessageForm(forms.ModelForm):
    attachment = forms.FileField(label="Anhang", required=False)
    voice_duration = forms.IntegerField(required=False, min_value=0, max_value=CHAT_VOICE_MAX_SECONDS)
    # "Später senden": local wall-clock time of the sender (the request runs in their timezone).
    send_at = forms.DateTimeField(
        label="Senden am",
        required=False,
        input_formats=["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"],
    )

    class Meta:
        model = ChatMessage
        fields = ["body"]
        labels = {"body": "Nachricht"}
        widgets = {
            "body": forms.Textarea(
                attrs={
                    "placeholder": "Nachricht schreiben ...",
                    "aria-label": "Nachricht",
                    "autocomplete": "off",
                    "rows": 1,
                }
            )
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields["body"].required = False

    def clean_body(self):
        return self.cleaned_data["body"].strip()

    def clean_attachment(self):
        upload = self.cleaned_data.get("attachment")
        if upload:
            self.attachment_kind = validate_chat_upload(upload)
            ensure_storage_available(self.user, upload.size)
        return upload

    def clean(self):
        cleaned_data = super().clean()
        if not cleaned_data.get("body") and not cleaned_data.get("attachment"):
            raise forms.ValidationError("Bitte gib eine Nachricht ein oder füge einen Anhang hinzu.")
        send_at = cleaned_data.get("send_at")
        if send_at:
            now = timezone.now()
            if cleaned_data.get("attachment"):
                self.add_error("send_at", "Nur Textnachrichten können geplant werden, keine Anhänge.")
            elif not cleaned_data.get("body"):
                self.add_error("send_at", "Bitte gib die Nachricht ein, die später gesendet werden soll.")
            elif send_at < now + SCHEDULE_MIN_LEAD:
                self.add_error(
                    "send_at", "Der Sendezeitpunkt muss mindestens eine Minute in der Zukunft liegen."
                )
            elif send_at > now + SCHEDULE_MAX_AHEAD:
                self.add_error("send_at", "Nachrichten lassen sich höchstens ein Jahr im Voraus planen.")
        return cleaned_data


class ChatPollForm(forms.Form):
    question = forms.CharField(
        label="Frage",
        max_length=ChatPoll._meta.get_field("question").max_length,
        widget=forms.TextInput(attrs={"placeholder": "Was möchtest du fragen?", "autocomplete": "off"}),
    )
    allows_multiple = forms.BooleanField(label="Mehrere Antworten erlauben", required=False)

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("auto_id", "id_poll_%s")
        super().__init__(*args, **kwargs)

    def clean_question(self):
        return self.cleaned_data["question"].strip()

    def clean(self):
        cleaned_data = super().clean()
        raw_options = self.data.getlist("option") if hasattr(self.data, "getlist") else []
        max_length = ChatPollOption._meta.get_field("text").max_length
        options = []
        seen = set()
        for raw_option in raw_options:
            text = " ".join(str(raw_option).split())
            if not text:
                continue
            if len(text) > max_length:
                raise forms.ValidationError(f"Eine Antwort darf höchstens {max_length} Zeichen lang sein.")
            if text.casefold() in seen:
                continue
            seen.add(text.casefold())
            options.append(text)
        if len(options) < ChatPoll.MIN_OPTIONS:
            raise forms.ValidationError("Gib mindestens zwei verschiedene Antworten an.")
        if len(options) > ChatPoll.MAX_OPTIONS:
            raise forms.ValidationError(f"Eine Umfrage hat höchstens {ChatPoll.MAX_OPTIONS} Antworten.")
        cleaned_data["options"] = options
        return cleaned_data


class ConversationStartForm(forms.Form):
    recipient = forms.ModelMultipleChoiceField(
        label="Kontakt(e)",
        queryset=User.objects.none(),
        widget=forms.CheckboxSelectMultiple,
    )
    title = forms.CharField(
        label="Gruppenname (optional)",
        max_length=140,
        required=False,
        widget=forms.TextInput(
            attrs={"placeholder": "z. B. Familie oder Projektteam", "autocomplete": "off"}
        ),
    )
    body = forms.CharField(
        label="Erste Nachricht",
        max_length=4000,
        required=False,
        widget=forms.Textarea(
            attrs={
                "placeholder": "Optionale erste Nachricht ...",
                "rows": 3,
            }
        ),
    )

    def __init__(self, *args, user=None, **kwargs):
        kwargs.setdefault("auto_id", "id_start_%s")  # shares the page with the compose form
        super().__init__(*args, **kwargs)
        users = (
            User.objects.filter(is_active=True)
            .exclude(pk=getattr(user, "pk", None))
            .order_by("first_name", "email", "username")
        )
        self.fields["recipient"].queryset = users

    def clean_body(self):
        return self.cleaned_data.get("body", "").strip()


class CalendarReminderForm(forms.ModelForm):
    due_at = forms.DateTimeField(
        label="Fällig am",
        required=False,
        input_formats=["%Y-%m-%dT%H:%M"],
        widget=forms.DateTimeInput(
            attrs={
                "type": "datetime-local",
                "autocomplete": "off",
            },
            format="%Y-%m-%dT%H:%M",
        ),
    )

    class Meta:
        model = CalendarReminder
        fields = ["title", "due_at"]
        labels = {"title": "Neue Erinnerung"}
        widgets = {
            "title": forms.TextInput(
                attrs={
                    "placeholder": "Neue Erinnerung",
                    "autocomplete": "off",
                }
            )
        }

    def __init__(self, *args, **kwargs):
        # Shares the calendar page with the event dialogs, which also have a "title" field.
        kwargs.setdefault("auto_id", "id_reminder_%s")
        super().__init__(*args, **kwargs)

    def clean_title(self):
        return self.cleaned_data["title"].strip()


class TaskForm(forms.ModelForm):
    due_at = forms.DateTimeField(
        label="Fällig am",
        required=False,
        input_formats=["%Y-%m-%dT%H:%M"],
        widget=forms.DateTimeInput(
            attrs={
                "type": "datetime-local",
                "autocomplete": "off",
            },
            format="%Y-%m-%dT%H:%M",
        ),
    )
    start_date = forms.DateField(
        label="Start",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        input_formats=["%Y-%m-%d"],
    )
    task_list = forms.ModelChoiceField(
        label="Projekt",
        queryset=TaskList.objects.none(),
        required=False,
        empty_label="Eingang (kein Projekt)",
    )
    kind = forms.ChoiceField(
        label="Typ",
        choices=Task.KIND_CHOICES,
        required=False,
        initial=Task.KIND_TASK,
        widget=IconSelect("kind"),
    )
    epic = forms.ModelChoiceField(
        label="Epic",
        queryset=Task.objects.none(),
        required=False,
        empty_label="Kein Epic",
    )
    component = forms.ModelChoiceField(
        label="Komponente",
        queryset=ProjectComponent.objects.none(),
        required=False,
        empty_label="Keine Komponente",
    )
    parent = forms.ModelChoiceField(
        label="Übergeordnete Aufgabe",
        queryset=Task.objects.none(),
        required=False,
        widget=forms.HiddenInput(),
    )
    labels = forms.ModelMultipleChoiceField(
        label="Labels",
        queryset=TaskLabel.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    assignee = forms.ModelChoiceField(
        label="Zuweisen an",
        queryset=User.objects.none(),
        required=False,
        empty_label="Niemand",
        widget=PersonSelect(),
    )
    note = forms.ModelChoiceField(
        label="Verknüpfte Notiz",
        queryset=Note.objects.none(),
        required=False,
        empty_label="Keine",
    )
    # Not a model field: saved as TaskShare rows through save_shares() after the task is saved.
    shared_with = forms.ModelMultipleChoiceField(
        label="Teilen mit",
        queryset=User.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    # Declared explicitly (rather than left to ModelForm auto-generation) so Django doesn't
    # prepend its own blank "---------" choice alongside the model's own "Keine" option.
    priority = forms.ChoiceField(
        label="Priorität",
        choices=Task.PRIORITY_CHOICES,
        required=False,
        initial=Task.PRIORITY_NONE,
        widget=IconSelect("priority"),
    )
    recurrence_rule = forms.ChoiceField(
        label="Wiederholung", choices=Task.RECURRENCE_CHOICES, required=False, initial=Task.RECURRENCE_NONE
    )
    # Optional so the inline "add subtask" quick form, which leaves these out, still validates.
    recurrence_interval = forms.IntegerField(
        label="Alle", required=False, min_value=1, max_value=Task.RECURRENCE_MAX_INTERVAL, initial=1
    )
    recurrence_weekdays = forms.MultipleChoiceField(
        label="An Wochentagen",
        choices=[(str(day), label) for day, label in enumerate(WEEKDAY_SHORT)],
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    recurrence_until = forms.DateField(
        label="Endet am",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        input_formats=["%Y-%m-%d"],
    )
    recurrence_count = forms.IntegerField(label="Noch … Mal", required=False, min_value=1, max_value=999)
    story_points = forms.IntegerField(
        label="Story Points",
        required=False,
        min_value=0,
        max_value=Task.STORY_POINT_MAX,
        # Any whole number up to STORY_POINT_MAX (LUNORA-117); empty means not estimated.
        widget=forms.NumberInput(attrs={"placeholder": "–", "inputmode": "numeric"}),
    )

    class Meta:
        model = Task
        fields = [
            "title",
            "description",
            "due_at",
            "start_date",
            "task_list",
            "kind",
            "epic",
            "component",
            "parent",
            "priority",
            "story_points",
            "labels",
            "recurrence_rule",
            "recurrence_interval",
            "recurrence_weekdays",
            "recurrence_until",
            "recurrence_count",
            "assignee",
            "note",
        ]
        labels = {"title": "Neue Aufgabe", "description": "Beschreibung"}
        widgets = {
            "title": forms.TextInput(
                attrs={
                    "placeholder": "Neue Aufgabe, z. B. „Bericht abgeben Freitag 14 Uhr !hoch“",
                    "autocomplete": "off",
                }
            ),
            "description": forms.Textarea(attrs={"rows": 3, "placeholder": "Details, Links, Notizen …"}),
        }

    # Off for imported rows (LUNORA-103): their titles are taken as they are.
    parse_quick_add = True

    # Where a new ticket can start (the create dialog, a board column); done needs _apply_task_status.
    STAGE_CHOICES = [(value, name) for value, name in Task.STATUS_CHOICES if value != Task.STATUS_DONE]

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.quick_add_result = None
        if user is not None:
            self.fields["task_list"].queryset = TaskList.objects.filter(owner=user)
            self.fields["task_list"].label_from_instance = lambda project: f"{project.name} ({project.key})"
            self.fields["epic"].queryset = (
                Task.objects.filter(user=user, kind=Task.KIND_EPIC, task_list__isnull=False, is_done=False)
                .exclude(pk=self.instance.pk)
                .select_related("task_list")
                .order_by("task_list__position", "number")
            )
            self.fields["epic"].label_from_instance = lambda epic: f"{epic.key} {epic.title}"
            self.fields["component"].queryset = ProjectComponent.objects.filter(
                project__owner=user
            ).select_related("project", "default_assignee")
            # A parent must itself be a top-level task, which caps subtasks at one level deep.
            self.fields["parent"].queryset = Task.objects.filter(user=user, parent__isnull=True)
            self.fields["labels"].queryset = TaskLabel.objects.filter(owner=user)
            self.fields["assignee"].queryset = (
                User.objects.filter(is_active=True)
                .select_related("profile")
                .order_by("first_name", "email", "username")
            )
            self.fields["assignee"].label_from_instance = display_name
            self.fields["assignee"].widget.attrs["data-person-self"] = str(user.pk)
            self.fields["shared_with"].queryset = self.fields["assignee"].queryset.exclude(pk=user.pk)
            self.fields["shared_with"].label_from_instance = display_name
            self.fields["note"].queryset = linkable_notes(user)
            self.fields["note"].label_from_instance = note_title
        if self.instance.pk and not self.is_bound:
            self.initial["shared_with"] = list(self.instance.shares.values_list("user_id", flat=True))
            self.initial["recurrence_weekdays"] = self.instance.recurrence_weekdays.split(",")

    def clean_recurrence_interval(self):
        return self.cleaned_data.get("recurrence_interval") or 1

    def clean(self):
        cleaned_data = super().clean()
        # Only the ticket dialogs send story points (LUNORA-95); a form without the field, such as the
        # task page's, keeps the estimate instead of clearing it.
        if self.is_bound and "story_points" not in self.data and self.instance.pk:
            cleaned_data["story_points"] = self.instance.story_points
        # Points count for the sprint's stories, tasks and bugs: an epic or a subtask carries none, or
        # sprint sums would count the same work twice.
        if cleaned_data.get("kind") == Task.KIND_EPIC or cleaned_data.get("parent"):
            cleaned_data["story_points"] = None
        # Weekdays only mean something for weekly tasks; stored sorted as "0,3".
        weekdays = cleaned_data.get("recurrence_weekdays") or []
        if cleaned_data.get("recurrence_rule") != "WEEKLY":
            weekdays = []
        cleaned_data["recurrence_weekdays"] = ",".join(sorted(weekdays))
        if cleaned_data.get("recurrence_rule") in {None, "", Task.RECURRENCE_NONE}:
            cleaned_data["recurrence_until"] = None
            cleaned_data["recurrence_count"] = None
        start_date, due_at = cleaned_data.get("start_date"), cleaned_data.get("due_at")
        if start_date and due_at and start_date > due_at.date():
            self.add_error("start_date", "Der Start muss am oder vor der Fälligkeit liegen.")
        # Partial POSTs (quick forms) leave the type out: keep the task's own, or a plain task.
        cleaned_data["kind"] = cleaned_data.get("kind") or self.instance.kind or Task.KIND_TASK
        parent = cleaned_data.get("parent")
        if parent:
            # Subtasks live in their parent's project (Task.save) and belong to no epic of their own.
            cleaned_data["task_list"] = parent.task_list
            cleaned_data["kind"] = Task.KIND_TASK
            cleaned_data["epic"] = None
            if self.instance.pk is None and "assignee" not in self.data and parent.assignee_id:
                cleaned_data["assignee"] = parent.assignee
        epic = cleaned_data.get("epic")
        if epic:
            if cleaned_data["kind"] == Task.KIND_EPIC:
                self.add_error("epic", "Ein Epic kann nicht zu einem anderen Epic gehören.")
            elif epic.task_list_id != getattr(cleaned_data.get("task_list"), "pk", None):
                self.add_error("epic", "Das Epic gehört zu einem anderen Projekt.")
        component = cleaned_data.get("component")
        if component:
            if component.project_id != getattr(cleaned_data.get("task_list"), "pk", None):
                self.add_error("component", "Die Komponente gehört zu einem anderen Projekt.")
            elif (
                self.instance.pk is None
                and not parent
                and not cleaned_data.get("assignee")
                and component.default_assignee_id
                and component.default_assignee.is_active
            ):
                # A new ticket goes to the component's default assignee unless someone was picked.
                cleaned_data["assignee"] = component.default_assignee
        # Only new tasks read their title as quick-add text; editing keeps the title as typed.
        if (
            self.parse_quick_add
            and self.instance.pk is None
            and self.user is not None
            and cleaned_data.get("title")
        ):
            self._apply_quick_add(cleaned_data)
        return cleaned_data

    def save_shares(self, task):
        """Sync the task's shares with the ticked people; returns the newly added share rows."""
        return update_task_shares(task, self.cleaned_data.get("shared_with") or [])

    def _apply_quick_add(self, cleaned_data):
        """Take a due date/time, priority and labels from the title ("Bericht Freitag 14 Uhr !hoch #arbeit").
        Fields filled in explicitly win over what the title says."""
        now = localtime_for_user(profile_or_user=self.user)
        result = parse_quick_add(
            cleaned_data["title"],
            today=now.date(),
            now_time=now.time().replace(tzinfo=None),
            labels={label.name.lower(): label for label in self.fields["labels"].queryset},
        )
        if not result.found_anything:
            return
        cleaned_data["title"] = result.title
        if result.due_date and not cleaned_data.get("due_at"):
            cleaned_data["due_at"] = datetime.combine(
                result.due_date, result.due_time or DEFAULT_DUE_TIME, tzinfo=get_user_zoneinfo(self.user)
            )
        if result.priority and cleaned_data.get("priority") in {None, "", Task.PRIORITY_NONE}:
            cleaned_data["priority"] = result.priority
        if result.labels:
            chosen = list(cleaned_data.get("labels") or [])
            cleaned_data["labels"] = chosen + [label for label in result.labels if label not in chosen]
        self.quick_add_result = result


# Fields the ticket page changes one at a time in its details (LUNORA-51).
INLINE_TICKET_FIELDS = (
    "title",
    "description",
    "priority",
    "kind",
    "epic",
    "component",
    "assignee",
    "story_points",
    "due_at",
    "labels",
)


def task_form_data(task, user):
    """The task's current values as TaskForm POST data, so one field can be changed and the whole
    form validated and saved as the edit dialog does (a field left out would be cleared)."""
    from django.http import QueryDict

    form = TaskForm(instance=task, user=user)
    data = QueryDict(mutable=True)
    for bound in form:
        value = bound.value()
        if value is None:
            continue
        if isinstance(value, (list, tuple)):
            data.setlist(bound.name, [str(item) for item in value if item not in (None, "")])
        elif hasattr(value, "strftime"):
            data[bound.name] = bound.field.widget.format_value(value)
        else:
            data[bound.name] = str(value)
    return data


def inline_ticket_form(task, user):
    """The TaskForm whose fields the ticket page's details render one by one (own ids, own labels,
    epics of the ticket's project only, sent as soon as they change)."""
    form = TaskForm(instance=task, user=user, auto_id="id_inline_%s")
    form.fields["epic"].queryset = form.fields["epic"].queryset.filter(task_list_id=task.task_list_id)
    form.fields["component"].queryset = form.fields["component"].queryset.filter(project_id=task.task_list_id)
    form.fields["kind"].choices = [choice for choice in Task.KIND_CHOICES if choice[0] != Task.KIND_EPIC]
    names = {
        "priority": "Priorität",
        "kind": "Typ",
        "epic": "Epic",
        "component": "Komponente",
        "assignee": "Bearbeiter",
        "story_points": "Story Points",
    }
    for name, label in names.items():
        form.fields[name].widget.attrs.update({"aria-label": label, "data-submit-on-change": ""})
    form.fields["due_at"].widget.attrs.update({"aria-label": "Fällig am"})
    return form


class TaskRescheduleForm(forms.Form):
    """A task dropped onto a calendar day; due_time only comes with a drop onto the week's time grid."""

    task_id = forms.IntegerField(min_value=1)
    due_date = forms.DateField(input_formats=["%Y-%m-%d"])
    due_time = forms.TimeField(required=False, input_formats=["%H:%M"])


class CalendarEventMoveForm(forms.Form):
    """An event dragged in the calendar: dropped onto a day, onto the time grid (start_minute), or its
    bottom edge stretched on the time grid (end_minute), each counted in minutes after midnight."""

    event_id = forms.IntegerField(min_value=1)
    date = forms.DateField(input_formats=["%Y-%m-%d"])
    start_minute = forms.IntegerField(required=False, min_value=0, max_value=24 * 60 - 1)
    end_minute = forms.IntegerField(required=False, min_value=1, max_value=24 * 60)


class TaskListForm(forms.ModelForm):
    # Checked by create_task_list, which also refuses an empty one.
    repository = forms.CharField(
        label="GitHub-Repository",
        required=False,
        max_length=200,
        widget=forms.TextInput(
            attrs={
                "placeholder": "besitzer/repository",
                "autocomplete": "off",
                "spellcheck": "false",
                "required": True,
            }
        ),
    )
    # Checked by create_task_list; empty means one is made from the name.
    key = forms.CharField(
        label="Schlüssel",
        required=False,
        max_length=10,
        widget=forms.TextInput(
            attrs={
                "placeholder": "Schlüssel, z. B. LUNORA",
                "autocomplete": "off",
                "autocapitalize": "characters",
            }
        ),
    )

    class Meta:
        model = TaskList
        fields = ["name", "color", "image"]
        labels = {"name": "Projektname", "color": "Farbe", "image": "Bild"}
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "Neues Projekt …", "autocomplete": "off"}),
            "image": forms.FileInput(attrs={"accept": PROFILE_IMAGE_ACCEPT}),
        }

    def __init__(self, *args, **kwargs):
        # The tasks page also renders the label form, which has a "name" field too.
        kwargs.setdefault("auto_id", "id_list_%s")
        super().__init__(*args, **kwargs)


class DocSpaceForm(forms.ModelForm):
    class Meta:
        model = DocSpace
        fields = ["name", "description", "color"]
        labels = {"name": "Name", "description": "Beschreibung (optional)", "color": "Farbe"}
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "z. B. Heimserver", "autocomplete": "off"}),
            "description": forms.TextInput(attrs={"autocomplete": "off"}),
            "color": IconSelect("tone"),
        }


class DocPageForm(forms.Form):
    """The "Neue Seite" dialog of the documentation area."""

    title = forms.CharField(
        label="Titel",
        required=False,
        max_length=200,
        widget=forms.TextInput(attrs={"placeholder": "Leer lassen für den Namen der Vorlage"}),
    )
    location = forms.ChoiceField(label="Wo?")
    template = forms.ChoiceField(
        label="Vorlage",
        required=False,
        choices=[(key, label) for key, (label, _text) in docs.TEMPLATES.items()],
    )
    # Only shown for the changelog template (docs.css).
    release = forms.ModelChoiceField(
        label="Aus Release füllen",
        required=False,
        queryset=Release.objects.none(),
        empty_label="Ohne Release",
    )

    def __init__(self, *args, user, **kwargs):
        kwargs.setdefault("auto_id", "id_doc_%s")
        super().__init__(*args, **kwargs)
        self.fields["location"].choices = docs.location_choices(user)
        self.fields["release"].queryset = (
            Release.objects.filter(task_list__owner=user)
            .select_related("task_list")
            .order_by("task_list__name", "-release_date", "-id")
        )
        self.fields["release"].label_from_instance = lambda release: f"{release.task_list.name} {release}"

    def clean_template(self):
        return self.cleaned_data["template"] or "blank"


class CalendarSubscriptionForm(forms.ModelForm):
    class Meta:
        model = CalendarSubscription
        fields = ["name", "url", "color"]
        labels = {"name": "Name", "url": "Geheime iCal-Adresse", "color": "Farbe"}
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "z. B. Privat", "autocomplete": "off"}),
            "url": forms.TextInput(
                attrs={
                    "placeholder": "https://… oder webcal://…",
                    "inputmode": "url",
                    "autocomplete": "off",
                    "spellcheck": "false",
                }
            ),
        }

    def __init__(self, *args, user, **kwargs):
        # The settings page has other forms with a "name" field.
        kwargs.setdefault("auto_id", "id_subscription_%s")
        super().__init__(*args, **kwargs)
        self.user = user

    def clean_url(self):
        try:
            return normalize_url(self.cleaned_data["url"])
        except SubscriptionError as error:
            raise forms.ValidationError(str(error)) from None

    def clean(self):
        cleaned_data = super().clean()
        if (
            CalendarSubscription.objects.filter(user=self.user, google_connection=None).count()
            >= MAX_SUBSCRIPTIONS
        ):
            raise forms.ValidationError(f"Du kannst höchstens {MAX_SUBSCRIPTIONS} Kalender abonnieren.")
        return cleaned_data

    def save(self, commit=True):
        self.instance.user = self.user
        return super().save(commit=commit)


class CalendarSubscriptionStyleForm(forms.ModelForm):
    """Name, color and icon of an existing subscription, edited from the calendar page."""

    class Meta:
        model = CalendarSubscription
        fields = ["name", "color", "icon"]


class CountdownForm(forms.ModelForm):
    class Meta:
        model = Countdown
        fields = ["title", "date"]
        labels = {"title": "Wofür", "date": "Datum"}
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": "z. B. Konzert", "autocomplete": "off"}),
            "date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }

    def __init__(self, *args, today=None, **kwargs):
        # The bookmark form on the same page has a "title" field too.
        kwargs.setdefault("auto_id", "countdown_%s")
        super().__init__(*args, **kwargs)
        self.today = today

    def clean_date(self):
        date = self.cleaned_data["date"]
        if self.today and date < self.today:
            raise forms.ValidationError("Das Datum liegt in der Vergangenheit.")
        return date


class BookmarkForm(forms.ModelForm):
    url = forms.URLField(
        label="Adresse",
        max_length=500,
        assume_scheme="https",
        # A text input, so "example.com" passes the browser and assume_scheme can add https://.
        widget=forms.TextInput(
            attrs={"placeholder": "example.com", "inputmode": "url", "autocomplete": "off"}
        ),
    )

    tags = forms.CharField(
        label="Tags",
        required=False,
        max_length=300,
        widget=forms.TextInput(attrs={"placeholder": "z. B. arbeit finanzen", "autocomplete": "off"}),
    )

    class Meta:
        model = Bookmark
        fields = ["title", "url", "tags"]
        labels = {"title": "Name"}
        widgets = {
            "title": forms.TextInput(
                attrs={"placeholder": "Leer lassen für den Seitentitel", "autocomplete": "off"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # A blank name is filled from the page's title (or its host) when saving.
        self.fields["title"].required = False
        if self.instance.pk:
            self.fields["tags"].initial = self.instance.tags

    def clean_tags(self):
        return normalize_tags(self.cleaned_data["tags"])

    def clean_url(self):
        # URLField also accepts ftp:// etc.; links on the dashboard stay plain web links.
        url = self.cleaned_data["url"]
        if not url.lower().startswith(("http://", "https://")):
            raise forms.ValidationError("Nur http- und https-Adressen sind erlaubt.")
        return url


class HabitForm(forms.ModelForm):
    class Meta:
        model = Habit
        fields = ["title", "cadence", "color", "reminder_time"]
        labels = {
            "title": "Gewohnheit",
            "cadence": "Rhythmus",
            "color": "Farbe",
            "reminder_time": "Erinnerung um",
        }
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": "z. B. 10 Minuten lesen", "autocomplete": "off"}),
            "reminder_time": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
        }


class HabitReminderForm(forms.ModelForm):
    class Meta:
        model = Habit
        fields = ["reminder_time"]
        widgets = {"reminder_time": forms.TimeInput(attrs={"type": "time"}, format="%H:%M")}


class ShoppingItemForm(forms.ModelForm):
    class Meta:
        model = ShoppingItem
        fields = ["name", "quantity"]
        labels = {"name": "Artikel", "quantity": "Menge"}
        widgets = {
            "name": forms.TextInput(
                attrs={
                    "placeholder": "z. B. Milch",
                    "autocomplete": "off",
                    "role": "combobox",
                    "aria-autocomplete": "list",
                    "aria-expanded": "false",
                    "aria-controls": "shopping-suggestions",
                }
            ),
            "quantity": forms.TextInput(attrs={"placeholder": "optional", "autocomplete": "off"}),
        }


class VocabularyListForm(forms.ModelForm):
    class Meta:
        model = VocabularyList
        fields = ["title", "source_language", "target_language"]
        labels = {
            "title": "Titel",
            "source_language": "Sprache der Begriffe",
            "target_language": "Übersetzung in",
        }
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": "z. B. Englisch Unit 3", "autocomplete": "off"}),
        }


class VocabularyCardForm(forms.ModelForm):
    class Meta:
        model = VocabularyCard
        fields = ["term", "translation", "note"]
        labels = {"term": "Begriff", "translation": "Übersetzung", "note": "Notiz / Beispielsatz"}
        widgets = {
            "term": forms.TextInput(attrs={"autocomplete": "off"}),
            "translation": forms.TextInput(attrs={"autocomplete": "off"}),
            "note": forms.TextInput(attrs={"autocomplete": "off", "placeholder": "optional"}),
        }


def _parse_decimal(raw):
    """German or English decimal text ("1.234,50", "1234.50", "1,5") as a Decimal, or None."""
    raw = (raw or "").strip().replace("€", "").replace(" ", "")
    if "," in raw:
        raw = raw.replace(".", "").replace(",", ".")
    try:
        value = Decimal(raw)
    except ArithmeticError:
        return None
    return value if value.is_finite() else None


def _parse_money(raw):
    """A euro amount between 0,01 € and 100.000 € with at most two decimals, else ValidationError."""
    amount = _parse_decimal(raw)
    if amount is None:
        raise forms.ValidationError("Bitte einen Betrag wie 12,50 eingeben.")
    if amount != amount.quantize(Decimal("0.01")):
        raise forms.ValidationError("Bitte einen Betrag mit höchstens zwei Nachkommastellen eingeben.")
    if not Decimal("0.01") <= amount <= Decimal("100000"):
        raise forms.ValidationError("Der Betrag muss zwischen 0,01 € und 100.000 € liegen.")
    return amount


class ExpenseForm(forms.Form):
    """One expense of a group; payer and participants are offered from the group's members only.

    `split_mode` "shares" and "amounts" read one `split_<user id>` field per ticked person;
    `cleaned_data["weights"]` then holds {user id: Decimal} (None for an equal split).
    """

    SPLIT_CHOICES = [("equal", "Gleich"), ("shares", "Nach Anteilen"), ("amounts", "Feste Beträge")]

    title = forms.CharField(
        label="Wofür",
        max_length=120,
        widget=forms.TextInput(attrs={"placeholder": "z. B. Wocheneinkauf", "autocomplete": "off"}),
    )
    amount = forms.CharField(
        label="Betrag in €",
        max_length=12,
        widget=forms.TextInput(attrs={"inputmode": "decimal", "placeholder": "0,00", "autocomplete": "off"}),
    )
    spent_on = forms.DateField(
        label="Datum",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        input_formats=["%Y-%m-%d"],
    )
    category = forms.ChoiceField(
        label="Kategorie", choices=Expense.CATEGORY_CHOICES, initial="other", required=False
    )
    paid_by = forms.ModelChoiceField(
        label="Bezahlt von", queryset=User.objects.none(), empty_label=None, widget=PersonSelect()
    )
    participants = forms.ModelMultipleChoiceField(
        label="Geteilt zwischen", queryset=User.objects.none(), widget=forms.CheckboxSelectMultiple
    )
    split_mode = forms.ChoiceField(
        label="Aufteilung", choices=SPLIT_CHOICES, initial="equal", required=False, widget=forms.RadioSelect
    )
    repeat_monthly = forms.BooleanField(label="Jeden Monat wiederholen", required=False)

    def __init__(self, *args, members=(), user=None, **kwargs):
        super().__init__(*args, **kwargs)
        member_ids = sorted(member.pk for member in members)
        queryset = User.objects.filter(pk__in=member_ids).select_related("profile").order_by("pk")
        for name in ("paid_by", "participants"):
            self.fields[name].queryset = queryset
            self.fields[name].label_from_instance = display_name
        names = {member.pk: display_name(member) for member in members}
        for member_id in member_ids:
            label = f"Anteil oder Betrag von {names[member_id]}"
            self.fields[f"split_{member_id}"] = forms.CharField(
                label=label,
                required=False,
                max_length=12,
                widget=forms.TextInput(
                    attrs={
                        "inputmode": "decimal",
                        "autocomplete": "off",
                        "class": "expense-split-input",
                        "aria-label": label,
                        "placeholder": "1",
                    }
                ),
            )
        self.member_ids = member_ids
        if not self.is_bound:
            self.initial.setdefault("paid_by", user.pk if user else None)
            self.initial.setdefault("participants", member_ids)
            self.initial.setdefault("spent_on", localtime_for_user(profile_or_user=user).date())

    def split_rows(self):
        """(participant checkbox, split field) per member, for the template."""
        checkboxes = {str(choice.data["value"]): choice for choice in self["participants"]}
        return [(checkboxes[str(pk)], self[f"split_{pk}"]) for pk in self.member_ids]

    def clean_title(self):
        return self.cleaned_data["title"].strip()

    def clean_amount(self):
        return _parse_money(self.cleaned_data["amount"])

    def clean_category(self):
        return self.cleaned_data["category"] or "other"

    def clean(self):
        cleaned = super().clean()
        cleaned["weights"] = None
        mode = cleaned.get("split_mode")
        participants = cleaned.get("participants")
        if mode not in ("shares", "amounts") or not participants:
            return cleaned
        weights = {}
        for person in participants:
            field = f"split_{person.pk}"
            raw = cleaned.get(field, "")
            if not raw.strip():
                self.add_error(field, "Bitte für jede ausgewählte Person einen Wert eintragen.")
                continue
            if mode == "amounts":
                try:
                    weights[person.pk] = _parse_money(raw)
                except forms.ValidationError as error:
                    self.add_error(field, error)
                continue
            share = _parse_decimal(raw)
            if (
                share is None
                or not Decimal("0") < share <= Decimal("1000")
                or share != share.quantize(Decimal("0.01"))
            ):
                self.add_error(field, "Anteile sind Zahlen wie 1, 2 oder 1,5.")
            else:
                weights[person.pk] = share
        if len(weights) < len(participants):
            return cleaned
        amount = cleaned.get("amount")
        if mode == "amounts" and amount is not None and sum(weights.values()) != amount:
            self.add_error(
                None,
                f"Die Beträge ergeben {euro(sum(weights.values()))}, die Ausgabe ist {euro(amount)}.",
            )
            return cleaned
        cleaned["weights"] = weights
        return cleaned


class RecipeForm(forms.ModelForm):
    servings = forms.IntegerField(
        label="Portionen", required=False, min_value=1, max_value=99, widget=forms.NumberInput()
    )
    ingredients = forms.CharField(
        label="Zutaten",
        required=False,
        max_length=5000,
        widget=forms.Textarea(
            attrs={
                "rows": 10,
                "placeholder": "Eine Zutat pro Zeile, z. B.\n200 g Mehl\n2 Eier\nFür die Soße:\n1 Becher Sahne",
            }
        ),
    )
    instructions = forms.CharField(
        label="Zubereitung", required=False, max_length=20000, widget=forms.Textarea(attrs={"rows": 12})
    )

    class Meta:
        model = Recipe
        fields = ["title", "servings", "ingredients", "instructions"]
        labels = {"title": "Titel"}
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": "z. B. Gemüselasagne", "autocomplete": "off"})
        }


class ContractForm(forms.ModelForm):
    amount = forms.DecimalField(
        label="Betrag", min_value=0, max_value=99_999_999, decimal_places=2, localize=True
    )
    term_months = forms.IntegerField(label="Mindestlaufzeit", required=False, min_value=1, max_value=240)
    renewal_months = forms.IntegerField(label="Verlängerung", min_value=1, max_value=60)
    notice_days = forms.IntegerField(label="Kündigungsfrist", min_value=0, max_value=365)
    remind_days = forms.IntegerField(label="Erinnern", min_value=1, max_value=90)

    class Meta:
        model = Contract
        fields = [
            "name",
            "provider",
            "category",
            "amount",
            "interval",
            "start_date",
            "term_months",
            "renewal_months",
            "notice_days",
            "remind_days",
            "notes",
        ]


class ContactForm(forms.ModelForm):
    birth_day = forms.IntegerField(label="Tag", required=False, min_value=1, max_value=31)
    birth_month = forms.IntegerField(label="Monat", required=False, min_value=1, max_value=12)
    birth_year = forms.IntegerField(label="Jahr", required=False, min_value=1900, max_value=2100)
    remind_days = forms.TypedChoiceField(
        label="Erinnern",
        choices=[("", "Nicht erinnern"), *Contact.REMIND_CHOICES],
        coerce=int,
        empty_value=None,
        required=False,
    )

    class Meta:
        model = Contact
        fields = [
            "name",
            "email",
            "phone",
            "address",
            "birth_day",
            "birth_month",
            "birth_year",
            "remind_days",
            "notes",
        ]

    def clean(self):
        cleaned = super().clean()
        try:
            clean_birthday(cleaned.get("birth_day"), cleaned.get("birth_month"), cleaned.get("birth_year"))
        except forms.ValidationError as error:
            self.add_error(None, error)
        return cleaned


class LoanForm(forms.ModelForm):
    class Meta:
        model = Loan
        fields = ["direction", "item", "person", "lent_on", "due_on", "notes"]

    def clean(self):
        cleaned = super().clean()
        lent_on, due_on = cleaned.get("lent_on"), cleaned.get("due_on")
        if lent_on and due_on and due_on < lent_on:
            self.add_error("due_on", "Die Rückgabe kann nicht vor dem Ausleihen liegen.")
        return cleaned


class NoteReminderForm(forms.Form):
    """The bell dialog's date and time, read in the user's own zone (UserTimezoneMiddleware)."""

    remind_at = forms.DateTimeField(input_formats=["%Y-%m-%dT%H:%M"])


class WishListForm(forms.ModelForm):
    class Meta:
        model = WishList
        fields = ["title"]
        labels = {"title": "Name der Liste"}
        widgets = {"title": forms.TextInput(attrs={"placeholder": "z. B. Geburtstag", "autocomplete": "off"})}


class WishListItemForm(forms.ModelForm):
    """The hand-corrected details of an item; the page fills them in again on "Aktualisieren"."""

    price = forms.DecimalField(
        label="Preis", required=False, min_value=0, max_value=99_999_999, decimal_places=2, localize=True
    )
    quantity = forms.IntegerField(label="Anzahl", min_value=0, max_value=99)
    target_price = forms.DecimalField(
        label="Preisalarm bei",
        required=False,
        min_value=0,
        max_value=99_999_999,
        decimal_places=2,
        localize=True,
    )
    priority = forms.ChoiceField(label="Wichtigkeit", choices=WishListItem.PRIORITY_CHOICES, required=False)

    def clean_priority(self):
        return self.cleaned_data["priority"] or WishListItem.PRIORITY_NORMAL

    class Meta:
        model = WishListItem
        fields = ["title", "price", "quantity", "priority", "target_price"]


class TaskLabelForm(forms.ModelForm):
    class Meta:
        model = TaskLabel
        fields = ["name", "color"]
        labels = {"name": "Labelname", "color": "Farbe"}
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "Neues Label …", "autocomplete": "off"}),
        }

    def __init__(self, *args, **kwargs):
        # The tasks page also renders the list form, which has a "name" field too.
        kwargs.setdefault("auto_id", "id_label_%s")
        super().__init__(*args, **kwargs)

    def clean_title(self):
        return self.cleaned_data["title"].strip()


class _CalendarEventDateTimeForm(forms.Form):
    title = forms.CharField(
        label="Titel",
        max_length=255,
        widget=forms.TextInput(
            attrs={
                "placeholder": "z. B. Zahnarzttermin",
                "autocomplete": "off",
                "autofocus": True,
            }
        ),
    )
    event_date = forms.DateField(
        label="Datum",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        input_formats=["%Y-%m-%d"],
    )
    # Optional last day for events spanning several days (e.g. dragged across the month grid).
    end_date = forms.DateField(
        label="Bis",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        input_formats=["%Y-%m-%d"],
    )
    start_time = forms.TimeField(
        label="Beginn",
        required=False,
        widget=forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
        input_formats=["%H:%M"],
    )
    end_time = forms.TimeField(
        label="Ende",
        required=False,
        widget=forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
        input_formats=["%H:%M"],
    )
    is_all_day = forms.BooleanField(label="Ganztägig", required=False)
    category = forms.ChoiceField(
        label="Kategorie",
        choices=CalendarEvent.CATEGORY_CHOICES,
        initial=CalendarEvent.CATEGORY_APPOINTMENT,
        required=False,
    )
    location = forms.CharField(
        label="Ort",
        max_length=255,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Optional", "autocomplete": "off"}),
    )
    attendees = forms.ModelMultipleChoiceField(
        label="Teilnehmer einladen",
        queryset=User.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        required=False,
    )
    reminder_minutes = forms.TypedChoiceField(
        label="Erinnerung",
        choices=EVENT_REMINDER_CHOICES,
        coerce=int,
        empty_value=None,
        required=False,
    )

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        self.fields["attendees"].queryset = (
            User.objects.filter(is_active=True)
            .exclude(pk=getattr(user, "pk", None))
            .order_by("first_name", "email", "username")
        )

    def clean_title(self):
        return self.cleaned_data["title"].strip()

    def clean_category(self):
        return self.cleaned_data.get("category") or CalendarEvent.CATEGORY_OTHER

    def clean_location(self):
        return self.cleaned_data.get("location", "").strip()

    def clean(self):
        cleaned_data = super().clean()
        event_date = cleaned_data.get("event_date")
        start_time = cleaned_data.get("start_time")
        end_time = cleaned_data.get("end_time")
        is_all_day = cleaned_data.get("is_all_day", False)

        if not event_date:
            return cleaned_data

        end_date = cleaned_data.get("end_date")
        if end_date and end_date < event_date:
            self.add_error("end_date", "Das Enddatum darf nicht vor dem Datum liegen.")
            return cleaned_data
        last_date = end_date or event_date

        user_timezone = get_user_zoneinfo(self.user)
        if is_all_day:
            start_at = datetime.combine(event_date, time.min, tzinfo=user_timezone)
            end_at = datetime.combine(last_date + timedelta(days=1), time.min, tzinfo=user_timezone)
        else:
            if not start_time:
                self.add_error("start_time", "Bitte gib eine Startzeit an.")
                return cleaned_data

            start_at = datetime.combine(event_date, start_time, tzinfo=user_timezone)
            if end_time:
                end_at = datetime.combine(last_date, end_time, tzinfo=user_timezone)
                if end_at <= start_at:
                    self.add_error("end_time", "Die Endzeit muss nach der Startzeit liegen.")
                    return cleaned_data
            else:
                end_at = datetime.combine(last_date, start_time, tzinfo=user_timezone) + timedelta(hours=1)

        cleaned_data["start_at"] = start_at
        cleaned_data["end_at"] = end_at
        return cleaned_data


class CalendarEventForm(_CalendarEventDateTimeForm):
    target_calendar = forms.ChoiceField(
        label="Kalender",
        choices=[(LUNORA_TARGET, "Lunora")],
        required=False,
        initial=LUNORA_TARGET,
    )
    repeat = forms.ChoiceField(
        label="Wiederholung",
        choices=[
            ("none", "Keine"),
            ("DAILY", "Täglich"),
            ("WEEKLY", "Wöchentlich"),
            ("MONTHLY", "Monatlich"),
            ("YEARLY", "Jährlich"),
        ],
        required=False,
        initial="none",
    )
    repeat_until = forms.DateField(
        label="Wiederholen bis",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        input_formats=["%Y-%m-%d"],
    )

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, user=user, **kwargs)
        self.fields["target_calendar"].choices = target_calendar_choices(user)
        if not self.is_bound:
            now = localtime_for_user(profile_or_user=user)
            start_at = (now + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
            self.initial.update(
                {
                    "event_date": start_at.date(),
                    "start_time": start_at.time(),
                    "end_time": (start_at + timedelta(hours=1)).time(),
                }
            )

    def clean(self):
        cleaned_data = super().clean()
        event_date = cleaned_data.get("event_date")
        if not event_date or "start_at" not in cleaned_data:
            return cleaned_data

        user_timezone = get_user_zoneinfo(self.user)
        repeat = cleaned_data.get("repeat") or "none"
        if repeat != "none":
            repeat_until = cleaned_data.get("repeat_until")
            if not repeat_until:
                self.add_error("repeat_until", "Bitte gib ein Enddatum für die Wiederholung an.")
                return cleaned_data
            if repeat_until < event_date:
                self.add_error("repeat_until", "Das Enddatum muss nach dem Startdatum liegen.")
                return cleaned_data
            if (repeat_until - event_date).days > 1825:
                self.add_error("repeat_until", "Die Wiederholung darf höchstens 5 Jahre umfassen.")
                return cleaned_data
            cleaned_data["repeat_until_at"] = datetime.combine(repeat_until, time.max, tzinfo=user_timezone)

        return cleaned_data

    def save(self, *, user):
        if not self.is_valid():
            raise ValueError("Ein ungültiges Terminformular kann nicht gespeichert werden.")

        start_at = self.cleaned_data["start_at"]
        end_at = self.cleaned_data["end_at"]
        duration = end_at - start_at
        repeat = self.cleaned_data.get("repeat") or "none"

        if repeat == "none":
            occurrence_starts = [start_at]
            recurrence_id = None
        else:
            occurrence_starts = expand_manual_recurrence(
                start_at, repeat, self.cleaned_data["repeat_until_at"]
            )
            recurrence_id = uuid.uuid4()

        events = CalendarEvent.objects.bulk_create(
            [
                CalendarEvent(
                    user=user,
                    title=self.cleaned_data["title"],
                    category=self.cleaned_data["category"],
                    location=self.cleaned_data["location"],
                    start_at=occurrence_start,
                    end_at=occurrence_start + duration,
                    is_all_day=self.cleaned_data["is_all_day"],
                    reminder_minutes=self.cleaned_data.get("reminder_minutes"),
                    recurrence_id=recurrence_id,
                    recurrence_rule="" if repeat == "none" else repeat,
                )
                for occurrence_start in occurrence_starts
            ]
        )
        sync_event_reminders(events)

        attendees = self.cleaned_data.get("attendees")
        if attendees:
            invitation_rows = CalendarEventAttendee.objects.bulk_create(
                [
                    CalendarEventAttendee(event=event, user=attendee, invited_by=user)
                    for event in events
                    for attendee in attendees
                ]
            )
            from app.services.notifications import materialize_event_invitation_notifications

            materialize_event_invitation_notifications(invitation_rows)

        return events[0] if events else None


class TaskTemplateUseForm(forms.Form):
    """Create a task from a template, optionally due at a given time (the user's timezone is active)."""

    template_id = forms.IntegerField()
    due_at = forms.DateTimeField(required=False, input_formats=["%Y-%m-%dT%H:%M"])


class TaskTimeEntryForm(forms.Form):
    """ "Zeit nachtragen": minutes on one of the user's visible tasks for a past day or today."""

    task = forms.ModelChoiceField(label="Aufgabe", queryset=Task.objects.none())
    day = forms.DateField(label="Tag", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    minutes = forms.IntegerField(
        label="Minuten",
        min_value=1,
        max_value=MANUAL_ENTRY_MAX_MINUTES,
        widget=forms.NumberInput(attrs={"inputmode": "numeric", "placeholder": "z. B. 45"}),
    )

    def __init__(self, *args, user, **kwargs):
        kwargs.setdefault("auto_id", "id_time_%s")
        super().__init__(*args, **kwargs)
        tasks = trackable_tasks(user)
        self.fields["task"].queryset = Task.objects.filter(pk__in=[task.pk for task in tasks])
        self.fields["task"].choices = [("", "Aufgabe wählen …")] + [
            (task.pk, f"{task.title}{' (erledigt)' if task.is_done else ''}") for task in tasks
        ]
        if not self.is_bound:
            self.initial.setdefault("day", localtime_for_user(profile_or_user=user).date())


class CalendarQuickAddForm(forms.Form):
    """One line like "Zahnarzt morgen 14 Uhr" becomes an event: an hour long at the named time, or all
    day when only a date is given. Anything more detailed goes through the full event dialog."""

    text = forms.CharField(
        label="Schnell eintragen",
        max_length=255,
        widget=forms.TextInput(
            attrs={"placeholder": "Schnell eintragen, z. B. „Zahnarzt morgen 14 Uhr“", "autocomplete": "off"}
        ),
    )

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned_data = super().clean()
        if not cleaned_data.get("text"):
            return cleaned_data
        now = localtime_for_user(profile_or_user=self.user)
        result = parse_quick_add(
            cleaned_data["text"].strip(), today=now.date(), now_time=now.time().replace(tzinfo=None)
        )
        if not result.due_date:
            raise forms.ValidationError(
                "Kein Datum erkannt. Schreib z. B. „morgen“, „Freitag“ oder „15.3.“ dazu – "
                "oder lege den Termin über „Termin“ an."
            )
        cleaned_data["result"] = result
        return cleaned_data

    def save(self):
        result = self.cleaned_data["result"]
        user_timezone = get_user_zoneinfo(self.user)
        if result.due_time:
            start_at = datetime.combine(result.due_date, result.due_time, tzinfo=user_timezone)
            end_at = start_at + timedelta(hours=1)
        else:
            start_at = datetime.combine(result.due_date, time.min, tzinfo=user_timezone)
            end_at = datetime.combine(result.due_date + timedelta(days=1), time.min, tzinfo=user_timezone)
        return CalendarEvent.objects.create(
            user=self.user,
            title=result.title,
            start_at=start_at,
            end_at=end_at,
            is_all_day=result.due_time is None,
        )


def event_last_date(event, local_start, local_end):
    """The event's last day for the "Bis" field, or None for single-day events (end_at is exclusive)."""
    last_date = (local_end - timedelta(seconds=1)).date() if event.is_all_day else local_end.date()
    return last_date if last_date > local_start.date() else None


class CalendarAvailabilityForm(_CalendarEventDateTimeForm):
    """The date/time part of the event dialogs, sent as a query string to look up whether the
    selected attendees are free; uses the same field names so the dialog can send itself as is."""

    exclude_event = forms.IntegerField(required=False, min_value=1)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["title"].required = False

    def clean(self):
        cleaned_data = super().clean()
        start_at, end_at = cleaned_data.get("start_at"), cleaned_data.get("end_at")
        if start_at and end_at and end_at - start_at > AVAILABILITY_MAX_SPAN:
            raise forms.ValidationError("Der Zeitraum ist zu lang.")
        attendees = cleaned_data.get("attendees")
        if attendees is not None and len(attendees) > AVAILABILITY_MAX_USERS:
            raise forms.ValidationError("Zu viele Personen ausgewählt.")
        return cleaned_data


class CalendarEventEditForm(_CalendarEventDateTimeForm):
    # Only offered for events of a series; anything else always edits just the event itself.
    scope = forms.ChoiceField(
        label="Änderungen übernehmen für",
        choices=SERIES_SCOPE_CHOICES,
        initial=SERIES_SCOPE_THIS,
        required=False,
        widget=forms.RadioSelect,
    )

    def __init__(self, *args, user=None, instance=None, **kwargs):
        self.instance = instance
        # Rendered on the same page as CalendarEventForm; its own ids keep every <label for> unique.
        kwargs.setdefault("auto_id", "id_edit_%s")
        super().__init__(*args, user=user, **kwargs)
        if instance is not None and not self.is_bound:
            instance_start = localtime_for_user(instance.start_at, user)
            instance_end = localtime_for_user(instance.end_at, user)
            self.initial.update(
                {
                    "title": instance.title,
                    "event_date": instance_start.date(),
                    "end_date": event_last_date(instance, instance_start, instance_end),
                    "start_time": instance_start.time(),
                    "end_time": instance_end.time(),
                    "is_all_day": instance.is_all_day,
                    "category": instance.category,
                    "location": instance.location,
                    "attendees": list(instance.attendees.values_list("user_id", flat=True)),
                    "reminder_minutes": ""
                    if instance.reminder_minutes is None
                    else str(instance.reminder_minutes),
                }
            )

    def clean_scope(self):
        return self.cleaned_data.get("scope") or SERIES_SCOPE_THIS

    @transaction.atomic
    def save(self):
        """Apply the edit to the event, or with a series scope to the chosen occurrences of its series.

        Series occurrences take the new title, category, place, times and attendees, and move by as
        many days as the edited occurrence moved, so a weekly series stays on its weekday rhythm.
        "Dieser und alle folgenden" splits those occurrences off into a series of their own.
        """
        event = self.instance
        scope = self.cleaned_data["scope"]
        targets = list(series_scope_events(event, scope).order_by("start_at", "id"))
        user_timezone = get_user_zoneinfo(self.user)
        new_start = self.cleaned_data["start_at"]
        new_end = self.cleaned_data["end_at"]
        day_shift = new_start.date() - event.start_at.astimezone(user_timezone).date()
        end_day_offset = new_end.date() - new_start.date()
        split_series = (
            scope == SERIES_SCOPE_FOLLOWING
            and CalendarEvent.objects.filter(
                user_id=event.user_id, recurrence_id=event.recurrence_id, start_at__lt=event.start_at
            ).exists()
        )
        recurrence_id = uuid.uuid4() if split_series else event.recurrence_id
        now = timezone.now()

        for target in targets:
            if target.pk == event.pk:
                target.start_at, target.end_at = new_start, new_end
            else:
                # Local wall-clock arithmetic keeps the time of day across daylight-saving changes.
                target_date = target.start_at.astimezone(user_timezone).date() + day_shift
                target.start_at = datetime.combine(target_date, new_start.time(), tzinfo=user_timezone)
                target.end_at = datetime.combine(
                    target_date + end_day_offset, new_end.time(), tzinfo=user_timezone
                )
            target.title = self.cleaned_data["title"]
            target.category = self.cleaned_data["category"]
            target.location = self.cleaned_data["location"]
            target.is_all_day = self.cleaned_data["is_all_day"]
            target.reminder_minutes = self.cleaned_data.get("reminder_minutes")
            target.recurrence_id = recurrence_id
            target.updated_at = now
        CalendarEvent.objects.bulk_update(
            targets,
            [
                "title",
                "category",
                "location",
                "start_at",
                "end_at",
                "is_all_day",
                "reminder_minutes",
                "recurrence_id",
                "updated_at",
            ],
        )

        new_attendee_ids = {attendee.id for attendee in self.cleaned_data.get("attendees") or []}
        target_ids = [target.pk for target in targets]
        existing = set(
            CalendarEventAttendee.objects.filter(event_id__in=target_ids).values_list("event_id", "user_id")
        )
        # Existing attendees keep their invitation and answer; only removed ones lose it.
        CalendarEventAttendee.objects.filter(event_id__in=target_ids).exclude(
            user_id__in=new_attendee_ids
        ).delete()
        invitation_rows = CalendarEventAttendee.objects.bulk_create(
            [
                CalendarEventAttendee(event=target, user_id=user_id, invited_by=self.user)
                for target in targets
                for user_id in new_attendee_ids
                if (target.pk, user_id) not in existing
            ]
        )
        if invitation_rows:
            from app.services.notifications import materialize_event_invitation_notifications

            materialize_event_invitation_notifications(invitation_rows)

        # After the attendee rows: removed invitees lose their reminder, the rest move with the event.
        sync_event_reminders(targets)
        return event


class RetroSettingsForm(forms.ModelForm):
    """The owner's settings dialog on a retro board."""

    class Meta:
        model = RetroBoard
        fields = [
            "title",
            "icebreaker",
            "max_cards",
            "votes_per_person",
            "votes_per_card",
            "timer_minutes",
            "anonymous",
            "hide_cards",
            "hide_votes",
            "join_enabled",
            "previous",
        ]
        labels = {
            "previous": "Actions aus Retro",
            "title": "Titel",
            "icebreaker": "Icebreaker (optional)",
            "max_cards": "Karten pro Person",
            "votes_per_person": "Stimmen pro Person",
            "votes_per_card": "Stimmen pro Karte",
            "timer_minutes": "Timer in Minuten",
            "anonymous": "Anonym",
            "hide_cards": "Karten verdecken",
            "hide_votes": "Stimmen verdecken",
            "join_enabled": "Einladungslink aktiv",
        }

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("auto_id", "retro_%s")
        super().__init__(*args, **kwargs)
        # The current choice stays valid after a hand-over, when it may belong to the old owner.
        self.fields["previous"].queryset = previous_choices(
            self.instance.owner, exclude=self.instance
        ) | RetroBoard.objects.filter(pk=self.instance.previous_id)
        self.fields["previous"].empty_label = "Keine"
        limits = {
            "max_cards": (0, 50),
            "votes_per_person": (1, 50),
            "votes_per_card": (1, 50),
            "timer_minutes": (1, 60),
        }
        for name, (low, high) in limits.items():
            self.fields[name].validators += [MinValueValidator(low), MaxValueValidator(high)]
            self.fields[name].widget.attrs.update(min=low, max=high)

    def clean(self):
        cleaned = super().clean()
        per_card, per_person = cleaned.get("votes_per_card"), cleaned.get("votes_per_person")
        if per_card and per_person and per_card > per_person:
            cleaned["votes_per_card"] = per_person
        return cleaned


# Automatically attach YFComponents classes (yf-input, yf-textarea, yf-select, yf-file)
# to every in-app Django form widget so forms across Lunora share the yfserver v2 component
# look as well as the custom Date, DateTime and Time Pickers (YFSRV-2).
_YF_SKIP_FORMS = {EmailLoginForm, RegistrationForm}
_YF_INPUT_WIDGETS = (
    forms.TextInput,
    forms.EmailInput,
    forms.URLInput,
    forms.NumberInput,
    forms.PasswordInput,
    forms.DateInput,
    forms.TimeInput,
    forms.DateTimeInput,
)


def _add_css_class(widget, css_class):
    existing = widget.attrs.get("class", "").split()
    if css_class not in existing:
        existing.append(css_class)
        widget.attrs["class"] = " ".join(existing)


def _apply_yf_widget_classes(form):
    for field in form.fields.values():
        widget = field.widget
        if isinstance(widget, forms.HiddenInput):
            continue
        if isinstance(widget, forms.Textarea):
            _add_css_class(widget, "yf-textarea")
        elif isinstance(widget, forms.Select) and not isinstance(
            widget, (forms.RadioSelect, forms.CheckboxSelectMultiple, forms.SelectMultiple)
        ):
            _add_css_class(widget, "yf-select")
        elif isinstance(widget, (forms.ClearableFileInput, forms.FileInput)):
            _add_css_class(widget, "yf-file")
        elif isinstance(widget, _YF_INPUT_WIDGETS):
            _add_css_class(widget, "yf-input")


def _wrap_form_init(cls):
    original_init = cls.__init__

    def _yf_init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        _apply_yf_widget_classes(self)

    cls.__init__ = _yf_init


for _obj in list(globals().values()):
    if (
        isinstance(_obj, type)
        and issubclass(_obj, forms.BaseForm)
        and _obj.__module__ == __name__
        and _obj not in _YF_SKIP_FORMS
        and not _obj.__name__.startswith("_")
    ):
        _wrap_form_init(_obj)
