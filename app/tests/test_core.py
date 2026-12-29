import hashlib
import io
import json
import mimetypes
import os
import re
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.core.files.storage import default_storage
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import resolve, reverse

from app.context_processors import analytics
from app.models import Note, Profile, SystemSettings, WishList
from app.services.area_nav import AREA_BARS
from app.services.note_files import private_note_storage
from app.services.system_settings import feature_flags
from app.templatetags.static_versioning import DIGEST_SALT, versioned_static
from app.view_models import (
    _dashboard_greeting,
    _dashboard_moment_icon,
    _dashboard_moment_label,
    _dashboard_tool_shortcuts,
)
from lunora.settings import BASE_DIR, database_config


class DashboardGreetingTests(SimpleTestCase):
    def test_dashboard_greeting_follows_local_hour(self):
        examples = {
            4: "Gute Nacht",
            5: "Guten Morgen",
            11: "Guten Tag",
            17: "Guten Abend",
            22: "Gute Nacht",
        }

        for hour, expected in examples.items():
            with self.subTest(hour=hour):
                now = datetime(2026, 8, 26, hour, 0, tzinfo=ZoneInfo("Europe/Berlin"))
                self.assertEqual(_dashboard_greeting(now), expected)

    def test_dashboard_moment_label_follows_local_hour(self):
        examples = {
            4: "Nachtruhe",
            5: "Ruhiger Start",
            11: "Fokussierter Tag",
            17: "Ruhiger Abend",
            22: "Nachtruhe",
        }

        for hour, expected in examples.items():
            with self.subTest(hour=hour):
                now = datetime(2026, 8, 26, hour, 0, tzinfo=ZoneInfo("Europe/Berlin"))
                self.assertEqual(_dashboard_moment_label(now), expected)

    def test_dashboard_moment_icon_follows_local_hour(self):
        examples = {
            4: "fa-regular fa-moon",
            5: "fa-regular fa-sun",
            17: "fa-solid fa-cloud-sun",
            22: "fa-regular fa-moon",
        }

        for hour, expected in examples.items():
            with self.subTest(hour=hour):
                now = datetime(2026, 8, 26, hour, 0, tzinfo=ZoneInfo("Europe/Berlin"))
                self.assertEqual(_dashboard_moment_icon(now), expected)

    def test_dashboard_shortcuts_use_correct_german_spelling(self):
        shortcuts = _dashboard_tool_shortcuts(
            [],
            0,
            {"today": {"city": "Bünde"}},
            0,
            {"weather": True, "messages": True, "notes": True, "vacation_planner": True},
        )

        subtitles = {item["title"]: item["subtitle"] for item in shortcuts}
        self.assertEqual(subtitles["Kalender"], "Kalender öffnen")
        self.assertEqual(subtitles["Nachrichten"], "Inbox öffnen")
        self.assertEqual(subtitles["Einstellungen"], "Profil & Präferenzen")


class StaticVersioningTests(SimpleTestCase):
    def test_javascript_assets_use_module_compatible_content_type(self):
        self.assertEqual(mimetypes.guess_type("notes.js")[0], "application/javascript")

    def test_versioned_static_uses_file_content_hash(self):
        static_path = BASE_DIR / "app" / "static" / "dist" / "css" / "base.min.css"
        expected_version = hashlib.sha256(DIGEST_SALT + static_path.read_bytes()).hexdigest()[:12]

        with TemporaryDirectory() as empty_root, override_settings(STATIC_ROOT=empty_root):
            self.assertEqual(
                versioned_static("css/base.css"),
                f"/static/dist/css/base.min.css?v={expected_version}",
            )

    def test_versioned_static_hashes_the_collected_file_nginx_serves(self):
        # During a deploy the source is already new while STATIC_ROOT still holds the old
        # file: the URL must follow the served file, or a CDN caches old content under it.
        with TemporaryDirectory() as root, override_settings(STATIC_ROOT=root, DEBUG=False):
            collected = Path(root) / "dist" / "css" / "base.min.css"
            collected.parent.mkdir(parents=True)
            collected.write_bytes(b"/* collected */")
            expected_version = hashlib.sha256(DIGEST_SALT + b"/* collected */").hexdigest()[:12]

            self.assertEqual(
                versioned_static("css/base.css"),
                f"/static/dist/css/base.min.css?v={expected_version}",
            )

    def test_nginx_immutably_caches_only_versioned_static_assets(self):
        nginx_config = (BASE_DIR / "deploy" / "nginx-lunora.conf").read_text(encoding="utf-8")

        self.assertIn("map $uri $lunora_static_path_cache_control", nginx_config)
        self.assertIn(
            "~^/static/js/bundles/chunks/[a-z0-9-]+-[A-Za-z0-9_-]{8,}\\.js$",
            nginx_config,
        )
        self.assertIn("map $arg_v $lunora_static_cache_control", nginx_config)
        self.assertIn('default "public, max-age=31536000, immutable";', nginx_config)
        self.assertIn('default "public, max-age=3600";', nginx_config)
        self.assertIn('""      $lunora_static_path_cache_control;', nginx_config)
        self.assertIn(
            "add_header Cache-Control $lunora_static_cache_control always;",
            nginx_config,
        )
        self.assertIn('add_header Cache-Control "public, max-age=3600" always;', nginx_config)

    def test_nginx_serves_root_favicon_without_reaching_django(self):
        nginx_config = (BASE_DIR / "deploy" / "nginx-lunora.conf").read_text(encoding="utf-8")

        self.assertIn("location = /favicon.ico {", nginx_config)
        self.assertIn("alias /srv/lunora/app/staticfiles/img/favicon.ico;", nginx_config)
        self.assertTrue((BASE_DIR / "app" / "static" / "img" / "favicon.ico").is_file())

    def test_css_subresources_are_explicitly_versioned(self):
        yfserver_css = (BASE_DIR / "app" / "static" / "yfserver" / "yfserver.css").read_text(encoding="utf-8")
        fontawesome_css = (
            BASE_DIR / "app" / "static" / "vendor" / "fontawesome" / "css" / "all.min.css"
        ).read_text(encoding="utf-8")

        self.assertRegex(yfserver_css, r"logo\.svg\?v=[0-9a-f]{10}")
        self.assertIn("fonts/geist-latin.woff2", yfserver_css)
        self.assertIn("fa-solid-900.woff2?v=fontawesome-7.2.0", fontawesome_css)
        self.assertIn("fa-regular-400.woff2?v=fontawesome-7.2.0", fontawesome_css)
        self.assertIn("fa-brands-400.woff2?v=fontawesome-7.2.0", fontawesome_css)

    def test_vendored_katex_stylesheet_matches_installed_katex(self):
        # KaTeX 0.18+ prefixes its CSS classes, so a stylesheet from another version than the
        # bundled JS breaks every formula. Re-vendor with `npm run vendor:katex` after a bump.
        katex_version = json.loads((BASE_DIR / "package.json").read_text(encoding="utf-8"))["dependencies"][
            "katex"
        ]
        vendor_dir = BASE_DIR / "app" / "static" / "vendor" / "katex"
        katex_css = (vendor_dir / "katex.min.css").read_text(encoding="utf-8")
        notes_template = (BASE_DIR / "app" / "templates" / "app" / "notes.html").read_text(encoding="utf-8")
        font_urls = re.findall(r"url\(([^)]+)\)", katex_css)

        self.assertIn(f'.katex-version:after{{content:"{katex_version}"}}', katex_css)
        self.assertIn("{% versioned_static 'vendor/katex/katex.min.css' %}", notes_template)
        self.assertNotIn("cdn.jsdelivr.net", notes_template)
        self.assertTrue(font_urls)
        for font_url in font_urls:
            path, _, query = font_url.partition("?")
            self.assertEqual(query, f"v=katex-{katex_version}", font_url)
            self.assertTrue((vendor_dir / path).is_file(), font_url)

    def test_notes_editor_uses_split_es_module_bundle(self):
        bundle_dir = BASE_DIR / "app" / "static" / "js" / "bundles"
        entry_path = bundle_dir / "notes.js"
        entry_source = entry_path.read_text(encoding="utf-8")
        chunk_paths = list((bundle_dir / "chunks").glob("*.js"))
        chunk_names = [path.name for path in chunk_paths]

        self.assertLess(entry_path.stat().st_size, 100_000)
        self.assertTrue(any(name.startswith("editor-core-") for name in chunk_names))
        self.assertTrue(any(name.startswith("editor-extensions-") for name in chunk_names))
        self.assertTrue(any(name.startswith("syntax-highlighting-") for name in chunk_names))
        self.assertTrue(any(name.startswith("math-renderer-") for name in chunk_names))
        self.assertLess(max(path.stat().st_size for path in chunk_paths), 500_000)
        # KaTeX stays lazy: reached only through a dynamic import, either of the math-renderer chunk
        # itself or of the small facade Vite adds because the public note page imports it too.
        self.assertRegex(
            entry_source,
            r'import\(["`]\./chunks/(?:math-renderer|katex)-[A-Za-z0-9_-]+\.js["`]\)',
        )
        self.assertNotRegex(entry_source, r'from\s*["`]\./chunks/math-renderer-')
        public_entry = (bundle_dir / "note_public.js").read_text(encoding="utf-8")
        self.assertNotRegex(public_entry, r'from\s*["`]\./chunks/(?:math-renderer|editor-core)-')

        notes_template = (BASE_DIR / "app" / "templates" / "app" / "notes.html").read_text(encoding="utf-8")
        self.assertIn(
            '<script src="{% versioned_static \'js/bundles/notes.js\' %}" type="module"></script>',
            notes_template,
        )


class ContentSecurityPolicyTests(TestCase):
    def test_page_script_carries_the_nonce_of_the_header(self):
        response = self.client.get("/register/")
        policy = response.headers["Content-Security-Policy"]
        nonce = re.search(r"'nonce-([^']+)'", policy).group(1)
        self.assertIn(f'<script nonce="{nonce}">', response.content.decode())
        self.assertIn("frame-ancestors 'none'", policy)
        self.assertNotIn("script-src 'unsafe-inline'", policy)

    def test_every_request_gets_its_own_nonce(self):
        policies = {self.client.get("/register/").headers["Content-Security-Policy"] for _ in range(2)}
        self.assertEqual(len(policies), 2)

    def test_templates_have_no_script_the_policy_would_block(self):
        # A blocked inline handler or script fails silently in the browser, not in any other test.
        problems = []
        for path in (BASE_DIR / "app" / "templates").rglob("*.html"):
            text = path.read_text(encoding="utf-8")
            for match in re.finditer(r"<script\b[^>]*>|\son[a-z]+\s*=\s*[\"']", text):
                tag = match.group(0)
                if tag.startswith("<script") and ("src=" in tag or "nonce=" in tag):
                    continue
                problems.append(f"{path.name}:{text.count(chr(10), 0, match.start()) + 1}: {tag}")
        self.assertEqual(problems, [])


class DesignTokenTests(SimpleTestCase):
    """Guard the shared design tokens in base.css against per-page drift."""

    CSS_DIR = BASE_DIR / "app" / "static" / "css"
    # Below this size a rem font-size is UI text and must come from the --text-* scale;
    # larger values are display sizes (hero titles, clock, big numbers).
    DISPLAY_FONT_SIZE_REM = 2.2

    def css_lines(self, *, include_base=True):
        for path in sorted(self.CSS_DIR.glob("*.css")):
            if path.name == "base.css" and not include_base:
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                yield f"{path.name}:{number}", line

    def test_page_stylesheets_do_not_override_the_profile_accent(self):
        offenders = [
            location
            for location, line in self.css_lines(include_base=False)
            if re.search(r"--color-accent(-strong)?\s*:", line)
        ]

        self.assertEqual(offenders, [], "Pages must follow the profile accent from base.css.")

    def test_accent_tints_are_derived_from_the_accent_variable(self):
        hard_coded_accent = re.compile(
            r"rgba?\(\s*(181,\s*150,\s*104|194,\s*162,\s*118|190,\s*148,\s*85)\b|#(c2a276|b59668|9e8055)\b",
            re.IGNORECASE,
        )
        offenders = [
            location
            for location, line in self.css_lines()
            if hard_coded_accent.search(line) and not re.match(r"\s*--color-accent:", line)
        ]

        self.assertEqual(
            offenders,
            [],
            "Use color-mix(in srgb, var(--color-accent) N%, transparent) instead of a fixed accent tone.",
        )

    def test_ui_font_sizes_use_the_type_scale(self):
        offenders = [
            location
            for location, line in self.css_lines()
            for value in re.findall(r"font-size:\s*(\d*\.?\d+)rem", line)
            if 0 < float(value) < self.DISPLAY_FONT_SIZE_REM
        ]

        self.assertEqual(offenders, [], "Use a --text-* token from base.css for UI font sizes.")


class PwaTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="pwa@example.com",
            email="pwa@example.com",
            password="secret-12345",
        )
        Profile.objects.create(user=self.user, display_name="PWA")

    def test_service_worker_is_public_and_root_scoped(self):
        response = self.client.get("/service-worker.js")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("application/javascript"))
        self.assertEqual(response["Service-Worker-Allowed"], "/")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertContains(response, 'const OFFLINE_URL = "/offline/";')
        self.assertContains(response, 'request.mode === "navigate"')
        self.assertContains(response, 'requestUrl.pathname.startsWith("/static/")')
        self.assertContains(response, "caches.match(request);")
        self.assertNotContains(response, "ignoreSearch")
        self.assertRegex(
            response.content.decode("utf-8"),
            r'"/static/dist/css/base\.min\.css\?v=[0-9a-f]{12}"',
        )
        self.assertRegex(
            response.content.decode("utf-8"),
            r'"/static/dist/css/phone\.min\.css\?v=[0-9a-f]{12}"',
        )
        self.assertRegex(
            response.content.decode("utf-8"),
            r'"/static/dist/js/base\.min\.js\?v=[0-9a-f]{12}"',
        )

    def test_service_worker_does_not_precache_personal_pages_or_media(self):
        response = self.client.get("/service-worker.js")
        content = response.content.decode("utf-8")

        self.assertNotIn('"/home/"', content)
        self.assertNotIn("/notes/", content)
        self.assertNotIn("/messages/", content)
        self.assertNotIn("/calendar/", content)
        self.assertNotIn("/media/", content)
        self.assertNotIn("/private_media/", content)

    def test_service_worker_caches_navigated_pages_for_offline_use(self):
        response = self.client.get("/service-worker.js")
        content = response.content.decode("utf-8")

        self.assertIn("const PAGES_CACHE = ", content)
        self.assertIn("async function servePage(request)", content)
        self.assertIn("caches.match(request, { cacheName: PAGES_CACHE })", content)
        self.assertIn("isCacheablePage(request, networkResponse)", content)

    def test_service_worker_clears_page_cache_on_logout(self):
        response = self.client.get("/service-worker.js")
        content = response.content.decode("utf-8")

        self.assertIn('const LOGOUT_URL = "/logout/";', content)
        self.assertIn("requestUrl.pathname === LOGOUT_URL", content)
        self.assertIn("caches.delete(PAGES_CACHE)", content)

    def test_service_worker_handles_web_push_and_notification_clicks(self):
        response = self.client.get("/service-worker.js")
        content = response.content.decode("utf-8")

        self.assertIn('self.addEventListener("push"', content)
        self.assertIn('self.addEventListener("notificationclick"', content)
        self.assertIn("showNotification", content)
        self.assertIn("clients.openWindow", content)

    def test_offline_page_is_public_and_neutral(self):
        response = self.client.get("/offline/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Du bist offline")
        self.assertContains(response, "data-offline-retry")
        self.assertNotContains(response, "Hauptnavigation")
        self.assertEqual(response["X-Robots-Tag"], "noindex, noarchive")

    def test_manifest_contains_install_metadata_and_shortcuts(self):
        manifest_path = BASE_DIR / "app" / "static" / "site.webmanifest"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        self.assertEqual(manifest["id"], "/")
        self.assertEqual(manifest["start_url"], "/home/")
        self.assertEqual(manifest["scope"], "/")
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual(manifest["background_color"], "#fafaf9")
        self.assertEqual(manifest["theme_color"], "#fafaf9")
        self.assertTrue(any("maskable" in icon.get("purpose", "") for icon in manifest["icons"]))
        self.assertEqual(
            [shortcut["short_name"] for shortcut in manifest["shortcuts"]],
            ["Tickets", "Einkaufszettel", "Notizen", "Kalender", "Dashboard"],
        )

    def test_manifest_leaves_out_shortcuts_of_switched_off_features(self):
        SystemSettings.objects.create(tasks_enabled=False, disabled_tools=["shopping"])

        manifest = self.client.get("/site.webmanifest").json()

        self.assertEqual(
            [shortcut["short_name"] for shortcut in manifest["shortcuts"]],
            ["Notizen", "Kalender", "Dashboard"],
        )

    def test_manifest_is_served_with_the_instance_name(self):
        response = self.client.get("/site.webmanifest")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/manifest+json")
        manifest = response.json()
        self.assertEqual((manifest["name"], manifest["short_name"]), ("Lunora", "Lunora"))
        self.assertEqual(manifest["start_url"], "/home/")

        with self.settings(LUNORA_APP_NAME="Lunora-Dev"):
            manifest = self.client.get("/site.webmanifest").json()
            self.assertEqual((manifest["name"], manifest["short_name"]), ("Lunora-Dev", "Lunora-Dev"))
            page = self.client.get("/register/")
            self.assertContains(page, '<meta name="apple-mobile-web-app-title" content="Lunora-Dev">')

    def test_dev_instance_uses_the_icons_with_the_dev_badge(self):
        def icon_paths(manifest):
            return [icon["src"] for entry in [manifest, *manifest["shortcuts"]] for icon in entry["icons"]]

        manifest = self.client.get("/site.webmanifest").json()
        self.assertTrue(all(src.startswith("/static/img/icon-") for src in icon_paths(manifest)))
        login = self.client.get("/login/")
        self.assertContains(login, 'href="/static/img/apple-touch-icon.png?v=brand-4"')
        self.assertNotContains(login, "data-yf-env")
        self.assertNotContains(self.client.get("/offline/"), "data-yf-env")
        self.assertNotContains(self.client.get("/datenschutz/"), "data-yf-env")

        with self.settings(LUNORA_ICON_DIR="img/dev"):
            manifest = self.client.get("/site.webmanifest").json()
            for src in icon_paths(manifest):
                self.assertTrue(src.startswith("/static/img/dev/icon-"), src)
                self.assertTrue(
                    (BASE_DIR / "app" / "static" / src.removeprefix("/static/").split("?")[0]).exists()
                )
            login = self.client.get("/login/")
            self.assertContains(login, 'href="/static/img/dev/favicon.ico?v=brand-4"')
            self.assertContains(login, 'href="/static/img/dev/apple-touch-icon.png?v=brand-4"')
            self.assertContains(
                self.client.get("/service-worker.js"), '"/static/img/dev/icon-192.png?v=brand-4"'
            )

        # The DEV badge next to the yfserver mark (yfserver.css) follows the title suffix.
        with self.settings(LUNORA_TITLE_SUFFIX="-dev"):
            self.assertContains(self.client.get("/login/"), '<html lang="de" data-yf-env="dev">')
            self.assertContains(self.client.get("/offline/"), '<html lang="de" data-yf-env="dev">')
            self.assertContains(self.client.get("/datenschutz/"), '<html lang="de" data-yf-env="dev" ')

        # Every production icon has its dev counterpart (scripts/make-dev-icons.py).
        for name in (
            "icon-192.png",
            "icon-512.png",
            "icon-maskable-512.png",
            "apple-touch-icon.png",
            "favicon-16.png",
            "favicon-32.png",
            "favicon.ico",
        ):
            self.assertTrue((BASE_DIR / "app" / "static" / "img" / "dev" / name).exists(), name)

    def test_pages_load_the_manifest_with_credentials(self):
        # Cloudflare Access in front of the dev instance lets the manifest through only with its cookie.
        for path in ("/login/", "/register/"):
            self.assertContains(
                self.client.get(path),
                '<link rel="manifest" href="/site.webmanifest" crossorigin="use-credentials">',
            )

    def test_manifest_share_target_posts_to_the_share_page(self):
        manifest = json.loads((BASE_DIR / "app" / "static" / "site.webmanifest").read_text(encoding="utf-8"))

        share_target = manifest["share_target"]
        self.assertEqual(share_target["action"], "/share/")
        self.assertEqual(share_target["method"], "POST")
        self.assertEqual(share_target["params"], {"title": "title", "text": "text", "url": "url"})

    def test_service_worker_hands_shared_content_over_in_the_fragment(self):
        content = self.client.get("/service-worker.js").content.decode("utf-8")

        self.assertIn('const SHARE_URL = "/share/";', content)
        self.assertIn('request.method === "POST" && requestUrl.pathname === SHARE_URL', content)
        self.assertIn("Response.redirect(`${SHARE_URL}#${shared}`, 303)", content)

    def test_share_page_offers_every_destination(self):
        WishList.objects.create(owner=self.user, title="Geschenke")
        self.assertRedirects(
            self.client.get("/share/"), "/login/?next=/share/", fetch_redirect_response=False
        )

        self.client.login(username="pwa@example.com", password="secret-12345")
        response = self.client.get("/share/")

        self.assertContains(response, 'action="/share/note/"')
        self.assertContains(response, 'formaction="/tasks/" name="form_name" value="task_add"')
        self.assertContains(response, 'formaction="/home/bookmarks/" name="form_name" value="bookmark_add"')
        self.assertContains(response, 'formaction="/tools/recipes/" name="form_name" value="recipe_import"')
        self.assertContains(response, "Auf „Geschenke“")
        self.assertContains(response, "dist/js/share.min.js")

    def test_shared_text_and_link_become_a_note(self):
        self.client.login(username="pwa@example.com", password="secret-12345")
        response = self.client.post(
            "/share/note/",
            {"title": "Guter Artikel", "text": "Unbedingt lesen", "url": "https://example.com/artikel"},
        )

        note = Note.objects.get(owner=self.user)
        self.assertRedirects(response, f"/notes/{note.pk}/", fetch_redirect_response=False)
        self.assertEqual(note.title, "Guter Artikel")
        self.assertIn("Unbedingt lesen", note.plain_text)
        self.assertIn("https://example.com/artikel", json.dumps(note.document))
        self.assertIn('"type": "link"', json.dumps(note.document))

    def test_a_title_alone_becomes_an_empty_note(self):
        # The command palette's "!n …" posts only the typed line as the title.
        self.client.login(username="pwa@example.com", password="secret-12345")
        response = self.client.post("/share/note/", {"title": "Ideen für Freitag"})

        note = Note.objects.get(owner=self.user)
        self.assertRedirects(response, f"/notes/{note.pk}/", fetch_redirect_response=False)
        self.assertEqual(note.title, "Ideen für Freitag")
        self.assertEqual(note.plain_text, "")

    def test_shared_note_respects_the_notes_switch(self):
        SystemSettings.objects.update_or_create(pk=1, defaults={"notes_enabled": False})
        self.client.login(username="pwa@example.com", password="secret-12345")

        response = self.client.post("/share/note/", {"title": "x", "text": "y"})

        self.assertEqual(response.status_code, 503)
        self.assertFalse(Note.objects.exists())

    def test_base_and_settings_expose_pwa_controls(self):
        public_response = self.client.get("/register/")  # login.html is standalone (yfserver design)

        self.assertContains(public_response, 'data-service-worker-url="/service-worker.js"')
        self.assertContains(public_response, "site.webmanifest")
        self.assertContains(public_response, "viewport-fit=cover")
        # The page shrinks above the phone's keyboard instead of disappearing behind it (LUNORA-203).
        self.assertContains(public_response, "interactive-widget=resizes-content")
        self.assertContains(self.client.get("/login/"), "interactive-widget=resizes-content")
        self.assertContains(public_response, 'name="apple-mobile-web-app-status-bar-style"')

        self.client.login(username="pwa@example.com", password="secret-12345")
        settings_response = self.client.get("/settings/")

        self.assertContains(settings_response, "data-pwa-install-panel")
        self.assertContains(settings_response, "data-pwa-install")
        self.assertContains(settings_response, "App installieren")


class DatabaseConfigurationTests(SimpleTestCase):
    def test_local_development_uses_sqlite(self):
        with patch.dict(
            os.environ,
            {
                "DJANGO_DATABASE_ENGINE": "sqlite",
                "DJANGO_SQLITE_PATH": "local.sqlite3",
            },
            clear=True,
        ):
            config = database_config(debug=True)["default"]

        self.assertEqual(config["ENGINE"], "django.db.backends.sqlite3")
        self.assertEqual(config["NAME"], BASE_DIR / "local.sqlite3")
        self.assertEqual(config["OPTIONS"]["transaction_mode"], "IMMEDIATE")

    def test_production_rejects_sqlite(self):
        with patch.dict(
            os.environ,
            {"DJANGO_DATABASE_ENGINE": "sqlite"},
            clear=True,
        ):
            with self.assertRaisesMessage(
                ImproperlyConfigured,
                "DJANGO_DATABASE_ENGINE muss bei DJANGO_DEBUG=false auf postgresql gesetzt sein.",
            ):
                database_config(debug=False)

    def test_postgresql_uses_server_connection_settings(self):
        with patch.dict(
            os.environ,
            {
                "DJANGO_DATABASE_ENGINE": "postgresql",
                "DJANGO_DB_NAME": "lunora",
                "DJANGO_DB_USER": "lunora_user",
                "DJANGO_DB_PASSWORD": "secret",
                "DJANGO_DB_HOST": "db.internal",
                "DJANGO_DB_PORT": "5433",
                "DJANGO_DB_CONN_MAX_AGE": "120",
                "DJANGO_DB_CONNECT_TIMEOUT": "7",
                "DJANGO_DB_SSLMODE": "require",
            },
            clear=True,
        ):
            config = database_config(debug=False)["default"]

        self.assertEqual(config["ENGINE"], "django.db.backends.postgresql")
        self.assertEqual(config["NAME"], "lunora")
        self.assertEqual(config["USER"], "lunora_user")
        self.assertEqual(config["PASSWORD"], "secret")
        self.assertEqual(config["HOST"], "db.internal")
        self.assertEqual(config["PORT"], "5433")
        self.assertEqual(config["CONN_MAX_AGE"], 120)
        self.assertTrue(config["CONN_HEALTH_CHECKS"])
        self.assertEqual(
            config["OPTIONS"],
            {"connect_timeout": 7, "sslmode": "require"},
        )

    def test_postgresql_requires_database_name_and_user(self):
        with patch.dict(
            os.environ,
            {"DJANGO_DATABASE_ENGINE": "postgresql"},
            clear=True,
        ):
            with self.assertRaisesMessage(
                ImproperlyConfigured,
                "DJANGO_DB_NAME, DJANGO_DB_USER, DJANGO_DB_PASSWORD muss für PostgreSQL gesetzt sein.",
            ):
                database_config(debug=False)

    def test_production_rejects_placeholder_database_password(self):
        with patch.dict(
            os.environ,
            {
                "DJANGO_DATABASE_ENGINE": "postgresql",
                "DJANGO_DB_NAME": "lunora",
                "DJANGO_DB_USER": "lunora",
                "DJANGO_DB_PASSWORD": "change-me",
            },
            clear=True,
        ):
            with self.assertRaisesMessage(
                ImproperlyConfigured,
                "DJANGO_DB_PASSWORD muss für PostgreSQL gesetzt sein.",
            ):
                database_config(debug=False)


class PrivateMediaStorageTests(SimpleTestCase):
    def test_storage_follows_private_media_root_override(self):
        with TemporaryDirectory() as private_root, override_settings(PRIVATE_MEDIA_ROOT=private_root):
            self.assertEqual(private_note_storage.location, os.path.abspath(private_root))

    def test_test_runner_keeps_uploads_out_of_real_media_folders(self):
        self.assertNotEqual(os.path.abspath(private_note_storage.location), str(BASE_DIR / "private_media"))
        self.assertNotEqual(os.path.abspath(default_storage.location), str(BASE_DIR / "media"))


class CommandPaletteTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="lea", email="lea@example.com", password="pw-12345!")

    def test_palette_is_rendered_for_signed_in_users_only(self):
        self.assertNotContains(self.client.get("/login/"), "data-command-palette")

        self.client.force_login(self.user)
        response = self.client.get("/home/")

        self.assertContains(response, "data-command-palette")
        self.assertContains(response, "data-header-search")
        self.assertContains(response, 'data-quick-search-url="/search/quick/"')
        self.assertContains(response, 'href="/settings/#settings-security"')
        self.assertNotContains(response, 'id="command-administration"')

    def test_palette_hides_disabled_features_and_shows_admin_for_superusers(self):
        SystemSettings.objects.update_or_create(
            pk=1, defaults={"notes_enabled": False, "tools_enabled": False}
        )
        admin = User.objects.create_superuser(
            username="admin", email="admin@example.com", password="pw-12345!"
        )
        self.client.force_login(admin)

        response = self.client.get("/home/")

        self.assertNotContains(response, 'id="command-notes"')
        self.assertNotContains(response, 'id="command-vocabulary"')
        self.assertContains(response, 'id="command-tasks"')
        self.assertContains(response, 'id="command-administration"')


class TitleSuffixTests(TestCase):
    def test_title_ends_with_lunora_by_default(self):
        response = self.client.get("/login/")

        self.assertContains(response, "• Lunora</title>")

    @override_settings(LUNORA_TITLE_SUFFIX="-dev")
    def test_title_suffix_marks_the_dev_instance(self):
        response = self.client.get("/login/")

        self.assertContains(response, "• Lunora-dev</title>")


class HealthEndpointTests(TestCase):
    def test_reports_ok_without_login_and_without_details(self):
        from app.services.health import record_automation_run

        record_automation_run()
        response = self.client.get("/healthz/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"status": "ok", "checks": {"database": "ok", "cache": "ok", "automations": "ok"}},
        )
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["X-Robots-Tag"], "noindex")
        self.assertNotIn("sessionid", response.cookies)

    @override_settings(LUNORA_HEALTH_REQUIRE_AUTOMATIONS=True, LUNORA_AUTOMATION_INTERVAL_SECONDS=60)
    def test_stale_or_missing_automation_loop_fails_where_required(self):
        from datetime import timedelta

        from django.utils import timezone

        from app.services.health import record_automation_run

        response = self.client.get("/healthz/")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["checks"]["automations"], "unknown")

        record_automation_run(now=timezone.now() - timedelta(minutes=6))
        response = self.client.get("/healthz/")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(),
            {"status": "error", "checks": {"database": "ok", "cache": "ok", "automations": "stale"}},
        )

        record_automation_run(now=timezone.now() - timedelta(minutes=4))
        self.assertEqual(self.client.get("/healthz/").status_code, 200)

    @override_settings(LUNORA_HEALTH_REQUIRE_AUTOMATIONS=False)
    def test_automations_are_only_reported_where_not_required(self):
        response = self.client.get("/healthz/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["checks"]["automations"], "unknown")

    def test_cache_failure_returns_503(self):
        with (
            patch("app.services.health.cache.set", side_effect=ConnectionError("redis down")),
            self.assertLogs("app.services.health", level="WARNING"),
        ):
            response = self.client.get("/healthz/")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["checks"]["cache"], "error")
        self.assertNotContains(response, "redis down", status_code=503)

    def test_database_failure_returns_503(self):
        with (
            patch("app.services.health.connection.cursor", side_effect=RuntimeError("db gone")),
            self.assertLogs("app.services.health", level="WARNING"),
        ):
            response = self.client.get("/healthz/")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["checks"]["database"], "error")

    def test_only_get_is_allowed(self):
        self.assertEqual(self.client.post("/healthz/").status_code, 405)

    @override_settings(SECURE_SSL_REDIRECT=True)
    def test_is_reachable_over_plain_http_for_local_monitors(self):
        self.assertEqual(self.client.get("/healthz/").status_code, 200)
        self.assertEqual(self.client.get("/login/").status_code, 301)

    def test_run_automations_records_a_heartbeat(self):
        from django.core.management import call_command

        from app.models import AutomationHeartbeat

        with patch("app.management.commands.run_automations.run_scheduled_tasks") as run:
            run.return_value = {
                "reminder_emails": {"sent": 0, "failed": 0},
                "weekly_summaries": {"sent": 0, "failed": 0},
            }
            call_command("run_automations", stdout=io.StringIO())
        self.assertTrue(AutomationHeartbeat.objects.filter(pk=1).exists())

    def test_failing_step_does_not_stop_the_later_ones(self):
        from app.services.scheduled_tasks import failed_steps, run_scheduled_tasks

        with (
            patch(
                "app.services.scheduled_tasks.send_due_reminder_emails",
                side_effect=RuntimeError("geheime-url"),
            ),
            patch(
                "app.services.scheduled_tasks.send_pending_web_push_notifications",
                return_value={"sent": 1, "failed": 0},
            ) as web_push,
            self.assertLogs("app.services.scheduled_tasks", "ERROR") as logs,
        ):
            result = run_scheduled_tasks()

        self.assertEqual(failed_steps(result), ["reminder_emails"])
        web_push.assert_called_once()
        self.assertIn("RuntimeError", logs.output[0])
        self.assertNotIn("geheime-url", logs.output[0])

    def test_run_automations_reports_a_failed_step_without_a_heartbeat(self):
        from django.core.management import CommandError, call_command

        from app.models import AutomationHeartbeat

        with patch("app.management.commands.run_automations.run_scheduled_tasks") as run:
            run.return_value = {
                "reminder_emails": {"sent": 0, "failed": 0, "error": True},
                "weekly_summaries": {"sent": 0, "failed": 0},
            }
            with self.assertRaisesMessage(CommandError, "reminder_emails"):
                call_command("run_automations", stdout=io.StringIO())
        self.assertFalse(AutomationHeartbeat.objects.filter(pk=1).exists())


class ContactFormTests(TestCase):
    DATA = {"name": "Mia Muster", "email": "mia@example.com", "message": "Eine Frage zu Lunora."}

    def setUp(self):
        cache.clear()

    def test_message_goes_to_the_operator_without_login_or_analytics(self):
        self.assertNotContains(self.client.get("/kontakt/"), "yf-analytics.js")
        with override_settings(CLOUDFLARE_TURNSTILE_REQUIRED=False):
            self.assertContains(self.client.post("/kontakt/", self.DATA), "Nachricht gesendet")
        self.assertEqual(mail.outbox[0].to, ["kontakt@yfserver.de"])
        self.assertEqual(mail.outbox[0].reply_to, ["mia@example.com"])
        self.assertIn("Eine Frage zu Lunora.", mail.outbox[0].body)

    def test_bots_and_bad_addresses_send_nothing(self):
        bad = self.DATA | {"email": "mia@example.com\nBcc: x@example.com"}
        with override_settings(CLOUDFLARE_TURNSTILE_REQUIRED=False):
            self.client.post("/kontakt/", bad)
        with patch("app.views.contact_form_views.verify_turnstile_token", return_value=False):
            self.assertContains(self.client.post("/kontakt/", self.DATA), "Sicherheitsprüfung")
        self.assertEqual(mail.outbox, [])

    @override_settings(CLOUDFLARE_TURNSTILE_REQUIRED=False)
    def test_limit_and_mail_failure_point_to_the_address(self):
        with (
            patch("app.views.contact_form_views.EmailMessage.send", side_effect=OSError),
            self.assertLogs("app.views.contact_form_views", "ERROR"),
        ):
            self.assertContains(
                self.client.post("/kontakt/", self.DATA), "kontakt@yfserver.de", status_code=502
            )
        for _ in range(4):
            self.assertEqual(self.client.post("/kontakt/", self.DATA).status_code, 200)
        self.assertContains(self.client.post("/kontakt/", self.DATA), "Zu viele", status_code=429)
        self.assertEqual(len(mail.outbox), 4)


class AnalyticsTests(TestCase):
    """Google Analytics must never learn an address or title, nor share a page with a secret."""

    def test_privacy_page_is_public_and_sends_only_the_url_name(self):
        response = self.client.get("/datenschutz/")
        self.assertContains(response, 'data-path="/privacy"')
        self.assertContains(response, "data-yf-consent")

    def test_ticket_page_hides_the_ticket_key(self):
        request = RequestFactory().get("/browse/LUNORA-1/")
        request.resolver_match = resolve(request.path)
        page = analytics(request)["analytics_page"]
        self.assertNotIn("LUNORA", page)

    def test_pages_with_secrets_load_nothing(self):
        for path in (
            "/login/",
            "/login/zwei-faktor/",
            "/register/",
            "/reset/uid/token/",
            "/settings/",
            "/administration/",
            "/s/notes/token/",
            "/retro/join/token/",
        ):
            with self.subTest(path=path):
                request = RequestFactory().get(path)
                request.resolver_match = resolve(path)
                self.assertEqual(analytics(request), {})


class PhoneLayoutTests(TestCase):
    """The tab bar, the sheets and the stylesheet that turn the pages into a phone app."""

    def setUp(self):
        self.user = User.objects.create_user(username="phone", password="StrongPassword123!")
        Profile.objects.create(user=self.user, display_name="Phone")

    def test_phone_styles_come_last_and_only_apply_to_narrow_screens(self):
        self.client.force_login(self.user)
        html = self.client.get("/tools/habits/").content.decode("utf-8")

        self.assertRegex(html, r'phone(\.min)?\.css[^>]*media="screen and \(max-width: 720px\)"')
        self.assertGreater(html.index("css/phone."), html.index("css/tools."))

    def tab_bar(self, path):
        html = self.client.get(path).content.decode("utf-8")
        return re.search(r'<nav class="app-tabbar.*?</nav>', html, re.S).group()

    def test_tab_bar_links_the_areas_and_marks_the_current_one(self):
        self.client.force_login(self.user)
        response = self.client.get("/notes/")

        self.assertContains(response, 'class="app-tabbar"', count=1)
        self.assertContains(
            response, '<a href="/notes/" aria-current="page"><i class="fa-regular fa-note-sticky"', count=2
        )
        self.assertContains(response, 'popovertarget="app-areas"', count=1)

    def test_tab_bar_shows_the_pages_of_the_current_area(self):
        self.client.force_login(self.user)
        for path, links in (
            ("/calendar/", ["/calendar/", "/week/", "/vacation-planner/", "/tools/contacts/"]),
            ("/week/", ["/calendar/", "/week/", "/vacation-planner/", "/tools/contacts/"]),
            ("/tools/recipes/", ["/tools/shopping/", "/tools/recipes/", "/tools/wishlist/"]),
        ):
            with self.subTest(path=path):
                bar = self.tab_bar(path)
                self.assertEqual(re.findall(r'href="([^"]+)"', bar), links)
                self.assertEqual(re.findall(r'href="([^"]+)" aria-current="page"', bar), [path])
                self.assertIn('popovertarget="app-areas"', bar)

    def test_full_height_layouts_leave_room_for_the_status_bar(self):
        for path in sorted((BASE_DIR / "app/static/css").glob("*.css")):
            css = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name):
                self.assertNotRegex(css, r"calc\(100d?vh - (?!var\(--safe-top\))", "use var(--view-height)")
                if path.name != "base.css":
                    self.assertNotIn("safe-area-inset-top", css, "use var(--safe-top)")

    def test_area_tabs_follow_the_switched_off_features(self):
        SystemSettings.objects.update_or_create(
            pk=1,
            defaults={
                "vacation_planner_enabled": False,
                "disabled_tools": ["contacts", "loans", "contracts"],
            },
        )
        cache.clear()
        self.client.force_login(self.user)

        self.assertEqual(re.findall(r'href="([^"]+)"', self.tab_bar("/calendar/")), ["/calendar/", "/week/"])
        # Only one page of the area is left: the main areas are more use than a single tab.
        self.assertIn('href="/home/"', self.tab_bar("/tools/expenses/"))

    def test_every_area_tab_is_a_page_with_a_known_switch(self):
        flags = feature_flags()
        for _label, tabs in AREA_BARS:
            self.assertLessEqual(len(tabs), 4)
            for tab in tabs:
                with self.subTest(tab=tab.label):
                    self.assertTrue(reverse(tab.url_name))
                    self.assertTrue(tab.flag is None or tab.flag in flags)

    def test_tab_bar_leaves_out_areas_that_are_switched_off(self):
        SystemSettings.objects.update_or_create(
            pk=1, defaults={"notes_enabled": False, "tools_enabled": False}
        )
        cache.clear()
        self.client.force_login(self.user)
        bar = (
            self.client.get("/home/")
            .content.decode("utf-8")
            .split('class="app-tabbar"')[1]
            .split("app-areas__foot")[0]
        )

        self.assertNotIn('href="/notes/"', bar)
        self.assertNotIn('href="/tools/"', bar)
        self.assertIn('href="/tickets/"', bar)

    def test_visitors_get_no_tab_bar(self):
        self.assertNotContains(self.client.get("/login/"), "app-tabbar")

    def test_every_floating_button_opens_a_sheet_on_its_page(self):
        self.client.force_login(self.user)
        paths = (
            "habits",
            "recipes",
            "expenses",
            "vocabulary",
            "retro",
            "uml",
            "whiteboard",
            "wishlist",
            "poker",
        )
        paths += ("bookmarks", "contracts", "contacts", "loans")
        for path in [f"/tools/{name}/" for name in paths] + ["/messages/", "/vacation-planner/"]:
            with self.subTest(path=path):
                html = self.client.get(path).content.decode("utf-8")
                target = re.search(r'class="phone-fab" popovertarget="([^"]+)"', html).group(1)
                self.assertEqual(html.count(f'<div class="phone-sheet" id="{target}" popover>'), 1)
                self.assertEqual(html.count(f'popovertarget="{target}" popovertargetaction="hide"'), 1)
