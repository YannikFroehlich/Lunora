"""Safe, dependency-free Markdown renderer with automatic ticket-key linking (LUNORA-55).

Used for ticket descriptions and comments on /browse/<key>/, the editor's preview and the release
notes. Raw HTML is always escaped first; only http(s), mailto and same-origin relative URLs are turned
into links, and ticket keys (such as LUNORA-12) are linked only when the viewer can actually see that
ticket. Fenced code blocks name their language and are highlighted by ``code_highlight`` (LUNORA-112);
GFM tables (``| a | b |`` over ``|---|:---:|``) become tables with their columns' alignment.
"""

import re
from functools import reduce
from operator import or_

from django.contrib.auth import get_user_model
from django.db.models import Q
from django.urls import reverse
from django.utils.html import escape
from django.utils.safestring import mark_safe

from app.services.code_highlight import highlight_code, language_label
from app.services.notes import display_name
from app.services.tasks import task_participants, visible_tasks

TICKET_KEY_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_-])([A-Z][A-Z0-9]{1,9})-(\d+)(?![A-Za-z0-9_-])")
USER_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_.-])@([A-Za-z0-9_][A-Za-z0-9_.-]{0,149})")
FENCE_RE = re.compile(r"^\s*```([A-Za-z0-9_+-]*)\s*$")
HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*#*$")
HR_RE = re.compile(r"^\s*(?:---+|\*\*\*+)\s*$")
UL_RE = re.compile(r"^\s*[-*+]\s+(.*)$")
UL_CHECK_LINE_RE = re.compile(r"^(\s*[-*+]\s+\[)([ xX])(\]\s+.*)$")
CHECK_RE = re.compile(r"^\[([ xX])\]\s+(.*)$")
OL_RE = re.compile(r"^\s*\d+[.)]\s+(.*)$")
QUOTE_RE = re.compile(r"^\s*>\s?(.*)$")
# A table's second line: |---|:--:|--:| (outer pipes optional, at least one pipe or a lone cell).
TABLE_SEPARATOR_RE = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")
CELL_SPLIT_RE = re.compile(r"(?<!\\)\|")

INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
MD_LINK_RE = re.compile(r"\[([^\]\n]+)\]\(([^)\s]+)\)")
BARE_URL_RE = re.compile(r"(?<![A-Za-z0-9_=/\"'])(https?://[^\s<>\"']+)")
BOLD_RE = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
STRIKE_RE = re.compile(r"~~(.+?)~~")
ITALIC_RE = re.compile(
    r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)|(?<![A-Za-z0-9_])_(?!\s)(.+?)(?<!\s)_(?![A-Za-z0-9_])"
)

SAFE_URL_SCHEMES = ("http://", "https://", "mailto:")
TRAILING_PUNCT = ".,;:!?)]}"


def extract_ticket_keys(texts):
    """Return all unique (PROJECT_KEY, number) pairs mentioned across ``texts``."""
    pairs = set()
    for text in texts:
        if not text:
            continue
        for match in TICKET_KEY_MENTION_RE.finditer(text):
            pairs.add((match.group(1), int(match.group(2))))
    return pairs


def visible_ticket_map(user, texts):
    """Map visible ticket keys (e.g. 'LUNORA-12') mentioned in ``texts`` to their title and URL.

    Single batched query scoped to ``visible_tasks(user)`` so invisible or non-existent keys stay
    plain text and never leak existence or titles.
    """
    pairs = extract_ticket_keys(texts)
    if not pairs or not getattr(user, "is_authenticated", False):
        return {}
    condition = reduce(or_, (Q(task_list__key=key, number=number) for key, number in pairs))
    tickets = (
        visible_tasks(user)
        .filter(condition, number__isnull=False)
        .select_related("task_list")
        .only("id", "number", "title", "task_list__key")
    )
    result = {}
    for ticket in tickets:
        key = ticket.key
        if key:
            result[key] = {"title": ticket.title, "url": reverse("ticket_detail", args=[key])}
    return result


def _safe_url(raw_url):
    url = raw_url.strip()
    if not url:
        return None
    lower = url.lower()
    if lower.startswith(SAFE_URL_SCHEMES):
        return url
    if url.startswith("/") and not url.startswith("//"):
        return url
    return None


def extract_mentioned_usernames(texts):
    """Return lowercased usernames mentioned via ``@username`` across ``texts`` (skipping code spans/blocks)."""
    usernames = set()
    for text in texts:
        if not text:
            continue
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        in_fence = False
        for line in lines:
            if FENCE_RE.match(line):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            cleaned = INLINE_CODE_RE.sub(" ", line)
            cleaned = MD_LINK_RE.sub(lambda m: m.group(1), cleaned)
            cleaned = BARE_URL_RE.sub(" ", cleaned)
            for match in USER_MENTION_RE.finditer(cleaned):
                handle = match.group(1).rstrip(".-")
                if handle:
                    usernames.add(handle.lower())
    return usernames


def visible_mention_map(task, viewer=None):
    """Map lowercased usernames of active users who can see ``task`` to chip metadata."""
    user_ids = task_participants(task)
    if not user_ids:
        return {}
    User = get_user_model()
    users = User.objects.filter(pk__in=user_ids, is_active=True).select_related("profile")
    board_url = reverse("tickets_home")
    viewer_id = getattr(viewer, "pk", None)
    result = {}
    for person in users:
        result[person.username.lower()] = {
            "id": person.pk,
            "username": person.username,
            "name": display_name(person),
            "url": f"{board_url}?person={person.pk}",
            "is_self": viewer_id is not None and person.pk == viewer_id,
        }
    return result


def _render_inline(text, ticket_map, mention_map=None):
    """Escape raw text and apply safe inline Markdown, ticket-key linking and @mentions."""
    tokens = []

    def stash(html):
        placeholder = f"\x00T{len(tokens)}\x00"
        tokens.append(html)
        return placeholder

    # 1. Extract inline code spans first so their content is never parsed as Markdown or ticket keys.
    def replace_code(match):
        return stash(f"<code>{escape(match.group(1))}</code>")

    working = INLINE_CODE_RE.sub(replace_code, text)

    # 2. Extract Markdown links [label](url).
    def replace_md_link(match):
        label, raw_url = match.group(1), match.group(2)
        safe = _safe_url(raw_url)
        if not safe:
            return match.group(0)
        attrs = (
            ' target="_blank" rel="noopener noreferrer"'
            if safe.lower().startswith(("http://", "https://"))
            else ""
        )
        return stash(f'<a href="{escape(safe)}"{attrs}>{escape(label)}</a>')

    working = MD_LINK_RE.sub(replace_md_link, working)

    # 3. Extract bare http(s) URLs.
    def replace_bare_url(match):
        raw_url = match.group(1)
        trailing = ""
        while raw_url and raw_url[-1] in TRAILING_PUNCT:
            if raw_url[-1] == ")" and raw_url.count("(") >= raw_url.count(")"):
                break
            trailing = raw_url[-1] + trailing
            raw_url = raw_url[:-1]
        safe = _safe_url(raw_url)
        if not safe:
            return match.group(0)
        escaped_url = escape(safe)
        return (
            stash(f'<a href="{escaped_url}" target="_blank" rel="noopener noreferrer">{escaped_url}</a>')
            + trailing
        )

    working = BARE_URL_RE.sub(replace_bare_url, working)

    # 4. Escape all remaining plain text (placeholders use NUL bytes, unaffected by HTML escaping).
    escaped = escape(working)

    # 5. Auto-link visible ticket keys (e.g. LUNORA-12) before emphasis so keys inside bold/lists work.
    if ticket_map:

        def replace_ticket_key(match):
            key = f"{match.group(1)}-{match.group(2)}"
            info = ticket_map.get(key)
            if not info:
                return key
            title = escape(f"{key}: {info['title']}")
            url = escape(info["url"])
            return stash(f'<a class="ticket-key-link" href="{url}" title="{title}">{escape(key)}</a>')

        escaped = TICKET_KEY_MENTION_RE.sub(replace_ticket_key, escaped)

    # 5b. Auto-link @username mentions for users who have access to the ticket.
    if mention_map:

        def replace_user_mention(match):
            raw = match.group(1)
            handle = raw.rstrip(".-")
            trailing = raw[len(handle) :]
            info = mention_map.get(handle.lower()) if handle else None
            if not info:
                return match.group(0)
            cls = "ticket-mention is-self" if info.get("is_self") else "ticket-mention"
            title = escape(f"{info['name']} (@{info['username']})")
            url = escape(info["url"])
            label = escape(f"@{info['username']}")
            return stash(f'<a class="{cls}" href="{url}" title="{title}">{label}</a>') + trailing

        escaped = USER_MENTION_RE.sub(replace_user_mention, escaped)

    # 6. Inline emphasis (bold, strikethrough, italic).
    escaped = BOLD_RE.sub(lambda m: f"<strong>{m.group(1) or m.group(2)}</strong>", escaped)
    escaped = STRIKE_RE.sub(lambda m: f"<del>{m.group(1)}</del>", escaped)
    escaped = ITALIC_RE.sub(lambda m: f"<em>{m.group(1) or m.group(2)}</em>", escaped)

    # 7. Restore stashed HTML tokens.
    for index, html in enumerate(tokens):
        escaped = escaped.replace(f"\x00T{index}\x00", html)
    return escaped


def _table_cells(line):
    """The cells of one table row: outer pipes dropped, split on unescaped pipes."""
    row = line.strip()
    if row.startswith("|"):
        row = row[1:]
    if row.endswith("|") and not row.endswith("\\|"):
        row = row[:-1]
    return [cell.strip().replace("\\|", "|") for cell in CELL_SPLIT_RE.split(row)]


def _is_table_start(lines, index):
    return (
        "|" in lines[index]
        and index + 1 < len(lines)
        and "|" in lines[index + 1] + lines[index]
        and bool(TABLE_SEPARATOR_RE.match(lines[index + 1]))
        and "-" in lines[index + 1]
        # As in GFM, the separator has one cell per header cell; "a | b" over "---" stays text.
        and len(_table_cells(lines[index + 1])) == len(_table_cells(lines[index]))
    )


def _render_table(lines, index, ticket_map, mention_map=None):
    """Render the table starting at ``index``; returns its HTML and the index after it."""
    header = _table_cells(lines[index])
    aligns = []
    for spec in _table_cells(lines[index + 1]):
        if spec.startswith(":") and spec.endswith(":"):
            aligns.append(' class="is-center"')
        elif spec.endswith(":"):
            aligns.append(' class="is-right"')
        else:
            aligns.append("")
    width = len(header)
    aligns = (aligns + [""] * width)[:width]
    index += 2
    rows = []
    while index < len(lines) and lines[index].strip() and "|" in lines[index]:
        cells = (_table_cells(lines[index]) + [""] * width)[:width]
        rows.append(cells)
        index += 1
    head = "".join(
        f'<th scope="col"{align}>{_render_inline(cell, ticket_map, mention_map)}</th>'
        for cell, align in zip(header, aligns, strict=True)
    )
    body = "".join(
        "<tr>"
        + "".join(
            f"<td{align}>{_render_inline(cell, ticket_map, mention_map)}</td>"
            for cell, align in zip(cells, aligns, strict=True)
        )
        + "</tr>"
        for cells in rows
    )
    html = (
        '<div class="md-table-wrap" tabindex="0" role="region" aria-label="Tabelle">'
        f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"
    )
    return html, index


def _render_code(code, lang):
    """A fenced code block: its language's name on top (tickets.js adds copy and wrap buttons there)
    and the highlighted code below."""
    label = language_label(lang)
    lang_attr = f' data-lang="{escape(lang.lower())}"' if lang else ""
    code_class = f' class="language-{escape(lang.lower())}"' if lang else ""
    head = f'<span class="md-code-lang">{escape(label)}</span>' if label else ""
    return (
        f'<div class="md-code"{lang_attr}><div class="md-code-head">{head}</div>'
        f'<pre tabindex="0"><code{code_class}>{highlight_code(code, lang)}</code></pre></div>'
    )


def checklist_progress(text):
    """Return ``(done, total)`` for Markdown checklist items outside fenced code blocks."""
    if not text or "[" not in text:
        return 0, 0
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    done = total = 0
    in_fence = False
    for line in lines:
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = UL_CHECK_LINE_RE.match(line)
        if match:
            total += 1
            if match.group(2).lower() == "x":
                done += 1
    return done, total


def toggle_checklist_item(text, item_index, *, checked=None):
    """Toggle the ``item_index``-th Markdown checklist item (0-based, outside code fences).

    Returns ``(new_text, new_checked, done, total)`` or raises ``IndexError`` when out of range.
    """
    if item_index < 0:
        raise IndexError("Checklist index out of range")
    newline = "\r\n" if "\r\n" in (text or "") else "\n"
    lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    in_fence = False
    seen = 0
    toggled = False
    new_checked = False
    done = 0
    for idx, line in enumerate(lines):
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = UL_CHECK_LINE_RE.match(line)
        if not match:
            continue
        currently_checked = match.group(2).lower() == "x"
        if seen == item_index:
            new_checked = (not currently_checked) if checked is None else bool(checked)
            lines[idx] = f"{match.group(1)}{'x' if new_checked else ' '}{match.group(3)}"
            toggled = True
            if new_checked:
                done += 1
        elif currently_checked:
            done += 1
        seen += 1
    if not toggled:
        raise IndexError("Checklist index out of range")
    return newline.join(lines), new_checked, done, seen


def render_ticket_markdown(text, *, ticket_map=None, mention_map=None, interactive_checks=False):
    """Render ``text`` as safe HTML with Markdown formatting, ticket-key links and @mentions."""
    if not text:
        return mark_safe("")
    ticket_map = ticket_map or {}
    mention_map = mention_map or {}
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks = []
    index = 0
    total = len(lines)
    check_index = 0

    while index < total:
        line = lines[index]

        if not line.strip():
            index += 1
            continue

        # Fenced code block
        fence = FENCE_RE.match(line)
        if fence:
            code_lines = []
            index += 1
            while index < total and not FENCE_RE.match(lines[index]):
                code_lines.append(lines[index])
                index += 1
            if index < total:
                index += 1
            blocks.append(_render_code(chr(10).join(code_lines), fence.group(1)))
            continue

        # GFM table: a row of cells over a |---|:---:| separator line
        if _is_table_start(lines, index):
            html, index = _render_table(lines, index, ticket_map, mention_map)
            blocks.append(html)
            continue

        # Horizontal rule
        if HR_RE.match(line):
            blocks.append("<hr>")
            index += 1
            continue

        # Heading (# -> h3 .. #### -> h6 so page h1/h2 hierarchy stays valid)
        heading = HEADING_RE.match(line)
        if heading:
            level = min(len(heading.group(1)) + 2, 6)
            blocks.append(f"<h{level}>{_render_inline(heading.group(2), ticket_map, mention_map)}</h{level}>")
            index += 1
            continue

        # Blockquote
        if QUOTE_RE.match(line):
            quote_lines = []
            while index < total:
                qmatch = QUOTE_RE.match(lines[index])
                if not qmatch:
                    break
                quote_lines.append(qmatch.group(1))
                index += 1
            inner = "<br>".join(_render_inline(item, ticket_map, mention_map) for item in quote_lines)
            blocks.append(f"<blockquote><p>{inner}</p></blockquote>")
            continue

        # Unordered list / checklist
        if UL_RE.match(line):
            items = []
            has_checklist = False
            while index < total:
                umatch = UL_RE.match(lines[index])
                if not umatch:
                    break
                body = umatch.group(1)
                cmatch = CHECK_RE.match(body)
                if cmatch:
                    has_checklist = True
                    checked = cmatch.group(1).lower() == "x"
                    state_cls = " is-checked" if checked else ""
                    sr_label = "Erledigt: " if checked else "Offen: "
                    icon = '<i class="fa-solid fa-check" aria-hidden="true"></i>' if checked else ""
                    if interactive_checks:
                        pressed = "true" if checked else "false"
                        btn_label = "Abhaken rückgängig machen" if checked else "Als erledigt abhaken"
                        items.append(
                            f'<li class="md-check{state_cls}">'
                            f'<button type="button" class="md-checkbox md-checkbox-btn{state_cls}"'
                            f' data-check-index="{check_index}" aria-pressed="{pressed}"'
                            f' aria-label="{btn_label}">{icon}</button>'
                            f"<span>{_render_inline(cmatch.group(2), ticket_map, mention_map)}</span></li>"
                        )
                    else:
                        items.append(
                            f'<li class="md-check{state_cls}">'
                            f'<span class="md-checkbox{state_cls}" aria-hidden="true">{icon}</span>'
                            f'<span class="visually-hidden">{sr_label}</span>'
                            f"<span>{_render_inline(cmatch.group(2), ticket_map, mention_map)}</span></li>"
                        )
                    check_index += 1
                else:
                    items.append(f"<li>{_render_inline(body, ticket_map, mention_map)}</li>")
                index += 1
            ul_cls = ' class="md-checklist"' if has_checklist else ""
            blocks.append(f"<ul{ul_cls}>{''.join(items)}</ul>")
            continue

        # Ordered list
        if OL_RE.match(line):
            items = []
            while index < total:
                omatch = OL_RE.match(lines[index])
                if not omatch:
                    break
                items.append(f"<li>{_render_inline(omatch.group(1), ticket_map, mention_map)}</li>")
                index += 1
            blocks.append(f"<ol>{''.join(items)}</ol>")
            continue

        # Paragraph (group consecutive non-block lines)
        para_lines = []
        while index < total:
            current = lines[index]
            if (
                not current.strip()
                or FENCE_RE.match(current)
                or HR_RE.match(current)
                or HEADING_RE.match(current)
                or QUOTE_RE.match(current)
                or UL_RE.match(current)
                or OL_RE.match(current)
                or _is_table_start(lines, index)
            ):
                break
            para_lines.append(_render_inline(current, ticket_map, mention_map))
            index += 1
        blocks.append(f"<p>{'<br>'.join(para_lines)}</p>")

    return mark_safe("\n".join(blocks))
