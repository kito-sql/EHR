"""
Django settings. Everything environment-specific comes from environment variables
(see .env.example). There is a single settings file on purpose: fewer places to look.
"""

from __future__ import annotations

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.utils.translation import gettext_lazy as _

BASE_DIR = Path(__file__).resolve().parent.parent


def env(name: str, default: str | None = None, *, required: bool = False) -> str:
    value = os.environ.get(name, default)
    if required and not value:
        raise ImproperlyConfigured(f"Environment variable {name} is required.")
    return value or ""


def env_bool(name: str, default: bool = False) -> bool:
    return env(name, "1" if default else "0").strip().lower() in {"1", "true", "yes", "on"}


def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in env(name, default).split(",") if item.strip()]


# --- Core -----------------------------------------------------------------------------------

DEBUG = env_bool("DJANGO_DEBUG", False)
SECRET_KEY = env("DJANGO_SECRET_KEY", required=True)
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")
ADMIN_URL = env("DJANGO_ADMIN_URL", "staff/")

INSTALLED_APPS = [
    "core.admin_apps.ClinicAdminConfig",  # replaces django.contrib.admin (custom site, optional 2FA)
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    "django_otp",
    "django_otp.plugins.otp_totp",
    # Project apps
    "core",
    "audit",
    "patients",
    "scheduling",
    "booking",
    "messaging",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django_otp.middleware.OTPMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "core.middleware.ContentSecurityPolicyMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
AUTH_USER_MODEL = "core.User"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.template.context_processors.i18n",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.clinic",
            ],
        },
    },
]

# --- Database (PostgreSQL only: the double-booking guard relies on it) -----------------------

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env("POSTGRES_DB", "clinic"),
        "USER": env("POSTGRES_USER", "clinic"),
        "PASSWORD": env("POSTGRES_PASSWORD"),
        "HOST": env("POSTGRES_HOST", "db"),
        "PORT": env("POSTGRES_PORT", "5432"),
        "CONN_MAX_AGE": 60,
        "CONN_HEALTH_CHECKS": True,
    }
}

# Database-backed cache: used for rate limiting. No Redis needed.
# Create the table once with: python manage.py createcachetable
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "django_cache",
    }
}

# --- Auth ------------------------------------------------------------------------------------

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LOGIN_URL = f"/{ADMIN_URL}login/"
STAFF_2FA_REQUIRED_GROUPS = env_list("STAFF_2FA_REQUIRED_GROUPS")
OTP_TOTP_ISSUER = "Clinic booking"

# --- i18n / time -----------------------------------------------------------------------------

LANGUAGE_CODE = "fr"
LANGUAGES = [
    ("fr", _("French")),
    ("ar", _("Arabic")),
    ("en", _("English")),
]
LOCALE_PATHS = [BASE_DIR / "locale"]
USE_I18N = True
USE_TZ = True
TIME_ZONE = "Africa/Tunis"

# Tunisian mobile number prefixes (first digit of the 8-digit national number).
# Adjust here if operators open new ranges.
TN_MOBILE_PREFIXES = env("TN_MOBILE_PREFIXES", "2459")

# --- Public booking anti-abuse ----------------------------------------------------------------

MAX_UPCOMING_ONLINE_BOOKINGS_PER_PHONE = int(env("MAX_UPCOMING_ONLINE_BOOKINGS_PER_PHONE", "3"))
RATELIMIT_BOOKING_PER_IP_PER_HOUR = int(env("RATELIMIT_BOOKING_PER_IP_PER_HOUR", "10"))
RATELIMIT_LINK_PER_IP_PER_10MIN = int(env("RATELIMIT_LINK_PER_IP_PER_10MIN", "60"))
# Booking form submitted faster than this after display = a bot.
BOOKING_FORM_MIN_SECONDS = int(env("BOOKING_FORM_MIN_SECONDS", "3"))

# --- Static files (served by the reverse proxy in production) -------------------------------

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

# --- Security --------------------------------------------------------------------------------

TRUST_PROXY_HEADERS = env_bool("TRUST_PROXY_HEADERS", False)
if TRUST_PROXY_HEADERS:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_AGE = 8 * 60 * 60  # one working day
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
X_FRAME_OPTIONS = "DENY"
SECURE_REFERRER_POLICY = "same-origin"
SECURE_CONTENT_TYPE_NOSNIFF = True

if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = env_bool("DJANGO_SECURE_SSL_REDIRECT", True)
    SECURE_REDIRECT_EXEMPT = [r"^healthz$"]
    SECURE_HSTS_SECONDS = int(env("DJANGO_HSTS_SECONDS", "31536000"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = False

# Content-Security-Policy (core.middleware). Only our own origin: no CDNs, fonts or trackers.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'self'; object-src 'none'"
)

# --- Logging: phone numbers are masked in every log line ------------------------------------

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"mask_phones": {"()": "core.logging.PhoneMaskFilter"}},
    "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"}},
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "plain", "filters": ["mask_phones"]},
    },
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", "INFO")},
    "loggers": {
        "django.db.backends": {"level": "WARNING"},
    },
}

# --- Messaging (SMS reminders) -----------------------------------------------------------------

# Public address of the site, used in links inside SMS (no trailing slash).
PUBLIC_BASE_URL = env("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/")

# Channel name -> class. "sms" uses SMS_BACKEND: "console" (development, nothing is sent) or "http".
_SMS_BACKENDS = {
    "console": "messaging.channels.console.ConsoleChannel",
    "http": "messaging.channels.http_sms.HttpSmsChannel",
}
SMS_BACKEND = env("SMS_BACKEND", "console")
if SMS_BACKEND not in _SMS_BACKENDS:
    raise ImproperlyConfigured(f"SMS_BACKEND must be one of {sorted(_SMS_BACKENDS)}")
MESSAGE_CHANNELS = {
    "sms": _SMS_BACKENDS[SMS_BACKEND],
    "whatsapp": "messaging.channels.whatsapp.WhatsAppChannel",
}
SMS_CONSOLE_SHOW_BODY = env_bool("SMS_CONSOLE_SHOW_BODY", False)  # dev only, needs DEBUG too

SMS_HTTP = {
    "URL": env("SMS_HTTP_URL"),
    "FORMAT": env("SMS_HTTP_FORMAT", "json"),
    "AUTH_HEADER": env("SMS_HTTP_AUTH_HEADER"),
    "AUTH_VALUE": env("SMS_HTTP_AUTH_VALUE"),
    "FIELD_TO": env("SMS_HTTP_FIELD_TO", "to"),
    "FIELD_TEXT": env("SMS_HTTP_FIELD_TEXT", "text"),
    "FIELD_SENDER": env("SMS_HTTP_FIELD_SENDER", "from"),
    "SENDER_ID": env("SMS_SENDER_ID"),
    "FIELD_REF": env("SMS_HTTP_FIELD_REF", "reference"),
    "TO_FORMAT": env("SMS_HTTP_TO_FORMAT", "e164"),
    "RESPONSE_ID": env("SMS_HTTP_RESPONSE_ID", "message_id"),
    "TIMEOUT": int(env("SMS_HTTP_TIMEOUT", "15")),
}

# Delivery reports from the gateway: /hooks/sms-status/<SECRET>/
SMS_WEBHOOK = {
    "SECRET": env("SMS_WEBHOOK_SECRET"),
    "ID_FIELD": env("SMS_WEBHOOK_ID_FIELD", "message_id"),
    "STATUS_FIELD": env("SMS_WEBHOOK_STATUS_FIELD", "status"),
    "DELIVERED": [s.lower() for s in env_list("SMS_WEBHOOK_DELIVERED", "delivered,delivrd,success")],
    "FAILED": [s.lower() for s in env_list("SMS_WEBHOOK_FAILED", "failed,undelivered,undeliv,rejected,rejectd,expired")],
}

# /healthz reports the dispatcher as stale if it has not completed a run for this long.
DISPATCHER_STALE_MINUTES = int(env("DISPATCHER_STALE_MINUTES", "15"))
