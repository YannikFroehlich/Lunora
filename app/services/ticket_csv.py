"""CSV export and import of tickets (LUNORA-103).

The export writes what the backlog shows (same scope, view and filters) with ``;`` as separator
and a byte order mark, so spreadsheet programs open it with umlauts intact. The import reads such a
file (or any other CSV) into one project: columns are mapped to fields, every row is checked with
the page's TaskForm, and either every row is created or none. Names that match nothing (people,
labels, epics, components, releases) are errors of their row, never dropped silently.
"""

import csv
import io
from datetime import datetime

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from app.forms import TaskForm
from app.models import Release, Task, TaskLabel
from app.services.notes import display_name
from app.services.notifications import materialize_task_assignment_notifications
from app.services.tasks import record_ticket_created
from app.services.tickets import BACKLOG_VIEWS, board_filters, filter_tickets, mine_filter, scope_tickets
from app.services.user_preferences import localtime_for_user

MAX_BYTES = 512 * 1024
MAX_ROWS = 500
MAX_COLUMNS = 40
# Imports (each preview counts) per user and hour.
IMPORT_HITS_PER_HOUR = 30

EXPORT_COLUMNS = [
    "Schlüssel",
    "Titel",
    "Typ",
    "Status",
    "Lösung",
    "Priorität",
    "Story Points",
    "Bearbeiter",
    "Melder",
    "Epic",
    "Komponente",
    "Sprint",
    "Release",
    "Labels",
    "Fällig",
    "Start",
    "Erstellt",
    "Erledigt",
    "Beschreibung",
]

# What a column can be imported as, in the order the mapping offers them.
IMPORT_FIELDS = {
    "": "Nicht importieren",
    "title": "Titel",
    "description": "Beschreibung",
    "kind": "Typ",
    "status": "Status",
    "priority": "Priorität",
    "points": "Story Points",
    "assignee": "Bearbeiter",
    "labels": "Labels",
    "epic": "Epic",
    "component": "Komponente",
    "release": "Release",
    "due": "Fällig",
    "start": "Start",
}
# Column headings recognized without mapping by hand (German export, English Jira-style exports).
HEADER_ALIASES = {
    "titel": "title",
    "title": "title",
    "summary": "title",
    "zusammenfassung": "title",
    "beschreibung": "description",
    "description": "description",
    "typ": "kind",
    "type": "kind",
    "issue type": "kind",
    "vorgangstyp": "kind",
    "status": "status",
    "priorität": "priority",
    "prioritaet": "priority",
    "priority": "priority",
    "story points": "points",
    "story point estimate": "points",
    "storypoints": "points",
    "sp": "points",
    "punkte": "points",
    "bearbeiter": "assignee",
    "assignee": "assignee",
    "labels": "labels",
    "label": "labels",
    "epic": "epic",
    "epic link": "epic",
    "komponente": "component",
    "komponenten": "component",
    "component": "component",
    "components": "component",
    "release": "release",
    "fix version": "release",
    "fix versions": "release",
    "fällig": "due",
    "faellig": "due",
    "due": "due",
    "due date": "due",
    "fälligkeit": "due",
    "start": "start",
    "start date": "start",
}

# Characters that make spreadsheet programs read a cell as a formula.
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _cell(value):
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(FORMULA_PREFIXES) else text


def _when(value, user, *, with_time=True):
    if not value:
        return ""
    if not with_time:
        return value.strftime("%d.%m.%Y")
    return localtime_for_user(value, user).strftime("%d.%m.%Y %H:%M")


def export_tickets(user, projects, params):
    """The tickets the backlog shows for ``params`` (view and filters) as CSV text."""
    now = timezone.now()
    view = params.get("view") if params.get("view") in BACKLOG_VIEWS else ""
    view_filters = {
        "open": Q(is_done=False),
        "mine": mine_filter(user) & Q(is_done=False),
        "overdue": Q(is_done=False, due_at__lt=now),
        "done": Q(is_done=True),
    }
    tickets = scope_tickets(user, projects).filter(parent__isnull=True, archived_at__isnull=True)
    if view:
        tickets = tickets.filter(view_filters[view])
    tickets = (
        filter_tickets(tickets, board_filters(user, projects, params))
        .select_related(
            "task_list",
            "epic__task_list",
            "component",
            "sprint",
            "release",
            "user__profile",
            "assignee__profile",
        )
        .prefetch_related("labels")
        .order_by("task_list__position", "task_list_id", "number")
        .distinct()
    )
    buffer = io.StringIO()
    buffer.write("﻿")
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow(EXPORT_COLUMNS)
    for task in tickets:
        writer.writerow(
            _cell(value)
            for value in (
                task.key,
                task.title,
                task.kind_label,
                dict(Task.STATUS_CHOICES).get(task.stage, task.stage),
                task.resolution_label if task.is_done and task.resolution else "",
                task.get_priority_display() if task.priority not in ("", Task.PRIORITY_NONE) else "",
                "" if task.story_points is None else task.story_points,
                display_name(task.assignee) if task.assignee_id else "",
                display_name(task.user),
                task.epic.key if task.epic_id else "",
                task.component.name if task.component_id else "",
                task.sprint.name if task.sprint_id else "",
                task.release.name if task.release_id else "",
                ", ".join(label.name for label in task.labels.all()),
                _when(task.due_at, user),
                _when(task.start_date, user, with_time=False),
                _when(task.created_at, user),
                _when(task.completed_at, user) if task.is_done else "",
                task.description,
            )
        )
    return buffer.getvalue()


def decode_csv(raw):
    """The text of an uploaded file (UTF-8, else Windows-1252); ValidationError when it's too big or
    no text."""
    if len(raw) > MAX_BYTES:
        raise ValidationError(f"Die Datei ist zu groß (höchstens {MAX_BYTES // 1024} KB).")
    if isinstance(raw, bytes):
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", errors="replace")
    else:
        text = raw.removeprefix("\ufeff")
    if "\x00" in text:
        raise ValidationError("Das ist keine CSV-Datei.")
    return text


def read_csv(text):
    """``(header, rows)`` of the CSV text; ValidationError for files it can't take."""
    first_line = text.split("\n", 1)[0]
    delimiter = max((";", ",", "\t"), key=first_line.count)
    try:
        rows = [
            row
            for row in csv.reader(io.StringIO(text), delimiter=delimiter)
            if any(cell.strip() for cell in row)
        ]
    except csv.Error as error:
        raise ValidationError("Die CSV-Datei ließ sich nicht lesen.") from error
    if not rows:
        raise ValidationError("Die Datei ist leer.")
    header, rows = rows[0], rows[1:]
    if len(header) > MAX_COLUMNS:
        raise ValidationError(f"Höchstens {MAX_COLUMNS} Spalten.")
    if not rows:
        raise ValidationError("Die Datei hat nur eine Kopfzeile.")
    if len(rows) > MAX_ROWS:
        raise ValidationError(f"Höchstens {MAX_ROWS} Zeilen auf einmal.")
    return [cell.strip() for cell in header], rows


def guess_mapping(header):
    """Each column's field from its heading; a field is taken by its first column only."""
    mapping, taken = [], set()
    for heading in header:
        field = HEADER_ALIASES.get(heading.strip().lstrip("'").casefold(), "")
        mapping.append("" if field in taken else field)
        taken.add(field)
    return mapping


def mapping_errors(mapping):
    errors = []
    if "title" not in mapping:
        errors.append("Eine Spalte muss als Titel importiert werden.")
    for field in {field for field in mapping if field and mapping.count(field) > 1}:
        errors.append(f"„{IMPORT_FIELDS[field]}“ ist mehreren Spalten zugeordnet.")
    return errors


def _choice(value, choices, name):
    wanted = value.casefold()
    for key, label in choices:
        if wanted in (key.casefold(), label.casefold()):
            return key
    raise ValidationError(f"Unbekannte{name} „{value}“.")


def _date(value, *, with_time):
    formats = ["%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y"]
    if with_time:
        formats = ["%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%d.%m.%Y %H:%M", "%d.%m.%y %H:%M", *formats]
    for pattern in formats:
        try:
            return datetime.strptime(value, pattern), "%H" in pattern
        except ValueError:
            continue
    raise ValidationError(f"Unbekanntes Datum „{value}“ (z. B. 24.12.2026 oder 2026-12-24).")


class _Lookups:
    """Names of the user's people, labels, epics, components and releases, read once per import."""

    def __init__(self, user, project):
        self.people = {}
        for person in get_user_model().objects.filter(is_active=True).select_related("profile"):
            for name in {display_name(person), person.get_username(), person.email}:
                if name:
                    self.people.setdefault(name.casefold(), set()).add(person.pk)
        self.labels = {label.name.casefold(): label for label in TaskLabel.objects.filter(owner=user)}
        epics = Task.objects.filter(user=user, task_list=project, kind=Task.KIND_EPIC, is_done=False)
        self.epics = {}
        for epic in epics:
            self.epics.setdefault(epic.key.casefold(), epic)
            self.epics.setdefault(epic.title.casefold(), epic)
        self.components = {component.name.casefold(): component for component in project.components.all()}
        self.releases = {
            release.name.casefold(): release for release in Release.objects.filter(task_list=project)
        }

    def person(self, name):
        found = self.people.get(name.casefold(), set())
        if not found:
            raise ValidationError(f"Unbekannter Bearbeiter „{name}“.")
        if len(found) > 1:
            raise ValidationError(f"Bearbeiter „{name}“ ist nicht eindeutig.")
        return next(iter(found))


def _row_data(row, mapping, project, lookups):
    """TaskForm data, status and release of one CSV row, plus its errors."""
    values = {
        field: row[index].strip() if index < len(row) else "" for index, field in enumerate(mapping) if field
    }
    values = {
        field: value[1:] if value.startswith("'") and value[1:2] in FORMULA_PREFIXES else value
        for field, value in values.items()
    }
    data = {"task_list": project.pk, "title": values.get("title", ""), "kind": Task.KIND_TASK}
    extra = {"status": Task.STATUS_OPEN, "release": None}
    errors = []

    def check(field, convert):
        if values.get(field):
            try:
                convert(values[field])
            except ValidationError as error:
                errors.extend(error.messages)

    def set_value(key, value):
        data[key] = value

    check("description", lambda value: set_value("description", value))
    check("kind", lambda value: set_value("kind", _choice(value, Task.KIND_CHOICES, "r Typ")))
    check(
        "priority", lambda value: set_value("priority", _choice(value, Task.PRIORITY_CHOICES, " Priorität"))
    )
    check("status", lambda value: extra.update(status=_choice(value, Task.STATUS_CHOICES, "r Status")))

    def points(value):
        # "5" or a Jira export's "5.0" (LUNORA-95); only the scale's values.
        number = value.replace(",", ".")
        number = number[: -len(".0")] if number.endswith(".0") else number
        if not number.isdigit() or int(number) not in dict(Task.STORY_POINT_CHOICES):
            allowed = ", ".join(label for _value, label in Task.STORY_POINT_CHOICES)
            raise ValidationError(f"Story Points „{value}“ gibt es nicht (erlaubt: {allowed}).")
        data["story_points"] = int(number)

    check("points", points)
    check("assignee", lambda value: set_value("assignee", lookups.person(value)))

    def labels(value):
        names = [name.strip().lstrip("#") for name in value.replace(";", ",").split(",") if name.strip()]
        unknown = [name for name in names if name.casefold() not in lookups.labels]
        if unknown:
            raise ValidationError(f"Unbekannte Labels: {', '.join(unknown)}.")
        data["labels"] = [lookups.labels[name.casefold()].pk for name in names]

    check("labels", labels)

    def named(table, label):
        def convert(value):
            item = table.get(value.casefold())
            if item is None:
                raise ValidationError(f"{label} „{value}“ gibt es in {project.key} nicht.")
            return item

        return convert

    check("epic", lambda value: set_value("epic", named(lookups.epics, "Ein offenes Epic")(value).pk))
    check(
        "component",
        lambda value: set_value("component", named(lookups.components, "Die Komponente")(value).pk),
    )
    check("release", lambda value: extra.update(release=named(lookups.releases, "Das Release")(value)))

    def due(value):
        moment, has_time = _date(value, with_time=True)
        data["due_at"] = moment.strftime("%Y-%m-%dT%H:%M" if has_time else "%Y-%m-%dT09:00")

    check("due", due)
    check(
        "start", lambda value: set_value("start_date", _date(value, with_time=False)[0].strftime("%Y-%m-%d"))
    )
    if not data["title"]:
        errors.append("Der Titel fehlt.")
    return values, data, extra, errors


def preview_import(user, project, header, rows, mapping):
    """Every row with its mapped values and errors; ``forms`` holds a valid TaskForm per row when
    no row has an error."""
    lookups = _Lookups(user, project)
    preview = []
    for number, row in enumerate(rows, start=2):
        values, data, extra, errors = _row_data(row, mapping, project, lookups)
        form = TaskForm(data=data, user=user)
        form.parse_quick_add = False
        if not errors and not form.is_valid():
            errors = [error for field_errors in form.errors.values() for error in field_errors]
        preview.append({"line": number, "values": values, "errors": errors, "form": form, "extra": extra})
    return preview


@transaction.atomic
def import_tickets(user, project, preview):
    """Create one ticket per previewed row; nothing when any row has an error. Returns the tickets."""
    if any(item["errors"] for item in preview):
        return []
    now = timezone.now()
    created = []
    for item in preview:
        form = item["form"]
        task = form.save(commit=False)
        task.user = user
        task.priority = task.priority or Task.PRIORITY_NONE
        task.recurrence_rule = Task.RECURRENCE_NONE
        status = item["extra"]["status"]
        task.stage = status
        task.is_done = status == Task.STATUS_DONE
        task.is_in_progress = status in Task.WORKING_STAGES
        task.completed_at = now if task.is_done else None
        release = item["extra"]["release"]
        if release and task.parent_id is None:
            task.release = release
        task.save()
        form.save_m2m()
        record_ticket_created(task, user)
        created.append(task)
    materialize_task_assignment_notifications(created)
    return created
