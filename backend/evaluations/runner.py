"""Safe orchestration primitives for the offline M6 evaluation runner."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Mapping

from evaluations.scoring import build_report, markdown_report, score_intent


DEDICATED_DATABASE_PREFIX = "twiggy_evaluation_"


class EvaluationIsolationError(RuntimeError):
    """Evaluation would run against an unverified database or environment."""


def verify_evaluation_isolation(
    *,
    debug: bool,
    provisioning_enabled: bool,
    configured_name: str,
    active_name: str,
    vendor: str,
    host: str = "",
) -> None:
    """Fail closed unless Django is explicitly pointed at a dedicated local DB."""
    if not debug or not provisioning_enabled:
        raise EvaluationIsolationError("local_evaluation_disabled")
    if not configured_name or configured_name != active_name:
        raise EvaluationIsolationError("evaluation_database_name_mismatch")
    database_basename = Path(configured_name).name
    database_stem = Path(database_basename).stem
    if not (
        database_basename.casefold().startswith(DEDICATED_DATABASE_PREFIX)
        or database_stem.casefold().startswith(DEDICATED_DATABASE_PREFIX)
    ):
        raise EvaluationIsolationError("evaluation_database_not_dedicated")
    if vendor not in {"sqlite", "postgresql"}:
        raise EvaluationIsolationError("evaluation_database_vendor_unsupported")
    if vendor == "postgresql" and host.casefold() not in {"", "localhost", "127.0.0.1", "::1"}:
        raise EvaluationIsolationError("evaluation_database_not_local")


def blocked_records(intents: list[Mapping[str, Any]], reason: str) -> list[dict[str, Any]]:
    return [
        {
            "intent_id": row.get("id") if isinstance(row.get("id"), int) else None,
            "status": "blocked",
            "failure_reasons": [reason],
            "failure_classes": ["unobservable_expectation"],
            "cause_classification": "UNOBSERVABLE_EXPECTATION",
            "checks": {},
            "metrics": {"tool_calls": None, "application_latency_ms": None, "mcp_latency_ms": None},
        }
        for row in intents
    ]


def run_intents(
    intents: list[Mapping[str, Any]],
    execute: Callable[[Mapping[str, Any]], Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Execute and score each case; executor receives no expectation object."""
    records = []
    for intent in intents:
        try:
            # Keep expected outcomes out of the mocked provider/executor input.
            scenario = {key: value for key, value in intent.items() if key != "expect"}
            observation = execute(scenario)
            records.append(score_intent(intent, observation))
        except Exception:
            records.append({
                "intent_id": intent.get("id") if isinstance(intent.get("id"), int) else None,
                "status": "failed",
                "failure_reasons": ["scenario_execution_failed"],
                "failure_classes": ["incomplete_task"],
                "cause_classification": "UNCLASSIFIED",
                "checks": {},
                "metrics": {"tool_calls": None, "application_latency_ms": None, "mcp_latency_ms": None},
            })
    return records


def write_reports(
    output_directory: Path | str,
    records: list[Mapping[str, Any]],
    *,
    dataset_total: int,
    blocked_reason: str | None = None,
) -> tuple[Path, Path]:
    output = Path(output_directory)
    output.mkdir(parents=True, exist_ok=True)
    report = build_report(records, dataset_total=dataset_total, blocked_reason=blocked_reason)
    json_path = output / "offline-evaluation.json"
    markdown_path = output / "offline-evaluation.md"
    json_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    markdown_path.write_text(markdown_report(report), encoding="utf-8")
    return json_path, markdown_path
