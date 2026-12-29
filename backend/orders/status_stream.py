"""Authenticated per-user order status snapshots and SSE framing."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable, Iterable
from typing import Any

from asgiref.sync import sync_to_async
from django.db import connections
from django.utils import timezone

from orders.models import Order

ORDER_STATUS_POLL_SECONDS = 5
ORDER_STATUS_HEARTBEAT_SECONDS = 15


def owned_order_status_snapshot(user_id: int) -> list[dict[str, Any]]:
    """Return only status fields for orders and placement chats owned by a user."""
    rows = list(
        Order.objects.filter(user_id=user_id)
        .order_by("pk")
        .values("id", "status", "status_updated_at")
    )
    if not rows:
        return []

    from conversations.models import PendingAction

    conversations_by_order: dict[int, int] = {}
    actions = (
        PendingAction.objects.filter(
            user_id=user_id,
            action_type=PendingAction.ActionType.ORDER_PLACEMENT,
            result_order_id__in=[row["id"] for row in rows],
        )
        .order_by("result_order_id", "-created_at", "-pk")
        .values_list("result_order_id", "conversation_id")
    )
    for order_id, conversation_id in actions:
        conversations_by_order.setdefault(order_id, conversation_id)

    return [
        {
            "order_id": row["id"],
            "status": row["status"],
            "status_updated_at": timezone.localtime(row["status_updated_at"]).isoformat(),
            "conversation_id": conversations_by_order.get(row["id"]),
        }
        for row in rows
    ]


def changed_order_statuses(
    current: Iterable[dict[str, Any]],
    previous: dict[int, tuple[str, str]],
    *,
    snapshot: bool = False,
) -> list[dict[str, Any]]:
    """Select initial state or changed order versions without duplicate events."""
    changed = []
    for row in current:
        order_id = row["order_id"]
        version = (row["status"], row["status_updated_at"])
        if snapshot or previous.get(order_id) != version:
            changed.append({**row, "snapshot": snapshot})
    return changed


def format_order_status_event(payload: dict[str, Any]) -> bytes:
    event_id = f"{payload['order_id']}:{payload['status']}:{payload['status_updated_at']}"
    data = json.dumps(payload, separators=(",", ":"))
    return f"id: {event_id}\nevent: order_status\ndata: {data}\n\n".encode("utf-8")


async def stream_order_status_events(
    user_id: int,
    *,
    read_snapshot: Callable[[int], list[dict[str, Any]]] = owned_order_status_snapshot,
    poll_seconds: int = ORDER_STATUS_POLL_SECONDS,
) -> AsyncIterator[bytes]:
    """Stream an owned snapshot and subsequent state changes until disconnected."""
    previous: dict[int, tuple[str, str]] = {}
    first_snapshot = True
    last_heartbeat = time.monotonic()

    def read_snapshot_with_connection_cleanup(owner_id: int) -> list[dict[str, Any]]:
        from django.db import close_old_connections

        close_old_connections()
        try:
            return read_snapshot(owner_id)
        finally:
            connections.close_all()

    read_snapshot_async = sync_to_async(
        read_snapshot_with_connection_cleanup,
        thread_sensitive=False,
    )

    while True:
        current = await read_snapshot_async(user_id)
        events = changed_order_statuses(current, previous, snapshot=first_snapshot)
        for payload in events:
            yield format_order_status_event(payload)
        previous = {
            row["order_id"]: (row["status"], row["status_updated_at"])
            for row in current
        }
        first_snapshot = False

        now = time.monotonic()
        if not events and now - last_heartbeat >= ORDER_STATUS_HEARTBEAT_SECONDS:
            yield b": keep-alive\n\n"
            last_heartbeat = now
        await asyncio.sleep(poll_seconds)
