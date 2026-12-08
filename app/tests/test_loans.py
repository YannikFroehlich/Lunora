"""Lent & borrowed: the page, return reminders and search."""

from datetime import date, datetime, timedelta

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from app.models import Contact, Loan, Profile, UserNotification
from app.services.notifications import materialize_due_loan_reminders


def make_user(name):
    user = User.objects.create_user(
        username=f"{name}@example.com", email=f"{name}@example.com", password="pw"
    )
    Profile.objects.create(user=user, timezone_name="Europe/Berlin")
    return user


class LoanPageTests(TestCase):
    def setUp(self):
        self.lea = make_user("lea")
        self.tom = make_user("tom")
        self.client.force_login(self.lea)

    def save(self, **fields):
        data = {
            "form_name": "loan_save",
            "direction": "lent",
            "item": "Bohrmaschine",
            "person": "Anna",
            "lent_on": "2026-11-01",
            "due_on": "",
            "notes": "",
            **fields,
        }
        return self.client.post("/tools/loans/", data, follow=True)

    def test_add_return_reopen_edit_and_delete(self):
        Contact.objects.create(owner=self.lea, name="Anna Müller")
        response = self.save(due_on="2026-11-02")
        loan = Loan.objects.get(owner=self.lea)
        self.assertEqual(
            (loan.direction, loan.lent_on, loan.due_on), ("lent", date(2026, 11, 1), date(2026, 11, 2))
        )
        self.assertContains(response, "Gespeichert.")
        self.assertContains(response, "Tagen überfällig")
        self.assertContains(response, '<option value="Anna Müller">', html=False)

        self.client.post("/tools/loans/", {"form_name": "loan_return", "loan_id": loan.pk})
        loan.refresh_from_db()
        self.assertEqual(loan.returned_on, timezone.localdate())
        self.assertContains(self.client.get("/tools/loans/"), "Zurückgegeben (1)")

        self.client.post("/tools/loans/", {"form_name": "loan_reopen", "loan_id": loan.pk})
        loan.refresh_from_db()
        self.assertIsNone(loan.returned_on)

        self.save(loan_id=loan.pk, direction="borrowed", item="Leiter")
        loan.refresh_from_db()
        self.assertEqual((loan.direction, loan.item, loan.due_on), ("borrowed", "Leiter", None))

        self.client.post("/tools/loans/", {"form_name": "loan_delete", "loan_id": loan.pk})
        self.assertFalse(Loan.objects.exists())

    def test_due_before_lent_and_foreign_loans(self):
        response = self.save(due_on="2026-10-01")
        self.assertContains(response, "Die Rückgabe kann nicht vor dem Ausleihen liegen.")
        self.assertFalse(Loan.objects.exists())

        foreign = Loan.objects.create(owner=self.tom, item="Zelt", person="Lea", lent_on=date(2026, 1, 1))
        self.client.post("/tools/loans/", {"form_name": "loan_delete", "loan_id": foreign.pk})
        self.client.post("/tools/loans/", {"form_name": "loan_return", "loan_id": foreign.pk})
        foreign.refresh_from_db()
        self.assertIsNone(foreign.returned_on)
        self.assertNotContains(self.client.get("/tools/loans/"), "Zelt")

    def test_search_on_page_and_global(self):
        Loan.objects.create(owner=self.lea, item="Bohrmaschine", person="Anna", lent_on=date(2026, 1, 1))
        Loan.objects.create(
            owner=self.lea, direction="borrowed", item="Leiter", person="Tom", lent_on=date(2026, 1, 1)
        )
        response = self.client.get("/tools/loans/?q=Tom")
        self.assertContains(response, "Leiter")
        self.assertNotContains(response, 'contract-name">Bohrmaschine')

        response = self.client.get("/search/?q=Anna")
        self.assertEqual([row["title"] for row in response.context["loan_results"]], ["Bohrmaschine"])

    def test_contacts_and_loans_link_each_other_by_name(self):
        anna = Contact.objects.create(owner=self.lea, name="Anna Müller")
        foreign = Contact.objects.create(owner=self.tom, name="Bernd")
        drill = Loan.objects.create(
            owner=self.lea,
            item="Bohrmaschine",
            person="  anna   MÜLLER ",
            lent_on=date(2026, 1, 1),
            due_on=date(2026, 1, 2),
        )
        Loan.objects.create(
            owner=self.lea,
            direction="borrowed",
            item="Leiter",
            person="Anna Müller",
            lent_on=date(2026, 1, 1),
            returned_on=date(2026, 2, 1),
        )
        Loan.objects.create(owner=self.lea, item="Zelt", person="Bernd", lent_on=date(2026, 1, 1))
        Loan.objects.create(owner=self.tom, item="Kamera", person="Anna Müller", lent_on=date(2026, 1, 1))

        response = self.client.get("/tools/contacts/")
        [item] = response.context["items"]
        self.assertEqual([row["loan"] for row in item["loans"]], [drill])
        self.assertContains(response, f'href="/tools/loans/#loan-{drill.pk}"')
        self.assertContains(response, "Tagen überfällig")
        self.assertContains(response, f'href="/tools/loans/?contact={anna.pk}"')

        response = self.client.get("/tools/loans/")
        self.assertEqual([row["contact_id"] for row in response.context["lent"]], [anna.pk, None])
        self.assertContains(response, f'href="/tools/contacts/#contact-{anna.pk}"')

        response = self.client.get(f"/tools/loans/?contact={anna.pk}")
        self.assertEqual(response.context["new_values"]["person"], "Anna Müller")
        response = self.client.get(f"/tools/loans/?contact={foreign.pk}")
        self.assertNotIn("person", response.context["new_values"])


class LoanReminderTests(TestCase):
    def test_reminder_comes_on_the_due_day_and_again_after_postponing(self):
        lea = make_user("lea")
        loan = Loan.objects.create(
            owner=lea, item="Bohrmaschine", person="Anna", lent_on=date(2026, 3, 1), due_on=date(2026, 3, 15)
        )
        Loan.objects.create(
            owner=lea,
            item="Zurück",
            person="Anna",
            lent_on=date(2026, 3, 1),
            due_on=date(2026, 3, 10),
            returned_on=date(2026, 3, 9),
        )
        day_before = timezone.make_aware(datetime(2026, 3, 14, 12))
        due_day = timezone.make_aware(datetime(2026, 3, 15, 8))

        self.assertEqual(materialize_due_loan_reminders(now=day_before), 0)
        self.assertEqual(materialize_due_loan_reminders(now=due_day), 1)
        self.assertEqual(materialize_due_loan_reminders(now=due_day + timedelta(days=1)), 0)
        row = UserNotification.objects.get(kind=UserNotification.KIND_LOAN_DUE)
        self.assertEqual(row.title, "Zurückholen: Bohrmaschine")
        self.assertEqual(row.body, "Anna sollte es bis 15.03.2026 zurückgeben.")
        self.assertEqual(row.url, f"/tools/loans/#loan-{loan.pk}")

        loan.due_on = date(2026, 3, 20)
        loan.direction = Loan.DIRECTION_BORROWED
        loan.save()
        self.assertEqual(materialize_due_loan_reminders(now=timezone.make_aware(datetime(2026, 3, 20, 8))), 1)
        self.assertEqual(
            UserNotification.objects.latest("id").body, "Du wolltest es bis 20.03.2026 an Anna zurückgeben."
        )
