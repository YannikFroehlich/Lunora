import io
import json
import zipfile

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from app.models import SystemSettings, Task, TaskList, TaskShare, TicketAttachment, TrashedItem
from app.services.accounts import delete_account
from app.services.data_export import write_user_export
from app.services.storage_quota import user_storage_used
from app.services.trash import empty_trash, restore_item, trash_task
from app.tests.helpers import PNG_1X1_BYTES


def png(name="bild.png"):
    return SimpleUploadedFile(name, PNG_1X1_BYTES, content_type="image/png")


def text(name="fehler.log", body=b"Traceback ...\n"):
    return SimpleUploadedFile(name, body, content_type="text/plain")


class TicketAttachmentTests(TestCase):
    """LUNORA-59: files on tickets, served only to people who see the ticket."""

    def setUp(self):
        self.owner = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        self.mate = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        self.stranger = User.objects.create_user("eve", "eve@example.com", "pw-123456789")
        self.project = TaskList.objects.create(owner=self.owner, name="Lunora", key="LUNORA")
        self.ticket = Task.objects.create(user=self.owner, title="Absturz", task_list=self.project)
        TaskShare.objects.create(task=self.ticket, user=self.mate)
        self.client.force_login(self.owner)

    def _upload(self, *files, task=None):
        return self.client.post(
            "/tasks/",
            {
                "form_name": "ticket_attachment_add",
                "task_id": (task or self.ticket).pk,
                "attachments": list(files),
                "return_to": f"/browse/{self.ticket.key}/",
            },
        )

    def _file_exists(self, attachment):
        return attachment.file.storage.exists(attachment.file.name)

    def test_upload_show_download_and_delete(self):
        response = self._upload(png("screen.png"), text())
        self.assertRedirects(response, f"/browse/{self.ticket.key}/", fetch_redirect_response=False)
        image, log = TicketAttachment.objects.order_by("id")
        self.assertEqual((image.kind, log.kind), ("image", "file"))
        self.assertEqual(image.uploaded_by, self.owner)
        self.assertTrue(image.file.name.startswith(f"tickets/{self.ticket.pk}/"))
        self.assertEqual(
            list(
                self.ticket.events.filter(field="attachment")
                .order_by("id")
                .values_list("new_value", flat=True)
            ),
            ["screen.png", "fehler.log"],
        )

        page = self.client.get(f"/browse/{self.ticket.key}/")
        self.assertContains(page, 'id="ticket-attachments" data-soft-region')
        self.assertContains(page, f'<img src="/browse/attachments/{image.file_id}/inline/"')
        self.assertContains(page, "fehler.log")
        self.assertContains(page, 'enctype="multipart/form-data"')

        shown = self.client.get(f"/browse/attachments/{image.file_id}/inline/")
        self.assertEqual(shown["Content-Type"], "image/png")
        self.assertEqual(shown["X-Content-Type-Options"], "nosniff")
        self.assertEqual(b"".join(shown.streaming_content), PNG_1X1_BYTES)
        # Anything but a picture is only ever a download, as text.
        served = self.client.get(f"/browse/attachments/{log.file_id}/inline/")
        self.assertTrue(served["Content-Disposition"].startswith("attachment"))
        self.assertEqual(served["Content-Type"], "text/plain; charset=utf-8")
        served.close()

        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                "/tasks/",
                {"form_name": "ticket_attachment_delete", "file_id": log.file_id, "return_to": "/tasks/"},
            )
        self.assertFalse(TicketAttachment.objects.filter(pk=log.pk).exists())
        self.assertFalse(self._file_exists(log))
        self.assertEqual(
            self.ticket.events.filter(field="attachment").order_by("id").last().old_value, "fehler.log"
        )

    def test_only_people_who_see_the_ticket_get_files(self):
        self._upload(png())
        attachment = TicketAttachment.objects.get()
        url = f"/browse/attachments/{attachment.file_id}/inline/"

        self.client.force_login(self.stranger)
        self.assertEqual(self.client.get(url).status_code, 404)
        self._upload(png("fremd.png"))
        self.client.post("/tasks/", {"form_name": "ticket_attachment_delete", "file_id": attachment.file_id})
        self.assertEqual(TicketAttachment.objects.count(), 1)

        # Someone the ticket is shared with may look and add, but not delete others' files.
        self.client.force_login(self.mate)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        response.close()
        self._upload(text("bob.txt"))
        self.client.post("/tasks/", {"form_name": "ticket_attachment_delete", "file_id": attachment.file_id})
        self.assertEqual(TicketAttachment.objects.count(), 2)
        own = TicketAttachment.objects.get(uploaded_by=self.mate)
        self.client.post("/tasks/", {"form_name": "ticket_attachment_delete", "file_id": own.file_id})
        self.assertEqual(TicketAttachment.objects.count(), 1)

        # The ticket's owner may delete what others attached.
        TicketAttachment.objects.create(
            task=self.ticket,
            uploaded_by=self.mate,
            kind="file",
            original_name="x.txt",
            content_type="",
            size=1,
        )
        self.client.force_login(self.owner)
        other = TicketAttachment.objects.get(uploaded_by=self.mate)
        self.client.post("/tasks/", {"form_name": "ticket_attachment_delete", "file_id": other.file_id})
        self.assertFalse(TicketAttachment.objects.filter(pk=other.pk).exists())

    def test_rejected_uploads_store_nothing(self):
        fake = SimpleUploadedFile("bild.png", b"kein Bild", content_type="image/png")
        response = self._upload(png("gut.png"), fake)
        self.assertEqual(TicketAttachment.objects.count(), 0)
        messages = [str(message) for message in response.wsgi_request._messages]
        self.assertTrue(messages and messages[0].startswith("bild.png: "), messages)

        self._upload(SimpleUploadedFile("tool.exe", b"MZ", content_type="application/octet-stream"))
        self._upload(text("binär.log", b"a\x00b"))
        self.assertEqual(TicketAttachment.objects.count(), 0)

    def test_uploads_count_against_the_storage_limit(self):
        SystemSettings.objects.update_or_create(pk=1, defaults={"user_storage_limit_mb": 1})
        self._upload(png())
        self.assertEqual(user_storage_used(self.owner), len(PNG_1X1_BYTES))
        big = SimpleUploadedFile("gross.txt", b"x" * (1024 * 1024), content_type="text/plain")
        self._upload(big)
        self.assertEqual(TicketAttachment.objects.count(), 1)

    def test_trash_keeps_files_until_the_item_is_gone(self):
        self._upload(png())
        attachment = TicketAttachment.objects.get()

        item = trash_task(self.owner, self.ticket.pk)
        self.assertFalse(TicketAttachment.objects.exists())
        self.assertTrue(self._file_exists(attachment))
        with self.captureOnCommitCallbacks(execute=True):
            restore_item(self.owner, item.pk)
        restored = TicketAttachment.objects.get()
        self.assertEqual(restored.file.name, attachment.file.name)
        self.assertTrue(self._file_exists(restored))

        trash_task(self.owner, self.ticket.pk)
        with self.captureOnCommitCallbacks(execute=True):
            empty_trash(self.owner)
        self.assertFalse(TrashedItem.objects.exists())
        self.assertFalse(self._file_exists(attachment))

    def test_export_and_account_deletion(self):
        self._upload(text("fehler.log"))
        attachment = TicketAttachment.objects.get()

        buffer = io.BytesIO()
        write_user_export(self.owner, buffer)
        archive = zipfile.ZipFile(buffer)
        tasks = json.loads(archive.read("aufgaben.json"))["tasks"]
        [exported] = tasks[0]["attachments"]
        self.assertEqual(exported["name"], "fehler.log")
        self.assertEqual(archive.read(exported["file"]), b"Traceback ...\n")

        with self.captureOnCommitCallbacks(execute=True):
            delete_account(self.owner)
        self.assertFalse(self._file_exists(attachment))

    def test_board_card_cover_preview_and_toggle(self):
        from app.models import Sprint

        sprint = Sprint.objects.create(owner=self.owner, name="Sprint Cover", state=Sprint.STATE_ACTIVE)
        self.ticket.sprint = sprint
        self.ticket.save(update_fields=["sprint"])

        # Non-image attachment alone does not render a cover preview.
        self._upload(text("notes.log"))
        res_no_img = self.client.get("/tickets/")
        self.assertEqual(res_no_img.status_code, 200)
        self.assertNotContains(res_no_img, "ticket-card-cover")

        # Uploading an image shows the first image as card cover on the board.
        self._upload(png("first.png"))
        img = TicketAttachment.objects.get(kind=TicketAttachment.KIND_IMAGE)
        cover_url = f"/browse/attachments/{img.file_id}/inline/"
        res = self.client.get("/tickets/")
        self.assertContains(res, "ticket-card-cover")
        self.assertContains(res, cover_url)
        self.assertContains(res, "Cover ausblenden")

        # Board toggle (?covers=0) hides covers while keeping the toggle link.
        res_hidden = self.client.get("/tickets/?covers=0")
        self.assertNotContains(res_hidden, "ticket-card-cover")
        self.assertContains(res_hidden, "Cover anzeigen")

        # Unauthorized user cannot access the cover attachment.
        self.client.force_login(self.stranger)
        self.assertEqual(self.client.get(cover_url).status_code, 404)
