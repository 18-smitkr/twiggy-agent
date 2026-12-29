from ipaddress import ip_network
from pathlib import Path
import re
from unittest.mock import patch

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError
from django.test import Client, RequestFactory, override_settings
from django.http import HttpResponse

from config.proxy import TrustedProxyForwardedProtoMiddleware
from config.runtime_settings import build_runtime_settings


def production_env() -> dict[str, str]:
    return {
        "DJANGO_ENV": "production",
        "DJANGO_DEBUG": "false",
        "DJANGO_SECRET_KEY": "s" * 64,
        "DJANGO_ALLOWED_HOSTS": "genie.example.test,django,127.0.0.1",
        "DJANGO_CSRF_TRUSTED_ORIGINS": "https://genie.example.test",
        "DB_ENGINE": "postgresql",
        "DB_NAME": "twiggy",
        "DB_USER": "twiggy_app",
        "DB_PASSWORD": "synthetic-database-password",
        "DB_HOST": "postgres.example.test",
        "DB_PORT": "5432",
        "DB_SSLMODE": "require",
        "DJANGO_TRUST_PROXY_SSL_HEADER": "true",
        "DJANGO_TRUSTED_PROXY_CIDRS": "172.30.0.10/32",
    }


def test_production_requires_a_persistent_secret_and_postgresql_settings() -> None:
    env = production_env()
    env.pop("DJANGO_SECRET_KEY")
    with pytest.raises(ImproperlyConfigured, match="DJANGO_SECRET_KEY"):
        build_runtime_settings(env, base_dir=Path("/srv/twiggy/backend"))

    for key in ("DB_ENGINE", "DB_NAME", "DB_USER", "DB_PASSWORD", "DB_HOST", "DB_PORT"):
        env = production_env()
        env.pop(key)
        with pytest.raises(ImproperlyConfigured):
            build_runtime_settings(env, base_dir=Path("/srv/twiggy/backend"))

    env = production_env()
    env["DB_ENGINE"] = "sqlite"
    with pytest.raises(ImproperlyConfigured, match="PostgreSQL"):
        build_runtime_settings(env, base_dir=Path("/srv/twiggy/backend"))


def test_production_rejects_debug_and_evaluation_provisioning() -> None:
    for key, value in (
        ("DJANGO_DEBUG", "true"),
        ("LOCAL_EVALUATION_APP_CREDENTIALS_ENABLED", "true"),
        ("LOCAL_EVALUATION_SQLITE_PATH", "/tmp/evaluation.sqlite3"),
    ):
        env = production_env()
        env[key] = value
        with pytest.raises(ImproperlyConfigured):
            build_runtime_settings(env, base_dir=Path("/srv/twiggy/backend"))

    env = production_env()
    env["DB_SSLMODE"] = "disable"
    with pytest.raises(ImproperlyConfigured, match="TLS"):
        build_runtime_settings(env, base_dir=Path("/srv/twiggy/backend"))


def test_production_enables_secure_settings_and_verified_proxy_allowlist() -> None:
    runtime = build_runtime_settings(production_env(), base_dir=Path("/srv/twiggy/backend"))

    assert runtime["debug"] is False
    assert runtime["database"]["default"]["ENGINE"] == "django.db.backends.postgresql"
    assert runtime["database"]["default"]["CONN_MAX_AGE"] == 0
    assert runtime["allowed_hosts"] == ["genie.example.test", "django", "127.0.0.1"]
    assert runtime["csrf_trusted_origins"] == ["https://genie.example.test"]
    assert runtime["trust_proxy_ssl_header"] is True
    assert runtime["trusted_proxy_networks"] == (ip_network("172.30.0.10/32"),)
    assert runtime["secure_ssl_redirect"] is True
    assert runtime["secure_hsts_seconds"] > 0
    assert runtime["local_evaluation_credentials_enabled"] is False


def test_production_rejects_persistent_database_connection_override() -> None:
    env = production_env()
    env["DB_CONN_MAX_AGE"] = "60"

    with pytest.raises(ImproperlyConfigured, match="DB_CONN_MAX_AGE=0"):
        build_runtime_settings(env, base_dir=Path("/srv/twiggy/backend"))

    env["DB_CONN_MAX_AGE"] = "0"
    runtime = build_runtime_settings(env, base_dir=Path("/srv/twiggy/backend"))
    assert runtime["database"]["default"]["CONN_MAX_AGE"] == 0


def test_proxy_forwarded_proto_is_removed_for_untrusted_or_malformed_sources() -> None:
    captured = {}

    def downstream(request):
        captured["forwarded_proto"] = request.META.get("HTTP_X_FORWARDED_PROTO")
        return HttpResponse("ok")

    with override_settings(TRUSTED_PROXY_NETWORKS=(ip_network("172.30.0.10/32"),)):
        middleware = TrustedProxyForwardedProtoMiddleware(downstream)
        request = RequestFactory().get(
            "/", REMOTE_ADDR="198.51.100.8", HTTP_X_FORWARDED_PROTO="https"
        )
        middleware(request)
        assert captured["forwarded_proto"] is None

        request = RequestFactory().get(
            "/", REMOTE_ADDR="172.30.0.10", HTTP_X_FORWARDED_PROTO="https, http"
        )
        middleware(request)
        assert captured["forwarded_proto"] is None

        request = RequestFactory().get(
            "/", REMOTE_ADDR="172.30.0.10", HTTP_X_FORWARDED_PROTO="https"
        )
        middleware(request)
        assert captured["forwarded_proto"] == "https"


def test_local_settings_keep_sqlite_fallback_and_evaluation_opt_in() -> None:
    runtime = build_runtime_settings({}, base_dir=Path("/workspace/backend"))
    assert runtime["is_production"] is False
    assert runtime["debug"] is False
    assert runtime["database"]["default"]["ENGINE"] == "django.db.backends.sqlite3"
    assert runtime["database"]["default"]["NAME"] == Path("/workspace/backend/db.sqlite3")
    assert runtime["allowed_hosts"] == ["localhost", "127.0.0.1", "[::1]"]
    assert runtime["local_evaluation_credentials_enabled"] is False

    evaluation_runtime = build_runtime_settings(
        {
            "DJANGO_ENV": "development",
            "LOCAL_EVALUATION_SQLITE_PATH": "/tmp/twiggy_evaluation_local.sqlite3",
            "LOCAL_EVALUATION_APP_CREDENTIALS_ENABLED": "true",
        },
        base_dir=Path("/workspace/backend"),
    )
    assert evaluation_runtime["database"]["default"]["ENGINE"] == "django.db.backends.sqlite3"
    assert evaluation_runtime["local_evaluation_credentials_enabled"] is True


def test_chat_progress_stream_is_not_buffered_by_nginx() -> None:
    nginx_path = Path(__file__).resolve().parents[2] / "deploy" / "production" / "nginx.conf"
    config = nginx_path.read_text(encoding="utf-8")
    match = re.search(
        r"location\s+~\s+\^/api/conversations/\[0-9\]\+/messages/stream/\$\s*\{([^}]*)\}",
        config,
        re.DOTALL,
    )

    assert match is not None
    location = match.group(1)
    assert "proxy_buffering off;" in location
    assert "proxy_request_buffering off;" in location
    assert "proxy_cache off;" in location


def test_production_compose_forwards_provider_settings_only_to_django() -> None:
    compose_path = Path(__file__).resolve().parents[2] / "deploy" / "production" / "compose.yaml"
    config = compose_path.read_text(encoding="utf-8")

    service_blocks = {
        name: re.search(
            rf"(?ms)^  {re.escape(name)}:\n(?P<body>.*?)(?=^  [\w-]+:\n|^networks:\n|\Z)",
            config,
        ).group("body")
        for name in ("django", "mcp", "order-simulator")
    }
    provider_variables = (
        "MODEL_PROVIDER",
        "GEMINI_API_KEY",
        "GEMINI_MODEL",
        "GEMINI_TIMEOUT_SECONDS",
        "OPENAI_API_KEY",
        "OPENAI_MODEL",
        "OPENAI_TIMEOUT_SECONDS",
    )

    for variable in provider_variables:
        assert f"{variable}:" in service_blocks["django"]
        assert all(variable not in service_blocks[name] for name in ("mcp", "order-simulator"))


def test_nginx_uses_current_http2_directive() -> None:
    nginx_path = Path(__file__).resolve().parents[2] / "deploy" / "production" / "nginx.conf"
    config = nginx_path.read_text(encoding="utf-8")

    assert "listen 443 ssl;" in config
    assert "http2 on;" in config
    assert "listen 443 ssl http2;" not in config


@pytest.mark.django_db
def test_health_endpoints_are_generic_and_readiness_checks_database_and_migrations() -> None:
    client = Client()
    live = client.get("/health/live/")
    ready = client.get("/health/ready/")

    assert live.status_code == 200
    assert live.json() == {"status": "ok"}
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready"}

    with (
        patch("config.health.connection.cursor", side_effect=DatabaseError("private detail")),
        patch("config.health.logger.warning") as warning,
    ):
        unavailable = client.get("/health/ready/")
    assert unavailable.status_code == 503
    assert unavailable.json() == {"status": "not_ready"}
    assert b"private detail" not in unavailable.content
    warning.assert_called_once_with(
        "readiness failed category=database error_type=%s", "DatabaseError"
    )
    assert "private detail" not in str(warning.call_args)


@pytest.mark.django_db
def test_readiness_logs_sanitized_migration_failure() -> None:
    with (
        patch("config.health.MigrationExecutor") as executor_class,
        patch("config.health.logger.warning") as warning,
    ):
        executor = executor_class.return_value
        executor.loader.graph.leaf_nodes.return_value = []
        executor.migration_plan.side_effect = DatabaseError("private migration detail")

        response = Client().get("/health/ready/")

    assert response.status_code == 503
    assert response.json() == {"status": "not_ready"}
    warning.assert_called_once_with(
        "readiness failed category=migrations error_type=%s", "DatabaseError"
    )
    assert "private migration detail" not in str(warning.call_args)


@pytest.mark.django_db
def test_readiness_logs_only_pending_migration_count() -> None:
    with (
        patch("config.health.MigrationExecutor") as executor_class,
        patch("config.health.logger.warning") as warning,
    ):
        executor = executor_class.return_value
        executor.loader.graph.leaf_nodes.return_value = []
        executor.migration_plan.return_value = [("private_app", "private_migration")]

        response = Client().get("/health/ready/")

    assert response.status_code == 503
    assert response.json() == {"status": "not_ready"}
    warning.assert_called_once_with("readiness failed category=pending_migrations count=%d", 1)
    assert "private_app" not in str(warning.call_args)
    assert "private_migration" not in str(warning.call_args)
