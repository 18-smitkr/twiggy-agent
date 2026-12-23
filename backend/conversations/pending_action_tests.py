from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import override_settings
from django.utils import timezone

from cart.models import Cart, CartItem
from conversations.models import Conversation, PendingAction
from conversations.services import (
    PendingActionError,
    create_order_cancellation_pending_action,
    create_order_placement_pending_action,
    invalidate_pending_action,
    mark_expired_pending_action,
    record_high_value_approval,
)
from menu.models import Dish
from orders.models import Order, OrderConfirmation
from orders.services import build_order_preview
from restaurants.models import Restaurant


User = get_user_model()


def make_user(username: str):
    return User.objects.create_user(
        username=username,
        email=f"{username}@example.com",
        password="StrongPassword!42",
        address="10 Market Road, Bengaluru",
    )


def make_conversation(user, title="Pending action test"):
    return Conversation.objects.create(user=user, title=title)


def make_snapshot(user, *, price=Decimal("100.00"), quantity=2):
    restaurant = Restaurant.objects.create(
        name="Pending Action Kitchen",
        city="Bengaluru",
        is_open=True,
    )
    dish = Dish.objects.create(
        restaurant=restaurant,
        name="Vegetable Bowl",
        is_veg=True,
        contains_egg=False,
        is_jain_friendly=True,
        allergens=[],
        price=price,
        prep_time_minutes=10,
        is_available=True,
    )
    cart = Cart.objects.create(user=user, restaurant=restaurant)
    CartItem.objects.create(cart=cart, dish=dish, quantity=quantity)
    return build_order_preview(user)


def make_order(user, *, status=Order.Status.PLACED):
    restaurant = Restaurant.objects.create(
        name="Cancellation Kitchen",
        city="Bengaluru",
        is_open=True,
    )
    return Order.objects.create(
        user=user,
        restaurant=restaurant,
        status=status,
        subtotal=Decimal("100.00"),
        delivery_fee=Decimal("0.00"),
        total=Decimal("100.00"),
        delivery_address=user.address,
    )


@pytest.mark.django_db
def test_order_placement_pending_action_stores_snapshot_and_initial_state():
    user = make_user("pending-place-create")
    conversation = make_conversation(user)
    snapshot = make_snapshot(user)

    action = create_order_placement_pending_action(user, conversation)

    assert action.user == user
    assert action.conversation == conversation
    assert action.action_type == PendingAction.ActionType.ORDER_PLACEMENT
    assert action.status == PendingAction.Status.AWAITING_CONFIRMATION
    assert action.cart_fingerprint == snapshot.fingerprint
    assert action.subtotal_snapshot == snapshot.subtotal
    assert action.delivery_fee_snapshot == snapshot.delivery_fee
    assert action.total_snapshot == snapshot.total
    assert action.high_value_approval_required is False
    assert action.expires_at > timezone.now()


@pytest.mark.django_db
def test_placement_service_rejects_caller_supplied_snapshot_values():
    user = make_user("pending-no-snapshot-override")
    conversation = make_conversation(user)
    supplied_snapshot = make_snapshot(user, price=Decimal("25.00"), quantity=1)

    with pytest.raises(TypeError):
        create_order_placement_pending_action(user, conversation, supplied_snapshot)

    action = create_order_placement_pending_action(user, conversation)
    trusted_snapshot = build_order_preview(user)
    assert action.cart_fingerprint == trusted_snapshot.fingerprint
    assert action.subtotal_snapshot == trusted_snapshot.subtotal
    assert action.delivery_fee_snapshot == trusted_snapshot.delivery_fee
    assert action.total_snapshot == trusted_snapshot.total


@pytest.mark.django_db
def test_cancellation_pending_action_has_owned_order_and_no_cart_snapshot():
    user = make_user("pending-cancel-create")
    conversation = make_conversation(user)
    order = make_order(user)

    action = create_order_cancellation_pending_action(user, conversation, order)

    assert action.user == user
    assert action.conversation == conversation
    assert action.action_type == PendingAction.ActionType.ORDER_CANCELLATION
    assert action.status == PendingAction.Status.AWAITING_CONFIRMATION
    assert action.target_order == order
    assert action.cart_fingerprint is None
    assert action.subtotal_snapshot is None
    assert action.delivery_fee_snapshot is None
    assert action.total_snapshot is None
    assert action.high_value_approval_required is False


@pytest.mark.django_db
def test_creation_rejects_conversation_owned_by_another_user():
    user = make_user("pending-owner")
    other = make_user("pending-other")
    other_conversation = make_conversation(other)
    snapshot = make_snapshot(user)

    with pytest.raises(PendingActionError, match="Conversation not found"):
        create_order_placement_pending_action(user, other_conversation)

    assert not PendingAction.objects.exists()


@pytest.mark.django_db
def test_pending_action_transition_rejects_another_user():
    owner = make_user("pending-transition-owner")
    other = make_user("pending-transition-other")
    conversation = make_conversation(owner)
    snapshot = make_snapshot(owner)
    action = create_order_placement_pending_action(owner, conversation)

    with pytest.raises(PendingActionError, match="Conversation not found"):
        invalidate_pending_action(other, conversation, action)

    assert action.status == PendingAction.Status.AWAITING_CONFIRMATION


@pytest.mark.django_db
def test_pending_action_transition_rejects_another_conversation_for_same_user():
    user = make_user("pending-conversation-owner")
    source_conversation = make_conversation(user, "Source")
    other_conversation = make_conversation(user, "Other")
    snapshot = make_snapshot(user)
    action = create_order_placement_pending_action(user, source_conversation)

    with pytest.raises(PendingActionError, match="Pending action not found"):
        invalidate_pending_action(user, other_conversation, action)

    assert action.status == PendingAction.Status.AWAITING_CONFIRMATION


@pytest.mark.django_db
def test_cancellation_creation_rejects_order_owned_by_another_user():
    user = make_user("cancel-pending-owner")
    other = make_user("cancel-order-owner")
    conversation = make_conversation(user)
    other_order = make_order(other)

    with pytest.raises(PendingActionError, match="Order not found"):
        create_order_cancellation_pending_action(user, conversation, other_order)

    assert not PendingAction.objects.exists()


@pytest.mark.django_db
def test_cancellation_creation_rejects_ineligible_order_status():
    user = make_user("cancel-pending-status")
    conversation = make_conversation(user)
    order = make_order(user, status=Order.Status.CANCELLED)

    with pytest.raises(PendingActionError, match="not eligible"):
        create_order_cancellation_pending_action(user, conversation, order)


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("100.00"))
def test_high_value_approval_advances_only_to_awaiting_confirmation():
    user = make_user("high-approval")
    conversation = make_conversation(user)
    snapshot = make_snapshot(user, price=Decimal("100.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)
    assert action.status == PendingAction.Status.AWAITING_HIGH_VALUE_APPROVAL

    approved = record_high_value_approval(user, conversation, action)

    assert approved.status == PendingAction.Status.AWAITING_CONFIRMATION
    assert approved.high_value_approval_required is True
    assert approved.high_value_approved_at is not None
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("100.00"))
def test_high_value_approval_recomputes_snapshot_and_invalidates_changed_subtotal():
    user = make_user("high-mismatch")
    conversation = make_conversation(user)
    snapshot = make_snapshot(user, price=Decimal("100.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)
    cart_item = CartItem.objects.select_related("dish").get(cart__user=user)
    cart_item.dish.price = Decimal("125.00")
    cart_item.dish.save(update_fields=("price",))

    with pytest.raises(PendingActionError, match="Cart changed"):
        record_high_value_approval(user, conversation, action)

    action.refresh_from_db()
    assert action.status == PendingAction.Status.INVALIDATED
    assert action.high_value_approved_at is None
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("100.00"))
def test_changed_delivery_fee_and_total_invalidate_high_value_action():
    user = make_user("changed-delivery-fee")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("100.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)

    # The amount comparison also detects fee configuration changes that are
    # outside the existing cart fingerprint payload.
    with override_settings(ORDER_DELIVERY_FEE=Decimal("7.50")):
        with pytest.raises(PendingActionError, match="Cart changed"):
            record_high_value_approval(user, conversation, action)

    action.refresh_from_db()
    assert action.status == PendingAction.Status.INVALIDATED
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("100.00"))
def test_caller_cannot_approve_with_arbitrary_fingerprint():
    user = make_user("no-caller-fingerprint")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("100.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)

    with pytest.raises(TypeError):
        record_high_value_approval(
            user,
            conversation,
            action,
            current_cart_fingerprint="f" * 64,
        )

    assert PendingAction.objects.get(pk=action.pk).status == (
        PendingAction.Status.AWAITING_HIGH_VALUE_APPROVAL
    )


@pytest.mark.django_db
def test_high_value_approval_rejects_low_value_action():
    user = make_user("not-high-value")
    conversation = make_conversation(user)
    snapshot = make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)

    with pytest.raises(PendingActionError, match="not awaiting"):
        record_high_value_approval(user, conversation, action)


@pytest.mark.django_db
def test_expired_pending_action_is_marked_and_cannot_be_invalidated():
    user = make_user("expired-pending")
    conversation = make_conversation(user)
    snapshot = make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)
    PendingAction.objects.filter(pk=action.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )

    expired = mark_expired_pending_action(user, conversation, action)

    assert expired.status == PendingAction.Status.EXPIRED
    with pytest.raises(PendingActionError, match="not active"):
        invalidate_pending_action(user, conversation, action)


@pytest.mark.django_db
def test_expired_action_cannot_receive_high_value_approval():
    user = make_user("expired-approval")
    conversation = make_conversation(user)
    snapshot = make_snapshot(user, price=Decimal("1500.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)
    PendingAction.objects.filter(pk=action.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )

    with pytest.raises(PendingActionError, match="expired"):
        record_high_value_approval(user, conversation, action)


@pytest.mark.django_db
def test_invalidated_action_cannot_be_reused_for_approval():
    user = make_user("invalidated-approval")
    conversation = make_conversation(user)
    snapshot = make_snapshot(user, price=Decimal("1500.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)
    invalidate_pending_action(user, conversation, action)

    with pytest.raises(PendingActionError, match="not active"):
        record_high_value_approval(user, conversation, action)


@pytest.mark.django_db
def test_completed_action_cannot_be_reused_or_expired():
    user = make_user("completed-pending")
    conversation = make_conversation(user)
    snapshot = make_snapshot(user, price=Decimal("1500.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)
    PendingAction.objects.filter(pk=action.pk).update(
        status=PendingAction.Status.COMPLETED,
        completed_at=timezone.now(),
    )

    with pytest.raises(PendingActionError, match="not active"):
        invalidate_pending_action(user, conversation, action)
    with pytest.raises(PendingActionError, match="not active"):
        mark_expired_pending_action(user, conversation, action)


@pytest.mark.django_db
def test_database_constraints_reject_invalid_action_shapes_and_statuses():
    user = make_user("pending-db-constraints")
    conversation = make_conversation(user)
    expires_at = timezone.now() + timedelta(minutes=5)

    with pytest.raises(IntegrityError), transaction.atomic():
        PendingAction.objects.create(
            user=user,
            conversation=conversation,
            action_type=PendingAction.ActionType.ORDER_PLACEMENT,
            status=PendingAction.Status.AWAITING_CONFIRMATION,
            expires_at=expires_at,
        )

    order = make_order(user)
    with pytest.raises(IntegrityError), transaction.atomic():
        PendingAction.objects.create(
            user=user,
            conversation=conversation,
            action_type=PendingAction.ActionType.ORDER_CANCELLATION,
            status=PendingAction.Status.AWAITING_CONFIRMATION,
            expires_at=expires_at,
        )

    with pytest.raises(IntegrityError), transaction.atomic():
        PendingAction.objects.create(
            user=user,
            conversation=conversation,
            action_type=PendingAction.ActionType.ORDER_CANCELLATION,
            status="UNKNOWN",
            target_order=order,
            expires_at=expires_at,
        )


@pytest.mark.django_db
def test_database_constraint_rejects_inconsistent_snapshot_total():
    user = make_user("pending-db-total")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)

    with pytest.raises(IntegrityError), transaction.atomic():
        PendingAction.objects.filter(pk=action.pk).update(
            total_snapshot=action.total_snapshot + Decimal("1.00")
        )


@pytest.mark.django_db
def test_conversation_deletion_cascades_to_pending_actions():
    user = make_user("pending-conversation-cascade")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)

    conversation.delete()

    assert not PendingAction.objects.filter(pk=action.pk).exists()


@pytest.mark.django_db
def test_target_order_is_protected_from_deletion_while_pending_action_exists():
    user = make_user("pending-order-protect")
    conversation = make_conversation(user)
    order = make_order(user)
    create_order_cancellation_pending_action(user, conversation, order)

    with pytest.raises(ProtectedError):
        order.delete()

    assert Order.objects.filter(pk=order.pk).exists()


def test_pending_action_has_no_raw_confirmation_or_credential_fields():
    field_names = {field.name for field in PendingAction._meta.fields}

    assert "confirmation_id" not in field_names
    assert "confirmation_token" not in field_names
    assert "jwt" not in field_names
    assert "metadata" not in field_names
