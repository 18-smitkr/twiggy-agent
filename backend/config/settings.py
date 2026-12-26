import os
import secrets
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {
        "genie_console": {
            "class": "logging.StreamHandler",
            "formatter": "genie_safe",
        },
    },
    "formatters": {
        "genie_safe": {
            "format": "%(levelname)s %(message)s",
        },
    },
    "loggers": {
        "twiggy.genie": {
            "handlers": ["genie_console"],
            "level": "WARNING",
            "propagate": False,
        },
    },
}

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY") or secrets.token_urlsafe(50)
DEBUG = os.environ.get("DJANGO_DEBUG", "").lower() in {"1", "true", "yes"}
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "django_filters",
    "accounts",
    "restaurants",
    "menu",
    "cart",
    "orders",
    "genie",
    "conversations.apps.ConversationsConfig",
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
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

LOCAL_EVALUATION_SQLITE_PATH = os.environ.get("LOCAL_EVALUATION_SQLITE_PATH", "").strip()

if LOCAL_EVALUATION_SQLITE_PATH:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": LOCAL_EVALUATION_SQLITE_PATH,
        }
    }
elif os.environ.get("DB_NAME"):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ["DB_NAME"],
            "USER": os.environ.get("DB_USER", ""),
            "PASSWORD": os.environ.get("DB_PASSWORD", ""),
            "HOST": os.environ.get("DB_HOST", "localhost"),
            "PORT": os.environ.get("DB_PORT", "5432"),
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }

AUTH_USER_MODEL = "accounts.User"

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

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
DELIVERY_SPEED_KMH = float(os.environ.get("DELIVERY_SPEED_KMH", "30"))
ORDER_CONFIRMATION_TTL_SECONDS = int(os.environ.get("ORDER_CONFIRMATION_TTL_SECONDS", "600"))
ORDER_HIGH_VALUE_THRESHOLD = Decimal(os.environ.get("ORDER_HIGH_VALUE_THRESHOLD", "2000.00"))
ORDER_DELIVERY_FEE = Decimal(os.environ.get("ORDER_DELIVERY_FEE", "0.00"))
ORDER_SIMULATOR_INTERVAL_SECONDS = int(
    os.environ.get("ORDER_SIMULATOR_INTERVAL_SECONDS", "30")
)
ORDER_STATUS_DURATIONS_SECONDS = {
    "PLACED": int(os.environ.get("ORDER_PLACED_AFTER_SECONDS", "60")),
    "ACCEPTED": int(os.environ.get("ORDER_ACCEPTED_AFTER_SECONDS", "300")),
    "PREPARING": int(os.environ.get("ORDER_PREPARING_AFTER_SECONDS", "600")),
    "OUT_FOR_DELIVERY": int(os.environ.get("ORDER_OUT_FOR_DELIVERY_AFTER_SECONDS", "900")),
}

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "accounts.authentication.PurposeJWTAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
        "accounts.authentication.CredentialPurposePermission",
    ],
    "DEFAULT_FILTER_BACKENDS": [
        "django_filters.rest_framework.DjangoFilterBackend",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "evaluation_token": os.environ.get("EVALUATION_TOKEN_THROTTLE_RATE", "10/min"),
    },
}
EVALUATION_TOKEN_THROTTLE_RATE = os.environ.get("EVALUATION_TOKEN_THROTTLE_RATE", "10/min")

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=15),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=1),
    "ROTATE_REFRESH_TOKENS": True,
}

MCP_ACCESS_TOKEN_LIFETIME_SECONDS = int(
    os.environ.get("MCP_ACCESS_TOKEN_LIFETIME_SECONDS", "180")
)
EXECUTION_GRANT_LIFETIME_SECONDS = int(
    os.environ.get("EXECUTION_GRANT_LIFETIME_SECONDS", "60")
)
LOCAL_EVALUATION_APP_CREDENTIALS_ENABLED = os.environ.get(
    "LOCAL_EVALUATION_APP_CREDENTIALS_ENABLED", ""
).lower() in {"1", "true", "yes"}
LOCAL_EVALUATION_DATABASE_NAME = os.environ.get(
    "LOCAL_EVALUATION_DATABASE_NAME", ""
)
DJANGO_API_BASE_URL = os.environ.get(
    "DJANGO_API_BASE_URL", "http://127.0.0.1:8000"
).strip().rstrip("/")

GEMINI_API_KEY = os.environ.get('GEMINI_API_KEY', '').strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
GEMINI_TIMEOUT_SECONDS = float(os.environ.get('GEMINI_TIMEOUT_SECONDS', '90'))
MODEL_PROVIDER = os.environ.get("MODEL_PROVIDER", "gemini").strip().lower()
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.environ.get("OPENAI_MODEL", "").strip()
OPENAI_TIMEOUT_SECONDS = float(
    os.environ.get("OPENAI_TIMEOUT_SECONDS", os.environ.get("GEMINI_TIMEOUT_SECONDS", "30"))
)
MCP_SERVER_URL = os.environ.get("MCP_SERVER_URL", "http://127.0.0.1:8001/mcp").strip()
