from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase

from app.models import DayPlanException, Profile, VacationPeriod, VacationYear
from app.services.day_plan import day_kinds, unusual_days
from app.services.vacation_planner import annual_summary, calculate_period


class DayPlanTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="azubi@example.com", email="azubi@example.com", password="secret-12345"
        )
        # Monday to Wednesday at work, Thursday and Friday at vocational school.
        self.profile = Profile.objects.create(user=self.user, display_name="Azubi", week_plan="wwwssff")
        self.other = User.objects.create_user(
            username="other@example.com", email="other@example.com", password="secret-12345"
        )
        Profile.objects.create(user=self.other, display_name="Other")
        self.client.login(username="azubi@example.com", password="secret-12345")

    def test_week_plan_applies_and_the_newest_exception_wins(self):
        DayPlanException.objects.create(
            user=self.user, start_date=date(2099, 3, 2), end_date=date(2099, 3, 6), kind="s"
        )
        DayPlanException.objects.create(
            user=self.user, start_date=date(2099, 3, 6), end_date=date(2099, 3, 7), kind="w"
        )

        kinds = day_kinds(self.user, date(2099, 3, 2), date(2099, 3, 15))

        self.assertEqual("".join(kinds[date(2099, 3, day)] for day in range(2, 9)), "sssswwf")
        self.assertEqual("".join(kinds[date(2099, 3, day)] for day in range(9, 16)), "wwwssff")
        self.assertEqual(
            unusual_days(self.user, date(2099, 3, 9), date(2099, 3, 15)),
            {date(2099, 3, 12): "s", date(2099, 3, 13): "s"},
        )

    def test_school_holidays_turn_school_days_into_work_days_only(self):
        DayPlanException.objects.create(
            user=self.user, start_date=date(2099, 3, 9), end_date=date(2099, 3, 22), kind="h"
        )
        # Block teaching entered later still wins inside the holidays.
        DayPlanException.objects.create(
            user=self.user, start_date=date(2099, 3, 19), end_date=date(2099, 3, 19), kind="s"
        )

        kinds = day_kinds(self.user, date(2099, 3, 9), date(2099, 3, 22))

        self.assertEqual("".join(kinds[date(2099, 3, day)] for day in range(9, 16)), "wwwwwff")
        self.assertEqual("".join(kinds[date(2099, 3, day)] for day in range(16, 23)), "wwwswff")
        self.assertEqual(
            unusual_days(self.user, date(2099, 3, 9), date(2099, 3, 22)),
            {date(2099, 3, 12): "h", date(2099, 3, 13): "h", date(2099, 3, 19): "s", date(2099, 3, 20): "h"},
        )

    def test_vacation_in_school_holidays_costs_the_former_school_days_too(self):
        VacationYear.objects.create(user=self.user, year=2099, allowance_days=Decimal("30.0"))
        DayPlanException.objects.create(
            user=self.user, start_date=date(2099, 3, 9), end_date=date(2099, 3, 15), kind="h"
        )

        calculation = calculate_period(self.user, date(2099, 3, 9), date(2099, 3, 15))

        self.assertEqual(calculation["required_days"], Decimal("5.0"))

    def test_week_plan_has_no_holiday_choice(self):
        days = {f"day_{index}": kind for index, kind in enumerate("hwwwwff")}

        self.client.post("/settings/", {"form_name": "week_plan", **days})

        self.profile.refresh_from_db()
        self.assertEqual(self.profile.week_plan, "wwwssff")

    def test_vacation_is_charged_on_work_days_only(self):
        VacationYear.objects.create(user=self.user, year=2099, allowance_days=Decimal("30.0"))
        VacationPeriod.objects.create(user=self.user, start_date=date(2099, 3, 9), end_date=date(2099, 3, 15))

        calculation = calculate_period(self.user, date(2099, 3, 9), date(2099, 3, 15))

        self.assertEqual(calculation["required_days"], Decimal("3.0"))
        self.assertEqual(calculation["weekend_days"], 4)
        self.assertEqual(annual_summary(self.user, 2099)["planned_days"], Decimal("3.0"))

        DayPlanException.objects.create(
            user=self.user, start_date=date(2099, 3, 12), end_date=date(2099, 3, 12), kind="w"
        )
        self.assertEqual(
            calculate_period(self.user, date(2099, 3, 9), date(2099, 3, 15))["required_days"], Decimal("4.0")
        )

    def test_settings_save_the_week_plan_and_reject_unknown_kinds(self):
        days = {f"day_{index}": kind for index, kind in enumerate("wwwwsff")}

        response = self.client.post("/settings/", {"form_name": "week_plan", **days})

        self.assertEqual(response.status_code, 302)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.week_plan, "wwwwsff")

        self.client.post("/settings/", {"form_name": "week_plan", **days, "day_0": "x"})
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.week_plan, "wwwwsff")

    def test_settings_add_and_delete_only_own_exceptions(self):
        response = self.client.post(
            "/settings/",
            {
                "form_name": "day_plan_exception_add",
                "kind": "s",
                "start_date": "2099-05-04",
                "end_date": "2099-05-08",
                "note": " Blockunterricht ",
            },
        )

        self.assertEqual(response.status_code, 302)
        exception = DayPlanException.objects.get(user=self.user)
        self.assertEqual((exception.kind, exception.note), ("s", "Blockunterricht"))
        self.assertContains(self.client.get("/settings/"), "Blockunterricht")

        backwards = self.client.post(
            "/settings/",
            {
                "form_name": "day_plan_exception_add",
                "kind": "w",
                "start_date": "2099-05-08",
                "end_date": "2099-05-04",
            },
        )
        self.assertEqual(backwards.status_code, 200)
        self.assertEqual(DayPlanException.objects.count(), 1)

        foreign = DayPlanException.objects.create(
            user=self.other, start_date=date(2099, 5, 4), end_date=date(2099, 5, 4), kind="f"
        )
        self.client.post("/settings/", {"form_name": "day_plan_exception_delete", "exception_id": foreign.pk})
        self.assertTrue(DayPlanException.objects.filter(pk=foreign.pk).exists())
        self.client.post(
            "/settings/", {"form_name": "day_plan_exception_delete", "exception_id": exception.pk}
        )
        self.assertFalse(DayPlanException.objects.filter(pk=exception.pk).exists())

    def test_calendar_marks_school_days_but_the_agenda_skips_days_with_nothing_else(self):
        month = self.client.get("/calendar/?view=month&year=2099&month=3")

        days = {day["date_input"]: day for week in month.context["calendar_rows"] for day in week}
        self.assertEqual([marker["label"] for marker in days["2099-03-12"]["markers"]], ["Schule"])
        self.assertEqual(days["2099-03-11"]["markers"], [])

        agenda = self.client.get("/calendar/?view=agenda&date=2099-03-10").context["calendar_agenda"]
        self.assertEqual(agenda["days"], [])
