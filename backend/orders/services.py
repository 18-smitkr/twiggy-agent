import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from cart.models import Cart, CartItem
from cart.services import CartRuleViolation, validate_dish_for_user
from menu.models import Dish
from orders.models import Order, OrderConfirmation, OrderItem
from restaurants.models import Restaurant
from restaurants.services import estimate_delivery


class OrderRuleViolation(Exception):
    """An order cannot be previewed, confirmed, placed, or cancelled."""


class MissingDeliveryAddressError(OrderRuleViolation):
    """A non-evaluator checkout requires a saved delivery address."""


@dataclass(frozen=True)
class CurrentCartSnapshot:
    cart: Cart
    restaurant: Restaurant
    items: list[CartItem]
    subtotal: Decimal
    delivery_fee: Decimal
    total: Decimal
    fingerprint: str
    delivery_address: str
    delivery_latitude: Decimal | None
    delivery_longitude: Decimal | None
    estimated_delivery_minutes: int | None


def _fingerprint_payload(
    user: User,
    cart: Cart,
    restaurant: Restaurant,
    items: list[CartItem],
    delivery_address: str,
    delivery_latitude: Decimal | None,
    delivery_longitude: Decimal | None,
    estimated_delivery_minutes: int | None,
) -> dict[str, Any]:
    return {
        "user_id": user.pk,
        "diet": user.diet,
        "allergens": user.allergens,
        "delivery_address": delivery_address,
        "delivery_latitude": delivery_latitude,
        "delivery_longitude": delivery_longitude,
        "estimated_delivery_minutes": estimated_delivery_minutes,
        "cart_id": cart.pk,
        "cart_updated_at": cart.updated_at.isoformat(),
        "restaurant_id": restaurant.pk,
        "restaurant_name": restaurant.name,
        "restaurant_external_id": restaurant.external_id,
        "restaurant_is_open": restaurant.is_open,
        "restaurant_latitude": restaurant.latitude,
        "restaurant_longitude": restaurant.longitude,
        "items": [
            {
                "cart_item_id": item.pk,
                "updated_at": item.updated_at.isoformat(),
                "dish_id": item.dish_id,
                "dish_external_id": item.dish.external_id,
                "dish_name": item.dish.name,
                "prep_time_minutes": item.dish.prep_time_minutes,
                "unit_price": str(item.dish.price),
                "quantity": item.quantity,
                "is_available": item.dish.is_available,
                "is_veg": item.dish.is_veg,
                "contains_egg": item.dish.contains_egg,
                "is_jain_friendly": item.dish.is_jain_friendly,
                "allergens": item.dish.allergens,
            }
            for item in items
        ],
    }


def _fingerprint(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()
    return hashlib.sha256(encoded).hexdigest()


def _capture_current_cart(
    user: User,
    *,
    lock: bool,
    allow_missing_delivery_address: bool = False,
) -> CurrentCartSnapshot:
    cart_query = Cart.objects
    if lock:
        cart_query = cart_query.select_for_update()
    try:
        cart = cart_query.get(user_id=user.pk)
    except Cart.DoesNotExist as exc:
        raise OrderRuleViolation("Your cart is empty.") from exc

    item_query = CartItem.objects.filter(cart_id=cart.pk).order_by("id")
    if lock:
        item_query = item_query.select_for_update(of=("self",))
    items = list(item_query)
    if not items:
        raise OrderRuleViolation("Your cart is empty.")

    dish_ids = sorted({item.dish_id for item in items})
    dishes_query = Dish.objects.filter(pk__in=dish_ids).order_by("pk")
    if lock:
        dishes_query = dishes_query.select_for_update().select_related("restaurant")
    else:
        dishes_query = dishes_query.select_related("restaurant")
    dishes = {dish.pk: dish for dish in dishes_query}
    if len(dishes) != len(dish_ids):
        raise OrderRuleViolation("A dish in your cart no longer exists.")
    for item in items:
        item.dish = dishes[item.dish_id]

    restaurant_ids = {dish.restaurant_id for dish in dishes.values()}
    if len(restaurant_ids) != 1:
        raise OrderRuleViolation("Your cart contains dishes from more than one restaurant.")
    restaurant_id = next(iter(restaurant_ids))
    restaurant = dishes[items[0].dish_id].restaurant
    if cart.restaurant_id != restaurant_id or restaurant.pk != restaurant_id:
        raise OrderRuleViolation("Your cart restaurant no longer matches its dishes.")

    try:
        for item in items:
            validate_dish_for_user(user, item.dish)
    except CartRuleViolation as exc:
        raise OrderRuleViolation(str(exc)) from exc

    subtotal = sum(
        (item.dish.price * item.quantity for item in items),
        start=Decimal("0.00"),
    )
    delivery_fee = settings.ORDER_DELIVERY_FEE
    total = subtotal + delivery_fee
    delivery_address = user.address.strip()
    if not delivery_address and not allow_missing_delivery_address:
        raise MissingDeliveryAddressError(
            "Add a delivery address in Profile settings before placing an order."
        )
    delivery_latitude = user.delivery_latitude
    delivery_longitude = user.delivery_longitude
    estimated_delivery_minutes = None
    if delivery_latitude is not None and delivery_longitude is not None:
        # Competition docs do not define aggregation for multiple dishes. The order
        # ETA uses the longest dish prep time (parallel preparation), plus travel.
        preparation_minutes = max(item.dish.prep_time_minutes for item in items)
        estimate = estimate_delivery(
            user_latitude=delivery_latitude,
            user_longitude=delivery_longitude,
            restaurant_latitude=restaurant.latitude,
            restaurant_longitude=restaurant.longitude,
            preparation_minutes=preparation_minutes,
        )
        estimated_delivery_minutes = estimate.estimated_delivery_minutes
    payload = _fingerprint_payload(
        user, cart, restaurant, items, delivery_address,
        delivery_latitude, delivery_longitude, estimated_delivery_minutes,
    )
    return CurrentCartSnapshot(
        cart=cart,
        restaurant=restaurant,
        items=items,
        subtotal=subtotal,
        delivery_fee=delivery_fee,
        total=total,
        fingerprint=_fingerprint(payload),
        delivery_address=delivery_address,
        delivery_latitude=delivery_latitude,
        delivery_longitude=delivery_longitude,
        estimated_delivery_minutes=estimated_delivery_minutes,
    )


@transaction.atomic
def build_order_preview(
    user: User,
    *,
    allow_missing_delivery_address: bool = False,
) -> CurrentCartSnapshot:
    locked_user = User.objects.select_for_update().get(pk=user.pk)
    return _capture_current_cart(
        locked_user,
        lock=True,
        allow_missing_delivery_address=allow_missing_delivery_address,
    )


def serialize_order_preview(snapshot: CurrentCartSnapshot) -> dict[str, Any]:
    return {
        "restaurant": {
            "id": snapshot.restaurant.pk,
            "external_id": snapshot.restaurant.external_id,
            "name": snapshot.restaurant.name,
        },
        "delivery_address": snapshot.delivery_address,
        "delivery_location": {
            "latitude": str(snapshot.delivery_latitude) if snapshot.delivery_latitude is not None else None,
            "longitude": str(snapshot.delivery_longitude) if snapshot.delivery_longitude is not None else None,
        },
        "estimated_delivery_minutes": snapshot.estimated_delivery_minutes,
        "items": [
            {
                "cart_item_id": item.pk,
                "dish_id": item.dish_id,
                "dish_external_id": item.dish.external_id,
                "dish_name": item.dish.name,
                "prep_time_minutes": item.dish.prep_time_minutes,
                "unit_price": str(item.dish.price),
                "quantity": item.quantity,
                "line_total": str(item.dish.price * item.quantity),
            }
            for item in snapshot.items
        ],
        "subtotal": str(snapshot.subtotal),
        "delivery_fee": str(snapshot.delivery_fee),
        "total": str(snapshot.total),
    }


def _hash_confirmation_id(confirmation_id: str) -> str:
    return hashlib.sha256(confirmation_id.encode()).hexdigest()


@transaction.atomic
def create_order_confirmation(
    user: User,
    snapshot: CurrentCartSnapshot,
    *,
    high_value_approved: bool,
    allow_missing_delivery_address: bool = False,
) -> tuple[str, OrderConfirmation]:
    locked_user = User.objects.select_for_update().get(pk=user.pk)
    current = _capture_current_cart(
        locked_user,
        lock=True,
        allow_missing_delivery_address=allow_missing_delivery_address,
    )
    if current.fingerprint != snapshot.fingerprint:
        raise OrderRuleViolation("Your cart changed during preview. Preview again.")
    confirmation_id = secrets.token_urlsafe(32)
    expires_at = timezone.now() + timedelta(seconds=settings.ORDER_CONFIRMATION_TTL_SECONDS)
    confirmation = OrderConfirmation.objects.create(
        user=locked_user,
        confirmation_token_hash=_hash_confirmation_id(confirmation_id),
        cart_fingerprint=current.fingerprint,
        subtotal_snapshot=current.subtotal,
        delivery_fee_snapshot=current.delivery_fee,
        total_snapshot=current.total,
        delivery_address_snapshot=current.delivery_address,
        delivery_latitude_snapshot=current.delivery_latitude,
        delivery_longitude_snapshot=current.delivery_longitude,
        estimated_delivery_minutes_snapshot=current.estimated_delivery_minutes,
        high_value_approved=high_value_approved,
        expires_at=expires_at,
    )
    return confirmation_id, confirmation


@transaction.atomic
def place_confirmed_order(
    user: User,
    confirmation_id: str,
    *,
    allow_missing_delivery_address: bool = False,
) -> Order:
    locked_user = User.objects.select_for_update().get(pk=user.pk)
    confirmation = (
        OrderConfirmation.objects.select_for_update()
        .filter(
            user_id=locked_user.pk,
            confirmation_token_hash=_hash_confirmation_id(confirmation_id),
        )
        .first()
    )
    now = timezone.now()
    if (
        confirmation is None
        or confirmation.consumed_at is not None
        or confirmation.expires_at <= now
    ):
        raise OrderRuleViolation("Confirmation is invalid, expired, or already used.")

    snapshot = _capture_current_cart(
        locked_user,
        lock=True,
        allow_missing_delivery_address=allow_missing_delivery_address,
    )
    if snapshot.fingerprint != confirmation.cart_fingerprint:
        raise OrderRuleViolation("Your cart or order details changed after preview. Preview again.")
    if (
        snapshot.subtotal != confirmation.subtotal_snapshot
        or snapshot.delivery_fee != confirmation.delivery_fee_snapshot
        or snapshot.total != confirmation.total_snapshot
    ):
        raise OrderRuleViolation("Order prices changed after preview. Preview again.")
    requires_high_value_approval = snapshot.total > settings.ORDER_HIGH_VALUE_THRESHOLD
    if requires_high_value_approval and not confirmation.high_value_approved:
        raise OrderRuleViolation("Explicit high-value approval is required.")

    order = Order.objects.create(
        user=locked_user,
        restaurant=snapshot.restaurant,
        status=Order.Status.PLACED,
        subtotal=snapshot.subtotal,
        delivery_fee=snapshot.delivery_fee,
        total=snapshot.total,
        delivery_address=confirmation.delivery_address_snapshot,
        delivery_latitude=confirmation.delivery_latitude_snapshot,
        delivery_longitude=confirmation.delivery_longitude_snapshot,
        estimated_delivery_minutes=confirmation.estimated_delivery_minutes_snapshot,
        restaurant_external_id_snapshot=snapshot.restaurant.external_id or "",
        status_updated_at=now,
    )
    OrderItem.objects.bulk_create(
        [
            OrderItem(
                order=order,
                dish=item.dish,
                dish_name_snapshot=item.dish.name,
                dish_external_id_snapshot=item.dish.external_id or "",
                unit_price_snapshot=item.dish.price,
                quantity=item.quantity,
                line_total=item.dish.price * item.quantity,
            )
            for item in snapshot.items
        ]
    )
    confirmation.consumed_at = now
    confirmation.save(update_fields=("consumed_at",))
    snapshot.cart.items.all().delete()
    snapshot.cart.restaurant = None
    snapshot.cart.save(update_fields=("restaurant", "updated_at"))
    return order


@transaction.atomic
def cancel_order(user: User, order_id: int) -> Order:
    try:
        order = Order.objects.select_for_update().get(pk=order_id, user_id=user.pk)
    except Order.DoesNotExist as exc:
        raise OrderRuleViolation("Order not found.") from exc
    if order.status not in (Order.Status.PLACED, Order.Status.ACCEPTED):
        raise OrderRuleViolation("Only placed or accepted orders can be cancelled.")
    order.status = Order.Status.CANCELLED
    order.status_updated_at = timezone.now()
    order.save(update_fields=("status", "status_updated_at", "updated_at"))
    return order


@transaction.atomic
def advance_due_orders(*, now=None) -> int:
    current_time = now or timezone.now()
    transitions = {
        Order.Status.PLACED: Order.Status.ACCEPTED,
        Order.Status.ACCEPTED: Order.Status.PREPARING,
        Order.Status.PREPARING: Order.Status.OUT_FOR_DELIVERY,
        Order.Status.OUT_FOR_DELIVERY: Order.Status.DELIVERED,
    }
    updated = 0
    orders = (
        Order.objects.select_for_update(skip_locked=True)
        .filter(status__in=transitions)
        .order_by("status_updated_at", "pk")
    )
    for order in orders:
        duration = settings.ORDER_STATUS_DURATIONS_SECONDS[order.status]
        if (current_time - order.status_updated_at).total_seconds() < duration:
            continue
        order.status = transitions[order.status]
        order.status_updated_at = current_time
        order.save(update_fields=("status", "status_updated_at", "updated_at"))
        updated += 1
    return updated
