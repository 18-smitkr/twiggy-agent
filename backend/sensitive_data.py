"""Shared conservative credential detection and safe JSON tool-result handling."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any


_JWT = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}(?![A-Za-z0-9_-])")
# Current execution/confirmation credentials are 43 URL-safe characters. A
# longer adjacent run is also treated as credential-like; opaque IDs can false-positive.
_OPAQUE_CREDENTIAL = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{43,}(?![A-Za-z0-9_-])")
_API_KEY = re.compile(r"(?i)(?:AIza[0-9A-Za-z_-]{30,}|sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9_]{20,})")
_CREDENTIAL_ASSIGNMENT = re.compile(r"(?i)\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|execution[_-]?grant|confirmation[_-]?(?:id|token)|authorization|bearer)\s*[:= ]\s*['\"]?[A-Za-z0-9._~+/=-]{16,}")
_SECRET_KEYS = re.compile(r"(?i)(?:authorization|token|credential|api[_-]?key|execution[_-]?grant|password|secret|private[_-]?key)")


def contains_sensitive_credential(value: str) -> bool:
    return bool(_JWT.search(value) or _OPAQUE_CREDENTIAL.search(value) or _API_KEY.search(value) or _CREDENTIAL_ASSIGNMENT.search(value))


def validate_no_sensitive_credential(value: str) -> str:
    if contains_sensitive_credential(value):
        raise ValueError("Sensitive credential-like content is not allowed.")
    return value


def safe_tool_result(value: Any, *, max_depth: int = 8, max_items: int = 500) -> Any:
    """Validate JSON-shaped MCP output and reject secret-bearing fields or values."""
    remaining = [max_items]

    def visit(item: Any, depth: int) -> Any:
        remaining[0] -= 1
        if remaining[0] < 0 or depth > max_depth:
            raise ValueError("Tool result exceeds safe structure limits.")
        if item is None or isinstance(item, (bool, int, float)):
            return item
        if isinstance(item, str):
            if len(item) > 20_000:
                raise ValueError("Tool result string is too long.")
            # Pending-action references are non-secret routing identifiers.
            if item.startswith("pending-action:") and re.fullmatch(r"pending-action:[0-9]+:[0-9]+", item):
                return item
            validate_no_sensitive_credential(item)
            return item
        if isinstance(item, Mapping):
            result = {}
            for key, child in item.items():
                if not isinstance(key, str) or len(key) > 200:
                    raise ValueError("Tool result contains a restricted field.")
                if key == "confirmation_id":
                    if child is not None and (
                        not isinstance(child, str)
                        or not re.fullmatch(r"pending-action:[0-9]+:[0-9]+", child)
                    ):
                        raise ValueError("Tool result contains a restricted confirmation reference.")
                elif _SECRET_KEYS.search(key):
                    raise ValueError("Tool result contains a restricted field.")
                # The MCP placement contract calls this a confirmation_id, but
                # only a pending-action reference is a safe non-secret value.
                result[key] = visit(child, depth + 1)
            return result
        if isinstance(item, (list, tuple)):
            return [visit(child, depth + 1) for child in item]
        raise ValueError("Tool result is not valid structured data.")

    return visit(value, 0)
