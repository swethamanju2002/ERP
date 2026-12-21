"""Errors2Experts ERP settings. All secrets come from environment variables."""
import os
import sys
from pathlib import Path

from celery.schedules import crontab
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

try:  # optional .env support
    from dotenv import load_dotenv

    load_dotenv(BASE_DIR / ".env")
except ImportError:  # pragma: no cover
    pass


def env_bool(name, default=False):
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


DEBUG = env_bool("DJANGO_DEBUG", True)
TESTING = "test" in sys.argv

_DEV_KEY = "insecure-dev-key-change-me"
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", _DEV_KEY)
if not DEBUG and SECRET_KEY == _DEV_KEY and not TESTING:
    raise ImproperlyConfigured("Set DJANGO_SECRET_KEY when DJANGO_DEBUG is False.")

raw_hosts = os.getenv("DJANGO_ALLOWED_HOSTS") or os.getenv("ALLOWED_HOSTS")
if raw_hosts:
    ALLOWED_HOSTS = [h.strip() for h in raw_hosts.split(",") if h.strip()]
else:
    ALLOWED_HOSTS = ["127.0.0.1", "localhost", "swethag.pythonanywhere.com"]
CSRF_TRUSTED_ORIGINS = [
    f"https://{h}" for h in ALLOWED_HOSTS if h not in ("127.0.0.1", "localhost")
]SITE_URL = os.getenv("SITE_URL", "http://127.0.0.1:8000").rstrip("/")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "core",
    "accounts",
    "admissions",
    "finance",
    "invoices",
    "emi",
    "targets",
    "reports",
    "hr",
    "taskboard",
    "learning",
    "leads",
    "marketing",
    "meetings",
    "recordings",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "accounts.middleware.ActiveRoleMiddleware",
    "accounts.middleware.ForcePasswordChangeMiddleware",
    "hr.middleware.PresenceMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context.erp_context",
            ],
        },
    },
]

# ---------------------------------------------------------------- Database
if os.getenv("DB_ENGINE", "").lower() in ("postgres", "postgresql"):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.getenv("DB_NAME", "e2e_erp"),
            "USER": os.getenv("DB_USER", "e2e_user"),
            "PASSWORD": os.getenv("DB_PASSWORD", ""),
            "HOST": os.getenv("DB_HOST", "127.0.0.1"),
            "PORT": os.getenv("DB_PORT", "5432"),
            "CONN_MAX_AGE": 60,
        }
    }
else:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}}

# -------------------------------------------------------------------- Auth
AUTH_USER_MODEL = "accounts.User"
LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "core:home"
LOGOUT_REDIRECT_URL = "accounts:login"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
PASSWORD_HASHERS = ["django.contrib.auth.hashers.PBKDF2PasswordHasher", "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher"]
if TESTING:
    PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

PASSWORD_RESET_TIMEOUT = 60 * 60  # reset links expire after 1 hour

# Login rate limiting (see accounts.views.RateLimitedLoginView)
LOGIN_MAX_ATTEMPTS = 5
LOGIN_LOCKOUT_SECONDS = 15 * 60
TRUST_PROXY_HEADERS = env_bool("TRUST_PROXY_HEADERS", False)

# ------------------------------------------------------------ Localisation
LANGUAGE_CODE = "en-in"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True

# ------------------------------------------------------------- Static/files
STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}
# Sensitive files (payment proofs, invoices, archives) live OUTSIDE any web-served directory
# and are only streamed through permission-checked views.
PRIVATE_MEDIA_ROOT = Path(os.getenv("PRIVATE_MEDIA_ROOT", BASE_DIR / "private_media"))
if TESTING:  # tests never write into the real private storage
    import tempfile

    PRIVATE_MEDIA_ROOT = Path(tempfile.mkdtemp(prefix="e2e_test_media_"))
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "5"))
DATA_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ------------------------------------------------------------------- Cache
if os.getenv("REDIS_CACHE_URL"):
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.redis.RedisCache", "LOCATION": os.getenv("REDIS_CACHE_URL")}}
else:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

# ------------------------------------------------------------------- Email
EMAIL_BACKEND = os.getenv("EMAIL_BACKEND", "django.core.mail.backends.smtp.EmailBackend")
EMAIL_HOST = os.getenv("EMAIL_HOST", "localhost")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))
EMAIL_USE_SSL = env_bool("EMAIL_USE_SSL", False)  # port 465 servers; STARTTLS (EMAIL_USE_TLS, port 587) and SSL cannot both be on
EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", True) and not EMAIL_USE_SSL
EMAIL_TIMEOUT = int(os.getenv("EMAIL_TIMEOUT", "20"))  # seconds; without it an unreachable mail server could hang a request or worker forever
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", "Errors2Experts <noreply@example.com>")
EMAIL_MAX_ATTEMPTS = 5

# ------------------------------------------------------------------ Celery
CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL", "")
if CELERY_BROKER_URL and not TESTING:
    CELERY_TASK_ALWAYS_EAGER = False
else:
    # No Redis needed in development/tests: tasks run immediately in-process.
    CELERY_BROKER_URL = "memory://"
    CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = False
CELERY_TIMEZONE = TIME_ZONE
CELERY_ENABLE_UTC = False
CELERY_BEAT_SCHEDULE = {
    "emi-reminders-daily": {"task": "emi.tasks.process_emi_reminders", "schedule": crontab(hour=9, minute=0)},
    "emi-status-refresh": {"task": "emi.tasks.refresh_installment_statuses", "schedule": crontab(hour=0, minute=30)},
    "targets-evaluate-daily": {"task": "targets.tasks.evaluate_targets_task", "schedule": crontab(hour=18, minute=0)},
    "monthly-archive": {"task": "reports.tasks.monthly_archive_task", "schedule": crontab(day_of_month=1, hour=6, minute=0)},
    "task-overdue-notices": {"task": "taskboard.tasks.overdue_notices_task", "schedule": crontab(hour=9, minute=0)},
    "marketing-daily": {"task": "marketing.tasks.daily_task", "schedule": crontab(hour=8, minute=45)},
    "marketing-reminders": {"task": "marketing.tasks.marketing_reminders_task", "schedule": crontab(hour=9, minute=30)},
    "lead-followup-digests": {"task": "leads.tasks.followup_digest_task", "schedule": crontab(hour=8, minute=30)},
    "close-stale-attendance": {"task": "hr.tasks.close_stale_sessions_task", "schedule": crontab(hour=23, minute=55)},
    "meeting-reminders": {"task": "meetings.tasks.meeting_reminders_task", "schedule": crontab(minute="*/5")},
    "lunch-alerts": {"task": "hr.tasks.lunch_alerts_task", "schedule": crontab(minute="*/5")},
    "student-absence-check": {"task": "learning.tasks.absence_check_task", "schedule": crontab(hour=10, minute=30)},
    "recordings-monthly-archive": {"task": "recordings.tasks.monthly_archive_task", "schedule": crontab(day_of_month=1, hour=2, minute=30)},
    "recordings-retention": {"task": "recordings.tasks.retention_task", "schedule": crontab(hour=3, minute=30)},
    "retry-failed-emails": {"task": "core.tasks.retry_failed_emails", "schedule": crontab(minute="*/15")},
    "internship-reminders": {"task": "accounts.tasks.internship_reminders_task", "schedule": crontab(hour=9, minute=15)},
}


# ---------------------------------------------------------------- Security
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_AGE = 60 * 60 * 8
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
CSRF_COOKIE_HTTPONLY = False
X_FRAME_OPTIONS = "DENY"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
if not DEBUG and not TESTING:
    SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", True)
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    if env_bool("BEHIND_PROXY_SSL", True):
        SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "INFO"},
}
