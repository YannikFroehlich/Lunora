"""Contracts & subscriptions, and Lunora Wrapped."""

import io
import json
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, SimpleTestCase, TestCase
from django.utils import timezone

from app.models import (
    Contract,
    ContractFile,
    Habit,
    HabitCheck,
    Note,
    SystemSettings,
    Task,
    TaskTimeEntry,
    TrashedItem,
    UserNotification,
)
from app.services.accounts import delete_account
from app.services.contracts import add_months, contract_status, end_date, monthly_cost, next_deadline
from app.services.data_export import write_user_export
from app.services.notifications import materialize_due_contract_reminders
from app.services.storage_quota import user_storage_used
from app.services.trash import empty_trash, restore_item
from app.services.user_preferences import localtime_for_user
from app.services.wrapped import year_in_review
from app.tests.helpers import PNG_1X1_BYTES


def contract(**fields):
    defaults = {
        "name": "Handy",
        "amount": Decimal("20"),
        "interval": Contract.INTERVAL_MONTHLY,
        "start_date": date(2025, 1, 15),
        "term_months": 24,
        "renewal_months": 12,
        "notice_days": 90,
        "remind_days": 14,
    }
    return Contract(**{**defaults, **fields})


class ContractMathTests(SimpleTestCase):
    def test_deadline_moves_to_the_next_term_once_it_has_passed(self):
        item = contract()

        self.assertEqual(next_deadline(item, date(2026, 9, 1)).cancel_by, date(2026, 10, 17))
        later = next_deadline(item, date(2026, 11, 21))
        self.assertEqual((later.cancel_by, later.ends_on), (date(2027, 10, 17), date(2028, 1, 15)))

    def test_without_a_minimum_term_there_is_no_deadline(self):
        item = contract(term_months=None, notice_days=30)

        self.assertIsNone(next_deadline(item, date(2026, 11, 21)))
        self.assertEqual(
            contract_status(item, date(2026, 11, 21)), ("Jederzeit kündbar mit 30 Tagen Frist", "")
        )

    def test_a_cancelled_contract_ends_at_the_term_it_could_still_be_cancelled_for(self):
        self.assertEqual(end_date(contract(cancelled_on=date(2026, 9, 1))), date(2027, 1, 15))
        self.assertEqual(end_date(contract(cancelled_on=date(2026, 11, 1))), date(2028, 1, 15))
        self.assertEqual(
            end_date(contract(term_months=None, notice_days=30, cancelled_on=date(2026, 11, 1))),
            date(2026, 12, 1),
        )
        self.assertIsNone(end_date(contract()))

    def test_status_warns_inside_the_reminder_window(self):
        status, tone = contract_status(contract(), date(2026, 10, 10))

        self.assertEqual(tone, "warning")
        self.assertIn("Kündbar bis 17.10.2026 (noch 7 Tage)", status)
        self.assertIn("verlängert bis 15.01.2028", status)

    def test_monthly_cost_and_month_arithmetic(self):
        self.assertEqual(
            monthly_cost(contract(amount=Decimal("120"), interval=Contract.INTERVAL_YEARLY)), Decimal("10.00")
        )
        self.assertEqual(
            monthly_cost(contract(amount=Decimal("3"), interval=Contract.INTERVAL_WEEKLY)), Decimal("13.00")
        )
        self.assertEqual(add_months(date(2026, 1, 31), 1), date(2026, 2, 28))
        self.assertEqual(add_months(date(2026, 11, 30), 3), date(2027, 2, 28))


class ContractPageTests(TestCase):
    def setUp(self):
        self.lea = User.objects.create_user(
            username="lea@example.com", email="lea@example.com", password="pw"
        )
        self.tom = User.objects.create_user(
            username="tom@example.com", email="tom@example.com", password="pw"
        )
        self.client.force_login(self.lea)

    def save(self, **fields):
        data = {
            "form_name": "contract_save",
            "name": "Streaming",
            "provider": "",
            "category": "streaming",
            "amount": "12,99",
            "interval": "monthly",
            "start_date": "2026-01-01",
            "term_months": "",
            "renewal_months": "1",
            "notice_days": "30",
            "remind_days": "14",
            "notes": "",
            **fields,
        }
        return self.client.post("/tools/contracts/", data, follow=True)

    def test_add_edit_cancel_and_delete(self):
        response = self.save()
        item = Contract.objects.get(owner=self.lea)
        self.assertEqual(item.amount, Decimal("12.99"))
        self.assertContains(response, "Monatlich <strong>12,99 €</strong>", html=False)
        self.assertContains(response, "Streaming &amp; Medien")

        self.save(contract_id=item.pk, name="Musik", amount="120", interval="yearly")
        item.refresh_from_db()
        self.assertEqual((item.name, item.interval), ("Musik", "yearly"))
        self.assertContains(self.client.get("/tools/contracts/"), "= 10,00 € pro Monat")

        response = self.client.post(
            "/tools/contracts/", {"form_name": "contract_cancel", "contract_id": item.pk}, follow=True
        )
        item.refresh_from_db()
        self.assertIsNotNone(item.cancelled_on)
        self.assertContains(response, "Als gekündigt markiert")

        self.client.post("/tools/contracts/", {"form_name": "contract_delete", "contract_id": item.pk})
        self.assertFalse(Contract.objects.exists())

    def test_invalid_input_and_foreign_contracts(self):
        response = self.save(amount="viel")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Contract.objects.exists())

        foreign = contract(owner=self.tom)
        foreign.save()
        self.client.post("/tools/contracts/", {"form_name": "contract_delete", "contract_id": foreign.pk})
        self.save(contract_id=foreign.pk, name="Gekapert")
        foreign.refresh_from_db()
        self.assertEqual(foreign.name, "Handy")
        # A foreign id on save creates a new own contract instead of touching the other one.
        self.assertEqual(Contract.objects.filter(owner=self.lea).count(), 1)

    def test_reminder_comes_once_per_deadline(self):
        item = contract(owner=self.lea)
        item.save()
        Contract.objects.create(
            owner=self.lea, name="Weit weg", amount=1, start_date=date(2026, 1, 1), term_months=60
        )
        cancelled = contract(owner=self.lea, name="Gekündigt", cancelled_on=date(2026, 1, 1))
        cancelled.save()
        now = timezone.make_aware(datetime(2026, 10, 10, 12))

        self.assertEqual(materialize_due_contract_reminders(now=now), 1)
        self.assertEqual(materialize_due_contract_reminders(now=now), 0)

        row = UserNotification.objects.get(kind=UserNotification.KIND_CONTRACT_DEADLINE)
        self.assertEqual(row.source_key, f"contract:{item.pk}:2026-10-17")
        self.assertEqual(row.title, "Kündigungsfrist: Handy")
        self.assertIn("17.10.2026", row.body)


class ContractFileTests(TestCase):
    """LUNORA-207: PDFs and pictures on a contract, for its owner only."""

    def setUp(self):
        self.lea = User.objects.create_user("lea", "lea@example.com", "pw")
        self.tom = User.objects.create_user("tom", "tom@example.com", "pw")
        self.contract = contract(owner=self.lea)
        self.contract.save()
        self.client.force_login(self.lea)

    def pdf(self, name="Mietvertrag.pdf", body=b"%PDF-1.7 ...", content_type="application/pdf"):
        return SimpleUploadedFile(name, body, content_type=content_type)

    def post(self, form_name, **data):
        values = {"form_name": form_name, "contract_id": self.contract.pk, **data}
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post("/tools/contracts/", values, follow=True)

    def stored(self, file):
        return file.file.storage.exists(file.file.name)

    def test_add_open_and_delete(self):
        png = SimpleUploadedFile("Seite 2.PNG", PNG_1X1_BYTES, content_type="image/png")
        page = self.post("contract_file_add", files=[self.pdf(), png])
        document, picture = self.contract.files.all()
        self.assertEqual(user_storage_used(self.lea), document.size + picture.size)

        url = f"/tools/contracts/files/{document.file_id}/"
        self.assertContains(page, f'href="{url}"')
        self.assertContains(page, "Mietvertrag.pdf")
        response = self.client.get(url)
        self.assertEqual(b"".join(response.streaming_content), b"%PDF-1.7 ...")
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertEqual(response["Content-Disposition"], 'inline; filename="Mietvertrag.pdf"')
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        response = self.client.get(f"/tools/contracts/files/{picture.file_id}/")
        self.assertEqual(response["Content-Type"], "image/png")
        response.close()

        self.post("contract_file_delete", file_id=document.pk)
        self.assertEqual(list(self.contract.files.all()), [picture])
        self.assertEqual((self.stored(document), self.stored(picture)), (False, True))

    def test_others_neither_open_nor_change_them(self):
        self.post("contract_file_add", files=[self.pdf()])
        file = self.contract.files.get()
        own = contract(owner=self.tom)
        own.save()

        self.client.force_login(self.tom)
        self.assertEqual(self.client.get(f"/tools/contracts/files/{file.file_id}/").status_code, 404)
        self.assertNotContains(self.client.get("/tools/contracts/"), "Mietvertrag.pdf")
        self.post("contract_file_add", files=[self.pdf("Fremd.pdf")])
        self.post("contract_file_delete", file_id=file.pk)
        self.post("contract_file_delete", file_id=file.pk, contract_id=own.pk)
        self.assertEqual(list(ContractFile.objects.all()), [file])

        self.client.logout()
        self.assertEqual(self.client.get(f"/tools/contracts/files/{file.file_id}/").status_code, 302)

    def test_wrong_files_are_refused_as_a_whole(self):
        for name, body, content_type, error in (
            ("Vertrag.pdf", b"<html>", "application/pdf", "Vertrag.pdf: Die PDF-Datei ist ungültig."),
            ("Vertrag.pdf", b"%PDF-1.7", "text/html", "passen nicht zusammen"),
            ("Vertrag.html", b"%PDF-1.7", "application/pdf", "Erlaubt sind PDF, JPG, PNG und WebP."),
            ("Foto.svg", b"<svg/>", "image/svg+xml", "Erlaubt sind PDF, JPG, PNG und WebP."),
            ("Foto.png", b"%PDF-1.7", "image/png", "Foto.png: "),
        ):
            with self.subTest(name=name, content_type=content_type):
                upload = self.pdf(name, body, content_type)
                self.assertContains(self.post("contract_file_add", files=[self.pdf(), upload]), error)
        self.assertContains(self.post("contract_file_add"), "Bitte wähle eine Datei aus.")
        eleven = [self.pdf() for _ in range(11)]
        self.assertContains(self.post("contract_file_add", files=eleven), "höchstens 10 Dateien")
        SystemSettings.objects.update_or_create(pk=1, defaults={"user_storage_limit_mb": 1})
        big = self.pdf(body=b"%PDF-" + b"x" * 1024 * 1024)
        self.assertContains(self.post("contract_file_add", files=[big]), "Dein Speicher reicht dafür nicht")
        self.assertFalse(ContractFile.objects.exists())

    def test_trash_export_and_account_deletion_take_the_files_along(self):
        self.post("contract_file_add", files=[self.pdf("Kündigung.pdf")])
        file = self.contract.files.get()

        buffer = io.BytesIO()
        write_user_export(self.lea, buffer)
        archive = zipfile.ZipFile(buffer)
        entry = json.loads(archive.read("vertraege.json"))[0]["files"][0]
        self.assertEqual((entry["name"], archive.read(entry["file"])), ("Kündigung.pdf", b"%PDF-1.7 ..."))

        self.post("contract_delete")
        self.assertFalse(ContractFile.objects.exists())
        self.assertTrue(self.stored(file))
        with self.captureOnCommitCallbacks(execute=True):
            restore_item(self.lea, TrashedItem.objects.get().pk)
        self.assertEqual(self.contract.files.get(), file)
        self.assertTrue(self.stored(file))

        self.post("contract_delete")
        with self.captureOnCommitCallbacks(execute=True):
            empty_trash(self.lea)
        self.assertFalse(self.stored(file))

        files = []
        for name in ("Im Papierkorb", "Da"):
            self.contract = contract(owner=self.lea, name=name)
            self.contract.save()
            self.post("contract_file_add", files=[self.pdf()])
            files.append(self.contract.files.get())
            if name == "Im Papierkorb":
                self.post("contract_delete")
        with self.captureOnCommitCallbacks(execute=True):
            delete_account(self.lea)
        self.assertEqual([self.stored(file) for file in files], [False, False])


class WrappedTests(TestCase):
    def setUp(self):
        self.lea = User.objects.create_user(
            username="lea@example.com", email="lea@example.com", password="pw"
        )
        self.tom = User.objects.create_user(
            username="tom@example.com", email="tom@example.com", password="pw"
        )
        self.client.force_login(self.lea)
        self.year = localtime_for_user(timezone.now(), self.lea).year

    def test_counts_only_the_users_own_year(self):
        now = timezone.now()
        Task.objects.create(user=self.lea, title="A", is_done=True, completed_at=now)
        Task.objects.create(user=self.lea, title="B", is_done=False)
        Task.objects.create(user=self.tom, title="C", is_done=True, completed_at=now)
        # Done in an earlier year and only edited this year.
        Task.objects.create(user=self.lea, title="D", is_done=True, completed_at=now - timedelta(days=800))
        task = Task.objects.create(user=self.lea, title="Bericht")
        TaskTimeEntry.objects.create(
            task=task, user=self.lea, started_at=now, ended_at=now + timedelta(hours=2)
        )
        Note.objects.create(owner=self.lea, title="N", plain_text="eins zwei drei")
        habit = Habit.objects.create(owner=self.lea, title="Laufen")
        today = localtime_for_user(now, self.lea).date()
        for offset in range(3):
            day = today - timedelta(days=offset)
            if day.year == self.year:
                HabitCheck.objects.create(habit=habit, date=day)

        slides = {slide["key"]: slide for slide in year_in_review(self.lea, self.year)}

        self.assertEqual(slides["tasks"]["value"], "1")
        self.assertEqual(slides["time"]["value"], "2,0 h")
        self.assertIn("Bericht", slides["time"]["lines"][0])
        self.assertEqual(slides["notes"]["lines"], ["3 Wörter"])
        self.assertIn("Laufen", slides["habits"]["lines"][0])
        self.assertEqual(year_in_review(self.lea, self.year - 5), [])

    def test_page_renders_slides_and_falls_back_to_the_current_year(self):
        Note.objects.create(owner=self.lea, title="N", plain_text="Hallo")

        response = self.client.get("/wrapped/?year=1999")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["year"], self.year)
        self.assertContains(response, f"Dein Jahr {self.year}")
        self.assertContains(response, "Notizen geschrieben")

        empty = Client()
        empty.force_login(self.tom)
        self.assertContains(empty.get("/wrapped/"), "noch nicht genug zu erzählen")
