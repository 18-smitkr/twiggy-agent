"""Sanitized request-correlated diagnostics for Genie failures."""

from __future__ import annotations

import logging
import re
import uuid
from typing import Any


logger = logging.getLogger("twiggy.genie")
_REQUEST_ID_PATTERN = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_ERROR_TYPE_PATTERN = re.compile(r"\A[A-Za-z][A-Za-z0-9_]{0,63}\Z")
_PROVIDER_CODES = frozenset({
    "INVALID_ARGUMENT",
    "UNAUTHENTICATED",
    "PERMISSION_DENIED",
    "NOT_FOUND",
    "RESOURCE_EXHAUSTED",
    "FAILED_PRECONDITION",
    "ABORTED",
    "OUT_OF_RANGE",
    "UNAVAILABLE",
    "DEADLINE_EXCEEDED",
    "INTERNAL",
    "UNKNOWN",
})
_STAGES = frozenset({
    "credential_exchange",
    "mcp_connectivity",
    "tool_discovery",
    "provider_configuration",
    "provider_request",
    "response_validation",
    "agent_orchestration",
    "history_validation",
})
_CATEGORIES = frozenset({
    "credential_exchange_failed",
    "mcp_connection_failed",
    "tool_discovery_failed",
    "invalid_tool_contract",
    "provider_configuration_failed",
    "provider_request_failed",
    "provider_response_invalid",
    "empty_provider_response",
    "sensitive_provider_response",
    "assistant_output_invalid",
    "unsafe_history",
    "agent_failure",
    "tool_round_limit",
    "invalid_agent_input",
})
_MCP_FAILURE_CATEGORIES = frozenset({
    "tool_discovery_failed",
    "tool_contract_failed",
    "mcp_tool_call_failed",
    "mcp_tool_result_error",
    "execution_not_completed",
})
_MCP_TOOL_NAMES = frozenset({"place_order", "cancel_order"})
_MCP_TOOL_ERROR_CODES = frozenset({
    "application_confirmation_required",
    "authorized_action_mismatch",
    "backend_execution_rejected",
    "backend_rejected_request",
    "backend_error",
    "backend_timeout",
    "backend_unavailable",
    "backend_redirect_rejected",
    "insecure_execution_origin",
    "invalid_execution_context",
    "invalid_backend_response",
    "unauthenticated",
})


def request_correlation_id(request: Any) -> str:
    """Use a bounded caller ID or generate one; never log arbitrary header text."""
    supplied = request.headers.get("X-Request-ID") or request.headers.get("X-Correlation-ID")
    if isinstance(supplied, str) and _REQUEST_ID_PATTERN.fullmatch(supplied):
        return supplied
    return uuid.uuid4().hex


def safe_http_status(error: BaseException | None) -> int | None:
    """Read only an integer HTTP status from known exception attributes."""
    if error is None:
        return None
    value = getattr(error, "status_code", None)
    if value is None:
        value = getattr(getattr(error, "response", None), "status_code", None)
    if value is None:
        value = getattr(error, "code", None)
    if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599:
        return value
    return None


def safe_error_type(error: BaseException | None) -> str | None:
    """Return a bounded exception class name without rendering its message."""
    if error is None:
        return None
    name = type(error).__name__
    return name if isinstance(name, str) and _ERROR_TYPE_PATTERN.fullmatch(name) else "UnknownError"


def safe_provider_code(error: BaseException | None) -> str | None:
    """Return only a recognized provider status enum, never arbitrary text."""
    if error is None:
        return None
    value = getattr(error, "status", None)
    if isinstance(value, str):
        normalized = value.upper().replace(" ", "_")
        return normalized if normalized in _PROVIDER_CODES else None
    name = getattr(value, "name", None)
    if isinstance(name, str):
        normalized = name.upper().replace(" ", "_")
        return normalized if normalized in _PROVIDER_CODES else None
    return None


def log_failure(
    *,
    request_id: str,
    stage: str,
    category: str,
    http_status: int | None = None,
    error_type: str | None = None,
    provider_code: str | None = None,
) -> None:
    """Emit only allowlisted diagnostic fields; never include exception text."""
    safe_stage = stage if stage in _STAGES else "agent_orchestration"
    safe_category = category if category in _CATEGORIES else "agent_failure"
    safe_status = http_status if isinstance(http_status, int) and 100 <= http_status <= 599 else None
    safe_request_id = (
        request_id if isinstance(request_id, str) and _REQUEST_ID_PATTERN.fullmatch(request_id)
        else uuid.uuid4().hex
    )
    safe_type = (
        error_type if isinstance(error_type, str) and _ERROR_TYPE_PATTERN.fullmatch(error_type)
        else None
    )
    safe_provider_code_value = (
        provider_code
        if isinstance(provider_code, str) and provider_code in _PROVIDER_CODES
        else None
    )
    diagnostic = {
        "stage": safe_stage,
        "category": safe_category,
        "http_status": safe_status,
        "request_id": safe_request_id,
        "error_type": safe_type,
        "provider_code": safe_provider_code_value,
    }
    logger.warning(
        "genie_failure stage=%s category=%s http_status=%s error_type=%s provider_code=%s request_id=%s",
        safe_stage,
        safe_category,
        safe_status,
        safe_type,
        safe_provider_code_value,
        safe_request_id,
        extra={"genie_diagnostic": diagnostic},
    )


def log_mcp_execution_failure(
    *,
    request_id: str,
    category: str,
    tool: str,
    grant_header_propagated: bool | None,
    callback_available: bool | None,
    execution_endpoint_reached: bool | None,
    tool_error_code: str | None = None,
    http_status: int | None = None,
    error_type: str | None = None,
) -> None:
    """Log bounded confirmation diagnostics without request or credential data."""
    safe_category = category if category in _MCP_FAILURE_CATEGORIES else "mcp_tool_call_failed"
    safe_tool = tool if tool in _MCP_TOOL_NAMES else "unknown"
    safe_code = tool_error_code if tool_error_code in _MCP_TOOL_ERROR_CODES else None
    safe_status = (
        http_status if isinstance(http_status, int) and not isinstance(http_status, bool)
        and 100 <= http_status <= 599 else None
    )
    safe_request_id = (
        request_id if isinstance(request_id, str) and _REQUEST_ID_PATTERN.fullmatch(request_id)
        else uuid.uuid4().hex
    )
    safe_type = (
        error_type if isinstance(error_type, str) and _ERROR_TYPE_PATTERN.fullmatch(error_type)
        else None
    )
    diagnostic = {
        "category": safe_category,
        "tool": safe_tool,
        "grant_header_propagated": grant_header_propagated if isinstance(grant_header_propagated, bool) else None,
        "callback_available": callback_available if isinstance(callback_available, bool) else None,
        "execution_endpoint_reached": execution_endpoint_reached if isinstance(execution_endpoint_reached, bool) else None,
        "tool_error_code": safe_code,
        "http_status": safe_status,
        "error_type": safe_type,
        "request_id": safe_request_id,
    }
    logger.warning(
        "mcp_confirmation_failure category=%s tool=%s grant_header_propagated=%s callback_available=%s execution_endpoint_reached=%s tool_error_code=%s http_status=%s error_type=%s request_id=%s",
        safe_category,
        safe_tool,
        diagnostic["grant_header_propagated"],
        diagnostic["callback_available"],
        diagnostic["execution_endpoint_reached"],
        safe_code,
        safe_status,
        safe_type,
        safe_request_id,
        extra={"mcp_confirmation_diagnostic": diagnostic},
    )
