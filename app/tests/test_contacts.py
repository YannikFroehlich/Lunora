"""Contacts & birthdays: birthday math, vCard import/export, the page, reminders, calendar and search."""

from datetime import date, datetime

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from app.models import Contact, Profile, UserNotification
from app.services.contacts import (
    birthday_in,
    clean_birthday,
    export_vcard_file,
    next_birthday,
    parse_vcards,
)
from app.services.notifications import materialize_due_birthday_reminders


class BirthdayMathTests(SimpleTestCase):
    def test_leap_day_birthday_falls_on_28_february_in_other_years(self):
        contact = Contact(birth_day=29, birth_month=2)
        self.assertEqual(birthday_in(contact, 2027), date(2027, 2, 28))
        self.assertEqual(birthday_in(contact, 2028), date(2028, 2, 29))

    def test_next_birthday_is_today_or_next_year(self):
        contact = Contact(birth_day=10, birth_month=3)
        self.assertEqual(next_birthday(contact, date(2026, 3, 10)), date(2026, 3, 10))
        self.assertEqual(next_birthday(contact, date(2026, 3, 11)), date(2027, 3, 10))
        self.assertIsNone(next_birthday(Contact(), date(2026, 3, 11)))

    def test_clean_birthday(self):
        clean_birthday(None, None, None)
        clean_birthday(29, 2, None)
        clean_birthday(29, 2, 1992)
        for day, month, year in [
            (29, 2, 1991),
            (31, 4, None),
            (5, None, None),
            (None, None, 1990),
            (1, 1, 2999),
        ]:
            with self.assertRaises(ValidationError):
                clean_birthday(day, month, year)


class VcardTests(SimpleTestCase):
    def test_parses_folded_escaped_cards_with_every_birthday_form(self):
        text = (
            "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Anna Müller\r\nitem1.EMAIL;TYPE=INTERNET:anna@example.com\r\n"
            "TEL;TYPE=CELL:+49 170 1234\r\nADR;TYPE=HOME:;;Hauptstr. 1;Berlin;;10115;Deutschland\r\n"
            "BDAY:1990-03-15\r\nNOTE:Mag Tee\\, keinen Kaffee\\nund Kuchen\r\nEND:VCARD\r\n"
            "BEGIN:VCARD\nN:Schmidt;Tom;;;\nBDAY:--0704\nNOTE:sehr lange Zeile die\n  umbricht\nEND:VCARD\n"
            "BEGIN:VCARD\nFN:Lea\nBDAY:20010102T000000Z\nEND:VCARD\n"
        )
        anna, tom, lea = parse_vcards(text)
        self.assertEqual(anna["name"], "Anna Müller")
        self.assertEqual(anna["email"], "anna@example.com")
        self.assertEqual(anna["phone"], "+49 170 1234")
        self.assertEqual(anna["address"], "Hauptstr. 1\n10115 Berlin\nDeutschland")
        self.assertEqual(anna["birthday"], (15, 3, 1990))
        self.assertEqual(anna["notes"], "Mag Tee, keinen Kaffee\nund Kuchen")
        self.assertEqual(tom["n"], "Tom Schmidt")
        self.assertEqual(tom["birthday"], (4, 7, None))
        self.assertEqual(tom["notes"], "sehr lange Zeile die umbricht")
        self.assertEqual(lea["birthday"], (2, 1, 2001))

    def test_export_reads_back(self):
        contact = Contact(
            pk=7,
            name="Anna Müller",
            email="anna@example.com",
            phone="0170",
            notes="Tee, Kuchen",
            birth_day=15,
            birth_month=3,
        )
        text = export_vcard_file([contact])
        self.assertIn("N:Müller;Anna;;;\r\n", text)
        self.assertIn("BDAY:--0315\r\n", text)
        (card,) = parse_vcards(text)
        self.assertEqual(
            (card["name"], card["notes"], card["birthday"]), ("Anna Müller", "Tee, Kuchen", (15, 3, None))
        )


class ContactPageTests(TestCase):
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
            "form_name": "contact_save",
            "name": "Anna",
            "email": "",
            "phone": "",
            "address": "",
            "birth_day": "15",
            "birth_month": "3",
            "birth_year": "",
            "remind_days": "0",
            "notes": "",
            **fields,
        }
        return self.client.post("/tools/contacts/", data, follow=True)

    def test_add_edit_and_delete(self):
        response = self.save(email="anna@example.com")
        contact = Contact.objects.get(owner=self.lea)
        self.assertEqual((contact.birth_day, contact.birth_month, contact.birth_year), (15, 3, None))
        self.assertContains(response, "Kontakt gespeichert.")
        self.assertContains(response, 'href="mailto:anna@example.com"')

        self.save(contact_id=contact.pk, name="Anna M.", birth_year="1990", remind_days="")
        contact.refresh_from_db()
        self.assertEqual((contact.name, contact.birth_year, contact.remind_days), ("Anna M.", 1990, None))
        self.assertContains(self.client.get("/tools/contacts/"), "ohne Erinnerung")

        self.client.post("/tools/contacts/", {"form_name": "contact_delete", "contact_id": contact.pk})
        self.assertFalse(Contact.objects.exists())

    def test_invalid_birthday_and_foreign_contacts(self):
        response = self.save(birth_day="31", birth_month="2")
        self.assertContains(response, "Diesen Tag gibt es nicht.")
        self.assertFalse(Contact.objects.exists())

        foreign = Contact.objects.create(owner=self.tom, name="Tom")
        self.client.post("/tools/contacts/", {"form_name": "contact_delete", "contact_id": foreign.pk})
        self.save(contact_id=foreign.pk, name="Gekapert")
        foreign.refresh_from_db()
        self.assertEqual(foreign.name, "Tom")
        self.assertEqual(Contact.objects.filter(owner=self.lea).count(), 1)

    def test_search_upcoming_and_tool_flag(self):
        today = timezone.localdate()
        Contact.objects.create(
            owner=self.lea, name="Anna", birth_day=today.day, birth_month=today.month, birth_year=2000
        )
        Contact.objects.create(owner=self.lea, name="Bernd", phone="0170 555")
        Contact.objects.create(owner=self.tom, name="Fremd")
        response = self.client.get("/tools/contacts/")
        self.assertContains(response, "Nächster Geburtstag: <strong>Anna</strong> heute", html=False)
        self.assertNotContains(response, "Fremd")
        response = self.client.get("/tools/contacts/?q=555")
        self.assertContains(response, "Bernd")
        self.assertEqual([item["contact"].name for item in response.context["items"]], ["Bernd"])

    def test_import_and_export(self):
        Contact.objects.create(owner=self.lea, name="Anna")
        vcf = (
            "BEGIN:VCARD\nFN:anna\nEND:VCARD\n"
            "BEGIN:VCARD\nFN:Ben\nEMAIL:kein-mail\nBDAY:1990-02-30\nEND:VCARD\n"
            "BEGIN:VCARD\nFN:Cara\nBDAY:--1224\nEND:VCARD\n"
            "BEGIN:VCARD\nEMAIL:x@example.com\nEND:VCARD\n"
        )
        response = self.client.post(
            "/tools/contacts/",
            {
                "form_name": "contact_import",
                "vcard_file": SimpleUploadedFile("k.vcf", vcf.encode(), "text/vcard"),
            },
            follow=True,
        )
        self.assertContains(response, "2 Kontakt(e) importiert. 2 übersprungen")
        ben = Contact.objects.get(name="Ben")
        self.assertEqual((ben.email, ben.birth_day), ("", None))
        self.assertEqual(Contact.objects.get(name="Cara").birth_month, 12)

        response = self.client.post(
            "/tools/contacts/",
            {"form_name": "contact_import", "vcard_file": SimpleUploadedFile("k.vcf", b"nix", "text/vcard")},
            follow=True,
        )
        self.assertContains(response, "enthält keine Kontakte")

        response = self.client.get("/tools/contacts/export/")
        self.assertEqual(response["Content-Type"], "text/vcard; charset=utf-8")
        self.assertEqual(response.content.decode().count("BEGIN:VCARD"), 3)


class BirthdayReminderTests(TestCase):
    def setUp(self):
        self.lea = User.objects.create_user(
            username="lea@example.com", email="lea@example.com", password="pw"
        )
        Profile.objects.create(user=self.lea, timezone_name="Europe/Berlin", calendar_feed_token="lea-token")

    def test_reminder_comes_once_per_year_inside_the_window(self):
        anna = Contact.objects.create(
            owner=self.lea, name="Anna", birth_day=15, birth_month=3, birth_year=1990, remind_days=3
        )
        Contact.objects.create(owner=self.lea, name="Ohne", birth_day=15, birth_month=3, remind_days=None)
        Contact.objects.create(owner=self.lea, name="Später", birth_day=20, birth_month=3, remind_days=0)
        too_early = timezone.make_aware(datetime(2026, 3, 11, 12))
        now = timezone.make_aware(datetime(2026, 3, 12, 12))

        self.assertEqual(materialize_due_birthday_reminders(now=too_early), 0)
        self.assertEqual(materialize_due_birthday_reminders(now=now), 1)
        self.assertEqual(materialize_due_birthday_reminders(now=now), 0)
        row = UserNotification.objects.get(kind=UserNotification.KIND_BIRTHDAY)
        self.assertEqual(row.source_key, f"birthday:{anna.pk}:2026")
        self.assertEqual(row.title, "Geburtstag: Anna")
        self.assertEqual(row.body, "Am 15.03.2026 (in 3 Tagen) wird Anna 36.")

    def test_on_the_day_without_a_year(self):
        Contact.objects.create(owner=self.lea, name="Tom", birth_day=29, birth_month=2)
        now = timezone.make_aware(datetime(2027, 2, 28, 9))
        self.assertEqual(materialize_due_birthday_reminders(now=now), 1)
        self.assertEqual(UserNotification.objects.get().body, "Heute hat Tom Geburtstag.")

    def test_calendar_marker_feed_and_search(self):
        today = timezone.localdate()
        anna = Contact.objects.create(
            owner=self.lea, name="Anna", phone="0170", birth_day=today.day, birth_month=today.month
        )
        self.client.force_login(self.lea)
        response = self.client.get(f"/calendar/?view=month&year={today.year}&month={today.month}")
        self.assertContains(response, f'href="/tools/contacts/#contact-{anna.pk}"')
        self.assertContains(response, "🎂 Anna")

        feed = self.client.get("/calendar/feed/lea-token.ics").content.decode()
        self.assertIn(f"UID:lunora-birthday-{anna.pk}\r\n", feed)
        self.assertIn("RRULE:FREQ=YEARLY\r\n", feed)
        self.assertIn("SUMMARY:Geburtstag: Anna\r\n", feed)

        response = self.client.get("/search/?q=0170")
        self.assertEqual([row["title"] for row in response.context["contact_results"]], ["Anna"])


class BirthdayWidgetTests(TestCase):
    def setUp(self):
        self.lea = User.objects.create_user(
            username="lea@example.com", email="lea@example.com", password="pw"
        )
        Profile.objects.create(user=self.lea, timezone_name="Europe/Berlin")
        self.client.force_login(self.lea)

    def test_lists_the_next_birthdays_soonest_first(self):
        today = timezone.localdate()
        Contact.objects.create(owner=self.lea, name="Später", birth_day=1, birth_month=today.month % 12 + 1)
        Contact.objects.create(
            owner=self.lea, name="Heute", birth_day=today.day, birth_month=today.month, birth_year=2000
        )
        Contact.objects.create(owner=self.lea, name="Ohne Datum")
        other = User.objects.create_user(username="tom@example.com", email="tom@example.com", password="pw")
        Contact.objects.create(owner=other, name="Fremd", birth_day=today.day, birth_month=today.month)

        response = self.client.get("/home/")
        rows = response.context["dashboard_birthdays"]
        self.assertEqual([row["name"] for row in rows], ["Heute", "Später"])
        self.assertEqual((rows[0]["days_label"], rows[0]["age"]), ("heute", today.year - 2000))
        self.assertContains(response, "Nächste Geburtstage")

    def test_empty_state(self):
        self.assertContains(self.client.get("/home/"), "Noch keine Geburtstage eingetragen.")
