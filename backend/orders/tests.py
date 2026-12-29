from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.conf import settings
from django.core.management import call_command
from django.db import connections
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from cart.models import Cart, CartItem
from conversations.models import Conversation, PendingAction
from menu.models import Dish
from orders.models import Order, OrderConfirmation, OrderItem
from orders.services import (
    OrderRuleViolation,
    advance_due_orders,
    build_order_preview,
    cancel_order as cancel_order_service,
    create_order_confirmation,
    place_confirmed_order,
    serialize_order_preview,
)
from orders.serializers import OrderSerializer
from orders.status_stream import (
    changed_order_statuses,
    owned_order_status_snapshot,
    stream_order_status_events,
)
from restaurants.models import Restaurant


User = get_user_model()


def make_user(username: str = "order-user", *, diet: str = "veg", allergens=None):
    return User.objects.create_user(
        username=username,
        email=f"{username}@example.com",
        password="StrongPassword!42",
        diet=diet,
        allergens=allergens or [],
        address="10 Market Road, Bengaluru",
    )


def make_dish(
    *,
    restaurant: Restaurant | None = None,
    name: str = "Vegetable Bowl",
    price: Decimal = Decimal("100.00"),
    quantity: int = 2,
    **overrides: object,
) -> tuple[Dish, Cart, CartItem, User]:
    user = overrides.pop("user", None) or make_user()
    restaurant = restaurant or Restaurant.objects.create(
        name="Order Kitchen",
        city="Bengaluru",
        is_open=True,
    )
    dish = Dish.objects.create(
        restaurant=restaurant,
        name=name,
        is_veg=True,
        contains_egg=False,
        is_jain_friendly=True,
        allergens=[],
        allergens_known=True,
        price=price,
        prep_time_minutes=10,
        is_available=True,
        **overrides,
    )
    cart = Cart.objects.create(user=user, restaurant=restaurant)
    item = CartItem.objects.create(cart=cart, dish=dish, quantity=quantity)
    return dish, cart, item, user


def auth_client(user: User) -> APIClient:
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def preview_order(client: APIClient, *, approve_high_value: bool = False):
    user = client.handler._force_user
    try:
        snapshot = build_order_preview(user)
    except OrderRuleViolation as exc:
        return SimpleNamespace(status_code=400, data={"detail": str(exc)})
    approval_required = snapshot.total > settings.ORDER_HIGH_VALUE_THRESHOLD
    confirmation_id = None
    expires_at = None
    if not approval_required:
        confirmation_id, confirmation = create_order_confirmation(
            user,
            snapshot,
            high_value_approved=False,
        )
        expires_at = confirmation.expires_at
    return SimpleNamespace(
        status_code=200,
        data={
            "approval_required": approval_required,
            "high_value_approved": False,
            "preview_fingerprint": snapshot.fingerprint,
            "confirmation_id": confirmation_id,
            "expires_at": expires_at,
            "preview": serialize_order_preview(snapshot),
        },
    )


def place_order(client: APIClient, confirmation_id: str):
    try:
        order = place_confirmed_order(client.handler._force_user, confirmation_id)
    except OrderRuleViolation as exc:
        return SimpleNamespace(status_code=400, data={"detail": str(exc)})
    return SimpleNamespace(status_code=201, data=OrderSerializer(order).data)


@pytest.mark.django_db
def test_order_preview_returns_complete_server_calculated_preview_and_confirmation() -> None:
    dish, _, _, user = make_dish(price=Decimal("12.35"), quantity=3)
    response = preview_order(auth_client(user))

    assert response.status_code == 200
    assert response.data["approval_required"] is False
    assert response.data["preview"]["items"][0]["dish_id"] == dish.id
    assert response.data["preview"]["subtotal"] == "37.05"
    assert response.data["preview"]["total"] == "37.05"
    assert response.data["confirmation_id"]
    assert response.data["expires_at"]


@pytest.mark.django_db
@pytest.mark.parametrize("address", ["", "   ", "\t\r\n"])
def test_order_preview_rejects_missing_delivery_address_and_preserves_cart(address: str) -> None:
    _, cart, item, user = make_dish(quantity=1)
    user.address = address
    user.save(update_fields=("address",))

    response = preview_order(auth_client(user))

    assert response.status_code == 400
    assert "delivery address" in response.data["detail"].lower()
    assert CartItem.objects.filter(pk=item.pk, cart=cart).exists()
    assert Order.objects.filter(user=user).count() == 0


@pytest.mark.django_db
def test_place_rechecks_delivery_address_without_requiring_coordinates() -> None:
    _, cart, item, user = make_dish(quantity=1)
    response = preview_order(auth_client(user))
    assert response.status_code == 200
    assert response.data["preview"]["delivery_location"] == {
        "latitude": None,
        "longitude": None,
    }

    user.address = "  \n"
    user.save(update_fields=("address",))
    placed = place_order(auth_client(user), response.data["confirmation_id"])

    assert placed.status_code == 400
    assert "delivery address" in placed.data["detail"].lower()
    assert CartItem.objects.filter(pk=item.pk, cart=cart).exists()
    assert Order.objects.filter(user=user).count() == 0
    confirmation = OrderConfirmation.objects.get(user=user)
    assert confirmation.consumed_at is None


@pytest.mark.django_db
def test_order_preview_calculates_eta_and_returns_external_ids_and_location() -> None:
    restaurant = Restaurant.objects.create(
        external_id="R001", name="Order Kitchen", city="Bengaluru", is_open=True,
        latitude=Decimal("0"), longitude=Decimal("0"),
    )
    user = make_user()
    user.delivery_latitude = Decimal("0")
    user.delivery_longitude = Decimal("0.01")
    user.save(update_fields=("delivery_latitude", "delivery_longitude"))
    dish, _, _, _ = make_dish(user=user, restaurant=restaurant, quantity=1)
    dish.prep_time_minutes = 8
    dish.external_id = "D0005"
    dish.save(update_fields=("prep_time_minutes", "external_id"))
    client = auth_client(user)

    response = preview_order(client)

    assert response.status_code == 200
    preview = response.data["preview"]
    assert preview["delivery_address"] == user.address
    assert preview["delivery_location"] == {"latitude": "0.000000", "longitude": "0.010000"}
    assert preview["restaurant"]["external_id"] == "R001"
    assert preview["items"][0]["dish_external_id"] == "D0005"
    assert preview["estimated_delivery_minutes"] == 11
    confirmation = OrderConfirmation.objects.get(user=user)
    assert confirmation.delivery_latitude_snapshot == user.delivery_latitude
    assert confirmation.delivery_longitude_snapshot == user.delivery_longitude
    assert confirmation.estimated_delivery_minutes_snapshot == 11
    assert dish.restaurant_id == restaurant.pk


@pytest.mark.django_db
def test_order_preview_eta_is_null_when_delivery_coordinates_are_missing() -> None:
    restaurant = Restaurant.objects.create(
        name="Located Kitchen", city="Bengaluru", is_open=True,
        latitude=Decimal("12.0"), longitude=Decimal("77.0"),
    )
    _, _, _, user = make_dish(restaurant=restaurant)

    response = preview_order(auth_client(user))

    assert response.status_code == 200
    assert response.data["preview"]["estimated_delivery_minutes"] is None
    assert response.data["preview"]["delivery_location"] == {"latitude": None, "longitude": None}


@pytest.mark.django_db
def test_order_preview_eta_is_null_when_restaurant_coordinates_are_missing() -> None:
    restaurant = Restaurant.objects.create(name="Unlocated Kitchen", city="Bengaluru", is_open=True)
    _, _, _, user = make_dish(restaurant=restaurant)
    user.delivery_latitude = Decimal("12.0")
    user.delivery_longitude = Decimal("77.0")
    user.save(update_fields=("delivery_latitude", "delivery_longitude"))

    response = preview_order(auth_client(user))

    assert response.status_code == 200
    assert response.data["preview"]["estimated_delivery_minutes"] is None


@pytest.mark.django_db
def test_confirmation_id_is_random_and_only_its_hash_is_stored() -> None:
    _, _, _, user = make_dish()
    response = preview_order(auth_client(user))
    confirmation_id = response.data["confirmation_id"]
    confirmation = OrderConfirmation.objects.get(user=user)

    assert len(confirmation_id) >= 40
    assert confirmation_id not in confirmation.confirmation_token_hash
    assert confirmation.confirmation_token_hash != confirmation_id
    assert confirmation.expires_at > timezone.now()


@pytest.mark.django_db
def test_expired_confirmation_is_rejected() -> None:
    _, _, _, user = make_dish()
    client = auth_client(user)
    confirmation_id = preview_order(client).data["confirmation_id"]
    OrderConfirmation.objects.filter(user=user).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )

    response = place_order(client, confirmation_id)

    assert response.status_code == 400
    assert Order.objects.count() == 0


@pytest.mark.django_db
def test_invalid_and_cross_user_confirmations_are_rejected() -> None:
    _, _, _, owner = make_dish()
    owner_client = auth_client(owner)
    token = preview_order(owner_client).data["confirmation_id"]
    other_client = auth_client(make_user("different-order-user"))

    invalid = place_order(owner_client, "not-a-valid-confirmation-id-123456")
    cross_user = place_order(other_client, token)

    assert invalid.status_code == 400
    assert cross_user.status_code == 400
    assert Order.objects.count() == 0


@pytest.mark.django_db
def test_cart_modification_invalidates_confirmation() -> None:
    dish, _, item, user = make_dish()
    client = auth_client(user)
    token = preview_order(client).data["confirmation_id"]
    item.quantity = 3
    item.save(update_fields=("quantity",))

    response = place_order(client, token)

    assert response.status_code == 400
    assert Order.objects.count() == 0
    assert CartItem.objects.filter(pk=item.pk, dish=dish).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("changed_field", ["address", "coordinates"])
def test_delivery_location_changes_invalidate_confirmation(changed_field: str) -> None:
    _, _, _, user = make_dish()
    user.delivery_latitude = Decimal("12.0")
    user.delivery_longitude = Decimal("77.0")
    user.save(update_fields=("delivery_latitude", "delivery_longitude"))
    client = auth_client(user)
    token = preview_order(client).data["confirmation_id"]
    if changed_field == "address":
        user.address = "Different address, Bengaluru"
        user.save(update_fields=("address",))
    else:
        user.delivery_latitude = Decimal("13.0")
        user.save(update_fields=("delivery_latitude",))

    response = place_order(client, token)

    assert response.status_code == 400
    assert Order.objects.count() == 0


@pytest.mark.django_db
def test_placed_order_uses_confirmation_delivery_snapshot_and_external_ids() -> None:
    restaurant = Restaurant.objects.create(
        external_id="R002", name="Snapshot Kitchen", city="Bengaluru", is_open=True,
        latitude=Decimal("0"), longitude=Decimal("0"),
    )
    user = make_user()
    user.delivery_latitude = Decimal("0")
    user.delivery_longitude = Decimal("0.01")
    user.save(update_fields=("delivery_latitude", "delivery_longitude"))
    dish, _, _, _ = make_dish(user=user, restaurant=restaurant, quantity=1, external_id="D0006")
    client = auth_client(user)
    preview = preview_order(client)

    placed = place_order(client, preview.data["confirmation_id"])

    assert placed.status_code == 201
    order = Order.objects.get(user=user)
    item = OrderItem.objects.get(order=order)
    assert order.delivery_address == user.address
    assert order.delivery_latitude == Decimal("0.000000")
    assert order.delivery_longitude == Decimal("0.010000")
    assert order.estimated_delivery_minutes == preview.data["preview"]["estimated_delivery_minutes"]
    assert order.restaurant_external_id_snapshot == "R002"
    assert item.dish_external_id_snapshot == "D0006"
    assert item.dish_id == dish.pk


@pytest.mark.django_db
def test_confirmation_is_single_use_and_duplicate_placement_is_prevented() -> None:
    _, _, _, user = make_dish()
    client = auth_client(user)
    token = preview_order(client).data["confirmation_id"]

    first = place_order(client, token)
    second = place_order(client, token)

    assert first.status_code == 201
    assert second.status_code == 400
    assert Order.objects.count() == 1


@pytest.mark.django_db
def test_order_placement_is_atomic_if_item_creation_fails() -> None:
    _, cart, item, user = make_dish()
    client = auth_client(user)
    token = preview_order(client).data["confirmation_id"]

    with patch("orders.services.OrderItem.objects.bulk_create", side_effect=RuntimeError("db error")):
        with pytest.raises(RuntimeError):
            place_order(client, token)

    assert Order.objects.count() == 0
    assert CartItem.objects.filter(pk=item.pk, cart=cart).exists()
    confirmation = OrderConfirmation.objects.get(user=user)
    assert confirmation.consumed_at is None


@pytest.mark.django_db
def test_high_value_preview_requires_explicit_second_approval() -> None:
    _, _, _, user = make_dish(price=Decimal("2500.00"), quantity=1)
    client = auth_client(user)

    first = preview_order(client)
    approved = client.post(
        "/api/orders/preview/",
        {
            "approve_high_value": True,
            "preview_fingerprint": first.data["preview_fingerprint"],
        },
        format="json",
    )

    assert first.status_code == 200
    assert first.data["approval_required"] is True
    assert first.data["high_value_approved"] is False
    assert first.data["confirmation_id"] is None
    assert approved.status_code == 409
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db
def test_high_value_approval_cannot_be_reused_after_cart_changes() -> None:
    _, _, item, user = make_dish(price=Decimal("2500.00"), quantity=1)
    client = auth_client(user)
    first = preview_order(client)
    item.quantity = 2
    item.save(update_fields=("quantity",))

    response = client.post(
        "/api/orders/preview/",
        {
            "approve_high_value": True,
            "preview_fingerprint": first.data["preview_fingerprint"],
        },
        format="json",
    )

    assert response.status_code == 409
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db
def test_high_value_order_cannot_be_placed_without_approval_confirmation() -> None:
    _, _, _, user = make_dish(price=Decimal("2001.00"), quantity=1)
    client = auth_client(user)
    response = preview_order(client)

    assert response.data["confirmation_id"] is None
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db
def test_order_items_keep_historical_name_and_price_snapshots() -> None:
    dish, _, _, user = make_dish(price=Decimal("88.40"), quantity=2)
    client = auth_client(user)
    token = preview_order(client).data["confirmation_id"]
    dish.name = "Renamed Bowl"
    dish.price = Decimal("99.99")
    dish.save(update_fields=("name", "price"))

    response = place_order(client, token)

    assert response.status_code == 400
    new_preview = preview_order(client)
    order_response = place_order(client, new_preview.data["confirmation_id"])
    order_item = OrderItem.objects.get(order_id=order_response.data["id"])
    assert order_item.dish_name_snapshot == "Renamed Bowl"
    assert order_item.unit_price_snapshot == Decimal("99.99")
    assert order_item.line_total == Decimal("199.98")
    dish.price = Decimal("5.00")
    dish.save(update_fields=("price",))
    order_item.refresh_from_db()
    assert order_item.unit_price_snapshot == Decimal("99.99")
    assert order_item.line_total == Decimal("199.98")


@pytest.mark.django_db
def test_successful_order_clears_cart_and_records_snapshots() -> None:
    dish, cart, item, user = make_dish(price=Decimal("23.45"), quantity=2)
    client = auth_client(user)
    token = preview_order(client).data["confirmation_id"]

    response = place_order(client, token)

    order = Order.objects.get(pk=response.data["id"])
    saved_item = OrderItem.objects.get(order=order)
    cart.refresh_from_db()
    assert response.status_code == 201
    assert order.status == Order.Status.PLACED
    assert order.subtotal == Decimal("46.90")
    assert saved_item.dish_name_snapshot == dish.name
    assert saved_item.unit_price_snapshot == Decimal("23.45")
    assert saved_item.quantity == item.quantity
    assert saved_item.line_total == Decimal("46.90")
    assert not cart.items.exists()
    assert cart.restaurant is None


@pytest.mark.django_db
def test_order_list_detail_and_tracking_are_user_scoped() -> None:
    dish, _, _, user = make_dish()
    client = auth_client(user)
    token = preview_order(client).data["confirmation_id"]
    placed = place_order(client, token)
    order_id = placed.data["id"]
    other = auth_client(make_user("tracking-other"))

    assert client.get("/api/orders/").data[0]["id"] == order_id
    assert client.get(f"/api/orders/{order_id}/").status_code == 200
    tracking = client.get(f"/api/orders/{order_id}/track/")
    assert tracking.data["status"] == Order.Status.PLACED
    assert other.get(f"/api/orders/{order_id}/").status_code == 404
    assert other.get(f"/api/orders/{order_id}/track/").status_code == 404
    assert dish.order_items.exists()


@pytest.mark.django_db
@override_settings(
    ORDER_STATUS_DURATIONS_SECONDS={
        "PLACED": 0,
        "ACCEPTED": 0,
        "PREPARING": 0,
        "OUT_FOR_DELIVERY": 0,
    }
)
def test_status_simulator_updates_my_orders_and_tracking_views() -> None:
    dish, _, _, user = make_dish()
    order = Order.objects.create(
        user=user,
        restaurant=dish.restaurant,
        subtotal=Decimal("10.00"),
        delivery_fee=Decimal("0.00"),
        total=Decimal("10.00"),
        status_updated_at=timezone.now() - timedelta(days=1),
    )
    client = auth_client(user)
    expected = [
        Order.Status.ACCEPTED,
        Order.Status.PREPARING,
        Order.Status.OUT_FOR_DELIVERY,
        Order.Status.DELIVERED,
    ]

    for expected_status in expected:
        assert advance_due_orders() == 1
        assert client.get("/api/orders/").data[0]["status"] == expected_status
        assert client.get(f"/api/orders/{order.pk}/track/").data["status"] == expected_status


@pytest.mark.django_db
@override_settings(
    ORDER_STATUS_DURATIONS_SECONDS={
        "PLACED": 0,
        "ACCEPTED": 0,
        "PREPARING": 0,
        "OUT_FOR_DELIVERY": 0,
    }
)
def test_status_simulator_never_advances_cancelled_orders() -> None:
    dish, _, _, user = make_dish()
    order = Order.objects.create(
        user=user,
        restaurant=dish.restaurant,
        status=Order.Status.CANCELLED,
        subtotal=Decimal("10.00"),
        delivery_fee=Decimal("0.00"),
        total=Decimal("10.00"),
        status_updated_at=timezone.now() - timedelta(days=1),
    )

    assert advance_due_orders() == 0
    order.refresh_from_db()
    assert order.status == Order.Status.CANCELLED


@pytest.mark.django_db
def test_user_can_cancel_only_placed_or_accepted_orders() -> None:
    dish, _, _, user = make_dish()
    restaurant = dish.restaurant
    cancellable = Order.objects.create(
        user=user,
        restaurant=restaurant,
        subtotal=Decimal("10.00"),
        delivery_fee=Decimal("0.00"),
        total=Decimal("10.00"),
    )
    too_late = Order.objects.create(
        user=user,
        restaurant=restaurant,
        status=Order.Status.PREPARING,
        subtotal=Decimal("10.00"),
        delivery_fee=Decimal("0.00"),
        total=Decimal("10.00"),
    )
    cancelled = cancel_order_service(user, cancellable.pk)
    assert cancelled.status == Order.Status.CANCELLED
    with pytest.raises(OrderRuleViolation):
        cancel_order_service(user, too_late.pk)
    with pytest.raises(OrderRuleViolation):
        cancel_order_service(make_user("cancel-other"), cancellable.pk)
    legacy = auth_client(user).post(f"/api/orders/{too_late.pk}/cancel/")
    assert legacy.status_code == 409


@pytest.mark.django_db
@override_settings(
    ORDER_STATUS_DURATIONS_SECONDS={
        "PLACED": 0,
        "ACCEPTED": 0,
        "PREPARING": 0,
        "OUT_FOR_DELIVERY": 0,
    }
)
def test_status_simulator_advances_every_lifecycle_transition() -> None:
    dish, _, _, user = make_dish()
    order = Order.objects.create(
        user=user,
        restaurant=dish.restaurant,
        subtotal=Decimal("10.00"),
        delivery_fee=Decimal("0.00"),
        total=Decimal("10.00"),
        status_updated_at=timezone.now() - timedelta(days=1),
    )
    expected = [
        Order.Status.ACCEPTED,
        Order.Status.PREPARING,
        Order.Status.OUT_FOR_DELIVERY,
        Order.Status.DELIVERED,
    ]

    for expected_status in expected:
        assert advance_due_orders() == 1
        order.refresh_from_db()
        assert order.status == expected_status
    assert advance_due_orders() == 0


@pytest.mark.django_db
def test_status_simulator_management_command_supports_one_pass() -> None:
    with patch(
        "orders.management.commands.simulate_order_status.connections.close_all"
    ) as close_all:
        call_command("simulate_order_status", once=True)
    close_all.assert_called_once_with()


def test_status_simulator_closes_connections_after_iteration_failure() -> None:
    with (
        patch(
            "orders.management.commands.simulate_order_status.advance_due_orders",
            side_effect=RuntimeError("synthetic simulator failure"),
        ),
        patch(
            "orders.management.commands.simulate_order_status.connections.close_all"
        ) as close_all,
        pytest.raises(RuntimeError, match="synthetic simulator failure"),
    ):
        call_command("simulate_order_status", once=True)
    close_all.assert_called_once_with()


@pytest.mark.django_db
def test_status_simulator_worker_command_advances_synthetic_order() -> None:
    dish, _, _, user = make_dish()
    order = Order.objects.create(
        user=user,
        restaurant=dish.restaurant,
        subtotal=Decimal("10.00"),
        delivery_fee=Decimal("0.00"),
        total=Decimal("10.00"),
        status_updated_at=timezone.now() - timedelta(days=1),
    )

    with patch(
        "orders.management.commands.simulate_order_status.connections.close_all"
    ):
        call_command("simulate_order_status", once=True)

    order.refresh_from_db()
    assert order.status == Order.Status.ACCEPTED


@pytest.mark.django_db
def test_order_status_stream_requires_auth_and_rejects_delegated_mcp_credential() -> None:
    user = make_user("status-stream-auth")
    anonymous = APIClient().get("/api/orders/events/")
    assert anonymous.status_code == 401

    response = auth_client(user).get("/api/orders/events/")
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/event-stream")
    assert response["Cache-Control"] == "private, no-cache, no-store, must-revalidate"
    assert response["X-Accel-Buffering"] == "no"
    assert hasattr(response.streaming_content, "__aiter__")
    browser_event_stream = auth_client(user).get(
        "/api/orders/events/", HTTP_ACCEPT="text/event-stream"
    )
    assert browser_event_stream.status_code == 200
    assert browser_event_stream["Content-Type"].startswith("text/event-stream")

    delegated = APIClient()
    delegated.force_authenticate(
        user=user,
        token={
            "credential_purpose": "mcp",
            "credential_scopes": ["mcp:orders:read"],
        },
    )
    assert delegated.get("/api/orders/events/").status_code == 403


@pytest.mark.django_db
def test_order_status_stream_snapshots_only_owned_orders_and_detects_changes() -> None:
    dish, _, _, user = make_dish(name="Status Bowl")
    own_order = Order.objects.create(
        user=user,
        restaurant=dish.restaurant,
        subtotal=Decimal("10.00"),
        delivery_fee=Decimal("0.00"),
        total=Decimal("10.00"),
    )
    other_user = make_user("status-stream-other")
    other_order = Order.objects.create(
        user=other_user,
        restaurant=dish.restaurant,
        subtotal=Decimal("11.00"),
        delivery_fee=Decimal("0.00"),
        total=Decimal("11.00"),
    )

    initial = owned_order_status_snapshot(user.pk)
    assert [row["order_id"] for row in initial] == [own_order.pk]
    assert initial[0]["status"] == Order.Status.PLACED
    assert initial[0]["conversation_id"] is None
    assert changed_order_statuses(initial, {}, snapshot=True)[0]["snapshot"] is True

    previous = {
        row["order_id"]: (row["status"], row["status_updated_at"])
        for row in initial
    }
    assert changed_order_statuses(initial, previous) == []

    Order.objects.filter(pk=own_order.pk).update(
        status=Order.Status.PREPARING,
        status_updated_at=timezone.now(),
    )
    changed = owned_order_status_snapshot(user.pk)
    events = changed_order_statuses(changed, previous)
    assert len(events) == 1
    assert events[0]["order_id"] == own_order.pk
    assert events[0]["status"] == Order.Status.PREPARING
    assert other_order.pk not in {row["order_id"] for row in changed}


@pytest.mark.django_db
def test_order_status_snapshot_links_owned_order_to_its_placement_conversation() -> None:
    dish, _, _, user = make_dish(name="Conversation Status Bowl")
    order = Order.objects.create(
        user=user,
        restaurant=dish.restaurant,
        subtotal=Decimal("10.00"),
        delivery_fee=Decimal("0.00"),
        total=Decimal("10.00"),
    )
    conversation = Conversation.objects.create(user=user, title="Order chat")
    PendingAction.objects.create(
        user=user,
        conversation=conversation,
        action_type=PendingAction.ActionType.ORDER_PLACEMENT,
        status=PendingAction.Status.COMPLETED,
        cart_fingerprint="a" * 64,
        subtotal_snapshot=Decimal("10.00"),
        delivery_fee_snapshot=Decimal("0.00"),
        total_snapshot=Decimal("10.00"),
        expires_at=timezone.now() + timedelta(minutes=5),
        completed_at=timezone.now(),
        result_order=order,
    )

    snapshot = owned_order_status_snapshot(user.pk)
    assert snapshot[0]["conversation_id"] == conversation.pk


@pytest.mark.asyncio
async def test_order_status_stream_emits_snapshot_then_only_changed_status() -> None:
    snapshots = [
        [{"order_id": 4, "status": "PLACED", "status_updated_at": "v1", "conversation_id": 2}],
        [{"order_id": 4, "status": "ACCEPTED", "status_updated_at": "v2", "conversation_id": 2}],
    ]

    def read_snapshot(_user_id):
        return snapshots.pop(0)

    stream = stream_order_status_events(17, read_snapshot=read_snapshot, poll_seconds=0)
    first = await anext(stream)
    second = await anext(stream)
    await stream.aclose()

    assert b'"snapshot":true' in first
    assert b'"status":"PLACED"' in first
    assert b'"snapshot":false' in second
    assert b'"status":"ACCEPTED"' in second


@pytest.mark.asyncio
async def test_order_status_stream_closes_connections_after_successful_read() -> None:
    snapshot = [
        {
            "order_id": 7,
            "status": "PLACED",
            "status_updated_at": "v1",
            "conversation_id": None,
        }
    ]
    with patch(
        "orders.status_stream.connections.close_all", wraps=connections.close_all
    ) as close_all:
        stream = stream_order_status_events(17, read_snapshot=lambda _user_id: snapshot)
        await anext(stream)
        await stream.aclose()

    close_all.assert_called_once_with()


@pytest.mark.asyncio
async def test_order_status_stream_closes_connections_when_read_fails() -> None:
    def fail_read(_user_id):
        raise RuntimeError("synthetic snapshot failure")

    with patch(
        "orders.status_stream.connections.close_all", wraps=connections.close_all
    ) as close_all:
        stream = stream_order_status_events(17, read_snapshot=fail_read)
        with pytest.raises(RuntimeError, match="synthetic snapshot failure"):
            await anext(stream)

    close_all.assert_called_once_with()


@pytest.mark.django_db
def test_closed_restaurant_rejected_at_preview() -> None:
    _, _, _, user = make_dish(restaurant=Restaurant.objects.create(name="Closed", city="Bengaluru", is_open=False))

    response = preview_order(auth_client(user))

    assert response.status_code == 400


@pytest.mark.django_db
def test_restaurant_closure_after_preview_invalidates_order() -> None:
    dish, _, _, user = make_dish()
    client = auth_client(user)
    token = preview_order(client).data["confirmation_id"]
    Restaurant.objects.filter(pk=dish.restaurant_id).update(is_open=False)

    response = place_order(client, token)

    assert response.status_code == 400
    assert Order.objects.count() == 0


@pytest.mark.django_db
def test_preview_revalidates_diet_and_allergens() -> None:
    dish, _, _, user = make_dish()
    client = auth_client(user)
    dish.allergens = ["Peanuts"]
    dish.save(update_fields=("allergens",))
    user.allergens = [" peanuts "]
    user.save(update_fields=("allergens",))

    response = preview_order(client)

    assert response.status_code == 400
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db
def test_placement_revalidates_diet_and_allergens() -> None:
    dish, _, _, user = make_dish()
    client = auth_client(user)
    token = preview_order(client).data["confirmation_id"]
    dish.allergens = ["Milk"]
    dish.is_jain_friendly = False
    dish.save(update_fields=("allergens", "is_jain_friendly"))
    user.allergens = [" milk "]
    user.diet = "jain"
    user.save(update_fields=("allergens", "diet"))

    response = place_order(client, token)

    assert response.status_code == 400
    assert Order.objects.count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("method", "url", "data"),
    [
        ("post", "/api/orders/preview/", {}),
        ("post", "/api/orders/place/", {"confirmation_id": "a" * 40}),
        ("get", "/api/orders/", None),
        ("get", "/api/orders/1/", None),
        ("get", "/api/orders/1/track/", None),
        ("post", "/api/orders/1/cancel/", None),
    ],
)
def test_order_endpoints_require_authentication(
    method: str,
    url: str,
    data: dict[str, object] | None,
) -> None:
    response = getattr(APIClient(), method)(url, data, format="json")

    assert response.status_code == 401
