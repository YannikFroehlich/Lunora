"""
Django settings for the Lunora project.
"""

import mimetypes
import os
from pathlib import Path
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured
from django.utils.csp import CSP

mimetypes.add_type("application/javascript", ".js", strict=True)

BASE_DIR = Path(__file__).resolve().parent.parent


def load_env_file(env_path):
    """Load local key=value secrets before Django reads the settings."""
    if not env_path.exists():
        return

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue

        key, value = line.split("=", 1)
        clean_key = key.strip()
        clean_value = value.strip().strip('"').strip("'")
        os.environ.setdefault(clean_key, clean_value)


def env_bool(name, default=False):
    value = os.getenv(name)
    if value is None:
        return default
    return value.lower() in {"1", "true", "yes", "on"}


def env_list(name, default=""):
    value = os.getenv(name, default)
    return [item.strip() for item in value.split(",") if item.strip()]


def env_int(name, default=0):
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError as error:
        raise ImproperlyConfigured(f"{name} muss eine ganze Zahl sein.") from error


def env_admins(name, default=""):
    """Parse "Name:email,Name:email" (or plain emails) into Django's ADMINS format."""
    admins = []
    for entry in env_list(name, default):
        admin_name, _sep, email = entry.partition(":")
        admins.append((admin_name.strip(), email.strip() or admin_name.strip()))
    return admins


def database_config(debug):
    """Build the database configuration for local and production environments."""
    engine = os.getenv("DJANGO_DATABASE_ENGINE", "sqlite").strip().lower()

    if engine in {"sqlite", "sqlite3"}:
        if not debug:
            raise ImproperlyConfigured(
                "DJANGO_DATABASE_ENGINE muss bei DJANGO_DEBUG=false auf postgresql gesetzt sein."
            )

        sqlite_path = os.getenv("DJANGO_SQLITE_PATH", "db.sqlite3").strip()
        if not sqlite_path:
            raise ImproperlyConfigured("DJANGO_SQLITE_PATH darf nicht leer sein.")

        return {
            "default": {
                "ENGINE": "django.db.backends.sqlite3",
                "NAME": BASE_DIR / sqlite_path,
                # Take the write lock when a transaction starts. With the default DEFERRED mode,
                # two concurrent read-then-write transactions (e.g. autosave and presence ping)
                # deadlock and SQLite fails one instantly with "database is locked".
                "OPTIONS": {"transaction_mode": "IMMEDIATE"},
            }
        }

    if engine in {"postgres", "postgresql"}:
        required_values = {
            "DJANGO_DB_NAME": os.getenv("DJANGO_DB_NAME", "").strip(),
            "DJANGO_DB_USER": os.getenv("DJANGO_DB_USER", "").strip(),
        }
        if not debug:
            required_values["DJANGO_DB_PASSWORD"] = os.getenv("DJANGO_DB_PASSWORD", "").strip()
        missing = [
            name
            for name, value in required_values.items()
            if not value or (not debug and value == "change-me")
        ]
        if missing:
            raise ImproperlyConfigured(f"{', '.join(missing)} muss für PostgreSQL gesetzt sein.")

        options = {
            "connect_timeout": env_int("DJANGO_DB_CONNECT_TIMEOUT", 10),
        }
        ssl_mode = os.getenv("DJANGO_DB_SSLMODE", "").strip()
        if ssl_mode:
            options["sslmode"] = ssl_mode

        return {
            "default": {
                "ENGINE": "django.db.backends.postgresql",
                "NAME": required_values["DJANGO_DB_NAME"],
                "USER": required_values["DJANGO_DB_USER"],
                "PASSWORD": os.getenv("DJANGO_DB_PASSWORD", ""),
                "HOST": os.getenv("DJANGO_DB_HOST", "127.0.0.1").strip(),
                "PORT": os.getenv("DJANGO_DB_PORT", "5432").strip(),
                "CONN_MAX_AGE": env_int("DJANGO_DB_CONN_MAX_AGE", 60),
                "CONN_HEALTH_CHECKS": True,
                "OPTIONS": options,
            }
        }

    raise ImproperlyConfigured("DJANGO_DATABASE_ENGINE muss sqlite oder postgresql sein.")


load_env_file(BASE_DIR / ".env")

DEBUG = env_bool("DJANGO_DEBUG", True)

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "")
if not SECRET_KEY or (not DEBUG and SECRET_KEY == "change-me"):
    if DEBUG:
        SECRET_KEY = "django-insecure-lunora-local-dev-key-change-me"
    else:
        raise ImproperlyConfigured("DJANGO_SECRET_KEY muss gesetzt sein, wenn DJANGO_DEBUG=false ist.")

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS")
if not DEBUG and not ALLOWED_HOSTS:
    raise ImproperlyConfigured("DJANGO_ALLOWED_HOSTS muss gesetzt sein, wenn DJANGO_DEBUG=false ist.")

CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

# Lets a deployment without SMTP yet (e.g. LAN-only) pass `check --deploy` via mail.E001.
SILENCED_SYSTEM_CHECKS = env_list("DJANGO_SILENCED_SYSTEM_CHECKS")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # SearchVectorField/GinIndex for the stored note search vector; harmless on SQLite.
    "django.contrib.postgres",
    "app",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "app.services.system_settings.system_settings_scope",
    "django.middleware.csp.ContentSecurityPolicyMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "app.middleware.UserTimezoneMiddleware",
    "app.middleware.UserSessionMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "app.services.system_settings.tool_switch_gate",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "lunora.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.template.context_processors.csp",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "app.context_processors.appearance_settings",
                "app.context_processors.system_settings",
                "app.context_processors.area_navigation",
                "app.context_processors.analytics",
            ],
        },
    },
]

WSGI_APPLICATION = "lunora.wsgi.application"

DATABASES = database_config(DEBUG)

CACHE_URL = os.getenv("DJANGO_CACHE_URL", "").strip()
LUNORA_SSE_ENABLED = env_bool("LUNORA_SSE_ENABLED", True)
if CACHE_URL:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": CACHE_URL,
            "KEY_PREFIX": "lunora",
            "TIMEOUT": 300,
        }
    }
elif DEBUG:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "lunora-local",
        }
    }
else:
    raise ImproperlyConfigured("DJANGO_CACHE_URL muss gesetzt sein, wenn DJANGO_DEBUG=false ist.")

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]

LANGUAGE_CODE = os.getenv("DJANGO_LANGUAGE_CODE", "de-de")
TIME_ZONE = os.getenv("DJANGO_TIME_ZONE", "Europe/Berlin")
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / os.getenv("DJANGO_STATIC_ROOT", "staticfiles")
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"
PRIVATE_MEDIA_ROOT = BASE_DIR / os.getenv("DJANGO_PRIVATE_MEDIA_ROOT", "private_media")
# Redirects both media roots to a temp directory while tests run.
TEST_RUNNER = "lunora.test_runner.IsolatedMediaTestRunner"
PROFILE_IMAGE_MAX_BYTES = env_int("PROFILE_IMAGE_MAX_BYTES", 2 * 1024 * 1024)
PROFILE_IMAGE_MAX_WIDTH = env_int("PROFILE_IMAGE_MAX_WIDTH", 4096)
PROFILE_IMAGE_MAX_HEIGHT = env_int("PROFILE_IMAGE_MAX_HEIGHT", 4096)
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "/home/"
LOGOUT_REDIRECT_URL = "/login/"

SECURE_SSL_REDIRECT = env_bool("DJANGO_SECURE_SSL_REDIRECT", not DEBUG)
# Monitors on the host itself call /healthz/ over plain HTTP (127.0.0.1:8090 via Nginx).
SECURE_REDIRECT_EXEMPT = [r"^healthz/$"]
SESSION_COOKIE_SECURE = env_bool("DJANGO_SESSION_COOKIE_SECURE", not DEBUG)
CSRF_COOKIE_SECURE = env_bool("DJANGO_CSRF_COOKIE_SECURE", not DEBUG)
SECURE_HSTS_SECONDS = env_int("DJANGO_SECURE_HSTS_SECONDS", 31536000 if not DEBUG else 0)
SECURE_HSTS_INCLUDE_SUBDOMAINS = env_bool("DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS", False)
SECURE_HSTS_PRELOAD = env_bool("DJANGO_SECURE_HSTS_PRELOAD", False)
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = os.getenv("DJANGO_SECURE_REFERRER_POLICY", "same-origin")
# Scripts run only from our own origin or with the page's nonce. Inline styles stay allowed: the
# appearance settings, the editor and Leaflet all set style attributes. The two outside sources
# are Turnstile on the registration page and Leaflet and its base map on the weather page.
_TURNSTILE_ORIGIN = "https://challenges.cloudflare.com"
# Google Analytics, loaded by yfserver/yf-analytics.js only after consent.
_GTAG_ORIGIN = "https://www.googletagmanager.com"
GOOGLE_ANALYTICS_ID = "G-JMYPMJ56SB"  # shared by the yfserver.de sites, public; inactive on other hosts
SECURE_CSP = {
    "default-src": [CSP.SELF],
    "script-src": [CSP.SELF, CSP.NONCE, _TURNSTILE_ORIGIN, "https://unpkg.com/leaflet@1.9.4/", _GTAG_ORIGIN],
    "style-src": [CSP.SELF, CSP.UNSAFE_INLINE],
    # data: and blob: for the UML image export and Leaflet's empty placeholder tile.
    "img-src": [CSP.SELF, "data:", "blob:", "https://tile.openstreetmap.org"],
    "connect-src": [
        CSP.SELF,
        _GTAG_ORIGIN,
        "https://www.google-analytics.com",
        "https://region1.google-analytics.com",
    ],
    "frame-src": [_TURNSTILE_ORIGIN],
    "frame-ancestors": [CSP.NONE],
    "object-src": [CSP.NONE],
    "base-uri": [CSP.SELF],
    "form-action": [CSP.SELF],
}
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = env_bool("DJANGO_CSRF_COOKIE_HTTPONLY", False)

# Lowercase names on purpose: Django treats uppercase module attributes as settings, and the
# deprecated EMAIL_* settings must not be defined alongside MAILERS.
email_backend = os.getenv(
    "DJANGO_EMAIL_BACKEND",
    "django.core.mail.backends.console.EmailBackend",
)
email_options = {}
# Mailers created from MAILERS reject unknown OPTIONS, so SMTP options only go to SMTP.
if email_backend == "django.core.mail.backends.smtp.EmailBackend":
    email_options = {
        "host": os.getenv("DJANGO_EMAIL_HOST", "localhost"),
        "port": env_int("DJANGO_EMAIL_PORT", 587),
        "username": os.getenv("DJANGO_EMAIL_HOST_USER", ""),
        "password": os.getenv("DJANGO_EMAIL_HOST_PASSWORD", ""),
        "use_tls": env_bool("DJANGO_EMAIL_USE_TLS", True),
        "use_ssl": env_bool("DJANGO_EMAIL_USE_SSL", False),
        "timeout": env_int("DJANGO_EMAIL_TIMEOUT", 10),
    }
    if email_options["use_ssl"] and email_options["use_tls"]:
        raise ImproperlyConfigured(
            "DJANGO_EMAIL_USE_SSL und DJANGO_EMAIL_USE_TLS dürfen nicht gleichzeitig aktiv sein."
        )
    if not DEBUG:
        missing_email_settings = [
            name
            for name, value in {
                "DJANGO_EMAIL_HOST": email_options["host"],
                "DJANGO_EMAIL_HOST_USER": email_options["username"],
                "DJANGO_EMAIL_HOST_PASSWORD": email_options["password"],
            }.items()
            if not value or value == "change-me"
        ]
        if missing_email_settings:
            raise ImproperlyConfigured(
                f"{', '.join(missing_email_settings)} muss für SMTP in Produktion gesetzt sein."
            )

MAILERS = {"default": {"BACKEND": email_backend, "OPTIONS": email_options}}
DEFAULT_FROM_EMAIL = os.getenv("DJANGO_DEFAULT_FROM_EMAIL", "Lunora <noreply@localhost>")

# Empty by default: harmless while running locally with DEBUG=true. Set DJANGO_ADMINS
# once this is deployed with DEBUG=false and a real e-mail backend, and Django emails
# these addresses automatically on unhandled server errors.
ADMINS = env_admins("DJANGO_ADMINS")
MANAGERS = ADMINS
SERVER_EMAIL = os.getenv("DJANGO_SERVER_EMAIL", DEFAULT_FROM_EMAIL)

CLOUDFLARE_TURNSTILE_REQUIRED = env_bool("CLOUDFLARE_TURNSTILE_REQUIRED", not DEBUG)
CLOUDFLARE_TURNSTILE_SITE_KEY = os.getenv("CLOUDFLARE_TURNSTILE_SITE_KEY", "").strip()
CLOUDFLARE_TURNSTILE_SECRET_KEY = os.getenv("CLOUDFLARE_TURNSTILE_SECRET_KEY", "").strip()
CLOUDFLARE_TURNSTILE_EXPECTED_HOSTNAME = os.getenv("CLOUDFLARE_TURNSTILE_EXPECTED_HOSTNAME", "").strip()
CLOUDFLARE_TURNSTILE_TIMEOUT = env_int("CLOUDFLARE_TURNSTILE_TIMEOUT", 5)

if CLOUDFLARE_TURNSTILE_REQUIRED:
    missing_turnstile_settings = [
        name
        for name, value in {
            "CLOUDFLARE_TURNSTILE_SITE_KEY": CLOUDFLARE_TURNSTILE_SITE_KEY,
            "CLOUDFLARE_TURNSTILE_SECRET_KEY": CLOUDFLARE_TURNSTILE_SECRET_KEY,
            "CLOUDFLARE_TURNSTILE_EXPECTED_HOSTNAME": CLOUDFLARE_TURNSTILE_EXPECTED_HOSTNAME,
        }.items()
        if not value or value == "change-me"
    ]
    if missing_turnstile_settings:
        raise ImproperlyConfigured(
            f"{', '.join(missing_turnstile_settings)} muss für die geschützte Registrierung gesetzt sein."
        )


def _skip_disabled_feature_response(record):
    # 503 in this app only ever means "feature disabled" (see disabled_feature_response) -
    # expected, routine traffic, not a server error worth paging an admin about.
    return getattr(record, "status_code", None) != 503


LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "require_debug_false": {"()": "django.utils.log.RequireDebugFalse"},
        "skip_disabled_feature_response": {
            "()": "django.utils.log.CallbackFilter",
            "callback": _skip_disabled_feature_response,
        },
    },
    "handlers": {
        "console": {
            "level": "WARNING",
            "class": "logging.StreamHandler",
        },
        "mail_admins": {
            "level": "ERROR",
            "filters": ["require_debug_false", "skip_disabled_feature_response"],
            "class": "django.utils.log.AdminEmailHandler",
        },
    },
    "loggers": {
        "django": {
            "handlers": ["console", "mail_admins"],
            "level": "INFO",
            "propagate": False,
        },
        # Warnings from Lunora's own services (Turnstile, Web Push, notifications) reach the journal.
        "app": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
    },
}

LUNORA_AUTOMATION_INTERVAL_SECONDS = env_int("LUNORA_AUTOMATION_INTERVAL_SECONDS", 60)
# /healthz/ reports 503 while the run_automations loop hasn't finished a pass recently; off in
# development, where the loop usually isn't running.
LUNORA_HEALTH_REQUIRE_AUTOMATIONS = env_bool("LUNORA_HEALTH_REQUIRE_AUTOMATIONS", not DEBUG)
LUNORA_WEEKLY_SUMMARY_HOUR = env_int("LUNORA_WEEKLY_SUMMARY_HOUR", 8)
# Appended to every page title, e.g. "-dev" on the dev instance ("Anmelden • Lunora-dev").
LUNORA_TITLE_SUFFIX = os.getenv("LUNORA_TITLE_SUFFIX", "").strip()
# Name of the installed app (web manifest, home screen): "Lunora", on the dev instance "Lunora-Dev",
# so both can sit side by side on one phone.
LUNORA_APP_NAME = f"Lunora{LUNORA_TITLE_SUFFIX.title()}"
# A suffixed instance (dev) gets the app icons with the "DEV" badge (scripts/make-dev-icons.py).
LUNORA_ICON_DIR = "img/dev" if LUNORA_TITLE_SUFFIX else "img"

WEB_PUSH_VAPID_PUBLIC_KEY = os.getenv("WEB_PUSH_VAPID_PUBLIC_KEY", "").strip()
WEB_PUSH_VAPID_PRIVATE_KEY = os.getenv("WEB_PUSH_VAPID_PRIVATE_KEY", "").strip()
WEB_PUSH_VAPID_SUBJECT = os.getenv("WEB_PUSH_VAPID_SUBJECT", "").strip()
WEB_PUSH_ALLOWED_ENDPOINT_HOSTS = env_list(
    "WEB_PUSH_ALLOWED_ENDPOINT_HOSTS",
    "fcm.googleapis.com,updates.push.services.mozilla.com,notify.windows.com,push.apple.com",
)
WEB_PUSH_TTL_SECONDS = env_int("WEB_PUSH_TTL_SECONDS", 600)
WEB_PUSH_TIMEOUT_SECONDS = env_int("WEB_PUSH_TIMEOUT_SECONDS", 10)
WEB_PUSH_MAX_ATTEMPTS = env_int("WEB_PUSH_MAX_ATTEMPTS", 5)
if WEB_PUSH_TTL_SECONDS <= 0 or WEB_PUSH_TIMEOUT_SECONDS <= 0 or WEB_PUSH_MAX_ATTEMPTS <= 0:
    raise ImproperlyConfigured(
        "WEB_PUSH_TTL_SECONDS, WEB_PUSH_TIMEOUT_SECONDS und WEB_PUSH_MAX_ATTEMPTS müssen größer als 0 sein."
    )
WEB_PUSH_ENABLED = bool(WEB_PUSH_VAPID_PUBLIC_KEY and WEB_PUSH_VAPID_PRIVATE_KEY and WEB_PUSH_VAPID_SUBJECT)
if (
    any((WEB_PUSH_VAPID_PUBLIC_KEY, WEB_PUSH_VAPID_PRIVATE_KEY, WEB_PUSH_VAPID_SUBJECT))
    and not WEB_PUSH_ENABLED
):
    raise ImproperlyConfigured(
        "WEB_PUSH_VAPID_PUBLIC_KEY, WEB_PUSH_VAPID_PRIVATE_KEY und "
        "WEB_PUSH_VAPID_SUBJECT müssen gemeinsam gesetzt werden."
    )
if WEB_PUSH_VAPID_SUBJECT and not WEB_PUSH_VAPID_SUBJECT.startswith(("mailto:", "https://")):
    raise ImproperlyConfigured("WEB_PUSH_VAPID_SUBJECT muss mit mailto: oder https:// beginnen.")

if env_bool("DJANGO_USE_X_FORWARDED_PROTO", False):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_HOST = env_bool("DJANGO_USE_X_FORWARDED_HOST", False)
# Header carrying the real client IP for the audit log when Lunora sits behind a trusted proxy,
# e.g. "CF-Connecting-IP" behind Cloudflare. Empty: REMOTE_ADDR. Only set it when every request
# passes that proxy, otherwise clients can fake their address.
LUNORA_CLIENT_IP_HEADER = os.environ.get("LUNORA_CLIENT_IP_HEADER", "").strip()

# Sign-in through the central Keycloak realm (app/services/oidc.py); on when issuer, client ID and
# secret are set. OIDC_REQUIRED_GROUP limits it to one Keycloak group (dev instance: dev-access).
OIDC_ISSUER = os.environ.get("OIDC_ISSUER", "").strip().rstrip("/")
OIDC_CLIENT_ID = os.environ.get("OIDC_CLIENT_ID", "").strip()
OIDC_CLIENT_SECRET = os.environ.get("OIDC_CLIENT_SECRET", "").strip()
OIDC_REQUIRED_GROUP = os.environ.get("OIDC_REQUIRED_GROUP", "").strip()
# Keycloak only: password and passkey sign-in stay open to admins as a break-glass login;
# registration and password reset are off (accounts come from Keycloak invites).
OIDC_ONLY = env_bool("OIDC_ONLY", False)
if OIDC_ISSUER:
    # Logout answers the POST /logout/ with a redirect to Keycloak, and browsers apply the page's
    # form-action to that redirect too, so the Keycloak origin must be allowed there.
    _oidc_issuer = urlsplit(OIDC_ISSUER)
    SECURE_CSP["form-action"].append(f"{_oidc_issuer.scheme}://{_oidc_issuer.netloc}")

# MCP endpoint for AI assistants (app/services/assistant_access.py): Keycloak client IDs whose access
# tokens it accepts (the token's `azp`), e.g. "lunora-mcp". Empty: the endpoint is off (404).
LUNORA_MCP_CLIENT_IDS = env_list("LUNORA_MCP_CLIENT_IDS")

# Start pages that may show the signed-in user's overview and quick search (app/views/portal_views.py).
# They read it with the user's own session cookie, so only list pages you run yourself.
LUNORA_PORTAL_ORIGINS = env_list("LUNORA_PORTAL_ORIGINS")

# eBay Browse API keys (app/services/ebay_api.py) for wish list items from eBay, which refuses
# automated page requests. App ID and Cert ID of a "Production" keyset on developer.ebay.com.
LUNORA_EBAY_CLIENT_ID = os.getenv("LUNORA_EBAY_CLIENT_ID", "").strip()
LUNORA_EBAY_CLIENT_SECRET = os.getenv("LUNORA_EBAY_CLIENT_SECRET", "").strip()

# Cloudflare Workers AI (app/services/ticket_summary.py) for the on-demand ticket summary (LUNORA-172).
# Free daily allocation; without account ID and API token ("Workers AI" token) the button stays hidden.
CLOUDFLARE_AI_ACCOUNT_ID = os.getenv("CLOUDFLARE_AI_ACCOUNT_ID", "").strip()
CLOUDFLARE_AI_API_TOKEN = os.getenv("CLOUDFLARE_AI_API_TOKEN", "").strip()
CLOUDFLARE_AI_MODEL = os.getenv("CLOUDFLARE_AI_MODEL", "@cf/meta/llama-3.3-70b-instruct-fp8-fast").strip()
CLOUDFLARE_AI_TIMEOUT = env_int("CLOUDFLARE_AI_TIMEOUT", 30)
# The AI chat (app/services/ai_chat.py, LUNORA-185) on the same account. The model must support tool
# calls. The chat stops for the day after this many neurons (10,000 a day are free per account, shared
# with the ticket summary and the dev instance), so it never costs anything.
CLOUDFLARE_AI_CHAT_MODEL = os.getenv("CLOUDFLARE_AI_CHAT_MODEL", "@cf/zai-org/glm-4.7-flash").strip()
# Used instead when the conversation holds pictures: vision and tool calls (LUNORA-189).
CLOUDFLARE_AI_VISION_MODEL = os.getenv("CLOUDFLARE_AI_VISION_MODEL", "@cf/google/gemma-4-26b-a4b-it").strip()
CLOUDFLARE_AI_CHAT_DAILY_NEURONS = env_int("CLOUDFLARE_AI_CHAT_DAILY_NEURONS", 4500)

# Google Calendar OAuth2 (app/services/google_calendar.py): lets users connect their Google
# account to create events directly in writable Google calendars from Lunora.
GOOGLE_CALENDAR_CLIENT_ID = os.getenv("GOOGLE_CALENDAR_CLIENT_ID", "").strip()
GOOGLE_CALENDAR_CLIENT_SECRET = os.getenv("GOOGLE_CALENDAR_CLIENT_SECRET", "").strip()

# Weather API settings are kept server-side so browser code never exposes keys.
WEATHER_API_KEY = os.getenv("OPENWEATHER_API_KEY") or os.getenv("WEATHER_API_KEY", "")
WEATHER_API_BASE_URL = os.getenv(
    "OPENWEATHER_API_BASE_URL",
    "https://api.openweathermap.org/data/2.5",
)
WEATHER_GEO_API_BASE_URL = os.getenv(
    "OPENWEATHER_GEO_API_BASE_URL",
    "https://api.openweathermap.org/geo/1.0",
)
WEATHER_TILE_BASE_URL = os.getenv(
    "OPENWEATHER_TILE_BASE_URL",
    "https://tile.openweathermap.org/map",
)
WEATHER_DEFAULT_CITY = os.getenv("WEATHER_DEFAULT_CITY", "Bünde,de")
WEATHER_CACHE_SECONDS = env_int("WEATHER_CACHE_SECONDS", 600)
