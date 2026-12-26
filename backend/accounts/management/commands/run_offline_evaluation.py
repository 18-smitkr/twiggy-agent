"""Run the private official-intent suite with a deterministic mocked provider."""

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from evaluations.executor import OfflineApplicationExecutor, verify_official_catalogue
from evaluations.official_intents import get_official_intents
from evaluations.runner import (
    EvaluationIsolationError,
    blocked_records,
    run_intents,
    verify_evaluation_isolation,
    write_reports,
)
from official_dataset import load_official_dataset
from evaluations.scoring import summarize


class Command(BaseCommand):
    help = "Run a sanitized mocked end-to-end evaluation on a dedicated local evaluation database."

    def add_arguments(self, parser):
        parser.add_argument(
            "--output-dir",
            default=str(Path(__file__).resolve().parents[3] / "evaluations" / "reports"),
            help="Local directory for sanitized JSON and Markdown reports.",
        )

    def handle(self, *args, **options):
        try:
            dataset = load_official_dataset()
        except Exception:
            raise CommandError("The private evaluation fixtures failed validation.") from None
        intents = get_official_intents()
        if len(intents) != 40:
            raise CommandError("Expected exactly 40 evaluation fixtures.")

        db = connection.settings_dict
        try:
            verify_evaluation_isolation(
                debug=settings.DEBUG,
                provisioning_enabled=settings.LOCAL_EVALUATION_APP_CREDENTIALS_ENABLED,
                configured_name=settings.LOCAL_EVALUATION_DATABASE_NAME,
                active_name=str(db.get("NAME", "")),
                vendor=connection.vendor,
                host=str(db.get("HOST", "")),
            )
        except EvaluationIsolationError as exc:
            reason = str(exc)
            records = blocked_records(intents, reason)
            json_path, markdown_path = write_reports(
                options["output_dir"], records, dataset_total=len(intents), blocked_reason=reason
            )
            self.stdout.write(
                self.style.WARNING(
                    f"Blocked before database access: {reason}. "
                    f"Sanitized reports: {json_path} and {markdown_path}"
                )
            )
            return

        try:
            verify_official_catalogue(dataset)
        except Exception:
            reason = "official_catalogue_not_ready"
            records = blocked_records(intents, reason)
            json_path, markdown_path = write_reports(
                options["output_dir"], records, dataset_total=len(intents), blocked_reason=reason
            )
            self.stdout.write(
                self.style.WARNING(
                    f"Blocked before user creation: {reason}. "
                    f"Sanitized reports: {json_path} and {markdown_path}"
                )
            )
            return

        executor = OfflineApplicationExecutor()
        records = run_intents(intents, executor)
        summary = summarize(records, dataset_total=len(intents))
        too_few = summary["attempted"] < 25
        blocked_reason = "evaluation_min_scenarios_not_met" if too_few else None
        json_path, markdown_path = write_reports(
            options["output_dir"], records, dataset_total=len(intents),
            blocked_reason=blocked_reason,
        )
        message = (
            f"Mocked end-to-end application evaluation: "
            f"{summary['passed']} passed, {summary['failed']} failed, "
            f"{summary['blocked']} blocked of {summary['total_intents']}. "
            f"Reports: {json_path} and {markdown_path}"
        )
        if too_few:
            self.stdout.write(self.style.WARNING(
                f"Incomplete: only {summary['attempted']} scenarios were scored; "
                f"at least 25 are required. {message}"
            ))
        else:
            self.stdout.write(message)
