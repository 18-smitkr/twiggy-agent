"""Request-scoped transport metadata for trusted MCP execution calls."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError


EXECUTION_GRANT_HEADER = "X-Twiggy-Execution-Grant"
CONVERSATION_ID_HEADER = "X-Twiggy-Conversation-ID"
PENDING_ACTION_ID_HEADER = "X-Twiggy-Pending-Action-ID"
EXECUTION_OPERATION_HEADER = "X-Twiggy-Execution-Operation"
TARGET_ORDER_ID_HEADER = "X-Twiggy-Target-Order-ID"

_HEADER_NAMES = (
    EXECUTION_GRANT_HEADER,
    CONVERSATION_ID_HEADER,
    PENDING_ACTION_ID_HEADER,
    EXECUTION_OPERATION_HEADER,
    TARGET_ORDER_ID_HEADER,
)
_GRANT_PATTERN = re.compile(r"\A[A-Za-z0-9_-]{43}\Z")
_ID_PATTERN = re.compile(r"\A[1-9][0-9]{0,18}\Z")


class ExecutionTransportError(ToolError):
    """Malformed request-scoped execution metadata; safe to return to callers."""


@dataclass(frozen=True)
class MCPExecutionRequestContext:
    execution_grant: str = field(repr=False)
    conversation_id: int
    pending_action_id: int
    operation: str
    target_order_id: int | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.execution_grant, str)
            or _GRANT_PATTERN.fullmatch(self.execution_grant) is None
            or isinstance(self.conversation_id, bool)
            or not isinstance(self.conversation_id, int)
            or self.conversation_id <= 0
            or isinstance(self.pending_action_id, bool)
            or not isinstance(self.pending_action_id, int)
            or self.pending_action_id <= 0
            or not isinstance(self.operation, str)
            or self.operation not in {"place_order", "cancel_order"}
            or (
                self.operation == "place_order"
                and self.target_order_id is not None
            )
            or (
                self.operation == "cancel_order"
                and (
                    isinstance(self.target_order_id, bool)
                    or not isinstance(self.target_order_id, int)
                    or self.target_order_id <= 0
                )
            )
        ):
            raise ExecutionTransportError("Execution request metadata is invalid.")

    def request_headers(self) -> dict[str, str]:
        headers = {
            EXECUTION_GRANT_HEADER: self.execution_grant,
            CONVERSATION_ID_HEADER: str(self.conversation_id),
            PENDING_ACTION_ID_HEADER: str(self.pending_action_id),
            EXECUTION_OPERATION_HEADER: self.operation,
        }
        if self.target_order_id is not None:
            headers[TARGET_ORDER_ID_HEADER] = str(self.target_order_id)
        return headers


def _single_header(headers: Any, name: str) -> str | None:
    getlist = getattr(headers, "getlist", None)
    if callable(getlist):
        values = getlist(name)
    else:
        value = headers.get(name)
        values = [] if value is None else [value]
    if len(values) > 1:
        raise ExecutionTransportError("Execution request metadata is malformed.")
    return values[0] if values else None


def _parse_id(value: str | None) -> int:
    if not isinstance(value, str) or _ID_PATTERN.fullmatch(value) is None:
        raise ExecutionTransportError("Execution request metadata is malformed.")
    return int(value)


def extract_execution_request_context(
    mcp_context: Any,
    *,
    expected_operation: str,
    target_order_id: int | None = None,
) -> MCPExecutionRequestContext | None:
    """Extract and validate headers from this MCP request only.

    A missing grant means an ordinary MCP invocation. Partial, duplicate or
    malformed execution headers fail closed. The SDK exposes the original
    Starlette Request via ``Context.request_context.request``; no session or
    module-global state is used.
    """
    try:
        request = mcp_context.request_context.request
    except (AttributeError, ValueError):
        return None
    headers = getattr(request, "headers", None)
    if headers is None:
        return None

    values = {name: _single_header(headers, name) for name in _HEADER_NAMES}
    grant = values[EXECUTION_GRANT_HEADER]
    if grant is None:
        if any(value is not None for name, value in values.items() if name != TARGET_ORDER_ID_HEADER):
            raise ExecutionTransportError("Execution request metadata is malformed.")
        if values[TARGET_ORDER_ID_HEADER] is not None:
            raise ExecutionTransportError("Execution request metadata is malformed.")
        return None

    operation = values[EXECUTION_OPERATION_HEADER]
    if (
        _GRANT_PATTERN.fullmatch(grant) is None
        or operation not in {"place_order", "cancel_order"}
        or operation != expected_operation
    ):
        raise ExecutionTransportError("Execution request metadata is invalid.")
    conversation_id = _parse_id(values[CONVERSATION_ID_HEADER])
    pending_action_id = _parse_id(values[PENDING_ACTION_ID_HEADER])

    raw_target = values[TARGET_ORDER_ID_HEADER]
    if operation == "cancel_order":
        parsed_target = _parse_id(raw_target)
        if target_order_id is not None and parsed_target != target_order_id:
            raise ExecutionTransportError("Execution request metadata is invalid.")
    else:
        if raw_target is not None or target_order_id is not None:
            raise ExecutionTransportError("Execution request metadata is invalid.")
        parsed_target = None

    return MCPExecutionRequestContext(
        execution_grant=grant,
        conversation_id=conversation_id,
        pending_action_id=pending_action_id,
        operation=operation,
        target_order_id=parsed_target,
    )
