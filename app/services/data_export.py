"""Personal data export: everything a user owns in Lunora as one ZIP archive (JSON, Markdown, files)."""

import json
import os
import posixpath
import shutil
import tempfile
import zipfile
from pathlib import Path

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.utils import timezone
from django.utils.text import slugify

from app.models import (
    AiProviderConnection,
    Bookmark,
    CalendarEvent,
    CalendarEventComment,
    CalendarReminder,
    CalendarSubscription,
    ChatMessage,
    ChatMessageAttachment,
    Countdown,
    DayPlanException,
    DocSpace,
    ExpenseGroup,
    GoogleCalendarConnection,
    Habit,
    MealPlanEntry,
    Note,
    NoteFolder,
    NoteFolderShare,
    NoteTag,
    NoteTemplate,
    PokerSession,
    Recipe,
    Release,
    RetroBoard,
    SavedSearch,
    SavedTicketFilter,
    ScheduledChatMessage,
    ShoppingItem,
    ShoppingListShare,
    ShoppingProduct,
    Sprint,
    Task,
    TaskLabel,
    TaskList,
    TaskTemplate,
    TaskTimeEntry,
    TicketStar,
    TicketWatcher,
    TrashedItem,
    UmlDiagram,
    VacationPeriod,
    VacationYear,
    VocabularyList,
    Whiteboard,
    WhiteboardComment,
    WishList,
)
from app.services.note_markdown import note_markdown_filename, render_note_markdown
from app.services.notes import display_name
from app.services.retro import action_done, participant_name, ranked_topics, rating_summary
from app.services.tickets import link_label

README = """Lunora – Datenexport

Dieses Archiv enthält alle Daten, die du in Lunora angelegt hast:

- konto.json, konto/: Konto- und Profileinstellungen, dein Profilbild
- notizen.json, notizen/*.md: Notizen (Original-Dokument und Markdown), Ordner, Vorlagen
- doku.json: Doku-Bereiche mit ihrem Seitenbaum und den verknüpften Tickets; der Text einer Seite steht bei den Notizen (note_id)
- notiz-erinnerungen.json: Erinnerungen an Notizen
- notizen/anhaenge/: Dateien, die an deine Notizen angehängt sind
- notizen/versionen/*.json: ältere Fassungen deiner Notizen aus dem Versionsverlauf, benannt nach der id der Notiz
- aufgaben.json: Tickets, Listen, Labels und deine erfasste Zeit
- tickets/anhaenge/, tickets/projekt-*: Anhänge deiner Tickets und Projektbilder
- kalender.json: deine Termine, Erinnerungen und Kommentare an Terminen
- ki-anbieter.json: dein eigener Anbieter im KI-Chat (ohne API-Key)
- ki-chat.json: deine Unterhaltungen mit dem KI-Chat (ohne Bilder) und was er sich gemerkt hat
- papierkorb.json: Gelöschtes (Tickets, Termine, Gewohnheiten, Vokabellisten, Rezepte), das noch wiederhergestellt werden kann
- nachrichten.json, nachrichten/anhaenge/: Nachrichten (auch geplante und Umfragen) und Dateien, die du gesendet hast
- vokabeln.json: Vokabellisten mit Lernfortschritt
- uml/*.json: UML-Diagramme (lassen sich im Editor wieder importieren)
- whiteboards/*.json: Whiteboards (lassen sich im Editor wieder importieren)
- whiteboards/*-bilder/: die Bilder darauf, benannt nach der file-Angabe im JSON
- whiteboard-kommentare.json: deine Kommentare auf Whiteboards
- retros.json: deine Retrospektiven mit Karten, Stimmen und Actions (ohne Einladungslink)
- planning_poker.json: deine Planning-Poker-Sessions mit Runden und Ergebnissen (ohne Einladungslink)
- urlaub.json: Urlaubsjahre, Urlaube und eigene Feiertage
- gewohnheiten.json: Gewohnheiten mit allen abgehakten Tagen
- lesezeichen.json: Lesezeichen mit Beschreibung und Tags
- gespeicherte-suchen.json: gespeicherte Suchen der globalen Suche
- countdowns.json: Countdowns vom Dashboard
- einkaufszettel.json: Artikel auf deinem Einkaufszettel
- einkaufszettel-freigaben.json: mit wem du deinen Einkaufszettel teilst
- einkaufsprodukte.json: Produkte, die du per Strichcode gespeichert hast
- rezepte.json, wochenplan.json: Rezepte und geplante Gerichte
- ausgaben.json: Gruppen mit geteilten Ausgaben, Personen mit Anzeigenamen
- vertraege.json: Verträge und Abos mit Laufzeit und Kündigungsfrist
- vertraege/: die Dateien an deinen Verträgen
- kontakte.json: Kontakte mit Adresse, Geburtstag und Notizen
- verliehen-geliehen.json: Verliehenes und Geliehenes
- wunschlisten.json: Wunschlisten mit Artikeln und Preisen
- wunschlisten-geschenke.json: Geschenke, die du auf Wunschlisten anderer reserviert hast

Erstellt am {created}.
"""

CONTRACT_FIELDS = [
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
    "cancelled_on",
    "notes",
]

PROFILE_FIELDS = [
    "display_name",
    "theme",
    "date_format",
    "time_format",
    "timezone_name",
    "calendar_view",
    "week_plan",
    "school_subdivision",
    "notify_email",
    "notify_reminders",
    "notify_desktop",
    "notification_quiet_hours_enabled",
    "notification_quiet_start",
    "notification_quiet_end",
    "weekly_summary",
    "login_alerts",
    "assistant_permissions",
    "ai_memory_enabled",
    "weather_default_city",
    "dashboard_layout",
    "note_shortcuts",
    "ticket_wip_limits",
]


def export_temp_file():
    """An anonymous file on the same disk as the uploads: /tmp is a RAM disk on the server."""
    os.makedirs(settings.PRIVATE_MEDIA_ROOT, exist_ok=True)
    return tempfile.TemporaryFile(dir=settings.PRIVATE_MEDIA_ROOT)


def export_filename(user, now=None):
    stamp = timezone.localdate(now or timezone.now()).isoformat()
    return f"lunora-export-{slugify(user.get_username()) or 'konto'}-{stamp}.zip"


def write_user_export(user, fileobj):
    """Write the user's export archive into the binary file object."""
    with zipfile.ZipFile(fileobj, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("LIESMICH.txt", README.format(created=timezone.now().isoformat(timespec="seconds")))
        _add_json(archive, "konto.json", _account(user, archive))
        _add_json(archive, "notizen.json", _notes(user, archive))
        _add_json(archive, "doku.json", _docs(user))
        _add_json(archive, "aufgaben.json", _tasks(user, archive))
        _add_json(archive, "kalender.json", _calendar(user))
        _add_json(archive, "ki-anbieter.json", _ai_provider(user))
        _add_json(archive, "ki-chat.json", _ai_chats(user))
        _add_json(archive, "papierkorb.json", _trash(user))
        _add_json(archive, "nachrichten.json", _messages(user, archive))
        _add_json(archive, "vokabeln.json", _vocabulary(user))
        _add_json(archive, "urlaub.json", _vacation(user))
        _add_json(archive, "gewohnheiten.json", _habits(user))
        _add_json(
            archive,
            "lesezeichen.json",
            list(Bookmark.objects.filter(owner=user).values("title", "url", "description", "tags")),
        )
        _add_json(
            archive,
            "gespeicherte-suchen.json",
            list(SavedSearch.objects.filter(owner=user).values("query", "area")),
        )
        _add_json(
            archive, "countdowns.json", list(Countdown.objects.filter(owner=user).values("title", "date"))
        )
        _add_json(
            archive,
            "einkaufszettel.json",
            list(
                ShoppingItem.objects.filter(owner=user).values(
                    "name", "quantity", "is_done", "barcode", "created_at"
                )
            ),
        )
        _add_json(
            archive,
            "einkaufszettel-freigaben.json",
            [
                share.user.get_username()
                for share in ShoppingListShare.objects.filter(owner=user).select_related("user")
            ],
        )
        _add_json(
            archive,
            "einkaufsprodukte.json",
            list(
                ShoppingProduct.objects.filter(owner=user).values(
                    "barcode", "name", "brand", "package", "nutri_score", "nutrition", "created_at"
                )
            ),
        )
        _add_json(
            archive,
            "rezepte.json",
            list(
                Recipe.objects.filter(owner=user).values(
                    "title",
                    "servings",
                    "ingredients",
                    "instructions",
                    "source_url",
                    "created_at",
                    "updated_at",
                )
            ),
        )
        _add_json(
            archive,
            "wochenplan.json",
            [
                {"date": entry.date, "recipe": entry.recipe.title, "servings": entry.servings}
                for entry in MealPlanEntry.objects.filter(owner=user).select_related("recipe")
            ],
        )
        _add_json(archive, "ausgaben.json", _expense_groups(user))
        _add_json(archive, "vertraege.json", _contracts(user, archive))
        _add_json(
            archive,
            "kontakte.json",
            list(
                user.contacts.values(
                    "name",
                    "email",
                    "phone",
                    "address",
                    "birth_day",
                    "birth_month",
                    "birth_year",
                    "remind_days",
                    "notes",
                )
            ),
        )
        _add_json(
            archive,
            "verliehen-geliehen.json",
            list(
                user.loans.values("direction", "item", "person", "lent_on", "due_on", "returned_on", "notes")
            ),
        )
        _add_json(
            archive,
            "notiz-erinnerungen.json",
            [
                {"note": reminder.note.title, "remind_at": reminder.remind_at}
                for reminder in user.note_reminders.select_related("note")
            ],
        )
        _add_json(
            archive,
            "wunschlisten.json",
            [
                {
                    "title": wish_list.title,
                    "items": [
                        {
                            "title": item.title,
                            "url": item.url,
                            "price": item.price,
                            "currency": item.currency,
                            "quantity": item.quantity,
                            "priority": item.priority,
                            "target_price": item.target_price,
                            "fetched_at": item.fetched_at,
                            "created_at": item.created_at,
                            "price_history": list(item.price_points.values("price", "recorded_at")),
                        }
                        for item in wish_list.items.prefetch_related("price_points").all()
                    ],
                    # Who sees the list; what they reserved stays hidden from the owner here too.
                    "shared_with": [share.user.username for share in wish_list.shares.select_related("user")],
                }
                for wish_list in WishList.objects.filter(owner=user)
            ],
        )
        _add_json(
            archive,
            "wunschlisten-geschenke.json",
            [
                {
                    "list": reservation.item.wish_list.title,
                    "owner": reservation.item.wish_list.owner.username,
                    "item": reservation.item.title,
                    "url": reservation.item.url,
                    "reserved_at": reservation.created_at,
                }
                for reservation in user.wish_reservations.select_related("item__wish_list__owner")
            ],
        )
        for diagram in UmlDiagram.objects.filter(owner=user):
            name = f"uml/{diagram.pk}-{slugify(diagram.title) or 'diagramm'}.json"
            _add_json(archive, name, {"title": diagram.title, "document": diagram.document})
        for board in Whiteboard.objects.filter(owner=user):
            name = f"whiteboards/{board.pk}-{slugify(board.title) or 'whiteboard'}.json"
            _add_json(
                archive,
                name,
                {"format": "lunora-whiteboard", "title": board.title, "document": board.document},
            )
            for image in board.images.all():
                extension = Path(image.file.name).suffix
                _add_file(archive, f"whiteboards/{board.pk}-bilder/{image.file_id}{extension}", image.file)
        _add_json(archive, "retros.json", _retros(user))
        _add_json(archive, "planning_poker.json", _poker_sessions(user))
        _add_json(
            archive,
            "whiteboard-kommentare.json",
            [
                {"whiteboard": comment.board.title, "text": comment.body, "erstellt": comment.created_at}
                for comment in WhiteboardComment.objects.filter(author=user).select_related("board")
            ],
        )


def _poker_sessions(user):
    """Own Planning Poker sessions; invite tokens stay out of exports."""
    sessions = []
    for session in PokerSession.objects.filter(owner=user).prefetch_related("rounds__task"):
        sessions.append(
            {
                "title": session.title,
                "deck": session.deck,
                "created_at": session.created_at.isoformat(),
                "rounds": [
                    {
                        "title": r.title,
                        "ticket_key": r.task.key if r.task_id and r.task.key else "",
                        "state": r.state,
                        "final_estimate": r.final_estimate,
                        "applied_story_points": r.applied_story_points,
                    }
                    for r in session.rounds.all()
                ],
            }
        )
    return sessions


def _retros(user):
    """Own retros; the invite token stays out, authors and assignees appear by name only."""
    retros = []
    for board in RetroBoard.objects.filter(owner=user).prefetch_related(
        "columns", "actions__assignee__user__profile", "actions__task", "previous"
    ):
        columns = {column.pk: column.title for column in board.columns.all()}
        retros.append(
            {
                "title": board.title,
                "icebreaker": board.icebreaker,
                "mode": board.mode,
                "canvas_template": board.canvas_template,
                "phase": board.get_phase_display(),
                "created_at": board.created_at,
                "columns": list(columns.values()),
                "topics": [
                    {
                        "column": columns[topic["column_id"]],
                        "text": topic["text"],
                        "grouped": topic["children"],
                        "votes": topic["votes"],
                        "discussed": topic["discussed"],
                        **(
                            {
                                "pos_x": topic["pos_x"],
                                "pos_y": topic["pos_y"],
                                "tone": topic["tone"],
                            }
                            if board.mode == RetroBoard.MODE_CANVAS
                            else {}
                        ),
                    }
                    for topic in ranked_topics(board)
                ],
                "actions": [
                    {
                        "title": action.title,
                        "description": action.description,
                        "assignee": participant_name(action.assignee) if action.assignee else "",
                        "done": action_done(action),
                    }
                    for action in board.actions.all()
                ],
                "follows_up_on": board.previous.title if board.previous else "",
                # Totals only, like on the board: who gave which score stays out.
                "rating": rating_summary(board),
            }
        )
    return retros


def _contracts(user, archive):
    return [
        {
            **{name: getattr(contract, name) for name in CONTRACT_FIELDS},
            "files": [
                {
                    "name": item.original_name,
                    "created_at": item.created_at,
                    "file": _add_file(
                        archive, f"vertraege/{_safe_name(item.file_id, item.original_name)}", item.file
                    ),
                }
                for item in contract.files.all()
            ],
        }
        for contract in user.contracts.prefetch_related("files")
    ]


def _expense_groups(user):
    """The user's expense groups with every expense, people by display name (others' e-mails stay out)."""
    groups = []
    for group in ExpenseGroup.objects.filter(members__user=user).prefetch_related(
        "members__user__profile", "expenses__shares__user__profile", "expenses__paid_by__profile"
    ):
        groups.append(
            {
                "name": group.name,
                "members": [display_name(member.user) for member in group.members.all()],
                "expenses": [
                    {
                        "title": expense.title,
                        "category": expense.category,
                        "amount": expense.amount,
                        "spent_on": expense.spent_on,
                        "is_settlement": expense.is_settlement,
                        "paid_by": display_name(expense.paid_by) if expense.paid_by else None,
                        "shares": [
                            {
                                "person": display_name(share.user) if share.user else None,
                                "amount": share.amount,
                            }
                            for share in expense.shares.all()
                        ],
                    }
                    for expense in group.expenses.all()
                ],
                "monthly": [
                    {
                        "title": rule.title,
                        "amount": rule.amount,
                        "day_of_month": rule.day_of_month,
                        "next_on": rule.next_on,
                        "paid_by": display_name(rule.paid_by) if rule.paid_by else None,
                    }
                    for rule in group.recurring_expenses.select_related("paid_by__profile")
                ],
            }
        )
    return groups


def _add_json(archive, name, data):
    archive.writestr(name, json.dumps(data, cls=DjangoJSONEncoder, ensure_ascii=False, indent=2))


def _add_file(archive, name, field_file):
    """Copy a stored file into the archive; returns the archive path or None when it is missing."""
    try:
        with field_file.open("rb") as source, archive.open(name, "w") as target:
            shutil.copyfileobj(source, target)
    except (FileNotFoundError, OSError, ValueError):
        return None
    return name


def _project_rows(user, archive):
    rows = []
    for project in TaskList.objects.filter(owner=user).select_related("repository"):
        row = {
            "id": project.pk,
            "name": project.name,
            "key": project.key,
            "color": project.color,
            "description_templates": project.description_templates,
        }
        row["components"] = [
            {
                "name": component.name,
                "default_assignee": component.default_assignee.get_username()
                if component.default_assignee_id
                else None,
            }
            for component in project.components.select_related("default_assignee")
        ]
        repository = getattr(project, "repository", None)
        if repository:
            # The webhook secret and address are credentials and stay out of the export.
            row["github"] = {
                "repository": repository.full_name,
                "auto_status": repository.auto_status,
                "test_branch": repository.test_branch,
                "release_branch": repository.release_branch,
            }
        if project.image and archive is not None:
            extension = posixpath.splitext(project.image.name)[1]
            row["image"] = _add_file(archive, f"tickets/projekt-{project.key}{extension}", project.image)
        rows.append(row)
    return rows


def _safe_name(file_id, original_name):
    # basename() drops any directory part a crafted upload name might carry.
    return f"{file_id}-{posixpath.basename(original_name.replace(chr(92), '/')) or 'datei'}"


def _account(user, archive):
    profile = getattr(user, "profile", None)
    data = {
        "username": user.get_username(),
        "email": user.email,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "date_joined": user.date_joined,
        "last_login": user.last_login,
    }
    if profile is not None:
        data["profile"] = {field: getattr(profile, field) for field in PROFILE_FIELDS}
        data["profile"]["two_factor_enabled"] = profile.totp_enabled_at is not None
        data["profile"]["passkeys"] = list(user.passkeys.values("name", "created_at", "last_used_at"))
        data["profile"]["assistant_clients"] = list(
            user.assistant_clients.values("client_id", "first_used_at", "last_used_at", "revoked_at")
        )
        if profile.profile_image:
            extension = posixpath.splitext(profile.profile_image.name)[1]
            data["profile"]["profile_image"] = _add_file(
                archive, f"konto/profilbild{extension}", profile.profile_image
            )
    return data


def _notes(user, archive):
    notes = []
    tags = {}
    for note_id, name in NoteTag.objects.filter(user=user).values_list("note_id", "name"):
        tags.setdefault(note_id, []).append(name)
    for note in Note.objects.filter(owner=user).prefetch_related("attachments").order_by("id"):
        markdown_name = f"notizen/{note.pk}-{note_markdown_filename(note)}"
        archive.writestr(markdown_name, render_note_markdown(note))
        attachments = [
            {
                "name": item.original_name,
                "content_type": item.content_type,
                "size": item.size,
                "file": _add_file(
                    archive,
                    f"notizen/anhaenge/{note.pk}/{_safe_name(item.file_id, item.original_name)}",
                    item.file,
                ),
            }
            for item in note.attachments.all()
        ]
        # One file per note: up to 100 versions each are too much to hold in memory for all notes at once.
        versions = [
            {
                "revision": version.source_revision,
                "title": version.title,
                "document": version.document,
                "reason": version.get_reason_display(),
                "saved_by": display_name(version.created_by) if version.created_by else None,
                "created_at": version.created_at,
            }
            for version in note.versions.select_related("created_by__profile")
        ]
        versions_name = f"notizen/versionen/{note.pk}.json" if versions else None
        if versions:
            _add_json(archive, versions_name, versions)
        notes.append(
            {
                "id": note.pk,
                "title": note.title,
                "document": note.document,
                "plain_text": note.plain_text,
                "markdown": markdown_name,
                "tags": tags.get(note.pk, []),
                "in_trash": note.deleted_at is not None,
                "created_at": note.created_at,
                "updated_at": note.updated_at,
                "attachments": attachments,
                "versions": versions_name,
            }
        )
    return {
        "notes": notes,
        "folders": list(NoteFolder.objects.filter(owner=user).values("id", "name", "parent_id")),
        # People by display name, so their e-mail addresses stay out.
        "shared_folders": [
            {"folder_id": share.folder_id, "with": display_name(share.user), "role": share.role}
            for share in NoteFolderShare.objects.filter(folder__owner=user).select_related("user__profile")
        ],
        "templates": list(NoteTemplate.objects.filter(owner=user).values("name", "document", "created_at")),
    }


def _docs(user):
    spaces = DocSpace.objects.filter(owner=user).select_related("task_list").order_by("id")
    return [
        {
            "name": space.name,
            "description": space.description,
            "color": space.color,
            "project": space.task_list.key if space.task_list else None,
            "created_at": space.created_at,
            "pages": [
                {
                    "id": page.pk,
                    "note_id": page.note_id,
                    "parent_id": page.parent_id,
                    "position": page.position,
                    "release": page.release.name if page.release else None,
                    "tickets": [ticket.key for ticket in page.tickets.all()],
                }
                for page in space.pages.select_related("release").prefetch_related("tickets__task_list")
            ],
        }
        for space in spaces
    ]


def _tasks(user, archive=None):
    tasks = (
        Task.objects.filter(user=user)
        .select_related("release", "component")
        .prefetch_related(
            "labels",
            "comments__author",
            "shares__user",
            "events__actor",
            "links_out__to_task__task_list",
            "links_in__from_task__task_list",
            "attachments",
            "dev_items",
        )
        .order_by("id")
    )
    return {
        "lists": _project_rows(user, archive),
        "releases": list(
            Release.objects.filter(task_list__owner=user).values(
                "id", "task_list_id", "name", "release_date", "released_at"
            )
        ),
        "sprints": list(
            Sprint.objects.filter(owner=user).values(
                "id",
                "name",
                "goal",
                "state",
                "is_infinite",
                "start_date",
                "end_date",
                "started_at",
                "completed_at",
            )
        ),
        "labels": list(TaskLabel.objects.filter(owner=user).values("id", "name", "color")),
        "tasks": [
            {
                "id": task.pk,
                "key": task.key,
                "kind": task.kind,
                "title": task.title,
                "description": task.description,
                "due_at": task.due_at,
                "priority": task.priority,
                "story_points": task.story_points,
                "recurrence_rule": task.recurrence_rule,
                "recurrence_interval": task.recurrence_interval,
                "recurrence_weekdays": task.recurrence_weekdays,
                "recurrence_until": task.recurrence_until,
                "recurrence_count": task.recurrence_count,
                "is_done": task.is_done,
                "is_in_progress": task.is_in_progress,
                "status": task.status,
                "resolution": task.resolution,
                "completed_at": task.completed_at,
                "archived_at": task.archived_at,
                "sprint_id": task.sprint_id,
                "shared_with": [share.user.get_username() for share in task.shares.all()],
                "list_id": task.task_list_id,
                "parent_id": task.parent_id,
                "epic_id": task.epic_id,
                "label_ids": [label.pk for label in task.labels.all()],
                "created_at": task.created_at,
                "comments": [
                    {
                        "author": comment.author.get_username(),
                        "body": comment.body,
                        "created_at": comment.created_at,
                        "edited_at": comment.edited_at,
                        "via_assistant": comment.via_assistant,
                    }
                    for comment in task.comments.all()
                ],
                "history": [
                    {
                        "actor": event.actor.get_username() if event.actor else None,
                        "via_assistant": event.via_assistant,
                        "via_github": event.via_github,
                        "field": event.field,
                        "old": event.old_value,
                        "new": event.new_value,
                        "at": event.created_at,
                    }
                    for event in task.events.all()
                ],
                "release": task.release.name if task.release_id else None,
                "component": task.component.name if task.component_id else None,
                "attachments": [
                    {
                        "name": item.original_name,
                        "content_type": item.content_type,
                        "size": item.size,
                        "created_at": item.created_at,
                        "file": _add_file(
                            archive,
                            f"tickets/anhaenge/{task.pk}/{_safe_name(item.file_id, item.original_name)}",
                            item.file,
                        )
                        if archive is not None
                        else None,
                    }
                    for item in task.attachments.all()
                ],
                "development": [
                    {
                        "kind": item.kind,
                        "ref": item.ref,
                        "title": item.title,
                        "url": item.url,
                        "state": item.state,
                        "branch": item.branch,
                        "base_branch": item.base_branch,
                        "author": item.author,
                        "at": item.occurred_at,
                        "linked_by_hand": item.manual,
                        "unlinked": item.dismissed,
                    }
                    for item in task.dev_items.all()
                ],
                "links": [
                    {"kind": link.kind, "label": link_label(link, task), "with": link.to_task.key}
                    for link in task.links_out.all()
                ]
                + [
                    {"kind": link.kind, "label": link_label(link, task), "with": link.from_task.key}
                    for link in task.links_in.all()
                ],
            }
            for task in tasks
        ],
        # Own tracked time, also on tasks of others (shared or assigned).
        "time_entries": [
            {
                "task_id": entry.task_id,
                "task": entry.task.title,
                "started_at": entry.started_at,
                "ended_at": entry.ended_at,
                "seconds": entry.duration_seconds(),
            }
            for entry in TaskTimeEntry.objects.filter(user=user).select_related("task").order_by("started_at")
        ],
        "templates": [
            {
                "title": template.title,
                "priority": template.priority,
                "list_id": template.task_list_id,
                "label_ids": [label.pk for label in template.labels.all()],
                "subtasks": template.subtask_titles,
            }
            for template in TaskTemplate.objects.filter(owner=user).prefetch_related("labels")
        ],
        "starred": [
            {
                "kind": "project" if star.project_id else "ticket",
                "key": star.project.key if star.project_id else (star.task.key if star.task_id else ""),
                "title": star.project.name if star.project_id else (star.task.title if star.task_id else ""),
                "created_at": star.created_at,
            }
            for star in TicketStar.objects.filter(user=user).select_related("project", "task__task_list")
        ],
        "watching": [
            {"key": watch.task.key, "title": watch.task.title, "watching": watch.is_watching}
            for watch in TicketWatcher.objects.filter(user=user).select_related("task__task_list")
        ],
        "saved_filters": [
            {
                "name": saved.name,
                "params": saved.params,
                "is_default": saved.is_default,
                "created_at": saved.created_at,
            }
            for saved in SavedTicketFilter.objects.filter(user=user)
        ],
    }


def _ai_provider(user):
    """The own provider of the AI chat; its API key stays out."""
    return list(
        AiProviderConnection.objects.filter(user=user).values(
            "provider", "model", "daily_limit", "created_at"
        )
    )


def _ai_chats(user):
    return {
        "chats": [
            {
                "title": chat.title,
                "created_at": chat.created_at,
                "turns": [
                    {
                        "question": turn.question,
                        "image_count": turn.image_count,
                        "answer": turn.answer,
                        "actions": turn.actions,
                        "asked_at": turn.asked_at,
                    }
                    for turn in chat.turns.all()
                ],
            }
            for chat in user.ai_chats.prefetch_related("turns")
        ],
        "memory": list(user.ai_memories.values("text", "created_at")),
    }


def _calendar(user):
    return {
        "events": list(
            # Events of subscribed calendars are copies of someone else's data, re-fetched on every sync.
            CalendarEvent.objects.filter(user=user, subscription=None).values(
                "title",
                "category",
                "description",
                "location",
                "start_at",
                "end_at",
                "is_all_day",
                "recurrence_rule",
            )
        ),
        "reminders": list(
            CalendarReminder.objects.filter(user=user).values("title", "due_at", "is_done", "created_at")
        ),
        # The address stays out: it is a credential that reads the external calendar.
        "subscriptions": list(
            CalendarSubscription.objects.filter(user=user).values("name", "color", "icon", "created_at")
        ),
        # OAuth tokens stay out; only metadata of the linked Google Calendar connection is exported.
        "google_calendar": list(
            GoogleCalendarConnection.objects.filter(user=user).values(
                "account_email", "calendars", "created_at"
            )
        ),
        "comments": [
            {"event": comment.event.title, "body": comment.body, "created_at": comment.created_at}
            for comment in CalendarEventComment.objects.filter(author=user).select_related("event")
        ],
    }


TRASH_EXPORT_FIELDS = (
    "title",
    "description",
    "location",
    "start_at",
    "end_at",
    "is_all_day",
    "due_at",
    "is_done",
    "cadence",
    "source_language",
    "target_language",
    "servings",
    "ingredients",
    "instructions",
    "name",
    "provider",
    "category",
    "amount",
    "interval",
    "start_date",
    "cancelled_on",
    "email",
    "phone",
    "address",
    "birth_day",
    "birth_month",
    "birth_year",
    "item",
    "person",
    "direction",
    "lent_on",
    "due_on",
    "returned_on",
    "notes",
    "url",
    "tags",
    "price",
    "currency",
    "quantity",
    "document",
)
TRASH_EXPORT_MODELS = {
    "app.task",
    "app.calendarevent",
    "app.habit",
    "app.vocabularylist",
    "app.recipe",
    "app.contract",
    "app.contact",
    "app.loan",
    "app.bookmark",
    "app.wishlist",
    "app.wishlistitem",
    "app.retroboard",
    "app.umldiagram",
    "app.whiteboard",
}


def _trash(user):
    # Only the deleted things themselves: the snapshot also holds other people's ids.
    return [
        {
            "kind": item.kind,
            "deleted_at": item.deleted_at,
            "items": [
                {name: row["fields"][name] for name in TRASH_EXPORT_FIELDS if name in row["fields"]}
                for row in item.payload
                if row.get("model") in TRASH_EXPORT_MODELS
            ],
        }
        for item in TrashedItem.objects.filter(user=user)
    ]


def _messages(user, archive):
    messages = (
        ChatMessage.objects.filter(sender=user, is_deleted=False)
        .select_related("conversation", "poll")
        .prefetch_related("conversation__member_rows__user__profile", "poll__options__votes")
        .order_by("created_at", "id")
    )
    attachment_paths = {
        item.message_id: _add_file(
            archive, f"nachrichten/anhaenge/{_safe_name(item.file_id, item.original_name)}", item.file
        )
        for item in ChatMessageAttachment.objects.filter(message__sender=user, message__is_deleted=False)
    }
    return [
        {
            "conversation_id": message.conversation_id,
            "conversation": message.conversation.display_title_for(user),
            "body": message.body,
            "forwarded": message.is_forwarded,
            "created_at": message.created_at,
            "edited_at": message.edited_at,
            "attachment": attachment_paths.get(message.pk),
            "poll": _poll_export(message),
        }
        for message in messages
    ] + [
        {
            "conversation_id": scheduled.conversation_id,
            "conversation": scheduled.conversation.display_title_for(user),
            "body": scheduled.body,
            "scheduled_for": scheduled.send_at,
            "created_at": scheduled.created_at,
        }
        for scheduled in ScheduledChatMessage.objects.filter(sender=user)
        .select_related("conversation")
        .prefetch_related("conversation__member_rows__user__profile")
    ]


def _poll_export(message):
    poll = getattr(message, "poll", None)
    if poll is None:
        return None
    return {
        "question": poll.question,
        "allows_multiple": poll.allows_multiple,
        "closed_at": poll.closed_at,
        "options": [{"text": option.text, "votes": len(option.votes.all())} for option in poll.options.all()],
    }


def _vocabulary(user):
    return [
        {
            "title": item.title,
            "source_language": item.source_language,
            "target_language": item.target_language,
            "cards": list(
                item.cards.values(
                    "term", "translation", "note", "box", "due_at", "correct_count", "wrong_count"
                )
            ),
        }
        for item in VocabularyList.objects.filter(owner=user)
    ]


def _vacation(user):
    return {
        "years": [
            {
                "year": year.year,
                "allowance_days": year.allowance_days,
                "subdivision": year.subdivision,
                "custom_holidays": list(year.custom_holidays.values("date", "name", "day_value")),
            }
            for year in VacationYear.objects.filter(user=user)
        ],
        "periods": list(
            VacationPeriod.objects.filter(user=user).values("name", "start_date", "end_date", "notes")
        ),
        "day_plan_exceptions": list(
            DayPlanException.objects.filter(user=user).values("kind", "start_date", "end_date", "note")
        ),
    }


def _habits(user):
    return [
        {
            "title": habit.title,
            "cadence": habit.cadence,
            "color": habit.color,
            "reminder_time": habit.reminder_time,
            "created_at": habit.created_at,
            "checked_days": [check.date for check in habit.checks.all()],
        }
        for habit in Habit.objects.filter(owner=user).prefetch_related("checks")
    ]
