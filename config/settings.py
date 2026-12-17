import os
import sys
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env(name, default=None):
    return os.environ.get(name, default)


def env_bool(name, default=False):
    return str(os.environ.get(name, str(default))).strip().lower() in ("1", "true", "yes", "on")


def env_list(name, default=""):
    return [x.strip() for x in os.environ.get(name, default).split(",") if x.strip()]


DEBUG = env_bool("DJANGO_DEBUG", False)
# `manage.py generate_keys` must work before any secrets exist (it is what creates them)
KEYGEN = len(sys.argv) > 1 and sys.argv[1] == "generate_keys"

SECRET_KEY = env("DJANGO_SECRET_KEY")
if not SECRET_KEY:
    if DEBUG or KEYGEN:
        SECRET_KEY = "dev-only-insecure-secret-key-change-me"
    else:
        raise ImproperlyConfigured("DJANGO_SECRET_KEY is required (see .env.example)")

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1" if DEBUG else "")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS", "")

# ---- Encryption -----------------------------------------------------------
FIELD_ENCRYPTION_KEYS = env_list("FIELD_ENCRYPTION_KEYS", "")
BLIND_INDEX_KEY = env("BLIND_INDEX_KEY", "")
BACKUP_ENCRYPTION_KEY = env("BACKUP_ENCRYPTION_KEY", "")
if (DEBUG or KEYGEN) and not FIELD_ENCRYPTION_KEYS:
    # Deterministic dev-only key so `runserver` works out of the box. NEVER use in production.
    FIELD_ENCRYPTION_KEYS = ["Zm9yLWRldi1vbmx5LWRvLW5vdC11c2UtaW4tcHJvZCE="]
if (DEBUG or KEYGEN) and not BLIND_INDEX_KEY:
    BLIND_INDEX_KEY = "dev-only-blind-index-key"
if not DEBUG and not KEYGEN and (not FIELD_ENCRYPTION_KEYS or not BLIND_INDEX_KEY):
    raise ImproperlyConfigured("FIELD_ENCRYPTION_KEYS and BLIND_INDEX_KEY are required. Run: python manage.py generate_keys")

# ---- Apps -----------------------------------------------------------------
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "axes",
    "accounts",
    "crm",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "axes.middleware.AxesMiddleware",
    "crm.middleware.CurrentRequestMiddleware",
    "accounts.middleware.Require2FAMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "crm.context_processors.institute",
            ],
        },
    },
]

# ---- Database -------------------------------------------------------------
DATABASES = {
    "default": dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
        conn_max_age=60,
    )
}
if DATABASES["default"]["ENGINE"].endswith("sqlite3"):
    # wait for a busy database instead of failing at once (several staff saving at the same moment)
    DATABASES["default"].setdefault("OPTIONS", {})["timeout"] = 20
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ---- Auth & security ------------------------------------------------------
AUTH_USER_MODEL = "accounts.User"
AUTHENTICATION_BACKENDS = [
    "axes.backends.AxesStandaloneBackend",
    "django.contrib.auth.backends.ModelBackend",
]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]
try:  # argon2 is optional; fall back to Django's default PBKDF2
    import argon2  # noqa: F401
except ImportError:
    PASSWORD_HASHERS = ["django.contrib.auth.hashers.PBKDF2PasswordHasher"]

LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "crm:dashboard"
LOGOUT_REDIRECT_URL = "accounts:login"

# Lock out brute force: 5 failures -> 1 hour lock for that IP+username
AXES_FAILURE_LIMIT = int(env("AXES_FAILURE_LIMIT", "5"))
AXES_COOLOFF_TIME = 1
AXES_RESET_ON_SUCCESS = True
AXES_LOCKOUT_PARAMETERS = [["ip_address", "username"]]
AXES_IPWARE_PROXY_COUNT = int(env("PROXY_COUNT", "1"))  # 0 = nothing in front of the app (cPanel), 1 = nginx / Cloudflare
# With no proxy, never trust X-Forwarded-For: a client could fake it to dodge the lock-out.
AXES_IPWARE_META_PRECEDENCE_ORDER = (("HTTP_X_FORWARDED_FOR", "REMOTE_ADDR") if AXES_IPWARE_PROXY_COUNT
                                     else ("REMOTE_ADDR",))
AXES_ENABLED = env_bool("AXES_ENABLED", True)

REQUIRE_2FA = env_bool("REQUIRE_2FA", not DEBUG)
TWO_FACTOR_ISSUER = "ISTN CRM"

SESSION_COOKIE_AGE = int(env("SESSION_IDLE_MINUTES", "30")) * 60  # idle timeout
SESSION_SAVE_EVERY_REQUEST = True
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

if not DEBUG:
    SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", True)
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = int(env("SECURE_HSTS_SECONDS", "31536000"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = False

ADMIN_URL = env("ADMIN_URL", "manage-admin/").strip("/") + "/"

# ---- i18n -----------------------------------------------------------------
LANGUAGE_CODE = "en"
TIME_ZONE = "Asia/Kathmandu"
USE_I18N = True
USE_TZ = True

# ---- Static ---------------------------------------------------------------
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"
                    if not DEBUG else "django.contrib.staticfiles.storage.StaticFilesStorage"},
}

# ---- Institute details (shown on receipts / messages) ---------------------
INSTITUTE_NAME = env("INSTITUTE_NAME", "IT Skills Training Nepal")
INSTITUTE_SHORT = env("INSTITUTE_SHORT", "ISTN")
INSTITUTE_ADDRESS = env("INSTITUTE_ADDRESS", "Gairidhara, Kathmandu, Nepal")
INSTITUTE_PAN = env("INSTITUTE_PAN", "153502101")
INSTITUTE_PHONE = env("INSTITUTE_PHONE", "")
INSTITUTE_EMAIL = env("INSTITUTE_EMAIL", "")
INSTITUTE_WEBSITE = env("INSTITUTE_WEBSITE", "itskillstrainingnp.com")
# Shown on bills that still have a balance. Separate lines with |   e.g. "eSewa / Khalti: 98XXXXXXXX | Bank: ..."
INSTITUTE_PAYMENT_INFO = env("INSTITUTE_PAYMENT_INFO", "")

# ---- WhatsApp Cloud API ---------------------------------------------------
WHATSAPP_TOKEN = env("WHATSAPP_TOKEN", "")
WHATSAPP_PHONE_NUMBER_ID = env("WHATSAPP_PHONE_NUMBER_ID", "")
WHATSAPP_API_VERSION = env("WHATSAPP_API_VERSION", "v21.0")
WHATSAPP_FEE_TEMPLATE = env("WHATSAPP_FEE_TEMPLATE", "fee_reminder")
WHATSAPP_OVERDUE_TEMPLATE = env("WHATSAPP_OVERDUE_TEMPLATE", "fee_overdue")
WHATSAPP_TEMPLATE_LANG = env("WHATSAPP_TEMPLATE_LANG", "en")
WHATSAPP_VERIFY_TOKEN = env("WHATSAPP_VERIFY_TOKEN", "")
WHATSAPP_APP_SECRET = env("WHATSAPP_APP_SECRET", "")
# days relative to due date on which an automatic reminder is due (negative = before)
REMINDER_OFFSETS = sorted(int(x) for x in env_list("REMINDER_OFFSETS", "-3,0,3,7,14"))
REMINDER_MIN_GAP_DAYS = int(env("REMINDER_MIN_GAP_DAYS", "2"))

# ---- Lead capture API (website form / Make.com / n8n) ---------------------
LEAD_API_KEY = env("LEAD_API_KEY", "")

# ---- Voice commands -------------------------------------------------------
VOICE_LLM_PROVIDER = env("VOICE_LLM_PROVIDER", "rules")  # gemini | anthropic | rules
GEMINI_API_KEY = env("GEMINI_API_KEY", "")
GEMINI_MODEL = env("GEMINI_MODEL", "gemini-2.5-flash")
ANTHROPIC_API_KEY = env("ANTHROPIC_API_KEY", "")
ANTHROPIC_MODEL = env("ANTHROPIC_MODEL", "claude-haiku-5-5")
VOICE_PREVIEW_TTL_MINUTES = 10

# ---- Backups --------------------------------------------------------------
BACKUP_DIR = Path(env("BACKUP_DIR", str(BASE_DIR / "backups")))
BACKUP_COPY_DIR = env("BACKUP_COPY_DIR", "")          # e.g. a Google Drive synced folder
BACKUP_RCLONE_REMOTE = env("BACKUP_RCLONE_REMOTE", "")  # e.g. gdrive:istn-backups

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", "INFO")},
}
