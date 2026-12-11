import json
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from app.models import (
    Bookmark,
    CalendarEvent,
    CalendarReminder,
    ChatMessage,
    Conversation,
    ConversationMember,
    Countdown,
    ExpenseGroup,
    ExpenseGroupMember,
    MealPlanEntry,
    Note,
    Profile,
    Recipe,
    ShoppingItem,
    SystemSettings,
    Task,
    UserNotification,
    VacationPeriod,
    VacationYear,
)
from app.services.dashboard import (
    DASHBOARD_WIDGET_IDS,
    dashboard_presets,
    default_dashboard_layout,
    normalize_dashboard_layout,
    validate_dashboard_layout,
)
from app.services.expenses import add_expense
from app.services.user_preferences import get_user_zoneinfo, localtime_for_user


class DashboardCustomizationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="mira@example.com",
            email="mira@example.com",
            password="secret-12345",
        )
        self.profile = Profile.objects.create(user=self.user, display_name="Mira")

    def _login(self):
        self.client.login(username="mira@example.com", password="secret-12345")

    def _layout(self, *, order=None, hidden=None, widgets=None):
        layout = default_dashboard_layout()
        layout["order"] = order or list(DASHBOARD_WIDGET_IDS)
        layout["hidden"] = hidden or []
        for widget_id, settings in (widgets or {}).items():
            layout["widgets"][widget_id].update(settings)
        return layout

    def test_home_uses_default_layout_and_creates_missing_profile(self):
        self.profile.delete()
        self._login()

        response = self.client.get("/home/")

        self.assertEqual(response.status_code, 200)
        profile = Profile.objects.get(user=self.user)
        self.assertEqual(profile.dashboard_layout, default_dashboard_layout())
        self.assertEqual(
            [widget["id"] for widget in response.context["dashboard_widgets"]],
            list(DASHBOARD_WIDGET_IDS),
        )

    @override_settings(WEATHER_API_KEY="test-key")
    def test_home_defers_weather_provider_requests_until_after_render(self):
        self._login()

        with patch("app.services.weather_service.urlopen") as provider_request:
            response = self.client.get("/home/")

        self.assertEqual(response.status_code, 200)
        provider_request.assert_not_called()
        self.assertContains(response, 'data-dashboard-weather-url="/home/weather/"')
        self.assertContains(response, "Wetter wird geladen …")
        self.assertContains(response, "Vorhersage wird geladen …")

    def test_home_renders_saved_order(self):
        order = [
            "clock",
            "welcome",
            "quick_actions",
            "recent_tools",
            "upcoming_events",
            "weather",
            "tasks",
            "notifications",
            "stats",
            "habits",
            "bookmarks",
            "shopping",
            "meal_plan",
            "expenses",
            "birthdays",
            "countdown",
            "saved_searches",
            "activity",
        ]
        self.profile.dashboard_layout = self._layout(order=order)
        self.profile.save(update_fields=["dashboard_layout"])
        self._login()

        response = self.client.get("/home/")

        self.assertEqual(
            [widget["id"] for widget in response.context["dashboard_widgets"]],
            order,
        )

    def test_home_renders_widget_sizes_and_tones(self):
        self.profile.dashboard_layout = self._layout(
            widgets={"weather": {"size": "full", "tone": "blue"}, "clock": {"size": "medium"}}
        )
        self.profile.save(update_fields=["dashboard_layout"])
        self._login()

        response = self.client.get("/home/")

        widgets_by_id = {widget["id"]: widget for widget in response.context["dashboard_widgets"]}
        self.assertEqual(widgets_by_id["weather"]["size"], "full")
        self.assertEqual(widgets_by_id["weather"]["tone"], "blue")
        self.assertEqual(widgets_by_id["clock"]["size"], "medium")
        self.assertEqual(widgets_by_id["welcome"]["size"], "medium")
        self.assertContains(response, "dashboard-widget--full has-tone tone-blue")
        self.assertContains(response, "clock-panel dashboard-widget--medium")
        self.assertNotContains(response, 'class="sr-only"')

    def test_home_applies_widget_options(self):
        now = timezone.now()
        for index in range(5):
            Task.objects.create(user=self.user, title=f"Aufgabe {index}", due_at=now + timedelta(days=index))
        self.profile.dashboard_layout = self._layout(
            widgets={
                "tasks": {"limit": 3},
                "weather": {"show_tomorrow": False},
                "stats": {"period": "month"},
                "quick_actions": {"hidden_tiles": ["settings"]},
            }
        )
        self.profile.save(update_fields=["dashboard_layout"])
        self._login()

        response = self.client.get("/home/")

        html = response.content.decode()
        tasks_html = html.split('data-widget-id="tasks"', 1)[1].split("</section>", 1)[0]
        self.assertEqual(tasks_html.count("<li data-dashboard-item>"), 3)
        self.assertEqual(tasks_html.count("<li data-dashboard-item hidden>"), 2)
        self.assertIn('name="return_to" value="/home/"', tasks_html)
        self.assertContains(response, "data-dashboard-weather-tomorrow hidden")
        self.assertContains(response, 'data-stats-panel="week" hidden')
        self.assertContains(response, 'data-quick-tile="settings" hidden')
        self.assertContains(response, 'data-quick-tile="calendar">')

    def test_home_keeps_hidden_widgets_for_edit_mode_and_shows_empty_state(self):
        self.profile.dashboard_layout = self._layout(hidden=list(DASHBOARD_WIDGET_IDS))
        self.profile.save(update_fields=["dashboard_layout"])
        self._login()

        response = self.client.get("/home/")

        self.assertFalse(response.context["dashboard_visible_widgets"])
        self.assertContains(response, "Dein Dashboard ist leer")
        self.assertContains(response, 'data-widget-id="welcome"')
        self.assertContains(response, "hidden")

    def test_normalization_adds_missing_widgets_and_drops_obsolete_entries(self):
        broken_layout = {
            "version": 1,
            "order": ["clock", "unknown", "clock", "welcome"],
            "hidden": ["removed", "weather", "weather"],
        }

        normalized = normalize_dashboard_layout(broken_layout)

        self.assertEqual(normalized["version"], 4)
        self.assertEqual(normalized["order"][:2], ["clock", "welcome"])
        self.assertEqual(set(normalized["order"]), set(DASHBOARD_WIDGET_IDS))
        self.assertEqual(normalized["hidden"], ["weather"])
        self.assertEqual(normalized["widgets"], default_dashboard_layout()["widgets"])

    def test_normalization_upgrades_v2_wide_widgets_to_full_width(self):
        v2_layout = {
            "version": 2,
            "order": list(DASHBOARD_WIDGET_IDS),
            "hidden": ["weather"],
            "wide": ["removed", "clock", "clock"],
        }

        normalized = normalize_dashboard_layout(v2_layout)

        self.assertNotIn("wide", normalized)
        self.assertEqual(normalized["widgets"]["clock"]["size"], "full")
        self.assertEqual(normalized["widgets"]["welcome"]["size"], "medium")
        self.assertEqual(normalized["hidden"], ["weather"])

    def test_normalization_keeps_v3_large_widgets_wide(self):
        v3_layout = default_dashboard_layout()
        v3_layout["version"] = 3
        v3_layout["widgets"]["welcome"]["size"] = "large"
        v3_layout["widgets"]["tasks"]["size"] = "medium"

        normalized = normalize_dashboard_layout(v3_layout)

        self.assertEqual(normalized["version"], 4)
        # v3 "large" meant two thirds of the width; v4's large is a 4x4 square.
        self.assertEqual(normalized["widgets"]["welcome"]["size"], "full")
        self.assertEqual(normalized["widgets"]["tasks"]["size"], "medium")
        self.assertEqual(normalize_dashboard_layout(normalized), normalized)

    def test_normalization_replaces_invalid_widget_settings_with_defaults(self):
        layout = self._layout()
        layout["widgets"]["tasks"] = {"size": "huge", "tone": "blue", "limit": 4, "bogus": 1}
        layout["widgets"]["weather"] = "full"
        layout["widgets"]["unknown"] = {"size": "full"}

        normalized = normalize_dashboard_layout(layout)

        self.assertEqual(
            normalized["widgets"]["tasks"], {"size": "small", "tone": "blue", "limit": 5, "open": "board"}
        )
        self.assertEqual(normalized["widgets"]["weather"], default_dashboard_layout()["widgets"]["weather"])
        self.assertNotIn("unknown", normalized["widgets"])

    def test_presets_are_complete_valid_layouts(self):
        presets = dashboard_presets()

        self.assertEqual([preset["id"] for preset in presets], ["overview", "focus", "compact"])
        for preset in presets:
            with self.subTest(preset=preset["id"]):
                self.assertEqual(validate_dashboard_layout(preset["layout"]), (True, ""))
                self.assertEqual(normalize_dashboard_layout(preset["layout"]), preset["layout"])

    def test_default_and_preset_layouts_fill_whole_rows(self):
        # Cells per footprint on the 8-wide grid; full-width strips are rows of their own.
        area = {"small": 4, "medium": 8, "large": 16}
        for preset in dashboard_presets():
            layout = preset["layout"]
            with self.subTest(preset=preset["id"]):
                sizes = [
                    layout["widgets"][widget_id]["size"]
                    for widget_id in layout["order"]
                    if widget_id not in layout["hidden"]
                ]
                self.assertEqual(sum(area.get(size, 0) for size in sizes) % 16, 0, sizes)

    def test_saved_hidden_layout_is_ignored_when_customization_is_disabled(self):
        SystemSettings.objects.create(dashboard_customization_enabled=False)
        self.profile.dashboard_layout = self._layout(hidden=list(DASHBOARD_WIDGET_IDS))
        self.profile.save(update_fields=["dashboard_layout"])
        self._login()

        response = self.client.get("/home/")

        self.assertNotContains(response, "Dashboard anpassen")
        self.assertContains(response, "Willkommen zurück")
        self.assertContains(response, "Nächste Termine")
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.dashboard_layout["hidden"], list(DASHBOARD_WIDGET_IDS))

    def test_dashboard_layout_api_requires_login(self):
        response = self.client.patch(
            "/home/dashboard-layout/",
            data=json.dumps(default_dashboard_layout()),
            content_type="application/json",
        )

        self.assertRedirects(response, "/login/?next=/home/dashboard-layout/")

    def test_dashboard_layout_api_requires_csrf(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.login(username="mira@example.com", password="secret-12345")

        response = csrf_client.patch(
            "/home/dashboard-layout/",
            data=json.dumps(default_dashboard_layout()),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 403)

        csrf_client.get("/home/")
        token = csrf_client.cookies["csrftoken"].value
        response = csrf_client.patch(
            "/home/dashboard-layout/",
            data=json.dumps(default_dashboard_layout()),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=token,
        )

        self.assertEqual(response.status_code, 200)

    def test_dashboard_layout_api_saves_valid_layout_for_current_user_only(self):
        other = User.objects.create_user(
            username="lukas@example.com", email="lukas@example.com", password="secret-12345"
        )
        other_profile = Profile.objects.create(user=other, display_name="Lukas")
        layout = self._layout(
            order=[
                "recent_tools",
                "quick_actions",
                "upcoming_events",
                "weather",
                "clock",
                "welcome",
                "tasks",
                "notifications",
                "stats",
                "habits",
                "bookmarks",
                "shopping",
                "meal_plan",
                "expenses",
                "birthdays",
                "countdown",
                "saved_searches",
                "activity",
            ],
            hidden=["clock", "weather"],
            widgets={
                "recent_tools": {"size": "full", "tone": "green"},
                "tasks": {"size": "large", "limit": 8},
                "quick_actions": {"hidden_tiles": ["home", "settings"]},
            },
        )
        self._login()

        response = self.client.patch(
            "/home/dashboard-layout/",
            data=json.dumps(layout),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "layout": layout})
        self.profile.refresh_from_db()
        other_profile.refresh_from_db()
        self.assertEqual(self.profile.dashboard_layout, layout)
        self.assertEqual(other_profile.dashboard_layout, default_dashboard_layout())

    def test_dashboard_layout_api_rejects_invalid_layouts_without_saving(self):
        original_layout = self.profile.dashboard_layout
        invalid_layouts = [
            {"version": 2, "order": list(DASHBOARD_WIDGET_IDS), "hidden": [], "wide": []},
            {**self._layout(), "version": 3},
            {**self._layout(), "order": ["welcome"]},
            self._layout(
                order=["welcome", "welcome", "clock", "weather", "upcoming_events", "quick_actions"]
            ),
            self._layout(order=["welcome", "clock", "weather", "upcoming_events", "quick_actions", "bogus"]),
            {**self._layout(), "hidden": "weather"},
            {**self._layout(), "widgets": []},
            {**self._layout(), "widgets": {"bogus": {"size": "small"}}},
            {**self._layout(), "widgets": {"clock": "small"}},
            self._layout(widgets={"clock": {"size": "huge"}}),
            self._layout(widgets={"clock": {"tone": "orange"}}),
            self._layout(widgets={"clock": {"limit": 5}}),
            self._layout(widgets={"tasks": {"limit": 4}}),
            self._layout(widgets={"tasks": {"limit": True}}),
            self._layout(widgets={"weather": {"show_tomorrow": "no"}}),
            self._layout(widgets={"stats": {"period": "year"}}),
            self._layout(widgets={"quick_actions": {"hidden_tiles": ["bogus"]}}),
            self._layout(widgets={"quick_actions": {"hidden_tiles": ["home", "home"]}}),
            ["welcome", "clock"],
        ]
        self._login()

        for layout in invalid_layouts:
            response = self.client.patch(
                "/home/dashboard-layout/",
                data=json.dumps(layout),
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 400)
            self.profile.refresh_from_db()
            self.assertEqual(self.profile.dashboard_layout, original_layout)

    def test_dashboard_layout_api_respects_feature_flag(self):
        SystemSettings.objects.create(dashboard_customization_enabled=False)
        layout = self._layout(hidden=["welcome"])
        self._login()

        response = self.client.patch(
            "/home/dashboard-layout/",
            data=json.dumps(layout),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 503)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.dashboard_layout, default_dashboard_layout())

    def test_disabled_weather_or_messages_are_not_restored_by_dashboard_layout(self):
        SystemSettings.objects.create(weather_enabled=False, messages_enabled=False)
        self.profile.dashboard_layout = self._layout(
            order=["weather", "quick_actions", "recent_tools", "welcome", "clock", "upcoming_events"]
        )
        self.profile.save(update_fields=["dashboard_layout"])
        self._login()

        response = self.client.get("/home/")

        self.assertNotContains(response, 'data-widget-id="weather"')
        self.assertNotContains(response, "Nachrichten")
        self.assertContains(response, "Schnellzugriff")


class DashboardNotificationWidgetTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="mira@example.com",
            email="mira@example.com",
            password="secret-12345",
        )
        Profile.objects.create(user=self.user, display_name="Mira")

    def _login(self):
        self.client.login(username="mira@example.com", password="secret-12345")

    def test_dashboard_shows_latest_unread_notifications_only(self):
        now = timezone.now()
        UserNotification.objects.create(
            recipient=self.user,
            kind=UserNotification.KIND_NOTE_SHARE,
            title="Notiz geteilt",
            source_key="note-share:9001",
        )
        UserNotification.objects.create(
            recipient=self.user,
            kind=UserNotification.KIND_NOTE_SHARE,
            title="Bereits gelesen",
            source_key="note-share:9002",
            read_at=now,
        )
        Task.objects.create(user=self.user, title="Heute fällig", due_at=now + timedelta(hours=1))
        Task.objects.create(user=self.user, title="Nächste Woche", due_at=now + timedelta(days=3))
        self._login()

        response = self.client.get("/home/")

        self.assertContains(response, "Notiz geteilt")
        self.assertNotContains(response, "Bereits gelesen")
        self.assertEqual(len(response.context["dashboard_notifications"]), 1)
        # Tasks live in their own widget instead of a second list inside the notifications widget.
        self.assertNotContains(response, "Heutige Aufgaben")
        notifications_html = response.content.decode().split('data-widget-id="notifications"', 1)[1]
        self.assertNotIn("Heute fällig", notifications_html.split("</section>", 1)[0])
        self.assertContains(response, "Heute fällig")

    def test_dashboard_does_not_materialize_due_notification_sources(self):
        now = timezone.now()
        Task.objects.create(user=self.user, title="Überfällige Aufgabe", due_at=now - timedelta(minutes=2))
        CalendarReminder.objects.create(
            user=self.user,
            title="Überfällige Erinnerung",
            due_at=now - timedelta(minutes=1),
        )
        self._login()

        response = self.client.get("/home/")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(UserNotification.objects.filter(recipient=self.user).exists())
        self.assertEqual(response.context["unread_notification_count"], 0)
        self.assertEqual(response.context["dashboard_notifications"], [])

    def test_dashboard_skips_hidden_notification_widget_queries(self):
        layout = default_dashboard_layout()
        layout["hidden"] = ["notifications"]
        self.user.profile.dashboard_layout = layout
        self.user.profile.save(update_fields=["dashboard_layout"])
        self._login()

        with patch("app.view_models.dashboard_latest_notifications") as latest_notifications:
            response = self.client.get("/home/")

        self.assertEqual(response.status_code, 200)
        latest_notifications.assert_not_called()
        self.assertEqual(response.context["dashboard_notifications"], [])

    def test_dashboard_hides_task_widget_when_tasks_disabled(self):
        SystemSettings.objects.create(tasks_enabled=False)
        self._login()

        response = self.client.get("/home/")

        self.assertContains(response, 'data-widget-id="notifications"')
        self.assertNotContains(response, 'data-widget-id="tasks"')
        self.assertFalse(response.context["dashboard_tasks_enabled"])


class DashboardStatsWidgetTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="mira@example.com",
            email="mira@example.com",
            password="secret-12345",
        )
        Profile.objects.create(user=self.user, display_name="Mira")

    def _login(self):
        self.client.login(username="mira@example.com", password="secret-12345")

    def test_dashboard_shows_stat_tiles_for_enabled_features(self):
        # Wednesday mid-month at local midday, so the local year/week/month match what the view computes.
        now = datetime(2026, 6, 17, 12, 0, tzinfo=get_user_zoneinfo(self.user))
        with patch("django.utils.timezone.now", return_value=now):
            Task.objects.create(user=self.user, title="Erledigt", is_done=True)
            Task.objects.create(user=self.user, title="Offen")
            Note.objects.create(owner=self.user, title="Diese Woche bearbeitet")
            CalendarEvent.objects.create(
                user=self.user,
                title="Bald",
                start_at=now + timedelta(days=2),
                end_at=now + timedelta(days=2, hours=1),
            )
            VacationYear.objects.create(user=self.user, year=now.year, allowance_days=Decimal("30"))
            self._login()

            response = self.client.get("/home/")

        self.assertContains(response, "Statistik")
        dashboard_stats = response.context["dashboard_stats"]
        week_by_label = {tile["label"]: tile["value"] for tile in dashboard_stats["week"]}
        self.assertEqual(week_by_label["Erledigt (Woche)"], "1")
        self.assertEqual(week_by_label["Offene Tickets"], "1")
        self.assertEqual(week_by_label["Notizen (Woche)"], "1")
        self.assertEqual(week_by_label["Termine (Woche)"], "1")
        self.assertEqual(week_by_label[f"Resturlaub {now.year}"], "30 Tage")

        month_by_label = {tile["label"]: tile["value"] for tile in dashboard_stats["month"]}
        self.assertEqual(month_by_label["Erledigt (Monat)"], "1")
        self.assertEqual(month_by_label["Offene Tickets"], "1")
        self.assertEqual(month_by_label["Notizen (Monat)"], "1")
        self.assertEqual(month_by_label["Termine (Monat)"], "1")
        self.assertEqual(month_by_label[f"Resturlaub {now.year}"], "30 Tage")

    def test_dashboard_omits_tiles_for_disabled_features_and_unconfigured_vacation_year(self):
        SystemSettings.objects.create(tasks_enabled=False, notes_enabled=False)
        self._login()

        response = self.client.get("/home/")

        for period, done_label, notes_label, events_label in (
            ("week", "Erledigt (Woche)", "Notizen (Woche)", "Termine (Woche)"),
            ("month", "Erledigt (Monat)", "Notizen (Monat)", "Termine (Monat)"),
        ):
            labels = {tile["label"] for tile in response.context["dashboard_stats"][period]}
            self.assertNotIn(done_label, labels)
            self.assertNotIn("Offene Tickets", labels)
            self.assertNotIn(notes_label, labels)
            self.assertIn(events_label, labels)
            self.assertFalse(any(label.startswith("Resturlaub") for label in labels))

    def test_dashboard_stat_tiles_distinguish_week_and_month_activity(self):
        # Wednesday mid-month at local midday: week starts Mon 15th, month on the 1st.
        now = datetime(2026, 6, 17, 12, 0, tzinfo=get_user_zoneinfo(self.user))
        earlier_this_month = datetime(2026, 6, 10, 12, 0, tzinfo=now.tzinfo)
        task = Task.objects.create(user=self.user, title="Letzte Woche erledigt", is_done=True)
        Task.objects.filter(pk=task.pk).update(updated_at=earlier_this_month)
        self._login()

        with patch("django.utils.timezone.now", return_value=now):
            response = self.client.get("/home/")

        dashboard_stats = response.context["dashboard_stats"]
        week_value = next(
            tile["value"] for tile in dashboard_stats["week"] if tile["label"] == "Erledigt (Woche)"
        )
        month_value = next(
            tile["value"] for tile in dashboard_stats["month"] if tile["label"] == "Erledigt (Monat)"
        )
        self.assertEqual(week_value, "0")
        self.assertEqual(month_value, "1")

    def test_dashboard_skips_hidden_stats_widget_queries(self):
        layout = default_dashboard_layout()
        layout["hidden"] = ["stats"]
        self.user.profile.dashboard_layout = layout
        self.user.profile.save(update_fields=["dashboard_layout"])
        self._login()

        with patch("app.view_models._dashboard_stats") as dashboard_stats:
            response = self.client.get("/home/")

        self.assertEqual(response.status_code, 200)
        dashboard_stats.assert_not_called()
        self.assertEqual(response.context["dashboard_stats"], {})


# Adding a bookmark reads the page; no network in tests.
@patch("app.services.bookmarks.fetch_page_preview", new=lambda user, url: {})
class DashboardBookmarkWidgetTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="mira", email="mira@example.com", password="secret-12345"
        )
        Profile.objects.create(user=self.user, display_name="Mira")
        self.client.force_login(self.user)

    def test_add_form_lives_in_a_dialog_opened_from_the_widget_head(self):
        response = self.client.get("/home/")

        self.assertContains(
            response, 'data-dialog-open="bookmark-dialog" aria-label="Lesezeichen hinzufügen"'
        )
        html = response.content.decode()
        dialog = html.split('<dialog class="widget-dialog" id="bookmark-dialog"', 1)[1].split("</dialog>", 1)[
            0
        ]
        self.assertIn('value="bookmark_add"', dialog)
        self.assertIn('name="title"', dialog)
        self.assertIn('name="url"', dialog)

    def test_bookmarks_are_added_listed_and_removed_per_user(self):
        response = self.client.post(
            "/home/bookmarks/", {"form_name": "bookmark_add", "title": "Bank", "url": "bank.example.com"}
        )
        self.assertRedirects(response, "/home/", fetch_redirect_response=False)
        bookmark = Bookmark.objects.get(owner=self.user)
        self.assertEqual(bookmark.url, "https://bank.example.com")

        other = User.objects.create_user(username="lukas", password="secret-12345")
        foreign = Bookmark.objects.create(owner=other, title="Fremd", url="https://fremd.example.com")

        response = self.client.get("/home/")
        self.assertContains(
            response, 'href="https://bank.example.com" target="_blank" rel="noopener noreferrer"'
        )
        self.assertContains(response, "bank.example.com")
        self.assertNotContains(response, "Fremd")

        self.client.post("/home/bookmarks/", {"form_name": "bookmark_delete", "bookmark_id": foreign.id})
        self.client.post("/home/bookmarks/", {"form_name": "bookmark_delete", "bookmark_id": bookmark.id})
        self.assertFalse(Bookmark.objects.filter(owner=self.user).exists())
        self.assertTrue(Bookmark.objects.filter(pk=foreign.pk).exists())

    def test_only_web_links_are_accepted(self):
        for url in ("javascript:alert(1)", "ftp://example.com/datei", "data:text/html,hi"):
            with self.subTest(url=url):
                self.client.post("/home/bookmarks/", {"form_name": "bookmark_add", "title": "X", "url": url})
        self.assertFalse(Bookmark.objects.exists())
        self.assertEqual(self.client.get("/home/bookmarks/").status_code, 405)


class DashboardShoppingWidgetTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="mira", email="mira@example.com", password="secret-12345"
        )
        Profile.objects.create(user=self.user, display_name="Mira")
        self.client.force_login(self.user)

    def test_open_items_are_listed_in_aisle_order_without_ticked_or_foreign_ones(self):
        ShoppingItem.objects.create(owner=self.user, name="Milch", quantity="2 Liter")
        ShoppingItem.objects.create(owner=self.user, name="Äpfel")
        ShoppingItem.objects.create(owner=self.user, name="Brot", is_done=True)
        other = User.objects.create_user(username="lukas", password="secret-12345")
        ShoppingItem.objects.create(owner=other, name="Lukas' Kaffee")

        response = self.client.get("/home/")

        items = response.context["dashboard_shopping"]["items"]
        self.assertEqual([item.name for item in items], ["Äpfel", "Milch"])
        self.assertContains(response, "2 offen")
        self.assertContains(response, "2 Liter")
        self.assertNotContains(response, "Lukas&#x27; Kaffee")
        self.assertContains(response, 'data-dialog-open="shopping-dialog" aria-label="Artikel hinzufügen"')

    def test_tick_and_add_from_the_dashboard_return_to_it(self):
        item = ShoppingItem.objects.create(owner=self.user, name="Milch")

        response = self.client.post(
            "/tools/shopping/",
            {"form_name": "shopping_toggle", "item_id": item.pk, "done": "1", "return_to": "/home/"},
        )
        self.assertRedirects(response, "/home/", fetch_redirect_response=False)
        item.refresh_from_db()
        self.assertTrue(item.is_done)

        response = self.client.post(
            "/tools/shopping/",
            {"form_name": "shopping_add", "name": "Butter", "quantity": "", "return_to": "/home/"},
        )
        self.assertRedirects(response, "/home/", fetch_redirect_response=False)
        self.assertTrue(ShoppingItem.objects.filter(owner=self.user, name="Butter").exists())

        # A foreign return_to falls back to the shopping list itself.
        response = self.client.post(
            "/tools/shopping/",
            {"form_name": "shopping_add", "name": "Eier", "return_to": "https://evil.example.com/"},
        )
        self.assertRedirects(response, "/tools/shopping/?add=1", fetch_redirect_response=False)

    def test_widget_and_its_query_are_skipped_when_hidden_or_tools_are_off(self):
        layout = default_dashboard_layout()
        layout["hidden"] = ["shopping"]
        profile = self.user.profile
        profile.dashboard_layout = layout
        profile.save()
        self.assertEqual(self.client.get("/home/").context["dashboard_shopping"], {})

        profile.dashboard_layout = default_dashboard_layout()
        profile.save()
        SystemSettings.objects.update_or_create(pk=1, defaults={"tools_enabled": False})
        response = self.client.get("/home/")
        self.assertEqual(response.context["dashboard_shopping"], {})
        self.assertNotContains(response, 'id="shopping-dialog"')


class DashboardMealAndExpenseWidgetTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="lea", email="lea@example.com", password="pw-12345!")
        Profile.objects.create(user=self.user, display_name="Lea")
        self.client.force_login(self.user)

    def test_widgets_show_todays_meal_and_the_balance_per_group(self):
        today = localtime_for_user(profile_or_user=self.user).date()
        recipe = Recipe.objects.create(owner=self.user, title="Linseneintopf", servings=2)
        MealPlanEntry.objects.create(owner=self.user, recipe=recipe, date=today, servings=4)
        tom = User.objects.create_user(username="tom", email="tom@example.com", password="pw-12345!")
        group = ExpenseGroup.objects.create(name="WG")
        ExpenseGroupMember.objects.create(group=group, user=self.user)
        ExpenseGroupMember.objects.create(group=group, user=tom)
        add_expense(
            group,
            tom,
            title="Miete",
            amount=Decimal("90.00"),
            paid_by=tom,
            participants=[self.user, tom],
            spent_on=today,
        )

        response = self.client.get("/home/")

        self.assertEqual(
            response.context["dashboard_meal_plan"]["today"],
            [{"title": "Linseneintopf", "url": f"/tools/recipes/{recipe.pk}/?servings=4", "servings": 4}],
        )
        self.assertContains(response, "Linseneintopf")
        self.assertEqual(response.context["dashboard_expenses"][0]["label"], "-45,00 €")
        self.assertContains(response, "du schuldest noch etwas")


class DashboardActivityWidgetTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="lea", email="lea@example.com", password="pw-12345!")
        Profile.objects.create(user=self.user, display_name="Lea")
        self.tom = User.objects.create_user(username="tom", email="tom@example.com", password="pw-12345!")
        Profile.objects.create(user=self.tom, display_name="Tom")
        self.client.force_login(self.user)

    def test_lists_latest_notes_tasks_and_chats_newest_first(self):
        Note.objects.create(owner=self.user, title="Protokoll", last_edited_by=self.user)
        Task.objects.create(user=self.user, title="Steuer", is_done=True)
        conversation = Conversation.objects.create()
        ConversationMember.objects.create(conversation=conversation, user=self.user)
        ConversationMember.objects.create(conversation=conversation, user=self.tom)
        ChatMessage.objects.create(conversation=conversation, sender=self.tom, body="Kommst du mit?")
        Note.objects.create(owner=self.tom, title="Fremde Notiz")

        response = self.client.get("/home/")

        items = response.context["dashboard_activity"]
        self.assertEqual(
            [(item["kind"], item["title"], item["detail"]) for item in items],
            [
                ("message", "Tom: Kommst du mit?", ""),
                ("task", "Steuer", "erledigt"),
                ("note", "Protokoll", "von dir"),
            ],
        )
        self.assertEqual(items[0]["url"], f"/messages/{conversation.pk}/")
        self.assertContains(response, "Letzte Aktivität")

    def test_hidden_widget_skips_its_queries(self):
        layout = default_dashboard_layout()
        layout["hidden"] = ["activity"]
        self.user.profile.dashboard_layout = layout
        self.user.profile.save()
        Note.objects.create(owner=self.user, title="Protokoll")
        self.assertEqual(self.client.get("/home/").context["dashboard_activity"], [])


class DashboardCountdownWidgetTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="tara", email="tara@example.com", password="secret-12345"
        )
        Profile.objects.create(user=self.user, display_name="Tara")
        self.client.force_login(self.user)
        self.today = localtime_for_user(timezone.now(), self.user).date()

    def test_countdowns_are_added_counted_and_removed_per_user(self):
        target = self.today + timedelta(days=12)
        response = self.client.post(
            "/home/countdowns/",
            {"form_name": "countdown_add", "title": "Konzert", "date": target.isoformat()},
        )
        self.assertRedirects(response, "/home/", fetch_redirect_response=False)
        countdown = Countdown.objects.get(owner=self.user)
        other = User.objects.create_user(username="ole", password="secret-12345")
        foreign = Countdown.objects.create(owner=other, title="Fremd", date=target)

        response = self.client.get("/home/")
        items = response.context["dashboard_countdowns"]
        self.assertEqual(
            [(item["title"], item["days"], item["label"]) for item in items], [("Konzert", 12, "in 12 Tagen")]
        )
        self.assertContains(response, 'data-dialog-open="countdown-dialog"')
        self.assertNotContains(response, "Fremd")

        self.client.post("/home/countdowns/", {"form_name": "countdown_delete", "countdown_id": foreign.id})
        self.client.post("/home/countdowns/", {"form_name": "countdown_delete", "countdown_id": countdown.id})
        self.assertFalse(Countdown.objects.filter(owner=self.user).exists())
        self.assertTrue(Countdown.objects.filter(pk=foreign.pk).exists())

    def test_past_dates_are_refused_and_passed_countdowns_disappear(self):
        yesterday = self.today - timedelta(days=1)
        self.client.post(
            "/home/countdowns/",
            {"form_name": "countdown_add", "title": "Gestern", "date": yesterday.isoformat()},
        )
        self.assertFalse(Countdown.objects.exists())
        Countdown.objects.create(owner=self.user, title="Vorbei", date=yesterday)
        Countdown.objects.create(owner=self.user, title="Heute", date=self.today)
        items = self.client.get("/home/").context["dashboard_countdowns"]
        self.assertEqual([(item["title"], item["label"]) for item in items], [("Heute", "heute")])

    def test_next_vacation_counts_down_and_running_one_shows_its_end(self):
        VacationPeriod.objects.create(
            user=self.user, start_date=self.today + timedelta(days=1), end_date=self.today + timedelta(days=5)
        )
        items = self.client.get("/home/").context["dashboard_countdowns"]
        self.assertEqual(
            [(item["title"], item["label"], item["running"]) for item in items],
            [("Tarifurlaub", "morgen", False)],
        )

        VacationPeriod.objects.create(
            user=self.user, start_date=self.today, end_date=self.today + timedelta(days=2)
        )
        item = self.client.get("/home/").context["dashboard_countdowns"][0]
        self.assertTrue(item["running"])
        self.assertTrue(item["label"].startswith("noch bis "))
