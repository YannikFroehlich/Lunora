import secrets

from django.contrib import messages as django_messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import content_disposition_header
from django.utils.text import slugify
from django.views.decorators.http import require_GET

from app.forms import (
    CalendarAvailabilityForm,
    CalendarEventEditForm,
    CalendarEventForm,
    CalendarEventMoveForm,
    CalendarQuickAddForm,
    CalendarReminderForm,
    CalendarSubscriptionForm,
    CalendarSubscriptionStyleForm,
)
from app.models import CalendarEvent, CalendarEventAttendee, CalendarReminder, Profile
from app.services.calendar_service import (
    SERIES_SCOPE_THIS,
    add_event_comment,
    attendee_availability,
    build_calendar_feed,
    build_event_ics,
    can_view_event,
    delete_event_comment,
    free_slots,
    move_calendar_event,
    moved_event_times,
    own_conflicts,
    series_scope_events,
    sync_event_reminders,
)
from app.services.calendar_subscriptions import can_refresh, sync_subscription
from app.services.google_calendar import (
    GOOGLE_TARGET_PREFIX,
    LUNORA_TARGET,
    GoogleCalendarError,
    authorization_url,
    connect_google_calendar,
    create_google_event,
    delete_google_event,
    mirror_created_event,
    new_oauth_session,
    target_calendar_label,
    update_google_event,
)
from app.services.google_calendar import (
    is_configured as google_calendar_configured,
)
from app.services.habits import WEEKDAY_SHORT
from app.services.linked_notes import link_event_note, linkable_notes
from app.services.meeting_notes import create_meeting_note
from app.services.notes import readable_note_ids
from app.services.system_settings import disabled_feature_response, feature_enabled
from app.services.trash import trash_events
from app.services.user_preferences import format_user_date, format_user_time, localtime_for_user
from app.view_models import get_calendar_context, get_calendar_event_detail_context
from app.views.navigation import local_return_to, posted_id
from app.views.trash_views import trashed_message

# The calendars panel edits, refreshes and removes subscriptions; adding one stays in settings.
CALENDAR_PAGE_SUBSCRIPTION_FORMS = {
    "calendar_subscription_style",
    "calendar_subscription_refresh",
    "calendar_subscription_delete",
}


def _google_event(user, event_id):
    """The user's event in a mirrored Google calendar, which is edited through Google (LUNORA-31)."""
    if not feature_enabled("calendar_subscriptions"):
        return None
    return (
        CalendarEvent.objects.filter(pk=event_id if str(event_id or "").isdigit() else 0, user=user)
        .exclude(subscription__google_connection=None)
        .select_related("subscription__google_connection", "user__profile")
        .first()
    )


def _update_google_event(request, event, **changes):
    fields = {
        "title": event.title,
        "start_at": event.start_at,
        "end_at": event.end_at,
        "is_all_day": event.is_all_day,
        "location": event.location,
        **changes,
    }
    try:
        update_google_event(event, **fields)
    except GoogleCalendarError as error:
        django_messages.error(request, str(error))
        return False
    return True


@login_required
def calendar(request):
    calendar_event_creation_enabled = feature_enabled("calendar_event_creation")
    calendar_reminders_enabled = feature_enabled("calendar_reminders")
    event_form = CalendarEventForm(user=request.user) if calendar_event_creation_enabled else None
    edit_form = None
    editing_event_id = None

    form_name = request.POST.get("form_name", "") if request.method == "POST" else ""
    if form_name in CALENDAR_PAGE_SUBSCRIPTION_FORMS:
        if not feature_enabled("calendar_subscriptions"):
            return disabled_feature_response(request, "calendar_subscriptions")
        handle_subscription_form(request, form_name)
        return redirect(request.get_full_path())

    if request.method == "POST" and request.POST.get("form_name") == "calendar_event_add":
        if not calendar_event_creation_enabled:
            return disabled_feature_response(request, "calendar_event_creation")
        event_form = CalendarEventForm(request.POST, user=request.user)
        if event_form.is_valid():
            target = event_form.cleaned_data.get("target_calendar") or LUNORA_TARGET
            if target.startswith(GOOGLE_TARGET_PREFIX):
                calendar_id = target[len(GOOGLE_TARGET_PREFIX) :]
                try:
                    created = create_google_event(
                        request.user,
                        calendar_id,
                        title=event_form.cleaned_data["title"],
                        start_at=event_form.cleaned_data["start_at"],
                        end_at=event_form.cleaned_data["end_at"],
                        is_all_day=event_form.cleaned_data["is_all_day"],
                        location=event_form.cleaned_data["location"],
                        reminder_minutes=event_form.cleaned_data.get("reminder_minutes"),
                        repeat=event_form.cleaned_data.get("repeat") or "none",
                        repeat_until=event_form.cleaned_data.get("repeat_until"),
                    )
                except GoogleCalendarError as error:
                    event_form.add_error(None, str(error))
                else:
                    if feature_enabled("calendar_subscriptions"):
                        mirror_created_event(request.user, calendar_id, created)
                    label = target_calendar_label(request.user, target)
                    django_messages.success(request, f"Termin in „{label}“ erstellt.")
                    return redirect(request.get_full_path())
            else:
                event_form.save(user=request.user)
                django_messages.success(request, "Termin erstellt.")
                return redirect(request.get_full_path())

    quick_add_form = CalendarQuickAddForm(user=request.user) if calendar_event_creation_enabled else None
    if request.method == "POST" and request.POST.get("form_name") == "calendar_quick_add":
        if not calendar_event_creation_enabled:
            return disabled_feature_response(request, "calendar_event_creation")
        quick_add_form = CalendarQuickAddForm(request.POST, user=request.user)
        if quick_add_form.is_valid():
            event = quick_add_form.save()
            when = format_user_date(event.start_at, request.user)
            if not event.is_all_day:
                when = f"{when}, {format_user_time(event.start_at, request.user)}"
            django_messages.success(request, f"Termin „{event.title}“ am {when} eingetragen.")
            # The command palette adds events from any page and wants to stay there.
            return redirect(local_return_to(request) or request.get_full_path())

    if request.method == "POST" and request.POST.get("form_name") == "calendar_event_edit":
        if not calendar_event_creation_enabled:
            return disabled_feature_response(request, "calendar_event_creation")
        editing_event_id = request.POST.get("event_id")
        google_event = _google_event(request.user, editing_event_id)
        event = (
            google_event
            or CalendarEvent.objects.filter(pk=editing_event_id, user=request.user, subscription=None).first()
        )
        if event is None:
            django_messages.error(request, "Termin konnte nicht bearbeitet werden.")
            return redirect(request.get_full_path())
        edit_form = CalendarEventEditForm(request.POST, user=request.user, instance=event)
        if edit_form.is_valid():
            data = edit_form.cleaned_data
            if google_event is not None:
                # Only what Google holds: category, reminder and invitees aren't kept for Google events.
                if _update_google_event(
                    request,
                    google_event,
                    title=data["title"],
                    start_at=data["start_at"],
                    end_at=data["end_at"],
                    is_all_day=data["is_all_day"],
                    location=data["location"],
                ):
                    django_messages.success(request, f"Termin in „{event.subscription.name}“ aktualisiert.")
            else:
                edit_form.save()
                if event.recurrence_id and data["scope"] != SERIES_SCOPE_THIS:
                    django_messages.success(request, "Terminserie aktualisiert.")
                else:
                    django_messages.success(request, "Termin aktualisiert.")
            return redirect(request.get_full_path())

    if request.method == "POST" and request.POST.get("form_name") == "calendar_event_move":
        # Sent by dragging an event onto another day or time, or stretching it on the time grid.
        if not calendar_event_creation_enabled:
            return disabled_feature_response(request, "calendar_event_creation")
        move_form = CalendarEventMoveForm(request.POST)
        google_event = (
            _google_event(request.user, move_form.cleaned_data["event_id"]) if move_form.is_valid() else None
        )
        if google_event is not None:
            times = moved_event_times(
                google_event,
                request.user,
                move_form.cleaned_data["date"],
                start_minute=move_form.cleaned_data["start_minute"],
                end_minute=move_form.cleaned_data["end_minute"],
            )
            if times is None:
                django_messages.error(request, "Termin konnte nicht verschoben werden.")
            else:
                _update_google_event(request, google_event, start_at=times[0], end_at=times[1])
            return redirect(request.get_full_path())
        if not move_form.is_valid() or not move_calendar_event(
            request.user,
            move_form.cleaned_data["event_id"],
            target_date=move_form.cleaned_data["date"],
            start_minute=move_form.cleaned_data["start_minute"],
            end_minute=move_form.cleaned_data["end_minute"],
        ):
            django_messages.error(request, "Termin konnte nicht verschoben werden.")
        return redirect(request.get_full_path())

    if request.method == "POST" and request.POST.get("form_name") == "calendar_event_delete":
        if not calendar_event_creation_enabled:
            return disabled_feature_response(request, "calendar_event_creation")
        google_event = _google_event(request.user, request.POST.get("event_id"))
        if google_event is not None:
            # Google keeps no copy in Lunora's trash: the event is deleted there for good.
            try:
                delete_google_event(google_event)
            except GoogleCalendarError as error:
                django_messages.error(request, str(error))
            else:
                django_messages.success(request, f"Termin aus „{google_event.subscription.name}“ gelöscht.")
            return redirect(request.get_full_path())
        event = CalendarEvent.objects.filter(
            pk=request.POST.get("event_id") or 0, user=request.user, subscription=None
        ).first()
        if event is not None:
            # The edit dialog's delete button sends the chosen series scope along.
            item = trash_events(request.user, series_scope_events(event, request.POST.get("scope")))
            trashed_message(
                request,
                item,
                "Termine in den Papierkorb gelegt."
                if item.item_count > 1
                else "Termin in den Papierkorb gelegt.",
            )
        return redirect(request.get_full_path())

    if request.method == "POST" and request.POST.get("form_name") == "calendar_event_delete_series":
        if not calendar_event_creation_enabled:
            return disabled_feature_response(request, "calendar_event_creation")
        recurrence_id = request.POST.get("recurrence_id")
        if recurrence_id and (
            item := trash_events(
                request.user, CalendarEvent.objects.filter(recurrence_id=recurrence_id, user=request.user)
            )
        ):
            trashed_message(request, item, "Terminserie in den Papierkorb gelegt.")
        return redirect(request.get_full_path())

    if request.method == "POST" and request.POST.get("form_name") == "event_rsvp":
        _respond_to_invitation(request)
        return redirect(request.get_full_path())

    if request.method == "POST" and request.POST.get("form_name") == "reminder_add":
        if not calendar_reminders_enabled:
            return disabled_feature_response(request, "calendar_reminders")
        reminder_form = CalendarReminderForm(request.POST)
        if reminder_form.is_valid():
            reminder = reminder_form.save(commit=False)
            reminder.user = request.user
            reminder.save()
            django_messages.success(request, "Erinnerung erstellt.")
            return redirect(request.get_full_path())
    elif request.method == "POST" and request.POST.get("form_name") == "reminder_toggle":
        if not calendar_reminders_enabled:
            return disabled_feature_response(request, "calendar_reminders")
        reminder = CalendarReminder.objects.filter(
            user=request.user, pk=request.POST.get("reminder_id")
        ).first()
        if reminder:
            reminder.is_done = request.POST.get("is_done") == "on"
            reminder.save(update_fields=["is_done", "updated_at"])
        return redirect(request.get_full_path())
    elif request.method == "POST" and request.POST.get("form_name") == "reminder_delete":
        if not calendar_reminders_enabled:
            return disabled_feature_response(request, "calendar_reminders")
        deleted_count, _details = CalendarReminder.objects.filter(
            user=request.user,
            pk=request.POST.get("reminder_id"),
        ).delete()
        if deleted_count:
            django_messages.success(request, "Erinnerung gelöscht.")
        return redirect(request.get_full_path())
    else:
        reminder_form = CalendarReminderForm() if calendar_reminders_enabled else None

    context = get_calendar_context(
        request.user,
        year=request.GET.get("year"),
        month=request.GET.get("month"),
        view=_calendar_view(request),
        day=request.GET.get("date"),
    )
    context.update(
        {
            "event_form": event_form,
            "quick_add_form": quick_add_form,
            "edit_form": edit_form
            or (CalendarEventEditForm(user=request.user) if calendar_event_creation_enabled else None),
            "editing_event_id": editing_event_id,
            # Keeps the series choice visible when an invalid edit reopens the dialog.
            "editing_event_series": bool(
                edit_form and edit_form.instance and edit_form.instance.recurrence_id
            ),
            # Reopens an invalid edit of a Google event in its Google mode.
            "editing_event_google": edit_form.instance.subscription.name
            if edit_form and edit_form.instance and edit_form.instance.subscription_id
            else "",
            "reminder_form": reminder_form,
            "calendar_event_creation_enabled": calendar_event_creation_enabled,
            "calendar_reminders_enabled": calendar_reminders_enabled,
        }
    )
    return render(request, "app/calendar.html", context)


def _respond_to_invitation(request):
    """Accept or decline the requesting user's own invitation (``attendee_id``)."""
    status = request.POST.get("status")
    if status not in {CalendarEventAttendee.STATUS_ACCEPTED, CalendarEventAttendee.STATUS_DECLINED}:
        return
    attendee = (
        CalendarEventAttendee.objects.filter(pk=request.POST.get("attendee_id"), user=request.user)
        .select_related("event")
        .first()
    )
    if attendee is not None:
        attendee.status = status
        attendee.responded_at = timezone.now()
        attendee.save(update_fields=["status", "responded_at"])
        # Accepting adds the event's reminder for this person, declining removes it.
        sync_event_reminders([attendee.event])


def _viewable_event(request, event_id):
    event = get_object_or_404(
        CalendarEvent.objects.select_related("user__profile", "subscription"), pk=event_id
    )
    if not can_view_event(event, request.user):
        raise Http404
    if event.subscription_id and not feature_enabled("calendar_subscriptions"):
        raise Http404
    return event


@login_required
@require_GET
def calendar_event_ics(request, event_id):
    """The event as a single .ics file, e.g. for a calendar outside Lunora."""
    event = _viewable_event(request, event_id)
    response = HttpResponse(build_event_ics(event), content_type="text/calendar; charset=utf-8")
    filename = f"{slugify(event.title) or 'termin'}.ics"
    response["Content-Disposition"] = content_disposition_header(as_attachment=True, filename=filename)
    response["Cache-Control"] = "private, no-store"
    return response


@login_required
def calendar_event_detail(request, event_id):
    """One event with its invitees and comments; for the organizer and everyone invited."""
    event = _viewable_event(request, event_id)
    comments_enabled = feature_enabled("calendar_event_creation")
    comment_error = ""
    if request.method == "POST":
        form_name = request.POST.get("form_name")
        if form_name == "event_rsvp":
            _respond_to_invitation(request)
            return redirect(request.get_full_path())
        if form_name == "event_note":
            if event.user_id != request.user.pk or event.subscription_id or not feature_enabled("notes"):
                return redirect(request.path)
            if link_event_note(request.user, event, posted_id(request, "note_id")):
                django_messages.success(request, "Verknüpfung gespeichert.")
            else:
                django_messages.error(request, "Diese Notiz kannst du nicht verknüpfen.")
            return redirect(request.path)
        if form_name == "event_meeting_note":
            if not feature_enabled("notes"):
                return disabled_feature_response(request, "notes")
            try:
                note = create_meeting_note(event, request.user)
            except ValidationError as error:
                django_messages.error(request, " ".join(error.messages))
                return redirect(request.path)
            return redirect("note_detail", note_id=note.id)
        if form_name in {"event_comment", "event_comment_delete"} and not comments_enabled:
            return disabled_feature_response(request, "calendar_event_creation")
        if form_name == "event_comment":
            try:
                comment = add_event_comment(event, request.user, request.POST.get("body"))
            except ValueError as error:
                comment_error = str(error)
            else:
                return redirect(f"{request.path}#comment-{comment.pk}")
        elif form_name == "event_comment_delete":
            if delete_event_comment(event, request.user, request.POST.get("comment_id")):
                django_messages.success(request, "Kommentar gelöscht.")
            return redirect(request.path)

    context = get_calendar_event_detail_context(event, request.user)
    if feature_enabled("notes"):
        readable = readable_note_ids(request.user, [event.note_id])
        context["linked_note"] = event.note if event.note_id in readable else None
        if context["is_owner"] and not context["is_subscribed"]:
            context["can_link_note"] = True
            context["linkable_notes"] = linkable_notes(request.user).values("id", "title")
    context.update(
        {
            "comments_enabled": comments_enabled,
            "comment_error": comment_error,
            "comment_draft": request.POST.get("body", "") if comment_error else "",
        }
    )
    return render(request, "app/calendar_event_detail.html", context)


def _calendar_view(request):
    """The view to show: one named in the URL is remembered on the profile, and /calendar/ without a
    period opens the remembered one."""
    view = request.GET.get("view")
    profile = getattr(request.user, "profile", None)
    if profile is None:
        return view
    if view in dict(Profile.CALENDAR_VIEW_CHOICES):
        if profile.calendar_view != view:
            profile.calendar_view = view
            profile.save(update_fields=["calendar_view"])
        return view
    if not any(request.GET.get(key) for key in ("year", "month", "date")):
        return profile.calendar_view
    return view


@login_required
@require_GET
def calendar_availability(request):
    """Free/busy of the people ticked in an event dialog for the time entered there (JSON)."""
    if not feature_enabled("calendar_event_creation"):
        return disabled_feature_response(request, "calendar_event_creation", json_response=True)
    form = CalendarAvailabilityForm(request.GET, user=request.user)
    if not form.is_valid() or "start_at" not in form.cleaned_data:
        return JsonResponse({"ok": False, "users": []}, status=400)
    exclude_event = form.cleaned_data.get("exclude_event")
    if exclude_event and not CalendarEvent.objects.filter(pk=exclude_event, user=request.user).exists():
        exclude_event = None
    start_at, end_at = form.cleaned_data["start_at"], form.cleaned_data["end_at"]
    users = attendee_availability(
        form.cleaned_data["attendees"], start_at, end_at, exclude_event_id=exclude_event
    )
    # Overlaps with the user's own calendar (LUNORA-31): their own events, so titles are fine here.
    conflicts, conflict_count = ([], 0)
    if not form.cleaned_data.get("is_all_day"):
        conflicts, conflict_count = own_conflicts(
            request.user, start_at, end_at, exclude_event_id=exclude_event
        )
    response = JsonResponse(
        {
            "ok": True,
            "users": users,
            "conflict_count": conflict_count,
            "conflicts": [
                {
                    "title": event.title,
                    "time": f"{format_user_time(event.start_at, request.user)}–"
                    f"{format_user_time(event.end_at, request.user)}",
                    "date": format_user_date(event.start_at, request.user),
                }
                for event in conflicts
            ],
        }
    )
    response["Cache-Control"] = "private, no-store"
    return response


@login_required
@require_GET
def calendar_free_slots(request):
    """The next times at which the user and the people ticked in an event dialog are all free, for
    the length entered there (JSON). Only times come back, nothing about the events in the way."""
    if not feature_enabled("calendar_event_creation"):
        return disabled_feature_response(request, "calendar_event_creation", json_response=True)
    form = CalendarAvailabilityForm(request.GET, user=request.user)
    if not form.is_valid() or "start_at" not in form.cleaned_data:
        return JsonResponse({"ok": False, "slots": []}, status=400)
    exclude_event = form.cleaned_data.get("exclude_event")
    if exclude_event and not CalendarEvent.objects.filter(pk=exclude_event, user=request.user).exists():
        exclude_event = None
    start_at, end_at = form.cleaned_data["start_at"], form.cleaned_data["end_at"]
    slots = free_slots(
        request.user,
        form.cleaned_data["attendees"],
        end_at - start_at,
        max(start_at, timezone.now()),
        exclude_event_id=exclude_event,
    )
    payload = []
    for begin, end in slots:
        local_begin, local_end = (
            localtime_for_user(begin, request.user),
            localtime_for_user(end, request.user),
        )
        payload.append(
            {
                "date": local_begin.date().isoformat(),
                "start_time": local_begin.strftime("%H:%M"),
                "end_time": local_end.strftime("%H:%M"),
                "label": f"{WEEKDAY_SHORT[local_begin.weekday()]} {format_user_date(local_begin, request.user)}, "
                f"{format_user_time(local_begin, request.user)}–{format_user_time(local_end, request.user)}",
            }
        )
    response = JsonResponse({"ok": True, "slots": payload})
    response["Cache-Control"] = "private, no-store"
    return response


@require_GET
def calendar_feed(request, token):
    """Public iCal subscription feed; the secret token in the URL is the only credential."""
    if not feature_enabled("calendar_feed"):
        return disabled_feature_response(request, "calendar_feed")
    profile = (
        Profile.objects.select_related("user").filter(calendar_feed_token=token, user__is_active=True).first()
    )
    if profile is None:
        raise Http404
    body = build_calendar_feed(profile.user, calendar_name=f"Lunora – {profile.name}")
    response = HttpResponse(body, content_type="text/calendar; charset=utf-8")
    response["Content-Disposition"] = 'inline; filename="lunora.ics"'
    response["Cache-Control"] = "private, no-cache"
    response["X-Robots-Tag"] = "noindex"
    return response


def handle_subscription_form(request, form_name):
    """Add, restyle, refresh or remove an external calendar (settings and calendar page); adding and
    refreshing fetch it right away."""
    if form_name == "calendar_subscription_add":
        form = CalendarSubscriptionForm(request.POST, user=request.user)
        if not form.is_valid():
            django_messages.error(
                request, " ".join(error for errors in form.errors.values() for error in errors)
            )
            return
        _sync_with_message(request, form.save())
        return
    subscription = request.user.calendar_subscriptions.filter(
        pk=request.POST.get("subscription_id") or 0
    ).first()
    if subscription is None:
        return
    if form_name == "calendar_subscription_style":
        form = CalendarSubscriptionStyleForm(request.POST, instance=subscription)
        if form.is_valid():
            form.save()
            django_messages.success(request, f"„{subscription.name}“ gespeichert.")
        else:
            django_messages.error(
                request, " ".join(error for errors in form.errors.values() for error in errors)
            )
    elif form_name == "calendar_subscription_delete":
        if subscription.google_connection_id:
            # Mirrors of the Google account go with its connection, in the settings.
            django_messages.error(request, "Google-Kalender trennst du in den Einstellungen.")
            return
        subscription.delete()
        django_messages.success(request, f"„{subscription.name}“ wird nicht mehr abonniert.")
    elif form_name == "calendar_subscription_refresh":
        if can_refresh(subscription):
            _sync_with_message(request, subscription)
        else:
            django_messages.info(request, f"„{subscription.name}“ wurde gerade erst aktualisiert.")


def _sync_with_message(request, subscription):
    if sync_subscription(subscription):
        django_messages.success(
            request, f"„{subscription.name}“ aktualisiert: {subscription.event_count} Termin(e)."
        )
    else:
        django_messages.error(
            request, f"„{subscription.name}“ konnte nicht geladen werden: {subscription.last_error}"
        )


GOOGLE_CALENDAR_OAUTH_SESSION_KEY = "google_calendar_oauth"


@login_required
@require_GET
def google_calendar_connect(request):
    if not feature_enabled("calendar_event_creation"):
        return disabled_feature_response(request, "calendar_event_creation")
    if not google_calendar_configured():
        django_messages.error(request, "Google Kalender ist auf diesem Server noch nicht eingerichtet.")
        return redirect("/settings/#settings-calendar")
    oauth_session = new_oauth_session()
    request.session[GOOGLE_CALENDAR_OAUTH_SESSION_KEY] = oauth_session
    return redirect(authorization_url(request, oauth_session))


@login_required
@require_GET
def google_calendar_callback(request):
    if not feature_enabled("calendar_event_creation"):
        return disabled_feature_response(request, "calendar_event_creation")
    oauth_session = request.session.pop(GOOGLE_CALENDAR_OAUTH_SESSION_KEY, None)
    if request.GET.get("error"):
        django_messages.info(request, "Verbindung mit Google Kalender wurde abgebrochen.")
        return redirect("/settings/#settings-calendar")
    state = request.GET.get("state", "")
    code = request.GET.get("code", "")
    if (
        not isinstance(oauth_session, dict)
        or not code
        or not state
        or not secrets.compare_digest(state, oauth_session.get("state", ""))
    ):
        django_messages.error(
            request, "Die Google-Kalender-Anmeldung ist abgelaufen oder ungültig. Bitte versuche es erneut."
        )
        return redirect("/settings/#settings-calendar")
    try:
        connection = connect_google_calendar(request, request.user, code, oauth_session)
    except GoogleCalendarError as error:
        django_messages.error(request, str(error))
    else:
        count = len(connection.calendars or [])
        django_messages.success(
            request, f"Google Kalender verbunden ({count} beschreibbare(r) Kalender gefunden)."
        )
    return redirect("/settings/#settings-calendar")
