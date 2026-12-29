"""Validated runtime configuration for local and production Django installs."""

from __future__ import annotations

import ipaddress
import os
import secrets
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured


def _truthy(value: str | None) -> bool:
    return (value or "").strip().casefold() in {"1", "true", "yes", "on"}


def _csv(value: str | None) -> list[str]:
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def _required(env: Mapping[str, str], name: str) -> str:
    value = env.get(name, "").strip()
    if not value:
        raise ImproperlyConfigured(f"{name} must be configured.")
    return value


def _production_database(env: Mapping[str, str]) -> dict:
    engine = _required(env, "DB_ENGINE").casefold()
    if engine not in {"postgresql", "django.db.backends.postgresql"}:
        raise ImproperlyConfigured("Production requires a PostgreSQL DB_ENGINE.")
    sslmode = env.get("DB_SSLMODE", "require").strip().casefold() or "require"
    if sslmode not in {"require", "verify-ca", "verify-full"}:
        raise ImproperlyConfigured("Production PostgreSQL requires a verified TLS DB_SSLMODE.")

    raw_conn_max_age = env.get("DB_CONN_MAX_AGE", "0").strip()
    try:
        conn_max_age = int(raw_conn_max_age)
    except ValueError:
        raise ImproperlyConfigured("Production ASGI requires DB_CONN_MAX_AGE=0.") from None
    if conn_max_age != 0:
        raise ImproperlyConfigured("Production ASGI requires DB_CONN_MAX_AGE=0.")

    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": _required(env, "DB_NAME"),
        "USER": _required(env, "DB_USER"),
        "PASSWORD": _required(env, "DB_PASSWORD"),
        "HOST": _required(env, "DB_HOST"),
        "PORT": _required(env, "DB_PORT"),
        "CONN_MAX_AGE": 0,
        "OPTIONS": {"sslmode": sslmode},
    }


def _production_hosts(env: Mapping[str, str]) -> tuple[list[str], list[str]]:
    hosts = _csv(_required(env, "DJANGO_ALLOWED_HOSTS"))
    if not hosts:
        raise ImproperlyConfigured("DJANGO_ALLOWED_HOSTS must contain at least one host.")
    if "*" in hosts:
        raise ImproperlyConfigured("DJANGO_ALLOWED_HOSTS must not contain '*'.")

    origins = _csv(_required(env, "DJANGO_CSRF_TRUSTED_ORIGINS"))
    if not origins:
        raise ImproperlyConfigured(
            "DJANGO_CSRF_TRUSTED_ORIGINS must contain at least one HTTPS origin."
        )
    for origin in origins:
        parsed = urlsplit(origin)
        if parsed.scheme != "https" or not parsed.netloc or parsed.path or parsed.query or parsed.fragment:
            raise ImproperlyConfigured(
                "DJANGO_CSRF_TRUSTED_ORIGINS must contain HTTPS origins only."
            )
    return hosts, origins


def _trusted_proxy_networks(env: Mapping[str, str]) -> tuple[bool, tuple]:
    enabled = _truthy(env.get("DJANGO_TRUST_PROXY_SSL_HEADER"))
    raw_networks = _csv(env.get("DJANGO_TRUSTED_PROXY_CIDRS"))
    if enabled and not raw_networks:
        raise ImproperlyConfigured(
            "DJANGO_TRUSTED_PROXY_CIDRS is required when proxy HTTPS headers are trusted."
        )
    try:
        networks = tuple(ipaddress.ip_network(value, strict=False) for value in raw_networks)
    except ValueError:
        raise ImproperlyConfigured("DJANGO_TRUSTED_PROXY_CIDRS contains an invalid network.") from None
    return enabled, networks


def build_runtime_settings(
    env: Mapping[str, str] | None = None, *, base_dir: Path
) -> dict:
    """Return validated settings without mutating the process environment."""
    env = os.environ if env is None else env
    runtime_environment = env.get("DJANGO_ENV", "development").strip().casefold()
    if runtime_environment not in {"development", "test", "staging", "production"}:
        raise ImproperlyConfigured("DJANGO_ENV must be development, test, staging, or production.")
    production = runtime_environment in {"staging", "production"}
    requested_debug = _truthy(env.get("DJANGO_DEBUG"))

    if production:
        if requested_debug:
            raise ImproperlyConfigured("DJANGO_DEBUG must be false in production.")
        secret_key = _required(env, "DJANGO_SECRET_KEY")
        if len(secret_key) < 50 or "replace-with" in secret_key.casefold():
            raise ImproperlyConfigured("DJANGO_SECRET_KEY must be a persistent, high-entropy value.")
        if env.get("LOCAL_EVALUATION_SQLITE_PATH", "").strip():
            raise ImproperlyConfigured("LOCAL_EVALUATION_SQLITE_PATH is forbidden in production.")
        if _truthy(env.get("LOCAL_EVALUATION_APP_CREDENTIALS_ENABLED")):
            raise ImproperlyConfigured("Local evaluation credential provisioning is disabled in production.")
        hosts, csrf_origins = _production_hosts(env)
        trust_proxy, proxy_networks = _trusted_proxy_networks(env)
        database = _production_database(env)
        return {
            "environment": runtime_environment,
            "is_production": True,
            "secret_key": secret_key,
            "debug": False,
            "allowed_hosts": hosts,
            "csrf_trusted_origins": csrf_origins,
            "database": {"default": database},
            "trust_proxy_ssl_header": trust_proxy,
            "trusted_proxy_networks": proxy_networks,
            "local_evaluation_credentials_enabled": False,
            "secure_ssl_redirect": _truthy(env.get("DJANGO_SECURE_SSL_REDIRECT", "true")),
            "secure_hsts_seconds": int(env.get("DJANGO_HSTS_SECONDS", "31536000")),
        }

    secret_key = env.get("DJANGO_SECRET_KEY", "").strip() or secrets.token_urlsafe(50)
    sqlite_path = env.get("LOCAL_EVALUATION_SQLITE_PATH", "").strip()
    db_name = env.get("DB_NAME", "").strip()
    if sqlite_path:
        database = {"ENGINE": "django.db.backends.sqlite3", "NAME": sqlite_path}
    elif db_name:
        database = {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": db_name,
            "USER": env.get("DB_USER", ""),
            "PASSWORD": env.get("DB_PASSWORD", ""),
            "HOST": env.get("DB_HOST", "localhost"),
            "PORT": env.get("DB_PORT", "5432"),
        }
    else:
        database = {"ENGINE": "django.db.backends.sqlite3", "NAME": base_dir / "db.sqlite3"}

    allowed_hosts = _csv(env.get("DJANGO_ALLOWED_HOSTS")) or ["localhost", "127.0.0.1", "[::1]"]
    trust_proxy, proxy_networks = _trusted_proxy_networks(env)
    return {
        "environment": runtime_environment,
        "is_production": False,
        "secret_key": secret_key,
        "debug": requested_debug,
        "allowed_hosts": allowed_hosts,
        "csrf_trusted_origins": _csv(env.get("DJANGO_CSRF_TRUSTED_ORIGINS")),
        "database": {"default": database},
        "trust_proxy_ssl_header": trust_proxy,
        "trusted_proxy_networks": proxy_networks,
        "local_evaluation_credentials_enabled": _truthy(
            env.get("LOCAL_EVALUATION_APP_CREDENTIALS_ENABLED")
        ),
        "secure_ssl_redirect": False,
        "secure_hsts_seconds": 0,
    }
