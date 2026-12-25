"""The documentation area (/docs/): spaces, page tree, reading view and the link with tickets."""

import base64
import io
import json
import zipfile
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from app.models import (
    DocPage,
    DocSpace,
    Note,
    NoteAttachment,
    Profile,
    Release,
    SystemSettings,
    Task,
    TaskList,
)
from app.services import docs
from app.services.assistant_access import ToolError, call_tool, store_upload, take_upload
from app.services.data_export import write_user_export
from app.services.global_search import GlobalSearch
from app.services.notes import create_attachment, create_note, set_trash_state, share_note
from app.services.tasks import set_task_status
from app.services.trash import restore_item, trash_task


class DocsTestCase(TestCase):
    def setUp(self):
        self.mira = User.objects.create_user("mira", "mira@example.com", "secret-12345")
        self.lukas = User.objects.create_user("lukas", "lukas@example.com", "secret-12345")
        self.profile = Profile.objects.create(user=self.mira, display_name="Mira")
        Profile.objects.create(user=self.lukas, display_name="Lukas")
        self.project = TaskList.objects.create(owner=self.mira, name="Lunora", key="LUN")
        self.ticket = Task.objects.create(
            user=self.mira, task_list=self.project, title="Doku bauen", description="Wie **Confluence**."
        )
        self.space = DocSpace.objects.create(owner=self.mira, name="Serverraum")
        self.client.force_login(self.mira)

    def page(self, title, *, parent=None, markdown="", user=None, **kwargs):
        location = f"page-{parent.pk}" if parent else f"space-{self.space.pk}"
        return docs.create_page(
            user or self.mira, title=title, location=location, markdown=markdown, **kwargs
        )

    def post(self, form_name, **data):
        return self.client.post(reverse("docs_action"), {"form_name": form_name, **data})

    def titles(self, space=None):
        return [(title, depth) for _page, title, depth in docs.flat_tree(docs.page_tree(space or self.space))]


class DocTreeTests(DocsTestCase):
    def test_pages_nest_and_keep_their_order(self):
        guide = self.page("Handbuch")
        self.page("Backup", parent=guide)
        self.page("Netzwerk")
        self.assertEqual(self.titles(), [("Handbuch", 0), ("Backup", 1), ("Netzwerk", 0)])

    def test_moving_takes_the_subpages_along_and_never_makes_a_cycle(self):
        guide = self.page("Handbuch")
        child = self.page("Backup", parent=guide)
        other = DocSpace.objects.create(owner=self.mira, name="Andere")
        for target in (guide, child):
            with self.assertRaises(ValidationError):
                docs.move_page(self.mira, guide, f"page-{target.pk}")
        self.post("page_move", page_id=guide.pk, location=f"space-{other.pk}")
        self.assertEqual(self.titles(), [])
        self.assertEqual(self.titles(other), [("Handbuch", 0), ("Backup", 1)])

    def test_nesting_is_limited(self):
        page = None
        for level in range(docs.MAX_DEPTH):
            page = self.page(f"Ebene {level}", parent=page)
        with self.assertRaises(ValidationError):
            self.page("Zu tief", parent=page)
        # Moving counts the pages below the moved one, too.
        two = self.page("Zwei")
        self.page("Drunter", parent=two)
        with self.assertRaises(ValidationError):
            docs.move_page(self.mira, two, f"page-{page.parent_id}")

    def test_shift_swaps_with_the_neighbour_and_stops_at_the_ends(self):
        first, second = self.page("Eins"), self.page("Zwei")
        self.post("page_shift", page_id=second.pk, direction="up")
        self.assertEqual([title for title, _ in self.titles()], ["Zwei", "Eins"])
        second.refresh_from_db()
        self.post("page_shift", page_id=second.pk, direction="up")
        self.post("page_shift", page_id=first.pk, direction="down")
        self.assertEqual([title for title, _ in self.titles()], ["Zwei", "Eins"])

    def test_subpages_of_a_trashed_page_stay_and_restoring_puts_it_back(self):
        guide = self.page("Handbuch")
        child = self.page("Backup", parent=guide)
        response = self.post("page_trash", page_id=guide.pk)
        self.assertRedirects(response, reverse("doc_space", args=[self.space.pk]))
        self.assertEqual(self.titles(), [("Backup", 0)])
        self.assertEqual(docs.ancestors(DocPage.objects.get(pk=child.pk)), [])
        self.assertContains(
            self.client.get(reverse("doc_space", args=[self.space.pk])), "Handbuch wiederherstellen"
        )
        # The editor's back link leads to the space once the page is gone.
        self.assertRedirects(
            self.client.get(reverse("doc_page", args=[guide.pk])), reverse("doc_space", args=[self.space.pk])
        )
        self.post("page_restore", page_id=guide.pk)
        self.assertEqual(self.titles(), [("Handbuch", 0), ("Backup", 1)])

    def test_purging_a_page_keeps_its_subpages(self):
        guide = self.page("Handbuch")
        self.page("Backup", parent=guide)
        set_trash_state(self.mira, guide.note_id, action="purge")
        self.assertEqual(self.titles(), [("Backup", 0)])

    def test_deleting_a_space_keeps_the_text_as_notes(self):
        page = self.page("Handbuch", markdown="Wichtig")
        self.post("space_delete", space_id=self.space.pk)
        self.assertFalse(DocSpace.objects.filter(pk=self.space.pk).exists())
        self.assertEqual(Note.objects.get(pk=page.note_id).plain_text, "Wichtig")
        self.assertContains(self.client.get(reverse("notes")), "Handbuch")

    def test_deleting_the_project_keeps_its_space(self):
        space = docs.space_for_project(self.mira, self.project)
        self.project.delete()
        space.refresh_from_db()
        self.assertIsNone(space.task_list)
        self.assertEqual(space.name, "Lunora")


class DocAccessTests(DocsTestCase):
    def test_others_see_and_change_nothing(self):
        page = self.page("Geheim")
        self.client.force_login(self.lukas)
        self.assertEqual(self.client.get(reverse("doc_page", args=[page.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("doc_space", args=[self.space.pk])).status_code, 404)
        self.assertNotContains(self.client.get(reverse("docs_home")), "Geheim")
        for form_name, data in {
            "page_trash": {"page_id": page.pk},
            "page_move": {"page_id": page.pk, "location": f"space-{self.space.pk}"},
            "page_restore": {"page_id": page.pk},
            "page_shift": {"page_id": page.pk, "direction": "up"},
            "ticket_link": {"page_id": page.pk, "ticket": "LUN-1"},
            "ticket_unlink": {"page_id": page.pk, "task_id": self.ticket.pk},
            "space_save": {"space_id": self.space.pk, "name": "Meins", "color": "red"},
            "space_delete": {"space_id": self.space.pk},
            "space_for_project": {"project_id": self.project.pk},
        }.items():
            with self.subTest(form_name=form_name):
                self.assertEqual(self.post(form_name, **data).status_code, 404)
        for location in (f"space-{self.space.pk}", f"page-{page.pk}", f"project-{self.project.pk}", "x", ""):
            with self.subTest(location=location), self.assertRaises(ValidationError):
                docs.create_page(self.lukas, title="Rein", location=location)
        self.assertEqual(DocPage.objects.count(), 1)
        self.space.refresh_from_db()
        self.assertEqual(self.space.name, "Serverraum")

    def test_a_shared_page_is_readable_without_the_tree_around_it(self):
        page = self.page("Handbuch", markdown="Siehe LUN-1")
        self.page("Geheim")
        docs.link_ticket(page, self.ticket)
        share_note(self.mira, page.note_id, self.lukas.pk, "reader")
        self.client.force_login(self.lukas)
        self.assertContains(self.client.get(reverse("docs_home")), "Handbuch")
        response = self.client.get(reverse("doc_page", args=[page.pk]))
        self.assertContains(response, "Siehe LUN-1")
        for hidden in ("Geheim", "Serverraum", "Doku bauen", "Bearbeiten</a>", "page_trash"):
            self.assertNotContains(response, hidden)

    def test_sidebar_lists_the_pages_right_below_the_open_space(self):
        other = DocSpace.objects.create(owner=self.mira, name="Zweiter Bereich")
        root = self.page("Startseite")
        self.page("Unterseite", parent=root)
        html = self.client.get(reverse("doc_space", args=[self.space.pk])).content.decode()
        sidebar = html[html.index('id="docs-nav"') : html.index("</nav>", html.index('id="docs-nav"'))]
        order = [sidebar.index(text) for text in ("Serverraum", "Startseite", "Unterseite", other.name)]
        self.assertEqual(order, sorted(order))
        # A lone top page has nothing beside it, so its subpages show at once.
        self.assertIn(f'id="docs-branch-{root.pk}" open', sidebar)

    def test_switched_off_answers_503_and_shows_pages_as_notes(self):
        page = self.page("Handbuch")
        for field in ("docs_enabled", "notes_enabled"):
            settings = SystemSettings.objects.get_or_create(pk=1)[0]
            settings.docs_enabled = settings.notes_enabled = True
            setattr(settings, field, False)
            settings.save()
            for url in (reverse("docs_home"), reverse("doc_page", args=[page.pk])):
                self.assertEqual(self.client.get(url).status_code, 503)
            self.assertEqual(self.post("page_trash", page_id=page.pk).status_code, 503)
            self.assertNotContains(self.client.get("/browse/LUN-1/"), "ticket-docs")
        settings.docs_enabled, settings.notes_enabled = False, True
        settings.save()
        self.assertContains(self.client.get(reverse("notes")), "Handbuch")


class DocReadingTests(DocsTestCase):
    def test_table_of_contents_and_heading_anchors(self):
        page = self.page("Handbuch", markdown="# Ziel\n\nText\n\n## Größe & <b>\n\n# Ziel")
        rendered = docs.render_page(self.mira, page)
        self.assertEqual([(item["text"], item["level"]) for item in rendered["toc"]][0], ("Ziel", 1))
        self.assertEqual([item["level"] for item in rendered["toc"]], [1, 2, 1])
        ids = [item["id"] for item in rendered["toc"]]
        self.assertEqual(len(set(ids)), 3)
        for anchor in ids:
            self.assertIn(f'id="{anchor}"', rendered["body"])
        self.assertNotIn("<b>", rendered["body"])

    def test_ticket_keys_become_links_except_in_code(self):
        page = self.page("Handbuch", markdown="LUN-1, `LUN-1`, LUN-99")
        body = docs.render_page(self.mira, page)["body"]
        self.assertEqual(body.count('href="/browse/LUN-1/"'), 1)
        self.assertIn("LUN-99", body)
        self.assertNotIn("/browse/LUN-1/", docs.render_page(self.lukas, page)["body"])

    def test_images_open_in_the_lightbox(self):
        page = self.page("Handbuch", markdown="Text")
        url = reverse("doc_page", args=[page.pk])
        self.assertNotContains(self.client.get(url), 'id="lightbox"')
        output = io.BytesIO()
        Image.new("RGB", (300, 200), "teal").save(output, "PNG")
        upload = SimpleUploadedFile("bild.png", output.getvalue(), content_type="image/png")
        image = create_attachment(self.mira, page.note_id, upload, kind="image")
        page.note.document = {
            "type": "doc",
            "content": [
                {"type": "noteImage", "attrs": {"attachmentId": str(image.file_id), "alt": 'Start "neu"'}},
                {"type": "noteImage", "attrs": {"attachmentId": "weg"}},
            ],
        }
        page.note.save()
        response = self.client.get(url)
        self.assertContains(response, 'id="lightbox"')
        self.assertContains(response, "js/lightbox")
        self.assertContains(response, '<a class="docs-image-link"', count=1)
        self.assertContains(response, 'data-lightbox-name="Start &quot;neu&quot;"')
        self.assertContains(response, reverse("note_attachment_download", args=[image.file_id, "download"]))

    def test_note_links_lead_to_pages_the_reader_may_open(self):
        target, private = self.page("Ziel"), create_note(self.mira, title="Privat")
        page = self.page("Quelle")
        page.note.document = {
            "type": "doc",
            "content": [
                {
                    "type": "paragraph",
                    "content": [
                        {"type": "noteLink", "attrs": {"noteId": target.note_id, "label": "Ziel"}},
                        {"type": "noteLink", "attrs": {"noteId": private.pk, "label": "Privat"}},
                    ],
                }
            ],
        }
        page.note.outgoing_links.create(target_note_id=target.note_id)
        page.note.outgoing_links.create(target_note=private)
        body = docs.render_page(self.mira, page)["body"]
        self.assertIn(f'href="{reverse("doc_page", args=[target.pk])}"', body)
        self.assertIn(f'href="{reverse("note_detail", args=[private.pk])}"', body)
        self.assertNotIn("href", docs.render_page(self.lukas, page)["body"])

    def test_pages_stay_out_of_the_notes_list_and_have_their_own_search_area(self):
        page = self.page("Handbuch", markdown="Zebrastreifen")
        create_note(self.mira, title="Zebra privat")
        listed = self.client.get(reverse("notes")).context["note_items"]
        self.assertEqual([item["title"] for item in listed], ["Zebra privat"])
        editor = self.client.get(reverse("note_detail", args=[page.note_id]))
        self.assertContains(editor, reverse("doc_page", args=[page.pk]))
        search = GlobalSearch(self.mira, "Zebra")
        self.assertEqual([row["title"] for row in search.results("notes", 5)], ["Zebra privat"])
        rows = search.results("docs", 5)
        self.assertEqual([row["url"] for row in rows], [reverse("doc_page", args=[page.pk])])


class DocTicketTests(DocsTestCase):
    def test_writing_docs_from_a_ticket_links_both(self):
        response = self.client.get("/browse/LUN-1/")
        self.assertContains(response, "Doku schreiben")
        response = self.post(
            "page_create",
            template="tech",
            location=response.context["doc_location"],
            ticket="LUN-1",
            return_to="/browse/LUN-1/",
        )
        page = DocPage.objects.get()
        self.assertRedirects(response, reverse("note_detail", args=[page.note_id]))
        self.assertEqual((page.space.name, page.space.task_list), ("Lunora", self.project))
        self.assertEqual(page.note.title, "Doku bauen")
        self.assertTrue(
            page.note.plain_text.startswith("Ausgangslage\nWie Confluence."), page.note.plain_text
        )
        self.assertContains(self.client.get("/browse/LUN-1/"), reverse("doc_page", args=[page.pk]))
        self.assertContains(self.client.get(reverse("doc_page", args=[page.pk])), "/browse/LUN-1/")
        # The second page finds the project's space again.
        location = self.client.get("/browse/LUN-1/").context["doc_location"]
        self.post("page_create", template="howto", location=location, ticket="LUN-1")
        self.assertEqual(DocSpace.objects.filter(task_list=self.project).count(), 1)
        self.assertEqual(self.ticket.doc_pages.count(), 2)

    def test_linking_from_both_sides(self):
        page = self.page("Handbuch")
        self.assertContains(self.client.get("/browse/LUN-1/"), "Vorhandene Doku-Seite")
        response = self.post("ticket_link", page_id=page.pk, ticket="LUN-1", return_to="/browse/LUN-1/")
        self.assertRedirects(response, "/browse/LUN-1/")
        self.post("ticket_link", page_id=page.pk, ticket="lun-1")
        self.assertEqual(list(page.tickets.all()), [self.ticket])
        self.assertContains(
            self.client.post(
                reverse("docs_action"),
                {"form_name": "ticket_link", "page_id": page.pk, "ticket": "LUN-77"},
                follow=True,
            ),
            "Das Ticket „LUN-77“ gibt es nicht",
        )
        self.post("ticket_unlink", page_id=page.pk, task_id=self.ticket.pk)
        self.assertFalse(page.tickets.exists())

    def test_the_ticket_page_only_names_readable_pages(self):
        page = self.page("Internes")
        docs.link_ticket(page, self.ticket)
        self.ticket.assignee = self.lukas
        self.ticket.save()
        self.client.force_login(self.lukas)
        self.assertNotContains(self.client.get("/browse/LUN-1/"), "Internes")
        share_note(self.mira, page.note_id, self.lukas.pk, "reader")
        response = self.client.get("/browse/LUN-1/")
        self.assertContains(response, "Internes")
        self.assertNotContains(response, "Serverraum")
        self.assertNotContains(response, 'value="ticket_unlink"')

    def test_links_survive_the_ticket_trash(self):
        kept, purged = self.page("Bleibt"), self.page("Weg")
        for page in (kept, purged):
            docs.link_ticket(page, self.ticket)
        item = trash_task(self.mira, self.ticket.pk)
        set_trash_state(self.mira, purged.note_id, action="purge")
        restore_item(self.mira, item.pk)
        self.assertEqual(list(Task.objects.get(pk=self.ticket.pk).doc_pages.all()), [kept])

    def test_changelog_page_of_a_release(self):
        release = Release.objects.create(
            task_list=self.project, name="1.4", release_date=timezone.localdate()
        )
        still_open = Task.objects.create(
            user=self.mira, task_list=self.project, title="Später", release=release
        )
        Task.objects.filter(pk=self.ticket.pk).update(release=release)
        self.ticket.refresh_from_db()
        set_task_status(self.mira, self.ticket.pk, Task.STATUS_DONE)
        releases = self.client.get("/tickets/LUN/releases/")
        data = {
            "template": "changelog",
            "release": release.pk,
            "location": releases.context["doc_location"],
        }
        response = self.post("page_create", **data)
        page = DocPage.objects.get()
        self.assertRedirects(response, reverse("doc_page", args=[page.pk]))
        self.assertEqual((page.release, page.note.title), (release, "Changelog 1.4"))
        self.assertIn("LUN-1: Doku bauen", page.note.plain_text)
        self.assertEqual(list(page.tickets.all()), [self.ticket])
        self.assertFalse(still_open.doc_pages.exists())
        # Asked for again, the page opens instead of being made twice.
        location = f"space-{page.space_id}"
        again = self.post("page_create", **{**data, "location": location})
        self.assertRedirects(again, reverse("doc_page", args=[page.pk]))
        self.assertEqual(DocPage.objects.count(), 1)

    def test_a_foreign_release_is_refused(self):
        project = TaskList.objects.create(owner=self.lukas, name="Fremd", key="FRE")
        release = Release.objects.create(task_list=project, name="Geheim")
        self.post("page_create", template="changelog", release=release.pk, location=f"space-{self.space.pk}")
        self.assertFalse(DocPage.objects.exists())

    def test_every_template_makes_a_valid_page(self):
        for template in docs.TEMPLATES:
            with self.subTest(template=template):
                self.post("page_create", template=template, location=f"space-{self.space.pk}")
        self.assertEqual(DocPage.objects.count(), len(docs.TEMPLATES))


class DocExportAndAssistantTests(DocsTestCase):
    def call(self, name, /, **arguments):
        result = call_tool(self.mira, name, arguments)
        return result["content"][0]["text"], result["isError"]

    def allow(self, **levels):
        self.profile.assistant_permissions = levels
        self.profile.save()
        self.mira.refresh_from_db()

    def test_export_holds_the_tree(self):
        guide = self.page("Handbuch")
        child = self.page("Backup", parent=guide)
        docs.link_ticket(child, self.ticket)
        buffer = io.BytesIO()
        write_user_export(self.mira, buffer)
        with zipfile.ZipFile(buffer) as archive:
            (space,) = json.loads(archive.read("doku.json"))
        self.assertEqual(space["name"], "Serverraum")
        rows = {row["id"]: row for row in space["pages"]}
        self.assertEqual(rows[child.pk]["parent_id"], guide.pk)
        self.assertEqual(rows[child.pk]["tickets"], ["LUN-1"])

    def test_assistants_need_the_users_permission(self):
        page = self.page("Handbuch", markdown="Text")
        self.assertTrue(self.call("docs_get")[1])
        self.allow(docs="read")
        text, failed = self.call("docs_get", page_id=page.pk)
        self.assertFalse(failed)
        self.assertIn("Text", text)
        self.assertTrue(self.call("docs_update", page_id=page.pk, title="Neu")[1])
        # The permission for the documentation doesn't open the tickets or the personal notes.
        docs.link_ticket(page, self.ticket)
        self.assertNotIn("Doku bauen", self.call("docs_get", page_id=page.pk)[0])
        self.allow(docs="write")
        self.assertTrue(self.call("docs_update", page_id=page.pk, keys=["LUN-1"])[1])
        create_note(self.mira, title="Tagebuch")
        self.assertNotIn("Tagebuch", self.call("docs_get")[0])
        self.allow(tasks="read")
        self.assertNotIn("Handbuch", self.call("ticket_get", key="LUN-1")[0])

    def test_assistant_writes_pages(self):
        self.allow(docs="write", tasks="read")
        text, failed = self.call(
            "docs_create", title="API", markdown="# Ziel\n\nAlt", project="LUN", keys=["LUN-1"]
        )
        self.assertFalse(failed, text)
        page = DocPage.objects.get()
        self.assertEqual(page.space.task_list, self.project)
        self.assertIn("API", self.call("ticket_get", key="LUN-1")[0])
        self.assertFalse(self.call("docs_update", page_id=page.pk, markdown="Neu", title="API 2")[1])
        self.assertFalse(self.call("docs_update", page_id=page.pk, append="Mehr", remove_keys=["LUN-1"])[1])
        page.note.refresh_from_db()
        self.assertEqual((page.note.title, page.note.plain_text), ("API 2", "Neu\nMehr"))
        # What was replaced can be brought back.
        self.assertIn("Alt", json.dumps([row.document for row in page.note.versions.all()]))
        self.assertFalse(page.tickets.exists())

    def test_assistant_does_not_replace_what_markdown_cannot_hold(self):
        self.allow(docs="write")
        page = self.page("Handbuch")
        page.note.document = {
            "type": "doc",
            "content": [
                {
                    "type": "paragraph",
                    "content": [{"type": "noteLink", "attrs": {"noteId": page.note_id, "label": "Ich"}}],
                }
            ],
        }
        page.note.save()
        self.assertTrue(self.call("docs_update", page_id=page.pk, markdown="Weg")[1])
        self.assertFalse(self.call("docs_update", page_id=page.pk, append="Dazu")[1])

    def _png(self, size=(300, 200)):
        output = io.BytesIO()
        Image.new("RGB", size, "teal").save(output, "PNG")
        return output.getvalue()

    def _add_image(self, page, data, filename="bild.png", **arguments):
        encoded = base64.b64encode(data).decode("ascii")
        return self.call(
            "docs_image_add", page_id=page.pk, filename=filename, data_base64=encoded, **arguments
        )

    def test_assistant_puts_a_picture_under_a_heading(self):
        self.allow(docs="write")
        page = self.page("Handbuch", markdown="# Start\n\nEins\n\n# Ende\n\nZwei")
        text, failed = self._add_image(page, self._png(), alt="Die Startseite", section="start")
        self.assertFalse(failed, text)
        self.assertFalse(self._add_image(page, self._png((2000, 50)), "breit.png")[1])
        page.note.refresh_from_db()
        blocks = page.note.document["content"]
        self.assertEqual(
            [block["type"] for block in blocks],
            ["heading", "paragraph", "noteImage", "heading", "paragraph", "noteImage"],
        )
        first, second = NoteAttachment.objects.order_by("pk")
        self.assertEqual(
            blocks[2]["attrs"], {"attachmentId": str(first.file_id), "alt": "Die Startseite", "width": 300}
        )
        self.assertEqual((blocks[5]["attrs"]["alt"], blocks[5]["attrs"]["width"]), ("breit.png", 720))
        self.assertIn("Die Startseite", self.call("docs_get", page_id=page.pk)[0])
        self.client.force_login(self.mira)
        html = self.client.get(reverse("doc_page", args=[page.pk])).content.decode()
        self.assertIn(str(first.file_id), html)
        self.assertIn('alt="Die Startseite"', html)

    def test_refused_pictures_leave_nothing_behind(self):
        self.allow(docs="write")
        page = self.page("Handbuch", markdown="# Start")
        foreign = DocSpace.objects.create(owner=self.lukas, name="Fremd")
        theirs = docs.create_page(self.lukas, title="Fremd", location=f"space-{foreign.pk}")
        share_note(self.lukas, theirs.note_id, self.mira.pk, "editor")
        self.assertTrue(self._add_image(theirs, self._png())[1])
        self.assertTrue(self._add_image(page, self._png(), section="Gibt es nicht")[1])
        self.assertTrue(self._add_image(page, b"kein Bild")[1])
        self.assertTrue(self._add_image(page, self._png(), "bild.svg")[1])
        self.assertTrue(self._add_image(page, self._png(), alt="x" * 301)[1])
        with (
            patch("app.services.assistant_access.save_note", side_effect=ValidationError("voll")),
            patch("django.db.models.fields.files.FieldFile.delete") as delete_file,
        ):
            self.assertTrue(self._add_image(page, self._png())[1])
        delete_file.assert_called_once_with(save=False)
        self.allow(docs="read")
        self.assertTrue(self._add_image(page, self._png())[1])
        self.assertFalse(NoteAttachment.objects.exists())

    def test_picture_file_goes_through_an_upload_address(self):
        self.allow(docs="write")
        page = self.page("Handbuch", markdown="# Start")
        request = RequestFactory().post("/mcp")
        result = call_tool(
            self.mira, "docs_image_add", {"page_id": page.pk, "filename": "bild.png"}, request=request
        )
        text = result["content"][0]["text"]
        self.assertFalse(result["isError"], text)
        token = next(line for line in text.splitlines() if line.startswith("http")).rsplit("/", 1)[1]
        pending = take_upload(token)
        self.assertIsNone(take_upload(token))
        self.assertIn("eingefügt", store_upload(self.mira, pending, self._png()))
        self.assertEqual(page.note.attachments.count(), 1)
        # The page went to the trash in the meantime.
        self.assertFalse(self.call("docs_delete", page_id=page.pk)[1])
        with self.assertRaises(ToolError):
            store_upload(self.mira, pending, self._png())

    def test_assistant_stays_with_own_pages_and_one_place(self):
        self.allow(docs="write", tasks="read")
        foreign = DocSpace.objects.create(owner=self.lukas, name="Fremd")
        page = docs.create_page(self.lukas, title="Fremde Seite", location=f"space-{foreign.pk}")
        share_note(self.lukas, page.note_id, self.mira.pk, "editor")
        self.assertTrue(self.call("docs_get", page_id=page.pk)[1])
        self.assertTrue(self.call("docs_update", page_id=page.pk, title="X")[1])
        self.assertTrue(self.call("docs_create", title="X", space_id=foreign.pk)[1])
        self.assertTrue(self.call("docs_create", title="X", space_id=self.space.pk, project="LUN")[1])
        self.assertTrue(self.call("docs_create", title="X")[1])
        self.assertTrue(self.call("docs_create", space_id=self.space.pk)[1])

    def test_assistant_moves_deletes_and_restores_pages(self):
        self.allow(docs="write")
        guide, other = self.page("Handbuch"), self.page("Netzwerk")
        child = self.page("Backup", parent=guide)
        self.assertFalse(self.call("docs_move", page_id=other.pk, direction="up")[1])
        self.assertEqual(self.titles(), [("Netzwerk", 0), ("Handbuch", 0), ("Backup", 1)])
        self.assertFalse(self.call("docs_move", page_id=other.pk, parent_page_id=guide.pk)[1])
        self.assertEqual(self.titles(), [("Handbuch", 0), ("Backup", 1), ("Netzwerk", 1)])
        for wrong in (
            {},
            {"direction": "left"},
            {"direction": "up", "space_id": self.space.pk},
            {"parent_page_id": child.pk},
        ):
            with self.subTest(wrong=wrong):
                self.assertTrue(self.call("docs_move", page_id=guide.pk, **wrong)[1])
        self.assertTrue(self.call("docs_restore", page_id=guide.pk)[1])
        self.assertFalse(self.call("docs_delete", page_id=guide.pk)[1])
        self.assertEqual(self.titles(), [("Backup", 0), ("Netzwerk", 0)])
        self.assertIn(f"im Papierkorb: [page_id {guide.pk}] Handbuch", self.call("docs_get")[0])
        self.assertFalse(self.call("docs_restore", page_id=guide.pk)[1])
        self.assertEqual(self.titles(), [("Handbuch", 0), ("Backup", 1), ("Netzwerk", 1)])

    def test_assistant_manages_spaces(self):
        self.allow(docs="write")
        self.assertFalse(self.call("docs_space_save", name="Reisen", color="green")[1])
        space = DocSpace.objects.get(name="Reisen")
        self.assertEqual((space.owner, space.color, space.task_list), (self.mira, "green", None))
        self.assertFalse(self.call("docs_space_save", space_id=space.pk, description="Alle Ziele")[1])
        space.refresh_from_db()
        self.assertEqual((space.name, space.description, space.color), ("Reisen", "Alle Ziele", "green"))
        self.assertTrue(self.call("docs_space_save")[1])
        self.assertTrue(self.call("docs_space_save", name="x" * 81)[1])
        page = self.page("Handbuch")
        self.assertFalse(self.call("docs_space_delete", space_id=self.space.pk)[1])
        self.assertFalse(DocSpace.objects.filter(pk=self.space.pk).exists())
        self.assertTrue(Note.objects.filter(pk=page.note_id, deleted_at__isnull=True).exists())

    def test_assistant_changes_nothing_of_others_and_nothing_with_read_access(self):
        foreign = DocSpace.objects.create(owner=self.lukas, name="Fremd")
        page = docs.create_page(self.lukas, title="Fremde Seite", location=f"space-{foreign.pk}")
        share_note(self.lukas, page.note_id, self.mira.pk, "editor")
        own = self.page("Eigene")
        calls = (
            ("docs_move", {"page_id": page.pk, "space_id": self.space.pk}),
            ("docs_move", {"page_id": own.pk, "space_id": foreign.pk}),
            ("docs_delete", {"page_id": page.pk}),
            ("docs_space_save", {"space_id": foreign.pk, "name": "Meins"}),
            ("docs_space_delete", {"space_id": foreign.pk}),
        )
        self.allow(docs="write")
        for name, arguments in calls:
            with self.subTest(name=name):
                self.assertTrue(self.call(name, **arguments)[1])
        docs.trash_page(self.lukas, page)
        self.assertTrue(self.call("docs_restore", page_id=page.pk)[1])
        self.allow(docs="read")
        self.assertTrue(self.call("docs_delete", page_id=own.pk)[1])
        self.assertTrue(self.call("docs_space_delete", space_id=self.space.pk)[1])
        foreign.refresh_from_db()
        self.assertEqual((foreign.name, self.titles()), ("Fremd", [("Eigene", 0)]))


class DocTemplateTests(DocsTestCase):
    """LUNORA-192: pages saved as own templates."""

    def save_template(self, page, name="Runbook"):
        return self.post("template_save", page_id=page.pk, name=name)

    def test_page_becomes_a_template_and_a_new_page(self):
        source = self.page("Backup", markdown="# Schritte in {{titel}}\n\n1. Dienst stoppen")
        self.assertRedirects(self.save_template(source), reverse("doc_page", args=[source.pk]))
        template = self.mira.note_templates.get()
        self.assertContains(self.client.get(reverse("docs_home")), f'value="own-{template.pk}"')
        self.post(
            "page_create",
            title="Restore",
            location=f"space-{self.space.pk}",
            template=f"own-{template.pk}",
        )
        page = DocPage.objects.exclude(pk=source.pk).get()
        self.assertEqual(page.note.title, "Restore")
        self.assertIn("Schritte in Restore", page.note.plain_text)
        self.assertIn("Dienst stoppen", page.note.plain_text)

    def test_page_without_title_is_named_after_the_template(self):
        self.save_template(self.page("Backup", markdown="Text"))
        template = self.mira.note_templates.get()
        self.post("page_create", location=f"space-{self.space.pk}", template=f"own-{template.pk}")
        self.assertTrue(DocPage.objects.filter(note__title="Runbook").exists())

    def test_rename_and_delete_leave_pages_alone(self):
        source = self.page("Backup", markdown="Text")
        self.save_template(source)
        self.save_template(source, "Zweite")
        template = self.mira.note_templates.get(name="Runbook")
        self.post("template_rename", template_id=template.pk, name="Zweite")
        template.refresh_from_db()
        self.assertEqual(template.name, "Runbook")
        self.post("template_rename", template_id=template.pk, name="Ablauf")
        template.refresh_from_db()
        self.assertEqual(template.name, "Ablauf")
        self.post("template_delete", template_id=template.pk)
        self.assertEqual([item.name for item in self.mira.note_templates.all()], ["Zweite"])
        self.assertTrue(DocPage.objects.filter(pk=source.pk).exists())

    def test_templates_belong_to_their_owner(self):
        source = self.page("Backup", markdown="Geheim")
        self.save_template(source)
        template = self.mira.note_templates.get()
        self.client.force_login(self.lukas)
        space = DocSpace.objects.create(owner=self.lukas, name="Lukas")
        self.assertNotContains(self.client.get(reverse("docs_home")), f"own-{template.pk}")
        self.assertEqual(self.save_template(source).status_code, 404)
        for form_name in ("template_rename", "template_delete"):
            self.assertEqual(self.post(form_name, template_id=template.pk, name="X").status_code, 404)
        self.post("page_create", location=f"space-{space.pk}", template=f"own-{template.pk}")
        self.assertFalse(space.pages.exists())
        for key in (f"own-{template.pk}", "own-", "own-x"):
            with self.assertRaises(ValidationError):
                docs.create_page(self.lukas, title="", location=f"space-{space.pk}", template=key)
