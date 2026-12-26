"""Bounded recommendation signals derived from the authenticated user's orders."""

from __future__ import annotations

from typing import Any

from accounts.models import User
from cart.services import CartRuleViolation, validate_dish_profile_constraints
from orders.models import Order, OrderItem
from sensitive_data import contains_sensitive_credential

MAX_PREFERENCE_LABELS = 5
MAX_PREFERENCE_HISTORY_ITEMS = 1_000
MAX_PREFERENCE_LABEL_LENGTH = 80


def _safe_label(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    label = " ".join(value.split())[:MAX_PREFERENCE_LABEL_LENGTH].strip()
    if not label or contains_sensitive_credential(label):
        return None
    return label


def _ranked_labels(
    labels: dict[str, tuple[str, set[int]]],
) -> list[dict[str, Any]]:
    ranked = sorted(
        labels.values(),
        key=lambda item: (-len(item[1]), item[0].casefold()),
    )
    return [
        {"name": label, "delivered_order_count": len(order_ids)}
        for label, order_ids in ranked[:MAX_PREFERENCE_LABELS]
    ]


def build_order_preference_memory(user_id: int) -> dict[str, list[dict[str, Any]]] | None:
    """Return top dishes and cuisines from this user's delivered orders only.

    Names are bounded catalogue labels, not descriptions. They remain untrusted
    data when passed to a model. No profile fields are read or changed here.
    """
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        return None
    try:
        user = User.objects.only("id", "diet", "allergens").get(pk=user_id)
    except User.DoesNotExist:
        return None

    dish_orders: dict[str, tuple[str, set[int]]] = {}
    cuisine_orders: dict[str, tuple[str, set[int]]] = {}
    delivered_items = (
        OrderItem.objects.filter(
            order__user_id=user_id,
            order__status=Order.Status.DELIVERED,
        )
        .select_related("dish", "dish__restaurant", "order__restaurant")
        .order_by("-order__created_at", "-pk")[:MAX_PREFERENCE_HISTORY_ITEMS]
    )
    for item in delivered_items:
        # Deleted dishes or dishes that conflict with the current saved diet or
        # allergens cannot become recommendation signals.
        if item.dish is None:
            continue
        try:
            validate_dish_profile_constraints(user, item.dish)
        except CartRuleViolation:
            continue

        dish_name = _safe_label(item.dish_name_snapshot)
        if dish_name:
            key = dish_name.casefold()
            label, order_ids = dish_orders.setdefault(key, (dish_name, set()))
            order_ids.add(item.order_id)

        cuisine_name = _safe_label(item.dish.cuisine or item.order.restaurant.cuisine)
        if cuisine_name:
            key = cuisine_name.casefold()
            label, order_ids = cuisine_orders.setdefault(key, (cuisine_name, set()))
            order_ids.add(item.order_id)

    dishes = _ranked_labels(dish_orders)
    cuisines = _ranked_labels(cuisine_orders)
    if not dishes and not cuisines:
        return None
    return {
        "frequently_ordered_dishes": dishes,
        "frequently_ordered_cuisines": cuisines,
    }
