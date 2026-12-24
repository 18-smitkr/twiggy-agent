"""Small structured security/business events with a strict safe-field allowlist."""

import logging


logger = logging.getLogger("twiggy.audit")
_ALLOWED_FIELDS = frozenset({"tool", "outcome", "reason", "operation", "action_type", "user_id", "conversation_id", "action_id", "order_id"})
_SAFE_ENUMS = frozenset({
    "started", "success", "failed", "blocked", "issued", "consumed", "revoked",
    "placed", "cancelled", "invalid", "expired", "replayed", "permission_denied",
    "tool_error", "unsafe_or_unexpected_result", "stale_state", "validation_error", "upstream_error",
})


def audit_event(event: str, **fields: object) -> None:
    """Emit JSON-like event fields only; arbitrary text and credential keys are dropped."""
    if not isinstance(event, str) or not event.replace("_", "").isalnum():
        event = "safe_failure"
    safe: dict[str, str | int] = {"event": event}
    for key, value in fields.items():
        if key not in _ALLOWED_FIELDS:
            continue
        if key in {"outcome", "reason", "operation", "action_type"}:
            if isinstance(value, str) and value in _SAFE_ENUMS | {"place_order", "cancel_order", "preview_order", "search_restaurants", "get_menu", "add_to_cart", "view_cart", "track_order", "ORDER_PLACEMENT", "ORDER_CANCELLATION"}:
                safe[key] = value
        elif isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            safe[key] = value
    logger.info("security_business_event", extra={"audit": safe})
