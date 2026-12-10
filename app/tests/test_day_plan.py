import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase

from app.models import DayPlanException, Profile, SchoolHoliday, VacationPeriod, VacationYear
from app.services.day_plan import day_kinds, unusual_days
from app.services.safe_fetch import FetchError
from app.services.school_holidays import refresh_due_school_holidays, refresh_subdivision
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


OPENHOLIDAYS_NW = json.dumps(
    [
        {
            "startDate": "2099-03-09",
            "endDate": "2099-03-15",
            "name": [
                {"language": "EN", "text": "Easter holidays"},
                {"language": "DE", "text": "Osterferien"},
            ],
        },
        {
            "startDate": "2099-07-01",
            "endDate": "2099-08-10",
            "name": [{"language": "DE", "text": "Sommerferien"}],
        },
    ]
).encode()


class SchoolHolidayTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            username="azubi@example.com", email="azubi@example.com", password="secret-12345"
        )
        self.profile = Profile.objects.create(
            user=self.user, display_name="Azubi", week_plan="wwwssff", school_subdivision="NW"
        )
        self.client.login(username="azubi@example.com", password="secret-12345")
        self.now = datetime(2099, 1, 15, 12, 0, tzinfo=UTC)

    def test_refresh_stores_the_state_holidays_with_german_names(self):
        with patch("app.services.safe_fetch.fetch", return_value=OPENHOLIDAYS_NW) as fetch:
            self.assertEqual(refresh_subdivision("NW", now=self.now), 2)

        url = fetch.call_args.args[0]
        self.assertIn("subdivisionCode=DE-NW", url)
        self.assertIn("validFrom=2099-01-01", url)
        self.assertIn("validTo=2100-12-31", url)
        self.assertEqual(
            list(SchoolHoliday.objects.values_list("name", "start_date")),
            [("Osterferien", date(2099, 3, 9)), ("Sommerferien", date(2099, 7, 1))],
        )

    def test_unreadable_answer_keeps_the_old_rows(self):
        with patch("app.services.safe_fetch.fetch", return_value=OPENHOLIDAYS_NW):
            refresh_subdivision("NW", now=self.now)
        with (
            patch("app.services.safe_fetch.fetch", return_value=b'{"oops": 1}'),
            self.assertRaises(FetchError),
        ):
            refresh_subdivision("NW", now=self.now)
        self.assertEqual(SchoolHoliday.objects.count(), 2)

    def test_state_holidays_turn_school_into_work_but_own_exceptions_win(self):
        with patch("app.services.safe_fetch.fetch", return_value=OPENHOLIDAYS_NW):
            refresh_subdivision("NW", now=self.now)
        DayPlanException.objects.create(
            user=self.user, start_date=date(2099, 3, 13), end_date=date(2099, 3, 13), kind="s"
        )

        kinds = day_kinds(self.user, date(2099, 3, 9), date(2099, 3, 15))

        self.assertEqual("".join(kinds[date(2099, 3, day)] for day in range(9, 16)), "wwwwsff")
        self.profile.school_subdivision = ""
        self.profile.save()
        self.user.refresh_from_db()
        kinds = day_kinds(self.user, date(2099, 3, 9), date(2099, 3, 15))
        self.assertEqual("".join(kinds[date(2099, 3, day)] for day in range(9, 16)), "wwwssff")

    def test_automation_refreshes_weekly_and_retries_a_failure_only_later(self):
        with patch("app.services.safe_fetch.fetch", return_value=OPENHOLIDAYS_NW) as fetch:
            self.assertEqual(refresh_due_school_holidays(now=self.now), {"refreshed": 1, "failed": 0})
            self.assertEqual(
                refresh_due_school_holidays(now=self.now + timedelta(days=1)), {"refreshed": 0, "failed": 0}
            )
        self.assertEqual(fetch.call_count, 1)

        cache.clear()
        later = self.now + timedelta(days=8)
        with patch("app.services.safe_fetch.fetch", side_effect=FetchError("weg")) as fetch:
            self.assertEqual(refresh_due_school_holidays(now=later), {"refreshed": 0, "failed": 1})
            self.assertEqual(refresh_due_school_holidays(now=later), {"refreshed": 0, "failed": 0})
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(SchoolHoliday.objects.count(), 2)

    def test_settings_load_the_holidays_when_a_state_is_picked(self):
        days = {f"day_{index}": kind for index, kind in enumerate("wwwssff")}
        with patch(
            "app.services.safe_fetch.fetch", side_effect=FetchError("Der Ferien-Server ist nicht erreichbar.")
        ):
            response = self.client.post(
                "/settings/", {"form_name": "week_plan", **days, "school_subdivision": "BY"}, follow=True
            )
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.school_subdivision, "BY")
        self.assertContains(response, "Die Schulferien konnten nicht geladen werden")

        cache.clear()
        with patch("app.services.safe_fetch.fetch", return_value=OPENHOLIDAYS_NW):
            response = self.client.post(
                "/settings/", {"form_name": "week_plan", **days, "school_subdivision": "NW"}, follow=True
            )
        self.assertContains(response, "Quelle: OpenHolidays API")
