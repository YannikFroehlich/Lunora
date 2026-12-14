from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase
from django.utils import timezone

from app.models import (
    CalendarEvent,
    CalendarEventAttendee,
    Habit,
    HabitCheck,
    Profile,
    Task,
    TaskList,
)
from app.services.notifications import send_weekly_summaries
from app.services.week_overview import parse_week, week_overview, week_title

BERLIN = ZoneInfo("Europe/Berlin")


class WeekOverviewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("mira", "mira@example.com", "pw-123456789")
        Profile.objects.create(
            user=self.user, timezone_name="Europe/Berlin", weekly_summary=True, notify_email=True
        )
        self.other = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        # Wednesday, 12 August 2026, 10:00 in Berlin; the week runs 10–16 August.
        self.now = datetime(2026, 8, 12, 10, 0, tzinfo=BERLIN)
        self.monday = date(2026, 8, 10)
        self.project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")

    def at(self, day, hour=9, minute=0):
        return datetime(2026, 8, day, hour, minute, tzinfo=BERLIN)

    def test_parse_week_takes_iso_weeks_or_dates_and_stays_near_today(self):
        today = date(2026, 8, 12)
        self.assertEqual(parse_week("2026-W33", today), self.monday)
        self.assertEqual(parse_week("2026-08-16", today), self.monday)
        self.assertEqual(parse_week("2026-W34", today), date(2026, 8, 17))
        self.assertEqual(parse_week("", today), self.monday)
        self.assertEqual(parse_week("Quatsch", today), self.monday)
        self.assertEqual(parse_week("2030-W01", today), self.monday)
        self.assertEqual(week_title(self.monday), "10.–16. August 2026")
        self.assertEqual(week_title(date(2026, 12, 28)), "28. Dezember 2026 – 3. Januar 2027")

    def test_days_hold_events_tasks_and_tickets_of_the_week(self):
        CalendarEvent.objects.create(
            user=self.user, title="Team Sync", start_at=self.at(11), end_at=self.at(11, 10)
        )
        CalendarEvent.objects.create(
            user=self.user, title="Messe", start_at=self.at(13, 15), end_at=self.at(15, 12)
        )
        CalendarEvent.objects.create(
            user=self.user, title="Letzte Woche", start_at=self.at(5), end_at=self.at(5, 10)
        )
        invited = CalendarEvent.objects.create(
            user=self.other, title="Bobs Party", start_at=self.at(14, 19), end_at=self.at(14, 22)
        )
        CalendarEventAttendee.objects.create(event=invited, user=self.user)
        declined = CalendarEvent.objects.create(
            user=self.other, title="Abgesagt", start_at=self.at(14, 8), end_at=self.at(14, 9)
        )
        CalendarEventAttendee.objects.create(
            event=declined, user=self.user, status=CalendarEventAttendee.STATUS_DECLINED
        )
        Task.objects.create(user=self.user, title="Steuer", due_at=self.at(12, 18))
        ticket = Task.objects.create(
            user=self.user, title="Bug fixen", task_list=self.project, due_at=self.at(16)
        )
        Task.objects.create(user=self.user, title="Alt", due_at=self.at(3))
        Task.objects.create(user=self.user, title="Nächste Woche", due_at=self.at(18))
        Task.objects.create(user=self.other, title="Bobs Aufgabe", due_at=self.at(12))
        Task.objects.create(user=self.other, title="Für Mira", assignee=self.user, due_at=self.at(13))
        Task.objects.create(user=self.user, title="Delegiert", assignee=self.other, due_at=self.at(13))

        week = week_overview(self.user, self.monday, now=self.now)
        days = {day["date"].day: day for day in week["days"]}

        self.assertEqual([event["title"] for event in days[11]["events"]], ["Team Sync"])
        self.assertEqual(days[11]["events"][0]["time"], "09:00–10:00")
        self.assertEqual([event["time"] for event in days[13]["events"]], ["ab 15:00"])
        self.assertEqual([event["time"] for event in days[14]["events"]], ["Ganztägig", "19:00–22:00"])
        self.assertEqual([event["title"] for event in days[15]["events"]], ["Messe"])
        self.assertEqual(week["event_count"], 3)
        self.assertEqual([item["title"] for item in days[12]["tasks"]], ["Steuer"])
        self.assertEqual(days[12]["tasks"][0]["time"], "18:00")
        self.assertEqual([item["title"] for item in days[13]["tasks"]], ["Für Mira"])
        self.assertEqual([item["key"] for item in days[16]["tickets"]], [ticket.key])
        self.assertEqual((week["task_count"], week["ticket_count"]), (2, 1))
        self.assertEqual([item["title"] for item in week["overdue"]], ["Alt"])
        self.assertTrue(days[12]["is_today"])
        self.assertTrue(days[11]["is_past"])

        later = week_overview(self.user, date(2026, 8, 17), now=self.now)
        self.assertEqual(later["overdue"], [])
        self.assertEqual(later["relative"], "Nächste Woche")

    def test_habits_show_their_weekly_progress(self):
        daily = Habit.objects.create(owner=self.user, title="Lesen")
        weekly = Habit.objects.create(owner=self.user, title="Sport", cadence=Habit.CADENCE_WEEKLY)
        for day in (date(2026, 8, 9), self.monday, date(2026, 8, 11)):
            HabitCheck.objects.create(habit=daily, date=day)
        HabitCheck.objects.create(habit=weekly, date=date(2026, 8, 12))

        habits = {row["title"]: row for row in week_overview(self.user, self.monday, now=self.now)["habits"]}

        self.assertEqual((habits["Lesen"]["done"], habits["Lesen"]["target"]), (2, 7))
        self.assertEqual(habits["Lesen"]["label"], "2 von 7 Tagen")
        self.assertEqual([day["checked"] for day in habits["Lesen"]["days"]][:3], [True, True, False])
        self.assertTrue(habits["Sport"]["complete"])
        self.assertEqual(habits["Sport"]["label"], "erledigt")

    def test_the_page_pages_through_weeks(self):
        self.client.force_login(self.user)
        CalendarEvent.objects.create(
            user=self.user,
            title="Zahnarzt",
            start_at=timezone.now(),
            end_at=timezone.now() + timedelta(hours=1),
        )
        response = self.client.get("/week/")
        self.assertContains(response, "<h1>Diese Woche</h1>", html=True)
        self.assertContains(response, "Zahnarzt")
        self.assertContains(response, f'href="?week={response.context["week"]["next"]}"')
        self.assertNotContains(response, ">Diese Woche</a>")

        response = self.client.get(f"/week/?week={response.context['week']['next']}")
        self.assertContains(response, "<h1>Nächste Woche</h1>", html=True)
        self.assertContains(response, ">Diese Woche</a>")
        self.assertContains(self.client.get("/home/"), 'id="command-week"')

    def test_the_weekly_summary_uses_the_same_week(self):
        monday = datetime(2026, 8, 10, 9, 0, tzinfo=BERLIN)
        CalendarEvent.objects.create(
            user=self.user, title="Team Sync", start_at=self.at(11), end_at=self.at(11, 10)
        )
        Task.objects.create(user=self.user, title="Bug fixen", task_list=self.project, due_at=self.at(14, 17))
        Task.objects.create(user=self.user, title="Alt", due_at=self.at(3))
        Habit.objects.create(owner=self.user, title="Lesen")

        send_weekly_summaries(now=monday)

        body = mail.outbox[0].body
        self.assertIn("Diese Woche (10.–16. August 2026):", body)
        self.assertIn("- Dienstag, 11.08.2026\n  09:00–10:00 – Team Sync", body)
        self.assertIn("  Fällig: LUNORA-1 Bug fixen (17:00)", body)
        self.assertIn("Überfällig:\n- Alt (fällig 03.08.2026)", body)
        self.assertIn("Gewohnheiten:\n- Lesen (täglich)", body)
