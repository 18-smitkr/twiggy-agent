"""Provision an application-purpose credential for a local evaluation run."""

import json

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from rest_framework.exceptions import ValidationError

from accounts.evaluation_provisioning import provision_local_application_evaluation


class Command(BaseCommand):
    help = (
        "Create a fresh local evaluation user and print its application access token. "
        "Use only with a dedicated, non-production evaluation database."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--profile-json",
            required=True,
            help="JSON evaluation profile (diet, allergens, city, budget and optional profile fields).",
        )

    def handle(self, *args, **options):
        configured_db = settings.LOCAL_EVALUATION_DATABASE_NAME
        active_db = str(connection.settings_dict["NAME"])
        if not settings.LOCAL_EVALUATION_APP_CREDENTIALS_ENABLED:
            raise CommandError("Local application-evaluation provisioning is disabled.")
        if not settings.DEBUG:
            raise CommandError("Local application-evaluation provisioning requires DEBUG mode.")
        if not configured_db or configured_db != active_db:
            raise CommandError(
                "The active database must match LOCAL_EVALUATION_DATABASE_NAME."
            )
        if connection.vendor not in {"sqlite", "postgresql"}:
            raise CommandError("Local evaluation provisioning requires SQLite or PostgreSQL.")
        if connection.vendor == "postgresql" and connection.settings_dict.get("HOST") not in {
            "",
            "localhost",
            "127.0.0.1",
            "::1",
        }:
            raise CommandError("The evaluation database must be on this machine.")

        try:
            profile = json.loads(options["profile_json"])
        except (TypeError, ValueError) as exc:
            raise CommandError("The evaluation profile must be valid JSON.") from exc
        if not isinstance(profile, dict):
            raise CommandError("The evaluation profile must be a JSON object.")

        try:
            _user, credential = provision_local_application_evaluation(profile)
        except ValidationError as exc:
            raise CommandError("The evaluation profile is invalid.") from exc

        # The command intentionally writes the credential only to its caller's
        # stdout so a local runner can capture it. Treat stdout as secret.
        self.stdout.write(credential)
