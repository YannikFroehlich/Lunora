"""The documentation area (/docs/, LUNORA-179): spaces with a tree of pages, linked with tickets.

A page is a note with a place in a tree (`DocPage`): it is written in the notes editor and read here,
and versions, attachments, comments, shares, export and the trash are the note's own. Who may read or
write a page is therefore decided by the note; the tree and the ticket links are changed by the owner.
"""

from html import unescape

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Max, Q
from django.urls import reverse
from django.utils.html import escape, format_html, strip_tags
from django.utils.safestring import mark_safe
from django.utils.text import slugify

from app.models import DocPage, DocPageTicket, DocSpace, Note, Task
from app.services.data_import import create_markdown_note
from app.services.note_html import NoteHtmlRenderer
from app.services.notes import (
    accessible_notes,
    create_note,
    display_name,
    get_accessible_note,
    list_note_templates,
    note_title,
    readable_note_ids,
    set_trash_state,
)
from app.services.tasks import visible_tasks
from app.services.ticket_markdown import TICKET_KEY_MENTION_RE, visible_ticket_map
from app.services.tickets import project_releases, release_notes_markdown, visible_projects
from app.services.user_preferences import format_user_datetime

# Levels of pages below a space. Keeps the sidebar readable and the recursion over the tree shallow.
MAX_DEPTH = 6
RECENT_PAGES = 8

# "own-<pk>" as a template means one of the user's own (NoteTemplate).
OWN_TEMPLATE_PREFIX = "own-"
# key: (label, Markdown). "# " is a top-level heading of the page, whose title is a field of its own.
TEMPLATES = {
    "blank": ("Leere Seite", ""),
    "tech": (
        "Technische Doku",
        "# Ziel\n\nWas soll erreicht werden, und für wen?\n\n"
        "# Umsetzung\n\nWie funktioniert es, und welche Teile gehören dazu?\n\n"
        "# Entscheidungen\n\n- \n\n"
        "# Testen\n\n- [ ] \n\n"
        "# Offene Punkte\n\n- [ ] \n",
    ),
    "howto": (
        "Anleitung",
        "# Wofür\n\nWann braucht man diese Anleitung?\n\n"
        "# Voraussetzungen\n\n- \n\n"
        "# Schritte\n\n1. \n\n"
        "# Wenn etwas nicht klappt\n\n- \n",
    ),
    "decision": (
        "Entscheidung",
        "# Ausgangslage\n\nWorum geht es, und warum jetzt?\n\n"
        "# Möglichkeiten\n\n| Möglichkeit | Dafür | Dagegen |\n| --- | --- | --- |\n|  |  |  |\n\n"
        "# Entscheidung\n\n\n\n"
        "# Folgen\n\n- \n",
    ),
    "meeting": (
        "Besprechung",
        "# Teilnehmer\n\n- \n\n# Themen\n\n- \n\n# Beschlüsse\n\n- \n\n# Aufgaben\n\n- [ ] \n",
    ),
    "changelog": ("Changelog", "# Neu\n\n- \n\n# Geändert\n\n- \n\n# Behoben\n\n- \n"),
}


def template_choices(user):
    """The templates of the "Neue Seite" dialog: the built-in ones, then the user's own, which are the
    same as in the notes area (LUNORA-192)."""
    built_in = [(key, label) for key, (label, _text) in TEMPLATES.items()]
    own = [(f"{OWN_TEMPLATE_PREFIX}{template.pk}", template.name) for template in list_note_templates(user)]
    return [*built_in, ("Eigene Vorlagen", own)] if own else built_in


# ---- Spaces and pages ----------------------------------------------------------------------------


def own_spaces(user):
    living = Q(pages__note__deleted_at__isnull=True)
    return (
        DocSpace.objects.filter(owner=user)
        .select_related("task_list")
        .annotate(page_count=Count("pages", filter=living))
    )


def own_pages(user):
    """The user's own pages outside the trash, without their text."""
    return (
        DocPage.objects.filter(space__owner=user, note__deleted_at__isnull=True)
        .select_related("note", "space")
        .defer("note__document", "note__plain_text", "note__search_vector")
    )


def shared_pages(user):
    """Other people's pages shared with the user."""
    return (
        DocPage.objects.filter(note__shares__user=user, note__deleted_at__isnull=True)
        .exclude(space__owner=user)
        .select_related("note__owner__profile")
        .defer("note__document", "note__plain_text", "note__search_vector")
        .order_by("-note__updated_at")
    )


def projects_without_space(user):
    return visible_projects(user).exclude(doc_spaces__in=DocSpace.objects.filter(owner=user))


def space_for_project(user, project):
    space, _created = DocSpace.objects.get_or_create(
        owner=user, task_list=project, defaults={"name": project.name, "color": project.color}
    )
    return space


def get_page(user, page_id):
    """The page with its note if the user may read it; raises DocPage.DoesNotExist otherwise. Its
    owner also gets it from the trash (``page.note.deleted_at``)."""
    page = DocPage.objects.select_related("space__task_list", "release").get(pk=page_id)
    try:
        page.note = get_accessible_note(user, page.note_id, allow_deleted=True)
    except Note.DoesNotExist as error:
        raise DocPage.DoesNotExist from error
    return page


def _tree(space):
    """(top level pages, {page id: its pages}) of a space, leaving out the trash.

    A page whose parent lies in the trash shows under the nearest page above it that doesn't, so
    deleting a page never hides the ones below it."""
    pages = {
        page.pk: page
        for page in space.pages.select_related("note").defer(
            "note__document", "note__plain_text", "note__search_vector"
        )
    }
    children = {}
    for page in pages.values():
        if page.note.deleted_at is None:
            parent = pages.get(page.parent_id)
            while parent is not None and parent.note.deleted_at is not None:
                parent = pages.get(parent.parent_id)
            children.setdefault(parent.pk if parent else None, []).append(page)
    return children.get(None, []), children


def page_tree(space, current=None):
    """The space's pages as nested nodes for the sidebar; the branch of ``current`` is open."""
    top, children = _tree(space)

    def node(page):
        nodes = [node(child) for child in children.get(page.pk, [])]
        is_current = current is not None and page.pk == current.pk
        return {
            "page": page,
            "title": note_title(page.note),
            "is_current": is_current,
            "children": nodes,
            "has_current": is_current or any(child["has_current"] for child in nodes),
        }

    return [node(page) for page in top]


def flat_tree(nodes, depth=0):
    """[(page, title, depth)] of `page_tree` nodes in reading order."""
    rows = []
    for node in nodes:
        rows += [(node["page"], node["title"], depth), *flat_tree(node["children"], depth + 1)]
    return rows


def ancestors(page):
    """The pages above this one outside the trash, topmost first."""
    chain = []
    parent = page.parent
    while parent is not None:
        if parent.note.deleted_at is None:
            chain.insert(0, parent)
        parent = parent.parent
    return chain


def project_location(user, project):
    """The `location_choices` value for the top level of a project's space, whether it exists or not."""
    space = DocSpace.objects.filter(owner=user, task_list=project).first()
    return f"space-{space.pk}" if space else f"project-{project.pk}"


def location_choices(user, *, without=None):
    """Choices for "where does the page go": every space and page of the user, and the projects that
    get their space with the first page. ``without`` leaves out a page and everything below it."""
    choices = []
    for space in own_spaces(user):
        choices.append((f"space-{space.pk}", f"{space.name} (oberste Ebene)"))
        hidden_below = None
        for page, title, depth in flat_tree(page_tree(space)):
            if hidden_below is not None and depth > hidden_below:
                continue
            hidden_below = depth if without is not None and page.pk == without.pk else None
            if hidden_below is None:
                choices.append((f"page-{page.pk}", f"{'– ' * (depth + 1)}{title}"))
    return choices + [
        (f"project-{project.pk}", f"{project.name} (neuer Bereich)")
        for project in projects_without_space(user)
    ]


def resolve_location(user, value):
    """(space, parent page or None) of a `location_choices` value."""
    kind, _, pk = str(value or "").partition("-")
    pk = int(pk) if pk.isdecimal() else 0
    if kind == "space" and (space := DocSpace.objects.filter(owner=user, pk=pk).first()):
        return space, None
    if kind == "page" and (page := own_pages(user).filter(pk=pk).first()):
        return page.space, page
    if kind == "project" and (project := visible_projects(user).filter(pk=pk).first()):
        return space_for_project(user, project), None
    raise ValidationError("Bitte wähle, wo die Seite stehen soll.")


def _next_position(space, parent):
    last = DocPage.objects.filter(space=space, parent=parent).aggregate(last=Max("position"))["last"]
    return 0 if last is None else last + 1


def _depth(page):
    """1 for a page on the top level of its space."""
    depth = 0
    while page is not None:
        depth, page = depth + 1, page.parent
    return depth


def _check_depth(parent, height=1):
    if _depth(parent) + height > MAX_DEPTH:
        raise ValidationError(f"Seiten lassen sich höchstens {MAX_DEPTH} Ebenen tief verschachteln.")


def create_page(user, *, title, location, template="blank", release=None, ticket=None, markdown=None):
    """A new page of the user. ``ticket`` is linked and its description opens the page, ``release``
    makes the page that release's changelog. ``markdown`` replaces the template."""
    own_template = None
    if template.startswith(OWN_TEMPLATE_PREFIX):
        own_id = template.removeprefix(OWN_TEMPLATE_PREFIX)
        own_template = list_note_templates(user).filter(pk=own_id).first() if own_id.isdecimal() else None
    if own_template is None and template not in TEMPLATES:
        raise ValidationError("Diese Vorlage gibt es nicht.")
    label, text = TEMPLATES[template] if own_template is None else ("", "")
    tickets = [ticket] if ticket else []
    if markdown is not None:
        text = markdown
    elif release is not None:
        text, tickets = release_changelog(user, release)
    elif ticket is not None and ticket.description.strip():
        text = f"# Ausgangslage\n\n{ticket.description.strip()}\n\n{text}"
    title = " ".join((title or "").split()) or (
        f"Changelog {release.name}" if release else ticket.title if ticket else label
    )
    with transaction.atomic():
        space, parent = resolve_location(user, location)
        _check_depth(parent)
        if own_template is not None:
            # Without a title the page is named after the template, whose placeholders are filled in.
            note = create_note(user, title=title[:200], custom_template_id=own_template.pk)
        else:
            note = create_markdown_note(user, text, title, title=title[:200])
        page = DocPage.objects.create(
            space=space, parent=parent, note=note, release=release, position=_next_position(space, parent)
        )
        DocPageTicket.objects.bulk_create([DocPageTicket(page=page, task=task) for task in tickets])
    return page


def release_changelog(user, release):
    """(Markdown, its done tickets) for the changelog page of a release the user owns."""
    item = next(
        item for item in project_releases(user, release.task_list) if item["release"].pk == release.pk
    )
    # The release's own heading goes, as the page has a title; its groups become the page's sections.
    _heading, _, notes = release_notes_markdown(item).partition("\n")
    text = notes.strip().replace("### ", "# ")
    if item["date_label"]:
        text = f"Release vom {item['date_label']}\n\n{text}"
    tasks = [card["task"] for card in item["cards"]]
    return text, [task for task in tasks if task.is_done and not task.is_undone_resolution]


def changelog_page(user, release):
    """The user's living changelog page of a release, or None."""
    return own_pages(user).filter(release=release).first()


def _subtree(page):
    """[[page], its pages, theirs, ...] including the trash, so a restored page is where it was."""
    levels = [[page]]
    while below := list(DocPage.objects.filter(parent__in=levels[-1])):
        levels.append(below)
    return levels


@transaction.atomic
def move_page(user, page, location):
    """Put the user's own page, with everything below it, at the end of another place."""
    # Locks the user's spaces, so two moves at once can't put two pages below each other.
    list(DocSpace.objects.select_for_update().filter(owner=user))
    page = own_pages(user).get(pk=page.pk)
    space, parent = resolve_location(user, location)
    levels = _subtree(page)
    moved = {item.pk for level in levels for item in level}
    if parent is not None and parent.pk in moved:
        raise ValidationError("Eine Seite kann nicht unter sich selbst stehen.")
    _check_depth(parent, len(levels))
    DocPage.objects.filter(pk__in=moved).update(space=space)
    page.space, page.parent, page.position = space, parent, _next_position(space, parent)
    page.save(update_fields=["space", "parent", "position"])
    return page


@transaction.atomic
def shift_page(page, step):
    """Move a page one place up (-1) or down (1) among the pages it is shown with."""
    top, children = _tree(page.space)
    siblings = next(rows for rows in [top, *children.values()] if any(row.pk == page.pk for row in rows))
    index = next(index for index, row in enumerate(siblings) if row.pk == page.pk)
    target = index + step
    if 0 <= target < len(siblings):
        siblings[index], siblings[target] = siblings[target], siblings[index]
        for position, row in enumerate(siblings):
            row.position = position
        DocPage.objects.bulk_update(siblings, ["position"])


def trashed_pages(space):
    return (
        space.pages.filter(note__deleted_at__isnull=False)
        .select_related("note")
        .order_by("-note__deleted_at")
    )


def trash_page(user, page):
    set_trash_state(user, page.note_id, action="trash")


def restore_page(user, page):
    set_trash_state(user, page.note_id, action="restore")


# ---- Tickets -------------------------------------------------------------------------------------


def linked_tickets(user, page):
    """The page's tickets the user may see, open ones first."""
    names = dict(Task.STATUS_CHOICES)
    tickets = (
        visible_tasks(user)
        .filter(doc_links__page=page, number__isnull=False)
        .select_related("task_list")
        .order_by("is_done", "task_list__key", "-number")
    )
    return [
        {
            "ticket": ticket,
            "key": ticket.key,
            "title": ticket.title,
            "status_name": names[ticket.status],
        }
        for ticket in tickets
    ]


def ticket_pages(user, task):
    """The pages linked to a ticket that the user may read, with whether they may unlink them."""
    pages = list(
        DocPage.objects.filter(ticket_links__task=task, note__deleted_at__isnull=True)
        .select_related("note", "space")
        .defer("note__document", "note__plain_text", "note__search_vector")
        .order_by("ticket_links__created_at", "ticket_links__id")
    )
    readable = readable_note_ids(user, [page.note_id for page in pages])
    return [
        {
            "page": page,
            "title": note_title(page.note),
            "is_own": page.space.owner_id == user.pk,
            # A space's name is its owner's; others only see the page.
            "meta": page.space.name if page.space.owner_id == user.pk else "Mit dir geteilt",
            "updated_label": format_user_datetime(page.note.updated_at, user),
        }
        for page in pages
        if page.note_id in readable
    ]


def ticket_docs_context(user, task):
    """The "Doku" panel of the ticket page."""
    pages = ticket_pages(user, task)
    linked = {item["page"].pk for item in pages}
    return {
        "doc_pages": pages,
        "doc_location": project_location(user, task.task_list),
        "doc_page_choices": [
            (page.pk, f"{note_title(page.note)} ({page.space.name})")
            for page in own_pages(user).order_by("note__title", "pk")
            if page.pk not in linked
        ],
    }


def link_ticket(page, task):
    DocPageTicket.objects.get_or_create(page=page, task=task)


def unlink_ticket(page, task_id):
    DocPageTicket.objects.filter(page=page, task_id=task_id).delete()


# ---- Reading view --------------------------------------------------------------------------------


class DocHtmlRenderer(NoteHtmlRenderer):
    """The public link's safe renderer plus what a signed-in reader gets: headings to jump to, links
    to other pages and notes, and ticket keys as links. Both kinds only where the reader has access."""

    def __init__(self, note, *, note_urls, ticket_map):
        super().__init__(
            note,
            attachment_url=lambda attachment, disposition: reverse(
                "note_attachment_download", args=[attachment.file_id, disposition]
            ),
        )
        self.note_urls = note_urls
        self.ticket_map = ticket_map
        self.headings = []

    def block(self, node):
        html = super().block(node)
        text = " ".join(unescape(strip_tags(html)).split()) if node.get("type") == "heading" else ""
        if not text:
            return html
        # The number keeps equal headings apart, the prefix keeps them off the page's own ids.
        anchor = f"abschnitt-{len(self.headings) + 1}-{slugify(text)[:60]}".rstrip("-")
        self.headings.append({"id": anchor, "text": text, "level": int(html[2])})
        return f'{html[:3]} id="{anchor}"{html[3:]}'

    def image(self, attrs):
        html = super().image(attrs)
        attachment = self.attachments.get(str(attrs.get("attachmentId", "")).lower())
        if not html.startswith("<figure>"):
            return html
        # Opens lightbox.js; without JavaScript the link shows the picture itself.
        name = attrs.get("alt") or attachment.original_name
        link = format_html(
            '<a class="docs-image-link" href="{}" data-lightbox-trigger data-lightbox-download="{}" '
            'data-lightbox-name="{}" aria-label="Bild vergrößern: {}">',
            self.attachment_url(attachment, "inline"),
            self.attachment_url(attachment, "download"),
            name,
            name,
        )
        return html.replace("<figure>", f"<figure>{link}", 1).replace("</figure>", "</a></figure>")

    def note_link(self, attrs):
        url = self.note_urls.get(attrs.get("noteId"))
        if not url:
            return super().note_link(attrs)
        return format_html('<a class="note-link" href="{}">{}</a>', url, attrs.get("label", ""))

    def leaf(self, text, marks):
        html = super().leaf(text, marks)
        if not self.ticket_map or any(mark.get("type") in {"link", "code"} for mark in marks):
            return html

        def link(match):
            ticket = self.ticket_map.get(match.group(0))
            if ticket is None:
                return match.group(0)
            return (
                f'<a class="docs-ticket-key" href="{escape(ticket["url"])}" '
                f'title="{escape(ticket["title"])}">{match.group(0)}</a>'
            )

        return TICKET_KEY_MENTION_RE.sub(link, html)


def _note_urls(user, note):
    """{note id: URL} of the notes this one links to, as far as the user may open them."""
    ids = readable_note_ids(user, note.outgoing_links.values_list("target_note_id", flat=True))
    pages = dict(DocPage.objects.filter(note__in=ids).values_list("note_id", "pk"))
    return {
        pk: reverse("doc_page", args=[pages[pk]]) if pk in pages else reverse("note_detail", args=[pk])
        for pk in ids
    }


def render_page(user, page):
    """{"body", "toc", "has_math", "has_images"} of a page for this reader."""
    note = page.note
    renderer = DocHtmlRenderer(
        note, note_urls=_note_urls(user, note), ticket_map=visible_ticket_map(user, [note.plain_text])
    )
    body = mark_safe(renderer.render())
    top = min((heading["level"] for heading in renderer.headings), default=0)
    toc = [{**heading, "level": heading["level"] - top + 1} for heading in renderer.headings]
    # A table of contents with a single entry says nothing.
    return {
        "body": body,
        "toc": toc if len(toc) > 1 else [],
        "has_math": "data-latex" in body,
        "has_images": "data-lightbox-trigger" in body,
    }


def recent_pages(user):
    """The pages changed last, the user's own and shared ones."""
    notes = (
        accessible_notes(user)
        .filter(doc_page__isnull=False)
        .select_related("doc_page__space")
        .defer("document", "plain_text", "search_vector")
        .order_by("-updated_at", "-id")[:RECENT_PAGES]
    )
    return [
        {
            "page": note.doc_page,
            "title": note_title(note),
            "meta": note.doc_page.space.name if note.owner_id == user.pk else display_name(note.owner),
            "updated_label": format_user_datetime(note.updated_at, user),
        }
        for note in notes
    ]
