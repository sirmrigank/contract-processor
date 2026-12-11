from pathlib import Path

from config.env import env_bool, env_float, env_int, env_list, env_str

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = env_str("DJANGO_SECRET_KEY", "insecure-dev-key-do-not-use-in-prod")
DEBUG = env_bool("DJANGO_DEBUG", default=True)
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "django_filters",
    "drf_spectacular",
    "batches",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------
if env_str("DJANGO_TEST_SQLITE") == "1":
    # Fast in-memory DB for local unit tests that don't need real Postgres
    # semantics (row locking tests use the real Postgres service instead).
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": ":memory:",
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": env_str("POSTGRES_DB", "contractproc"),
            "USER": env_str("POSTGRES_USER", "contractproc"),
            "PASSWORD": env_str("POSTGRES_PASSWORD", "contractproc"),
            "HOST": env_str("POSTGRES_HOST", "localhost"),
            "PORT": env_str("POSTGRES_PORT", "5432"),
            "CONN_MAX_AGE": env_int("DB_CONN_MAX_AGE", 60),
            "OPTIONS": {
                "connect_timeout": 5,
            },
        }
    }

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --------------------------------------------------------------------------
# I18N / static
# --------------------------------------------------------------------------
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"

# --------------------------------------------------------------------------
# Storage (document files)
# --------------------------------------------------------------------------
MEDIA_ROOT = env_str("MEDIA_ROOT", str(BASE_DIR / "media"))
MEDIA_URL = "media/"
STORAGE_BACKEND = env_str("STORAGE_BACKEND", "local")  # local | s3 (future)

# --------------------------------------------------------------------------
# DRF / OpenAPI
# --------------------------------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_PAGINATION_CLASS": "batches.pagination.BoundedPageNumberPagination",
    "PAGE_SIZE": 50,
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ],
    "EXCEPTION_HANDLER": "batches.exceptions.api_exception_handler",
    "DEFAULT_THROTTLE_CLASSES": [],
}

SPECTACULAR_SETTINGS = {
    "TITLE": "Bulk Contract Document Processing API",
    "DESCRIPTION": (
        "APIs for uploading batches of contract documents, tracking async "
        "extraction progress and reviewing extracted findings."
    ),
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
}

# --------------------------------------------------------------------------
# Celery
# --------------------------------------------------------------------------
CELERY_BROKER_URL = env_str("CELERY_BROKER_URL", "redis://localhost:6379/0")
CELERY_RESULT_BACKEND = env_str("CELERY_RESULT_BACKEND", "redis://localhost:6379/1")
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = TIME_ZONE
# acks_late + reject_on_worker_lost: a worker that crashes/is killed mid-task
# redelivers the task to another worker instead of silently dropping it.
# This is what gives us "at-least-once" execution; exactly-once is then
# enforced at the data layer (see batches/services, idempotent task bodies).
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_TASK_SOFT_TIME_LIMIT = env_int("CELERY_TASK_SOFT_TIME_LIMIT", 60)
CELERY_TASK_TIME_LIMIT = env_int("CELERY_TASK_TIME_LIMIT", 90)
CELERY_TASK_MAX_RETRIES = env_int("CELERY_TASK_MAX_RETRIES", 5)
CELERY_WORKER_CONCURRENCY = env_int("CELERY_WORKER_CONCURRENCY", 4)

CELERY_BEAT_SCHEDULE = {
    "recover-stuck-documents": {
        "task": "batches.tasks.recover_stuck_documents",
        "schedule": 60.0,  # every minute
    },
}

# --------------------------------------------------------------------------
# Batch / document limits (fixed constraints from the assignment, made
# configurable rather than hardcoded so they can be tuned per environment)
# --------------------------------------------------------------------------
MAX_DOCUMENTS_PER_BATCH = env_int("MAX_DOCUMENTS_PER_BATCH", 1000)
MAX_DOCUMENT_SIZE_BYTES = env_int("MAX_DOCUMENT_SIZE_BYTES", 15 * 1024 * 1024)
ALLOWED_DOCUMENT_EXTENSIONS = tuple(
    ext.lower()
    for ext in env_list("ALLOWED_DOCUMENT_EXTENSIONS", default=[".pdf", ".docx", ".txt"])
)
ZIP_MAX_UNCOMPRESSED_BYTES = env_int("ZIP_MAX_UNCOMPRESSED_BYTES", 2 * 1024 * 1024 * 1024)
ZIP_MAX_COMPRESSION_RATIO = env_int("ZIP_MAX_COMPRESSION_RATIO", 100)

# --------------------------------------------------------------------------
# Recovery thresholds
# --------------------------------------------------------------------------
STUCK_PROCESSING_THRESHOLD_MINUTES = env_int("STUCK_PROCESSING_THRESHOLD_MINUTES", 15)
STUCK_PENDING_THRESHOLD_MINUTES = env_int("STUCK_PENDING_THRESHOLD_MINUTES", 5)

# --------------------------------------------------------------------------
# Mocked extraction service tuning (so demos/tests can exercise retry paths)
# --------------------------------------------------------------------------
EXTRACTION_TRANSIENT_FAILURE_RATE = env_float("EXTRACTION_TRANSIENT_FAILURE_RATE", 0.1)
EXTRACTION_PERMANENT_FAILURE_RATE = env_float("EXTRACTION_PERMANENT_FAILURE_RATE", 0.02)
EXTRACTION_MIN_LATENCY_SECONDS = env_float("EXTRACTION_MIN_LATENCY_SECONDS", 0)
EXTRACTION_MAX_LATENCY_SECONDS = env_float("EXTRACTION_MAX_LATENCY_SECONDS", 0)

# --------------------------------------------------------------------------
# Logging — structured-ish (key=value) so logs are greppable in prod.
# --------------------------------------------------------------------------
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "structured": {
            "format": (
                "ts=%(asctime)s level=%(levelname)s logger=%(name)s "
                "msg=%(message)s"
            ),
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "structured",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": env_str("DJANGO_LOG_LEVEL", "INFO"),
    },
    "loggers": {
        "django.db.backends": {"level": "WARNING"},
    },
}
