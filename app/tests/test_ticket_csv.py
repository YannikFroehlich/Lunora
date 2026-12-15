"""LUNORA-103: CSV export and import of tickets."""

import csv
import io

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from app.models import ProjectComponent, Release, Task, TaskLabel, TaskList, TicketEvent
from app.services import ticket_csv


class TicketCsvTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789", first_name="Ada")
        self.bob = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        self.project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        self.label = TaskLabel.objects.create(owner=self.user, name="Backend")
        self.epic = Task.objects.create(user=self.user, task_list=self.project, title="Großes", kind="epic")
        self.client.force_login(self.user)

    def rows(self, response):
        text = response.content.decode("utf-8")
        self.assertTrue(text.startswith("﻿"))
        return list(csv.reader(io.StringIO(text.removeprefix("﻿")), delimiter=";"))

    def upload(self, text, **extra):
        return self.client.post(
            reverse("tickets_import"),
            {
                "project": self.project.pk,
                "step": "preview",
                "file": SimpleUploadedFile("t.csv", text.encode("utf-8"), content_type="text/csv"),
                **extra,
            },
        )

    def test_export_follows_the_backlog_filters_and_defuses_formulas(self):
        ticket = Task.objects.create(
            user=self.user,
            task_list=self.project,
            title="=HYPERLINK(1)",
            priority="high",
            assignee=self.bob,
            epic=self.epic,
        )
        ticket.labels.add(self.label)
        Task.objects.create(user=self.user, task_list=self.project, title="Leise", priority="low")
        response = self.client.get(reverse("tickets_export_csv") + "?project=LUNORA&priority=high")
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn("tickets-LUNORA-", response["Content-Disposition"])
        rows = self.rows(response)
        self.assertEqual(rows[0], ticket_csv.EXPORT_COLUMNS)
        self.assertEqual(len(rows), 2)
        row = dict(zip(rows[0], rows[1], strict=True))
        self.assertEqual(row["Titel"], "'=HYPERLINK(1)")
        self.assertEqual(
            (row["Priorität"], row["Bearbeiter"], row["Epic"]), ("Hoch", "bob@example.com", self.epic.key)
        )
        self.assertEqual(row["Labels"], "Backend")

        # Someone else's project stays out.
        other = User.objects.create_user("eve", "eve@example.com", "pw-123456789")
        TaskList.objects.create(owner=other, name="Geheim", key="SECRET")
        Task.objects.create(user=other, task_list=TaskList.objects.get(key="SECRET"), title="Geheim")
        rows = self.rows(self.client.get(reverse("tickets_export_csv")))
        self.assertNotIn("Geheim", [row[1] for row in rows])

    def test_export_reimports_into_another_project(self):
        target = TaskList.objects.create(owner=self.user, name="Kopie", key="COPY")
        ProjectComponent.objects.create(project=target, name="API")
        ticket = Task.objects.create(
            user=self.user, task_list=self.project, title="Rund", priority="medium", assignee=self.bob
        )
        ticket.labels.add(self.label)
        text = self.client.get(reverse("tickets_export_csv") + "?project=LUNORA").content.decode("utf-8")
        text = text.replace(f";{self.epic.key};", ";;")  # The epic doesn't exist in COPY.
        response = self.client.post(
            reverse("tickets_import"),
            {
                "project": target.pk,
                "step": "preview",
                "file": SimpleUploadedFile("t.csv", text.encode("utf-8"), content_type="text/csv"),
            },
        )
        self.assertContains(response, "alle Zeilen in Ordnung")
        self.assertEqual(Task.objects.filter(task_list=target).count(), 0)
        mapping = {f"map_{column['index']}": column["field"] for column in response.context["columns"]}
        response = self.client.post(
            reverse("tickets_import"),
            {"project": target.pk, "step": "import", "csv_text": response.context["csv_text"], **mapping},
        )
        self.assertRedirects(
            response, reverse("tickets_backlog") + "?project=COPY", fetch_redirect_response=False
        )
        copied = {task.title: task for task in Task.objects.filter(task_list=target)}
        self.assertEqual(set(copied), {"Rund", "Großes"})
        self.assertEqual((copied["Rund"].priority, copied["Rund"].assignee), ("medium", self.bob))
        self.assertEqual(list(copied["Rund"].labels.all()), [self.label])
        self.assertEqual(copied["Großes"].kind, "epic")
        self.assertTrue(TicketEvent.objects.filter(task=copied["Rund"], field="created").exists())

    def test_import_reports_every_bad_row_and_creates_nothing(self):
        Release.objects.create(task_list=self.project, name="1.0")
        text = (
            "Summary,Status,Assignee,Labels,Epic,Komponente,Release,Fällig\n"
            f"Gut,In Arbeit,bob,Backend,{self.epic.key},,1.0,24.12.2026\n"
            "Schlecht,Irgendwas,niemand,Gibtsnicht,LUNORA-99,Fremd,9.9,morgen\n"
            ",Offen,,,,,,\n"
        )
        response = self.upload(text)
        self.assertContains(response, "2 Zeilen mit Fehlern")
        errors = [item["errors"] for item in response.context["preview"]]
        self.assertEqual(errors[0], [])
        joined = " ".join(errors[1])
        for expected in (
            "Unbekannter Status „Irgendwas“",
            "Unbekannter Bearbeiter „niemand“",
            "Unbekannte Labels: Gibtsnicht",
            "Ein offenes Epic „LUNORA-99“",
            "Die Komponente „Fremd“",
            "Das Release „9.9“",
            "Unbekanntes Datum „morgen“",
        ):
            self.assertIn(expected, joined)
        self.assertIn("Der Titel fehlt.", errors[2])
        # Forcing the import step changes nothing while rows are bad.
        mapping = {f"map_{column['index']}": column["field"] for column in response.context["columns"]}
        self.client.post(
            reverse("tickets_import"),
            {"project": self.project.pk, "step": "import", "csv_text": text, **mapping},
        )
        self.assertFalse(Task.objects.filter(title__in=["Gut", "Schlecht"]).exists())

        # Without the bad rows everything goes in, quick-add text in titles stays as it is.
        text = (
            "Summary;Status;Assignee;Labels;Epic;Release;Fällig\n"
            f"Gut !hoch;In Arbeit;bob;Backend;{self.epic.key};1.0;24.12.2026 14:30\n"
        )
        response = self.upload(text)
        mapping = {f"map_{column['index']}": column["field"] for column in response.context["columns"]}
        self.client.post(
            reverse("tickets_import"),
            {"project": self.project.pk, "step": "import", "csv_text": text, **mapping},
        )
        ticket = Task.objects.get(title="Gut !hoch")
        self.assertEqual(
            (ticket.stage, ticket.is_in_progress, ticket.assignee), ("in_progress", True, self.bob)
        )
        self.assertEqual((ticket.epic, ticket.release.name), (self.epic, "1.0"))
        self.assertEqual(ticket.due_at.hour, 13)  # 14:30 in Berlin.

    def test_mapping_limits_and_foreign_projects(self):
        response = self.upload("Irgendwas\nA\n")
        self.assertContains(response, "Eine Spalte muss als Titel importiert werden.")
        response = self.upload("Titel\n" + "x\n" * (ticket_csv.MAX_ROWS + 1))
        self.assertContains(response, "Höchstens 500 Zeilen")
        self.assertIsNone(response.context.get("columns"))
        other = TaskList.objects.create(owner=self.bob, name="Bobs", key="BOB")
        self.client.post(
            reverse("tickets_import"),
            {
                "project": other.pk,
                "step": "import",
                "csv_text": "Titel\nEingeschmuggelt\n",
                "map_0": "title",
            },
        )
        self.assertFalse(Task.objects.filter(title="Eingeschmuggelt").exists())

    def test_imports_are_throttled(self):
        for _ in range(ticket_csv.IMPORT_HITS_PER_HOUR):
            self.upload("Titel\nA\n")
        response = self.upload("Titel\nA\n")
        self.assertContains(response, "Zu viele Importe")
