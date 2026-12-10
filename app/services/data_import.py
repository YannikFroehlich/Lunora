"""Import counterpart to the data export: Markdown files become notes, .ics files become events.

Both parsers are hand-written on the stdlib, like the rest of Lunora's file formats. Imported notes
still pass validate_note_document, so a parser bug can only fail an import, never store bad JSON.
"""

import calendar
import re
import uuid
from datetime import UTC, date, datetime, time, timedelta
from itertools import groupby
from pathlib import PurePath
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core.exceptions import ValidationError
from django.db import transaction

from app.models import CalendarEvent
from app.services.calendar_service import MANUAL_RECURRENCE_MAX_INSTANCES
from app.services.docx_import import import_docx_upload
from app.services.note_content import (
    ALLOWED_CODE_LANGUAGES,
    document_plain_text,
    safe_link_href,
    validate_note_document,
)
from app.services.notes import create_note
from app.services.user_preferences import get_user_zoneinfo

MAX_IMPORT_FILES = 20
MAX_IMPORT_FILE_BYTES = 2 * 1024 * 1024
MARKDOWN_EXTENSIONS = {".md", ".markdown", ".txt"}
ICS_EXTENSIONS = {".ics"}
DOCX_EXTENSIONS = {".docx"}
# Unbounded series ("every year") are expanded this far ahead, like the event form's own limit.
RECURRENCE_HORIZON_DAYS = 1825

# ---- Markdown → Tiptap document ----------------------------------------------------------------

# Files come from users, so a pattern must not backtrack polynomially: no adjacent \s* or lazy groups
# before an end anchor. Trailing "#" of a heading and table cells are taken apart in plain Python.
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
RULE_RE = re.compile(r"^ {0,3}([-*_])(?:\s*\1){2,}\s*$")
FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})\s*([\w+-]*)")
LIST_RE = re.compile(r"^(\s*)([-*+]|\d{1,9}[.)])\s+(?:\[([ xX])\]\s+)?(.*)$")
TABLE_SEPARATOR_CELL_RE = re.compile(r":?-{3,}:?")
MATH_BLOCK_RE = re.compile(r"^\$\$(.+)\$\$$")
# The export writes this byline under the title; it is not part of the note's content.
EXPORT_BYLINE_PREFIX = "*Zuletzt bearbeitet am "
# ponytail: INLINE_RE rescans to the line's end for every unclosed delimiter, so its cost grows with the
# square of the line. These limits bound that to seconds per file; a linear scanner would remove them.
MAX_INLINE_CHARS = 10_000
MAX_INLINE_COST = 1_000_000_000
MAX_INLINE_DEPTH = 8
INLINE_RE = re.compile(
    r"""
    \\(?P<esc>[\\`*_{}\[\]()#+\-.!|~<>$])
    | (?P<ticks>`+)(?P<code>.+?)(?P=ticks)
    | !?\[(?P<ltext>[^\]]*)\]\((?P<href>[^)\s]+)(?:\s+"[^"]*")?\)
    | <(?P<auto>https?://[^>\s]+)>
    | \*\*(?P<b1>.+?)\*\*
    | __(?P<b2>.+?)__
    | ~~(?P<strike>.+?)~~
    | \*(?P<i1>[^\s*](?:.*?[^\s])?)\*
    | (?<!\w)_(?P<i2>[^\s_](?:.*?[^\s])?)_(?!\w)
    | <(?P<tag>u|mark|sup|sub)>(?P<tagbody>.+?)</(?P=tag)>
    """,
    re.VERBOSE,
)
TAG_MARKS = {"u": "underline", "mark": "highlight", "sup": "superscript", "sub": "subscript"}


def _indent(line):
    return len(line) - len(line.lstrip(" "))


def _text_node(text, marks):
    node = {"type": "text", "text": text}
    if marks:
        node["marks"] = [dict(mark) for mark in marks]
    return node


def parse_inline(text, marks=()):
    """Inline Markdown (emphasis, code, links, the export's HTML tags) → text nodes with marks."""
    if len(text) > MAX_INLINE_CHARS or len(marks) >= MAX_INLINE_DEPTH:
        return [_text_node(text, marks)] if text else []
    nodes = []
    position = 0

    def add(value, node_marks):
        if not value:
            return
        if nodes and nodes[-1].get("marks", []) == [dict(mark) for mark in node_marks]:
            nodes[-1]["text"] += value
        else:
            nodes.append(_text_node(value, node_marks))

    for match in INLINE_RE.finditer(text):
        add(text[position : match.start()], marks)
        position = match.end()
        groups = match.groupdict()
        if groups["esc"] is not None:
            add(groups["esc"], marks)
        elif groups["code"] is not None:
            # Tiptap's code mark excludes every other mark.
            add(groups["code"].strip() if groups["ticks"] != "`" else groups["code"], ({"type": "code"},))
        elif groups["href"] is not None:
            href = safe_link_href(groups["href"])
            link_marks = (*marks, {"type": "link", "attrs": {"href": href}}) if href else marks
            for child in parse_inline(groups["ltext"] or groups["href"], link_marks):
                add(child["text"], tuple(child.get("marks", ())))
        elif groups["auto"] is not None:
            add(groups["auto"], (*marks, {"type": "link", "attrs": {"href": groups["auto"]}}))
        else:
            if groups["b1"] is not None or groups["b2"] is not None:
                inner, mark = groups["b1"] or groups["b2"], "bold"
            elif groups["strike"] is not None:
                inner, mark = groups["strike"], "strike"
            elif groups["i1"] is not None or groups["i2"] is not None:
                inner, mark = groups["i1"] or groups["i2"], "italic"
            else:
                inner, mark = groups["tagbody"], TAG_MARKS[groups["tag"]]
            for child in parse_inline(inner, (*marks, {"type": mark})):
                add(child["text"], tuple(child.get("marks", ())))
    add(text[position:], marks)
    return nodes


def _paragraph(lines):
    content = []
    for index, line in enumerate(lines):
        hard_break = line.endswith("\\") or line.endswith("  ")
        stripped = line.rstrip()
        if hard_break and stripped.endswith("\\"):
            stripped = stripped[:-1]
        content.extend(parse_inline(stripped.strip()))
        if index < len(lines) - 1:
            content.append({"type": "hardBreak"} if hard_break else _text_node(" ", ()))
    # Merge the joining spaces into neighbouring unformatted text.
    merged = []
    for (node_type, _marks), group in groupby(content, key=lambda node: (node["type"], node.get("marks"))):
        nodes = list(group)
        if node_type == "text":
            merged.append({**nodes[0], "text": "".join(node["text"] for node in nodes)})
        else:
            merged.extend(nodes)
    paragraph = {"type": "paragraph"}
    if merged:
        paragraph["content"] = merged
    return paragraph


def _table_cells(line):
    cells = line.strip()
    if cells.startswith("|"):
        cells = cells[1:]
    if cells.endswith("|") and not cells.endswith("\\|"):
        cells = cells[:-1]
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", cells)]


def _table(lines):
    rows = []
    for row_index, line in enumerate(lines):
        cell_type = "tableHeader" if row_index == 0 else "tableCell"
        cells = []
        for cell in _table_cells(line):
            parts = [part for part in re.split(r"<br\s*/?>", cell) if part.strip()] or [""]
            cells.append({"type": cell_type, "content": [_paragraph([part]) for part in parts]})
        rows.append({"type": "tableRow", "content": cells})
    return {"type": "table", "content": rows}


def _parse_list(lines, start):
    first = LIST_RE.match(lines[start])
    base_indent = len(first.group(1))
    ordered = first.group(2)[0].isdigit()
    is_task = first.group(3) is not None
    items = []
    index = start
    while index < len(lines):
        match = LIST_RE.match(lines[index])
        if (
            not match
            or len(match.group(1)) != base_indent
            or match.group(2)[0].isdigit() != ordered
            or (match.group(3) is not None) != is_task
        ):
            break
        content_indent = base_indent + len(match.group(2)) + 1
        item_lines = [match.group(4)]
        index += 1
        while index < len(lines):
            line = lines[index]
            if not line.strip():
                following = next((j for j in range(index + 1, len(lines)) if lines[j].strip()), None)
                if following is not None and _indent(lines[following]) > base_indent:
                    item_lines.extend([""] * (following - index))
                    index = following
                    continue
                break
            if _indent(line) <= base_indent:
                break
            item_lines.append(line[min(_indent(line), content_indent) :])
            index += 1
        children = parse_blocks(item_lines)
        if not children or children[0]["type"] != "paragraph":
            children.insert(0, {"type": "paragraph"})
        item = {"type": "taskItem" if is_task else "listItem", "content": children}
        if is_task:
            item["attrs"] = {"checked": match.group(3).lower() == "x"}
        items.append(item)
    if is_task:
        block = {"type": "taskList", "content": items}
    elif ordered:
        block = {"type": "orderedList", "content": items}
        number = int(first.group(2)[:-1])
        if number != 1:
            block["attrs"] = {"start": number}
    else:
        block = {"type": "bulletList", "content": items}
    return block, index


def _heading_text(match):
    """A heading's text without the optional closing hashes ("## Titel ##")."""
    return match.group(2).rstrip().rstrip("#").rstrip()


def _is_table_separator(line):
    cells = line.strip().removeprefix("|").removesuffix("|").split("|")
    return all(TABLE_SEPARATOR_CELL_RE.fullmatch(cell.strip()) for cell in cells)


def _is_export_byline(line):
    return line.startswith(EXPORT_BYLINE_PREFIX) and " von " in line and line.endswith("*")


def _starts_block(lines, index):
    line = lines[index]
    return bool(
        HEADING_RE.match(line)
        or RULE_RE.match(line)
        or FENCE_RE.match(line)
        or LIST_RE.match(line)
        or line.lstrip().startswith(">")
        or MATH_BLOCK_RE.match(line.strip())
        or (
            line.lstrip().startswith("|") and index + 1 < len(lines) and _is_table_separator(lines[index + 1])
        )
    )


def parse_blocks(lines):
    blocks = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            index += 1
            continue
        if fence := FENCE_RE.match(line):
            marker = fence.group(1)
            code_lines = []
            index += 1
            while index < len(lines) and not lines[index].strip().startswith(marker):
                code_lines.append(lines[index])
                index += 1
            index += 1
            language = fence.group(2).lower()
            block = {"type": "codeBlock"}
            if language in ALLOWED_CODE_LANGUAGES:
                block["attrs"] = {"language": language}
            if code_lines:
                block["content"] = [_text_node("\n".join(code_lines), ())]
            blocks.append(block)
        elif heading := HEADING_RE.match(line):
            block = {"type": "heading", "attrs": {"level": min(len(heading.group(1)), 3)}}
            if content := parse_inline(_heading_text(heading)):
                block["content"] = content
            blocks.append(block)
            index += 1
        elif RULE_RE.match(line):
            blocks.append({"type": "horizontalRule"})
            index += 1
        elif math := MATH_BLOCK_RE.match(line.strip()):
            blocks.append({"type": "mathBlock", "attrs": {"latex": math.group(1).strip()}})
            index += 1
        elif line.lstrip().startswith(">"):
            quoted = []
            while index < len(lines) and lines[index].lstrip().startswith(">"):
                quoted.append(re.sub(r"^\s*>\s?", "", lines[index]))
                index += 1
            blocks.append({"type": "blockquote", "content": parse_blocks(quoted) or [{"type": "paragraph"}]})
        elif LIST_RE.match(line):
            block, index = _parse_list(lines, index)
            blocks.append(block)
        elif (
            line.lstrip().startswith("|") and index + 1 < len(lines) and _is_table_separator(lines[index + 1])
        ):
            table_lines = [line]
            index += 2
            while index < len(lines) and lines[index].lstrip().startswith("|"):
                table_lines.append(lines[index])
                index += 1
            blocks.append(_table(table_lines))
        else:
            paragraph_lines = [line]
            index += 1
            while index < len(lines) and lines[index].strip() and not _starts_block(lines, index):
                paragraph_lines.append(lines[index])
                index += 1
            blocks.append(_paragraph(paragraph_lines))
    return blocks


def _markdown_lines(text):
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if sum(len(line) ** 2 for line in lines if len(line) <= MAX_INLINE_CHARS) > MAX_INLINE_COST:
        raise ValidationError("Die Datei enthält zu viele sehr lange Zeilen.")
    return lines


def markdown_blocks(text):
    """The document blocks for Markdown `text`, every line kept (no title taken out)."""
    try:
        return parse_blocks(_markdown_lines(text))
    except RecursionError as error:
        raise ValidationError("Der Text ist zu tief verschachtelt.") from error


def markdown_to_note(text, fallback_title):
    """Return (title, document); a leading "# Heading" becomes the title, as in the export."""
    lines = _markdown_lines(text)
    # An index instead of lines.pop(0), which would shift the whole list for every leading blank line.
    start = next((index for index, line in enumerate(lines) if line.strip()), len(lines))
    lines = lines[start:]
    title = fallback_title
    if lines and (heading := HEADING_RE.match(lines[0])) and len(heading.group(1)) == 1:
        title = _heading_text(heading) or fallback_title
        start = next((index for index, line in enumerate(lines) if index and line.strip()), len(lines))
        lines = lines[start:]
        if lines and _is_export_byline(lines[0].strip()):
            lines = lines[1:]
    try:
        content = parse_blocks(lines) or [{"type": "paragraph"}]
    except RecursionError as error:
        raise ValidationError("Die Datei ist zu tief verschachtelt.") from error
    return title[:200], {"type": "doc", "content": content}


def import_markdown_note(user, filename, text):
    return create_markdown_note(user, text, PurePath(filename).stem.strip() or "Importierte Notiz")


def import_shared_note(user, title, text, url=""):
    """A note from what another app shared with Lunora: the text, then the link unless the text
    already has it."""
    text, url = text.strip(), url.strip()
    if url and url not in text:
        # <…> is the Markdown autolink, which parse_inline turns into a link for http(s) only.
        text = f"{text}\n\n<{url}>".strip()
    return create_markdown_note(user, text, title.strip() or "Geteilte Notiz")


def create_markdown_note(user, text, fallback_title, *, title=None):
    """A new note from Markdown `text`; with `title` the text is kept whole and named that way."""
    if title is None:
        title, document = markdown_to_note(text, fallback_title)
    else:
        document = {"type": "doc", "content": markdown_blocks(text) or [{"type": "paragraph"}]}
    validate_note_document(document)
    with transaction.atomic():
        note = create_note(user, title=title)
        note.document = document
        note.plain_text = document_plain_text(document)
        note.save(update_fields=["document", "plain_text"])
    return note


# ---- iCalendar → events --------------------------------------------------------------------------

ICS_DURATION_RE = re.compile(
    r"^(?P<sign>[+-])?P(?:(?P<weeks>\d+)W)?(?:(?P<days>\d+)D)?"
    r"(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$"
)
SUPPORTED_FREQUENCIES = {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}
# RRULE parts _ics_occurrences understands; a rule with any other part (BYYEARDAY, BYHOUR, ...)
# imports as its first date only.
SUPPORTED_RULE_PARTS = {
    "FREQ",
    "INTERVAL",
    "UNTIL",
    "COUNT",
    "WKST",
    "BYDAY",
    "BYMONTHDAY",
    "BYMONTH",
    "BYWEEKNO",
    "BYSETPOS",
}
ICS_WEEKDAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
BYDAY_RE = re.compile(r"^([+-]?\d{1,2})?(MO|TU|WE|TH|FR|SA|SU)$")
# Periods walked at most, so a rule that rarely matches (FEB 30th never does) can't loop for long.
MAX_RECURRENCE_PERIODS = 5000
# Every occurrence of a series stores its own copy, so a long text would multiply in the database.
MAX_ICS_DESCRIPTION_CHARS = 10_000


def _ics_unescape(value):
    return re.sub(r"\\([\\;,nN])", lambda match: "\n" if match.group(1) in "nN" else match.group(1), value)


def _ics_properties(block_lines):
    properties = {}
    for line in block_lines:
        if ":" not in line:
            continue
        head, value = line.split(":", 1)
        name, *raw_params = head.split(";")
        params = {}
        for param in raw_params:
            key, _sep, param_value = param.partition("=")
            params[key.upper()] = param_value.strip('"')
        name = name.upper()
        if name == "EXDATE":
            # Calendars write several EXDATE lines, each possibly a comma-separated list.
            properties.setdefault(name, []).append((value, params))
            continue
        # Keep the first occurrence of every other property.
        properties.setdefault(name, (value, params))
    return properties


def _ics_datetime(value, params, default_zone):
    """Return (aware datetime, is_all_day) or None for values this importer can't read."""
    value = value.strip()
    try:
        if params.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", value):
            day = datetime.strptime(value[:8], "%Y%m%d").date()
            return datetime.combine(day, time.min, tzinfo=default_zone), True
        parsed = datetime.strptime(value.rstrip("Z"), "%Y%m%dT%H%M%S")
    except ValueError:
        return None
    if value.endswith("Z"):
        return parsed.replace(tzinfo=UTC), False
    zone = default_zone
    if params.get("TZID"):
        try:
            zone = ZoneInfo(params["TZID"])
        except (ZoneInfoNotFoundError, ValueError):
            # Outlook uses Windows zone names ("W. Europe Standard Time"); fall back to the user's.
            zone = default_zone
    return parsed.replace(tzinfo=zone), False


def _ics_duration(value):
    match = ICS_DURATION_RE.match(value.strip())
    if not match:
        return None
    parts = {key: int(number or 0) for key, number in match.groupdict().items() if key != "sign"}
    duration = timedelta(
        weeks=parts["weeks"],
        days=parts["days"],
        hours=parts["hours"],
        minutes=parts["minutes"],
        seconds=parts["seconds"],
    )
    return -duration if match.group("sign") == "-" else duration


def _ics_occurrences(rule, start_at, window=None):
    """Expand an RRULE from start_at into the series' start datetimes, or None for a rule this
    importer can't read (then only the first date is imported).

    Handles FREQ, INTERVAL, COUNT, UNTIL, BYDAY (with ordinals such as 2MO or -1FR in monthly and
    yearly rules), BYMONTHDAY, BYMONTH, BYWEEKNO (ISO weeks, yearly rules) and BYSETPOS ("the last
    workday of the month"). DTSTART is always the first occurrence, and every
    occurrence keeps start_at's wall-clock time, so a series stays at 9:00 across DST changes.

    With a ``window`` (start, end), as for subscribed calendars, the series runs up to the window's
    end instead of RECURRENCE_HORIZON_DAYS past DTSTART, and without COUNT the periods before the
    window are skipped, so a weekly series begun years ago still reaches today.
    """
    parts = dict(part.split("=", 1) for part in rule.upper().split(";") if "=" in part)
    frequency = parts.get("FREQ")
    if frequency not in SUPPORTED_FREQUENCIES or set(parts) - SUPPORTED_RULE_PARTS:
        return None
    try:
        interval = int(parts.get("INTERVAL", "1"))
        count = int(parts["COUNT"]) if "COUNT" in parts else MANUAL_RECURRENCE_MAX_INSTANCES
        months = {int(value) for value in parts["BYMONTH"].split(",")} if "BYMONTH" in parts else set()
        month_days = [int(value) for value in parts["BYMONTHDAY"].split(",")] if "BYMONTHDAY" in parts else []
        week_numbers = [int(value) for value in parts["BYWEEKNO"].split(",")] if "BYWEEKNO" in parts else []
        set_positions = [int(value) for value in parts["BYSETPOS"].split(",")] if "BYSETPOS" in parts else []
    except ValueError:
        return None
    by_day = []
    for token in parts["BYDAY"].split(",") if "BYDAY" in parts else []:
        match = BYDAY_RE.match(token.strip())
        if not match:
            return None
        by_day.append((int(match.group(1)) if match.group(1) else None, ICS_WEEKDAYS[match.group(2)]))
    # "The 20th Monday of the year" and ordinals in daily/weekly rules are left to the fallback.
    has_ordinal = any(ordinal for ordinal, _weekday in by_day)
    if interval < 1 or count < 1 or (has_ordinal and frequency in {"DAILY", "WEEKLY"}):
        return None
    if week_numbers and (frequency != "YEARLY" or has_ordinal or month_days):
        return None
    if frequency == "YEARLY" and by_day and not months and not week_numbers:
        return None
    if 0 in set_positions or 0 in week_numbers:
        return None

    until = window[1] if window else start_at + timedelta(days=RECURRENCE_HORIZON_DAYS)
    if "UNTIL" in parts:
        parsed = _ics_datetime(parts["UNTIL"], {}, start_at.tzinfo)
        if parsed:
            until_value = parsed[0]
            if parsed[1]:
                until_value = datetime.combine(until_value.date(), time.max, tzinfo=until_value.tzinfo)
            until = min(until, until_value)

    limit = min(count, MANUAL_RECURRENCE_MAX_INSTANCES)
    start_date = start_at.date()
    occurrences = [start_at]
    first_period = 0
    if window and "COUNT" not in parts:
        # One period early, since the elapsed count below is only exact for daily rules.
        first_period = max(0, _elapsed_periods(frequency, start_date, window[0].date()) // interval - 1)
    for period in range(first_period, first_period + MAX_RECURRENCE_PERIODS):
        period_start, days = _rule_period_days(
            frequency, start_date, period * interval, by_day, month_days, months, week_numbers
        )
        if datetime.combine(period_start, time.min, tzinfo=start_at.tzinfo) > until:
            break
        days = sorted(set(days))
        if set_positions:
            # Picked from the whole period, days before DTSTART included, as RFC 5545 counts them.
            days = sorted(
                {
                    days[position - 1 if position > 0 else position]
                    for position in set_positions
                    if 1 <= abs(position) <= len(days)
                }
            )
        for day in days:
            if day <= start_date:
                continue
            occurrence = datetime.combine(day, start_at.time(), tzinfo=start_at.tzinfo)
            if occurrence > until or len(occurrences) >= limit:
                return occurrences
            occurrences.append(occurrence)
    return occurrences[:limit]


def _elapsed_periods(frequency, start_date, day):
    """Roughly how many days, weeks, months or years lie between start_date and day."""
    if frequency == "DAILY":
        return (day - start_date).days
    if frequency == "WEEKLY":
        return (day - start_date).days // 7
    if frequency == "MONTHLY":
        return (day.year - start_date.year) * 12 + day.month - start_date.month
    return day.year - start_date.year


def _rule_period_days(frequency, start_date, step, by_day, month_days, months, week_numbers=()):
    """The first day of the step-th period (day, week, month or year) after start_date's own, and the
    days of that period the rule picks."""
    weekdays = {weekday for _ordinal, weekday in by_day}
    if frequency == "DAILY":
        day = start_date + timedelta(days=step)
        matches = (
            (not months or day.month in months)
            and (not weekdays or day.weekday() in weekdays)
            and (not month_days or day.day in _resolve_month_days(day.year, day.month, month_days))
        )
        return day, [day] if matches else []
    if frequency == "WEEKLY":
        # ponytail: weeks start on Monday (WKST is ignored); only an INTERVAL>1 rule with WKST=SU
        # and a Sunday in BYDAY would come out a week off.
        week_start = start_date - timedelta(days=start_date.weekday()) + timedelta(weeks=step)
        days = [week_start + timedelta(days=weekday) for weekday in weekdays or {start_date.weekday()}]
        return week_start, [day for day in days if not months or day.month in months]
    if frequency == "MONTHLY":
        month_index = start_date.month - 1 + step
        first = date(start_date.year + month_index // 12, month_index % 12 + 1, 1)
        if months and first.month not in months:
            return first, []
        return first, _rule_month_days(first.year, first.month, by_day, month_days, start_date.day)
    year = start_date.year + step
    if week_numbers:
        return date(year, 1, 1), _rule_week_days(year, week_numbers, by_day, months, start_date.weekday())
    days = []
    for month in sorted(months or {start_date.month}):
        days += _rule_month_days(year, month, by_day, month_days, start_date.day)
    return date(year, 1, 1), days


def _rule_week_days(year, week_numbers, by_day, months, default_weekday):
    """The days of ISO weeks of ``year`` (-1 is the last week) on the BYDAY weekdays, or on
    DTSTART's weekday without BYDAY. Days of week 1 or the last week that spill into the
    neighbouring year don't count, as RFC 5545 keeps the set within the year."""
    weeks_in_year = date(year, 12, 28).isocalendar().week
    weekdays = {weekday for _ordinal, weekday in by_day} or {default_weekday}
    days = []
    for week in week_numbers:
        week = week if week > 0 else weeks_in_year + week + 1
        if 1 <= week <= weeks_in_year:
            days += [date.fromisocalendar(year, week, weekday + 1) for weekday in weekdays]
    return [day for day in days if day.year == year and (not months or day.month in months)]


def _resolve_month_days(year, month, month_days):
    """BYMONTHDAY values as real days of that month; -1 is the last day, impossible days drop out."""
    last = calendar.monthrange(year, month)[1]
    resolved = (value if value > 0 else last + value + 1 for value in month_days)
    return {value for value in resolved if 1 <= value <= last}


def _rule_month_days(year, month, by_day, month_days, default_day):
    last = calendar.monthrange(year, month)[1]
    if month_days:
        days = [date(year, month, value) for value in _resolve_month_days(year, month, month_days)]
        weekdays = {weekday for _ordinal, weekday in by_day}
        return [day for day in days if not weekdays or day.weekday() in weekdays]
    if by_day:
        days = []
        for ordinal, weekday in by_day:
            matching = [date(year, month, value) for value in range(1, last + 1)]
            matching = [day for day in matching if day.weekday() == weekday]
            if ordinal is None:
                days += matching
            elif 1 <= abs(ordinal) <= len(matching):
                days.append(matching[ordinal - 1 if ordinal > 0 else ordinal])
        return days
    # A monthly series on the 31st skips shorter months, as RFC 5545 asks.
    return [date(year, month, default_day)] if default_day <= last else []


def parse_ics_events(text, default_zone):
    """Yield one dict per VEVENT; skipped (cancelled or unreadable) events yield None."""
    # PostgreSQL refuses NUL characters in text columns.
    unfolded = re.sub(r"\r?\n[ \t]", "", text.replace("\x00", "").replace("\r\n", "\n"))
    block = None
    for line in unfolded.split("\n"):
        upper = line.strip().upper()
        if upper == "BEGIN:VEVENT":
            block = []
        elif upper == "END:VEVENT" and block is not None:
            yield _ics_event(_ics_properties(block), default_zone)
            block = None
        elif block is not None:
            block.append(line.rstrip())


def _ics_event(properties, default_zone):
    if "DTSTART" not in properties:
        return None
    # A VEVENT with RECURRENCE-ID replaces one occurrence of the series with the same UID; a
    # cancelled one removes that occurrence, so it is kept instead of skipped.
    recurrence_of = None
    if "RECURRENCE-ID" in properties:
        parsed = _ics_datetime(*properties["RECURRENCE-ID"], default_zone)
        recurrence_of = parsed[0] if parsed else None
    cancelled = properties.get("STATUS", ("",))[0].strip().upper() == "CANCELLED"
    if cancelled and recurrence_of is None:
        return None
    start = _ics_datetime(*properties["DTSTART"], default_zone)
    if start is None:
        return None
    start_at, is_all_day = start
    end_at = None
    if "DTEND" in properties:
        end = _ics_datetime(*properties["DTEND"], default_zone)
        end_at = end[0] if end else None
    elif "DURATION" in properties:
        duration = _ics_duration(properties["DURATION"][0])
        end_at = start_at + duration if duration is not None else None
    if end_at is None or end_at < start_at:
        end_at = start_at + (timedelta(days=1) if is_all_day else timedelta(0))
    return {
        "uid": properties.get("UID", ("",))[0].strip()[:255],
        "title": _ics_unescape(properties.get("SUMMARY", ("",))[0]).strip()[:255] or "Ohne Titel",
        "location": _ics_unescape(properties.get("LOCATION", ("",))[0]).strip()[:255],
        "description": _ics_unescape(properties.get("DESCRIPTION", ("",))[0]).strip()[
            :MAX_ICS_DESCRIPTION_CHARS
        ],
        "start_at": start_at,
        "end_at": end_at,
        "is_all_day": is_all_day,
        "rrule": properties.get("RRULE", ("",))[0].strip(),
        "exdates": _ics_exdates(properties.get("EXDATE", []), default_zone),
        "recurrence_of": recurrence_of,
        "cancelled": cancelled,
    }


def _ics_exdates(values, default_zone):
    exdates = set()
    for value, params in values:
        for part in value.split(","):
            parsed = _ics_datetime(part, params, default_zone)
            if parsed:
                exdates.add(parsed[0])
    return exdates


def _ics_event_row(user, event, start, recurrence_id, frequency):
    return CalendarEvent(
        user=user,
        title=event["title"],
        category=CalendarEvent.CATEGORY_APPOINTMENT,
        description=event["description"],
        location=event["location"],
        start_at=start,
        end_at=start + (event["end_at"] - event["start_at"]),
        is_all_day=event["is_all_day"],
        import_uid=event["uid"],
        recurrence_id=recurrence_id,
        recurrence_rule=frequency if recurrence_id else "",
    )


def import_ics_events(user, text):
    """Create the file's events for user. Returns counts: created, duplicates, skipped, simplified."""
    # Events of subscribed calendars are mirrors that get replaced, so they don't block an import.
    known_uids = CalendarEvent.objects.filter(user=user, subscription=None).exclude(import_uid="")
    rows, counts = ics_event_rows(user, text, skip_uids=known_uids.values_list("import_uid", flat=True))
    CalendarEvent.objects.bulk_create(rows)
    return counts


def ics_event_rows(user, text, *, skip_uids=(), window=None, limit=None):
    """Unsaved CalendarEvent rows for an iCalendar text's events, plus counts (created, duplicates,
    skipped, simplified). Events whose UID is in skip_uids or came earlier in the text are duplicates.

    With a ``window`` (start, end) only occurrences overlapping it are kept; ``limit`` stops after
    that many rows, so a hostile calendar can't expand into millions of them.
    """
    default_zone = get_user_zoneinfo(user)
    known_uids = set(skip_uids)
    counts = {"created": 0, "duplicates": 0, "skipped": 0, "simplified": 0}
    events = []
    overrides = {}
    for event in parse_ics_events(text, default_zone):
        if event is None:
            counts["skipped"] += 1
        elif event["recurrence_of"] is not None and event["uid"]:
            overrides.setdefault(event["uid"], []).append(event)
        else:
            events.append(event)

    rows = []
    for event in events:
        series_overrides = overrides.pop(event["uid"], []) if event["uid"] else []
        if event["uid"] and event["uid"] in known_uids:
            counts["duplicates"] += 1
            continue
        known_uids.add(event["uid"])
        starts = [event["start_at"]]
        frequency = ""
        if event["rrule"]:
            occurrences = _ics_occurrences(event["rrule"], event["start_at"], window)
            if occurrences is None:
                counts["simplified"] += 1
            else:
                starts = occurrences
                frequency = re.search(r"FREQ=(\w+)", event["rrule"].upper()).group(1)
        replaced = event["exdates"] | {override["recurrence_of"] for override in series_overrides}
        starts = [start for start in starts if start not in replaced]
        moved = [override for override in series_overrides if not override["cancelled"]]
        if window:
            duration = event["end_at"] - event["start_at"]
            starts = [start for start in starts if start < window[1] and start + duration >= window[0]]
            moved = [item for item in moved if item["start_at"] < window[1] and item["end_at"] >= window[0]]
            if not starts and not moved:
                continue
        if not starts and not moved:
            counts["skipped"] += 1
            continue
        recurrence_id = uuid.uuid4() if len(starts) + len(moved) > 1 else None
        rows.extend(_ics_event_row(user, event, start, recurrence_id, frequency) for start in starts)
        rows.extend(
            _ics_event_row(user, moved_event, moved_event["start_at"], recurrence_id, frequency)
            for moved_event in moved
        )
        counts["created"] += 1
        if limit is not None and len(rows) >= limit:
            del rows[limit:]
            break
    # Changed occurrences whose series isn't in the file have nothing to replace.
    counts["skipped"] += sum(len(series_overrides) for series_overrides in overrides.values())
    return rows, counts


# ---- Upload dispatch -------------------------------------------------------------------------------


def import_files(user, files, *, notes_enabled, calendar_enabled):
    """Import uploaded files by extension; returns (success messages, error messages) in German."""
    successes, errors = [], []
    if len(files) > MAX_IMPORT_FILES:
        return [], [f"Bitte wähle höchstens {MAX_IMPORT_FILES} Dateien auf einmal."]
    note_count = 0
    for upload in files:
        name = upload.name or "Datei"
        extension = PurePath(name).suffix.lower()
        if extension not in MARKDOWN_EXTENSIONS | ICS_EXTENSIONS | DOCX_EXTENSIONS:
            errors.append(f"„{name}“: Nur .md-, .txt-, .docx- und .ics-Dateien können importiert werden.")
            continue
        if extension in DOCX_EXTENSIONS:
            if not notes_enabled:
                errors.append(f"„{name}“: Notizen sind gerade deaktiviert.")
                continue
            try:
                _note, skipped_images = import_docx_upload(user, upload)
            except ValidationError as error:
                errors.append(f"„{name}“: {' '.join(error.messages)}")
                continue
            note_count += 1
            if skipped_images:
                errors.append(f"„{name}“: {skipped_images} Bild(er) konnten nicht übernommen werden.")
            continue
        if upload.size > MAX_IMPORT_FILE_BYTES:
            errors.append(f"„{name}“ ist größer als 2 MB.")
            continue
        try:
            text = upload.read().decode("utf-8-sig")
        except UnicodeDecodeError:
            errors.append(f"„{name}“ ist keine UTF-8-Textdatei.")
            continue
        if extension in ICS_EXTENSIONS:
            if not calendar_enabled:
                errors.append(f"„{name}“: Termine anlegen ist gerade deaktiviert.")
                continue
            try:
                counts = import_ics_events(user, text)
            except (OverflowError, ValueError):  # Dates and intervals beyond what datetime can hold.
                errors.append(f"„{name}“ enthält ungültige Termine.")
                continue
            successes.append(_ics_summary(name, counts))
        else:
            if not notes_enabled:
                errors.append(f"„{name}“: Notizen sind gerade deaktiviert.")
                continue
            try:
                import_markdown_note(user, name, text)
            except ValidationError as error:
                errors.append(f"„{name}“: {' '.join(error.messages)}")
                continue
            note_count += 1
    if note_count:
        successes.insert(0, f"{note_count} Notiz(en) importiert.")
    return successes, errors


def _ics_summary(name, counts):
    parts = [f"„{name}“: {counts['created']} Termin(e) importiert"]
    if counts["duplicates"]:
        parts.append(f"{counts['duplicates']} schon vorhanden")
    if counts["skipped"]:
        parts.append(f"{counts['skipped']} übersprungen")
    if counts["simplified"]:
        parts.append(f"{counts['simplified']} Serie(n) nur mit dem ersten Termin")
    return ", ".join(parts) + "."
