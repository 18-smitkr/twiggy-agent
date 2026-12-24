import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier, Event
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.db import DataError, IntegrityError, connection, transaction
from django.db.models.deletion import ProtectedError
from django.test import override_settings
from django.db import close_old_connections, connections
from django.utils import timezone

from cart.models import Cart, CartItem
from conversations.models import Conversation, PendingAction
from conversations.services import (
    IssuedExecutionGrant,
    PendingActionError,
    ValidatedExecutionCredentialContext,
    confirm_order_cancellation,
    confirm_order_placement,
    consume_execution_grant,
    create_order_cancellation_pending_action,
    create_order_placement_pending_action,
    issue_execution_grant,
    invalidate_pending_action,
    mark_expired_pending_action,
    record_high_value_approval,
    revoke_execution_grant,
)
from menu.models import Dish
from orders.models import Order, OrderConfirmation
from orders.services import advance_due_orders, build_order_preview, place_confirmed_order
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


def authorize_action_for_model_test(action, operation):
    """Set valid synthetic grant metadata without introducing a raw credential."""
    PendingAction.objects.filter(pk=action.pk).update(
        status=PendingAction.Status.EXECUTION_AUTHORIZED,
        execution_grant_hash=f"{action.pk:064x}",
        execution_grant_operation=operation,
        execution_grant_expires_at=action.expires_at - timedelta(seconds=1),
        execution_grant_consumed_at=None,
    )
    action.refresh_from_db()
    return action


def make_execution_credential_context(user, *, parent_seconds=900, delegated_seconds=300):
    now = timezone.now()
    return ValidatedExecutionCredentialContext(
        user_id=user.pk,
        parent_application_expires_at=now + timedelta(seconds=parent_seconds),
        delegated_mcp_expires_at=now + timedelta(seconds=delegated_seconds),
    )


def issue_test_grant(user, conversation, action):
    return issue_execution_grant(
        user,
        conversation,
        action,
        credential_context=make_execution_credential_context(user),
    )


def set_postgres_concurrency_timeouts(application_name=None):
    with connections["default"].cursor() as cursor:
        cursor.execute("SET lock_timeout = '10s'")
        cursor.execute("SET statement_timeout = '20s'")
        if application_name is not None:
            cursor.execute(
                "SELECT set_config('application_name', %s, false)",
                [application_name],
            )


def wait_for_postgres_lock_wait(application_name, timeout=8):
    deadline = monotonic() + timeout
    poll_event = Event()
    while monotonic() < deadline:
        with connections["default"].cursor() as cursor:
            cursor.execute(
                "SELECT 1 FROM pg_stat_activity "
                "WHERE application_name = %s AND wait_event_type = 'Lock'",
                [application_name],
            )
            if cursor.fetchone() is not None:
                return
        poll_event.wait(0.01)
    raise AssertionError(f"PostgreSQL connection {application_name} did not wait on a lock.")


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
def test_database_accepts_valid_placement_and_cancellation_execution_authorizations():
    user = make_user("pending-grant-valid")
    conversation = make_conversation(user)
    make_snapshot(user)
    placement = create_order_placement_pending_action(user, conversation)
    cancellation = create_order_cancellation_pending_action(
        user,
        conversation,
        make_order(user),
    )

    authorize_action_for_model_test(placement, "place_order")
    authorize_action_for_model_test(cancellation, "cancel_order")

    assert PendingAction.objects.get(pk=placement.pk).status == (
        PendingAction.Status.EXECUTION_AUTHORIZED
    )
    assert PendingAction.objects.get(pk=cancellation.pk).status == (
        PendingAction.Status.EXECUTION_AUTHORIZED
    )


@pytest.mark.django_db
def test_database_accepts_null_and_valid_sha256_grant_hashes():
    user = make_user("pending-grant-hash-valid")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)
    assert action.execution_grant_hash is None

    valid_hash = "a" * 64
    PendingAction.objects.filter(pk=action.pk).update(
        status=PendingAction.Status.EXECUTION_AUTHORIZED,
        execution_grant_hash=valid_hash,
        execution_grant_operation="place_order",
        execution_grant_expires_at=action.expires_at - timedelta(seconds=1),
    )
    action.refresh_from_db()
    assert action.execution_grant_hash == valid_hash


@pytest.mark.django_db
@pytest.mark.parametrize(
    "invalid_hash",
    (
        "",
        "a" * 63,
        "a" * 65,
        "A" * 64,
        "g" * 64,
        "a" * 63 + " ",
        "a" * 63 + "\n",
        "a" * 64 + "\n",
    ),
    ids=(
        "empty",
        "short",
        "overlength",
        "uppercase",
        "non-hexadecimal",
        "trailing-space",
        "trailing-newline-at-64-chars",
        "overlength-trailing-newline",
    ),
)
def test_database_rejects_invalid_execution_grant_hashes(invalid_hash):
    last_character = ord(invalid_hash[-1]) if invalid_hash else 0
    user = make_user(f"pending-grant-hash-invalid-{len(invalid_hash)}-{last_character}")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)

    with pytest.raises((DataError, IntegrityError)), transaction.atomic():
        PendingAction.objects.filter(pk=action.pk).update(
            status=PendingAction.Status.EXECUTION_AUTHORIZED,
            execution_grant_hash=invalid_hash,
            execution_grant_operation="place_order",
            execution_grant_expires_at=action.expires_at - timedelta(seconds=1),
        )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "awaiting_status",
    (
        PendingAction.Status.AWAITING_HIGH_VALUE_APPROVAL,
        PendingAction.Status.AWAITING_CONFIRMATION,
    ),
)
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("100.00"))
def test_database_rejects_grant_metadata_in_both_awaiting_states(awaiting_status):
    user = make_user(f"pending-grant-awaiting-{awaiting_status.lower()}")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("100.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)
    if awaiting_status == PendingAction.Status.AWAITING_CONFIRMATION:
        action = record_high_value_approval(user, conversation, action)
    assert action.status == awaiting_status

    with pytest.raises(IntegrityError), transaction.atomic():
        PendingAction.objects.filter(pk=action.pk).update(
            execution_grant_hash=f"{action.pk:064x}",
            execution_grant_operation="place_order",
            execution_grant_expires_at=action.expires_at - timedelta(seconds=1),
        )


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("100.00"))
def test_database_accepts_high_value_grant_only_after_approval():
    user = make_user("pending-grant-high-value-approved")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("100.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)
    assert action.high_value_approval_required is True
    assert action.high_value_approved_at is None

    with pytest.raises(IntegrityError), transaction.atomic():
        PendingAction.objects.filter(pk=action.pk).update(
            status=PendingAction.Status.EXECUTION_AUTHORIZED,
            execution_grant_hash=f"{action.pk:064x}",
            execution_grant_operation="place_order",
            execution_grant_expires_at=action.expires_at - timedelta(seconds=1),
        )

    approved = record_high_value_approval(user, conversation, action)
    assert approved.high_value_approved_at is not None
    authorize_action_for_model_test(approved, "place_order")
    approved.refresh_from_db()
    assert approved.status == PendingAction.Status.EXECUTION_AUTHORIZED
    assert approved.high_value_approved_at is not None


@pytest.mark.django_db
@pytest.mark.parametrize(
    "missing_field",
    (
        "execution_grant_hash",
        "execution_grant_operation",
        "execution_grant_expires_at",
    ),
)
def test_database_rejects_authorized_action_missing_grant_metadata(missing_field):
    user = make_user(f"pending-grant-missing-{missing_field[-4:]}")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)
    values = {
        "status": PendingAction.Status.EXECUTION_AUTHORIZED,
        "execution_grant_hash": f"{action.pk:064x}",
        "execution_grant_operation": "place_order",
        "execution_grant_expires_at": action.expires_at - timedelta(seconds=1),
    }
    values[missing_field] = None

    with pytest.raises(IntegrityError), transaction.atomic():
        PendingAction.objects.filter(pk=action.pk).update(**values)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("action_type", "operation"),
    (
        (PendingAction.ActionType.ORDER_PLACEMENT, "cancel_order"),
        (PendingAction.ActionType.ORDER_CANCELLATION, "place_order"),
    ),
)
def test_database_rejects_grant_operation_for_wrong_action_type(action_type, operation):
    user = make_user(f"pending-grant-op-{operation}")
    conversation = make_conversation(user)
    if action_type == PendingAction.ActionType.ORDER_PLACEMENT:
        make_snapshot(user)
        action = create_order_placement_pending_action(user, conversation)
    else:
        action = create_order_cancellation_pending_action(
            user,
            conversation,
            make_order(user),
        )

    with pytest.raises(IntegrityError), transaction.atomic():
        PendingAction.objects.filter(pk=action.pk).update(
            status=PendingAction.Status.EXECUTION_AUTHORIZED,
            execution_grant_hash=f"{action.pk:064x}",
            execution_grant_operation=operation,
            execution_grant_expires_at=action.expires_at - timedelta(seconds=1),
        )


@pytest.mark.django_db
def test_database_rejects_grant_expiring_after_pending_action():
    user = make_user("pending-grant-late-expiry")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)

    with pytest.raises(IntegrityError), transaction.atomic():
        PendingAction.objects.filter(pk=action.pk).update(
            status=PendingAction.Status.EXECUTION_AUTHORIZED,
            execution_grant_hash=f"{action.pk:064x}",
            execution_grant_operation="place_order",
            execution_grant_expires_at=action.expires_at + timedelta(seconds=1),
        )


@pytest.mark.django_db
def test_database_rejects_consumption_without_grant_and_before_completion():
    user = make_user("pending-grant-consumed-no-grant")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)

    with pytest.raises(IntegrityError), transaction.atomic():
        PendingAction.objects.filter(pk=action.pk).update(
            execution_grant_consumed_at=timezone.now()
        )

    with pytest.raises(IntegrityError), transaction.atomic():
        PendingAction.objects.filter(pk=action.pk).update(
            status=PendingAction.Status.EXECUTION_AUTHORIZED,
            execution_grant_hash=f"{action.pk:064x}",
            execution_grant_operation="place_order",
            execution_grant_expires_at=action.expires_at - timedelta(seconds=1),
            execution_grant_consumed_at=timezone.now(),
        )


@pytest.mark.django_db
def test_database_rejects_completed_grant_backed_action_without_consumption():
    user = make_user("pending-grant-completed-unconsumed")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)

    with pytest.raises(IntegrityError), transaction.atomic():
        PendingAction.objects.filter(pk=action.pk).update(
            status=PendingAction.Status.COMPLETED,
            execution_grant_hash=f"{action.pk:064x}",
            execution_grant_operation="place_order",
            execution_grant_expires_at=action.expires_at - timedelta(seconds=1),
        )


@pytest.mark.django_db
def test_database_enforces_unique_non_null_grant_hash_but_allows_multiple_nulls():
    user = make_user("pending-grant-unique")
    first_conversation = make_conversation(user, "First")
    second_conversation = make_conversation(user, "Second")
    make_snapshot(user)
    first = create_order_placement_pending_action(user, first_conversation)
    second = create_order_placement_pending_action(user, second_conversation)

    # Ordinary rows may share the nullable value.
    assert first.execution_grant_hash is None
    assert second.execution_grant_hash is None
    duplicate_hash = f"{first.pk:064x}"
    authorize_action_for_model_test(first, "place_order")

    with pytest.raises(IntegrityError), transaction.atomic():
        PendingAction.objects.filter(pk=second.pk).update(
            status=PendingAction.Status.EXECUTION_AUTHORIZED,
            execution_grant_hash=duplicate_hash,
            execution_grant_operation="place_order",
            execution_grant_expires_at=second.expires_at - timedelta(seconds=1),
        )


@pytest.mark.django_db
def test_direct_confirmation_services_reject_execution_authorized_actions():
    user = make_user("pending-grant-direct-reject")
    conversation = make_conversation(user)
    make_snapshot(user)
    placement = create_order_placement_pending_action(user, conversation)
    order = make_order(user)
    cancellation = create_order_cancellation_pending_action(user, conversation, order)
    authorize_action_for_model_test(placement, "place_order")
    authorize_action_for_model_test(cancellation, "cancel_order")

    with pytest.raises(PendingActionError, match="not awaiting confirmation"):
        confirm_order_placement(user, conversation, placement)
    with pytest.raises(PendingActionError, match="not awaiting confirmation"):
        confirm_order_cancellation(user, conversation, cancellation)

    assert Order.objects.count() == 1
    assert OrderConfirmation.objects.count() == 0
    order.refresh_from_db()
    assert order.status == Order.Status.PLACED


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("100.00"))
def test_high_value_approval_service_rejects_execution_authorized_action_unchanged():
    user = make_user("pending-grant-approval-service-reject")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("100.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)
    approved = record_high_value_approval(user, conversation, action)
    authorize_action_for_model_test(approved, "place_order")
    order = make_order(user)
    approved.refresh_from_db()
    before = {
        "status": approved.status,
        "high_value_approved_at": approved.high_value_approved_at,
        "execution_grant_hash": approved.execution_grant_hash,
        "execution_grant_operation": approved.execution_grant_operation,
        "execution_grant_expires_at": approved.execution_grant_expires_at,
        "execution_grant_consumed_at": approved.execution_grant_consumed_at,
    }

    with pytest.raises(PendingActionError, match="not active"):
        record_high_value_approval(user, conversation, approved)

    approved.refresh_from_db()
    assert approved.status == before["status"] == PendingAction.Status.EXECUTION_AUTHORIZED
    assert approved.high_value_approved_at == before["high_value_approved_at"]
    assert approved.execution_grant_hash == before["execution_grant_hash"]
    assert approved.execution_grant_operation == before["execution_grant_operation"]
    assert approved.execution_grant_expires_at == before["execution_grant_expires_at"]
    assert approved.execution_grant_consumed_at == before["execution_grant_consumed_at"]
    order.refresh_from_db()
    assert order.status == Order.Status.PLACED
    assert Order.objects.count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    "terminal_status",
    (
        PendingAction.Status.INVALIDATED,
        PendingAction.Status.EXPIRED,
        PendingAction.Status.CANCELLED,
        PendingAction.Status.FAILED,
    ),
)
def test_terminal_action_with_retained_grant_hash_is_not_authorized(terminal_status):
    user = make_user(f"pending-grant-terminal-{terminal_status.lower()}")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)
    authorize_action_for_model_test(action, "place_order")
    PendingAction.objects.filter(pk=action.pk).update(status=terminal_status)
    action.refresh_from_db()

    assert action.execution_grant_hash is not None
    assert action.status == terminal_status
    with pytest.raises(PendingActionError, match="not awaiting confirmation"):
        confirm_order_placement(user, conversation, action)


@pytest.mark.django_db
@override_settings(
    ORDER_HIGH_VALUE_THRESHOLD=Decimal("1000.00"),
    ORDER_DELIVERY_FEE=Decimal("5.00"),
)
def test_direct_placement_and_cancellation_completion_keep_null_grant_hashes():
    user = make_user("pending-direct-completion-null-grant")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("25.00"), quantity=2)
    placement = create_order_placement_pending_action(user, conversation)
    order, completed_placement = confirm_order_placement(user, conversation, placement)
    assert completed_placement.status == PendingAction.Status.COMPLETED
    assert completed_placement.execution_grant_hash is None

    cancellation = create_order_cancellation_pending_action(user, conversation, order)
    cancelled_order, completed_cancellation = confirm_order_cancellation(
        user,
        conversation,
        cancellation,
    )
    assert cancelled_order.status == Order.Status.CANCELLED
    assert completed_cancellation.status == PendingAction.Status.COMPLETED
    assert completed_cancellation.execution_grant_hash is None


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


@pytest.mark.django_db
@override_settings(
    ORDER_HIGH_VALUE_THRESHOLD=Decimal("1000.00"),
    ORDER_DELIVERY_FEE=Decimal("5.00"),
)
def test_confirm_order_placement_places_low_value_order_and_clears_cart():
    user = make_user("confirm-low-value")
    conversation = make_conversation(user)
    snapshot = make_snapshot(user, price=Decimal("25.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)

    order, completed_action = confirm_order_placement(user, conversation, action)

    assert completed_action.status == PendingAction.Status.COMPLETED
    assert completed_action.result_order == order
    assert completed_action.completed_at is not None
    assert order.subtotal == snapshot.subtotal
    assert order.delivery_fee == snapshot.delivery_fee
    assert order.total == snapshot.total
    assert order.delivery_address == snapshot.delivery_address
    item = order.items.get()
    assert item.dish_name_snapshot == snapshot.items[0].dish.name
    assert item.unit_price_snapshot == snapshot.items[0].dish.price
    assert item.quantity == snapshot.items[0].quantity
    assert item.line_total == snapshot.items[0].dish.price * snapshot.items[0].quantity
    assert not CartItem.objects.filter(cart__user=user).exists()
    assert Cart.objects.get(user=user).restaurant_id is None
    confirmation = OrderConfirmation.objects.get(user=user)
    assert confirmation.consumed_at is not None
    assert order.pk == confirmation.user.orders.get().pk


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("100.00"))
def test_confirm_order_placement_succeeds_after_high_value_approval():
    user = make_user("confirm-high-value")
    conversation = make_conversation(user)
    snapshot = make_snapshot(user, price=Decimal("100.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)
    approved = record_high_value_approval(
        user,
        conversation,
        action,
    )

    order, completed_action = confirm_order_placement(user, conversation, approved)

    assert completed_action.status == PendingAction.Status.COMPLETED
    assert completed_action.result_order == order
    assert completed_action.high_value_approved_at is not None
    assert order.total == snapshot.total
    confirmation = OrderConfirmation.objects.get(user=user)
    assert confirmation.high_value_approved is True
    assert confirmation.consumed_at is not None


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("100.00"))
def test_high_value_placement_without_approval_is_invalidated_and_not_placed():
    user = make_user("confirm-missing-approval")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("100.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)
    PendingAction.objects.filter(pk=action.pk).update(
        status=PendingAction.Status.AWAITING_CONFIRMATION,
    )
    action.refresh_from_db()

    with pytest.raises(PendingActionError, match="renewed approval"):
        confirm_order_placement(user, conversation, action)

    action.refresh_from_db()
    assert action.status == PendingAction.Status.INVALIDATED
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("1000.00"))
def test_changed_high_value_threshold_invalidates_low_value_pending_action():
    user = make_user("confirm-threshold-changed")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("100.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)
    assert action.status == PendingAction.Status.AWAITING_CONFIRMATION

    with override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("100.00")):
        with pytest.raises(PendingActionError, match="renewed approval"):
            confirm_order_placement(user, conversation, action)

    action.refresh_from_db()
    assert action.status == PendingAction.Status.INVALIDATED
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db
def test_confirmation_rejects_unowned_or_wrong_type_actions():
    owner = make_user("confirm-owner")
    other = make_user("confirm-other")
    conversation = make_conversation(owner)
    snapshot = make_snapshot(owner, price=Decimal("25.00"), quantity=2)
    action = create_order_placement_pending_action(owner, conversation)

    with pytest.raises(PendingActionError, match="Conversation not found"):
        confirm_order_placement(other, conversation, action)

    other_conversation = make_conversation(owner, "Other")
    with pytest.raises(PendingActionError, match="Pending action not found"):
        confirm_order_placement(owner, other_conversation, action)

    order = make_order(owner)
    cancellation = create_order_cancellation_pending_action(owner, conversation, order)
    with pytest.raises(PendingActionError, match="not an order placement"):
        confirm_order_placement(owner, conversation, cancellation)

    assert Order.objects.count() == 1
    assert OrderConfirmation.objects.count() == 0
    assert snapshot.total > 0


@pytest.mark.django_db
def test_expired_and_invalidated_actions_cannot_be_confirmed():
    expired_user = make_user("confirm-expired")
    expired_conversation = make_conversation(expired_user)
    make_snapshot(expired_user, price=Decimal("25.00"), quantity=2)
    expired_action = create_order_placement_pending_action(
        expired_user,
        expired_conversation,
    )
    PendingAction.objects.filter(pk=expired_action.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )

    with pytest.raises(PendingActionError, match="expired"):
        confirm_order_placement(expired_user, expired_conversation, expired_action)

    invalid_user = make_user("confirm-invalidated")
    invalid_conversation = make_conversation(invalid_user)
    make_snapshot(invalid_user, price=Decimal("25.00"), quantity=2)
    invalid_action = create_order_placement_pending_action(
        invalid_user,
        invalid_conversation,
    )
    invalidate_pending_action(invalid_user, invalid_conversation, invalid_action)

    with pytest.raises(PendingActionError, match="not awaiting confirmation"):
        confirm_order_placement(invalid_user, invalid_conversation, invalid_action)

    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db
def test_action_expiring_during_preview_lock_acquisition_is_rejected():
    user = make_user("confirm-expires-during-preview")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("25.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)
    times = iter(
        (
            action.expires_at - timedelta(microseconds=1),
            action.expires_at + timedelta(microseconds=1),
        )
    )

    # Preview remains real; the service clock advances only after the preview
    # has acquired its cart-related locks.
    with patch(
        "conversations.services.timezone",
        SimpleNamespace(now=lambda: next(times)),
    ):
        with pytest.raises(PendingActionError, match="expired"):
            confirm_order_placement(user, conversation, action)

    action.refresh_from_db()
    assert action.status == PendingAction.Status.AWAITING_CONFIRMATION
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0
    assert CartItem.objects.filter(cart__user=user).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("changed_field", ["quantity", "price", "address"])
def test_cart_or_delivery_changes_invalidate_confirmation(changed_field):
    user = make_user(f"confirm-changed-{changed_field}")
    conversation = make_conversation(user)
    _snapshot = make_snapshot(user, price=Decimal("25.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)
    cart_item = CartItem.objects.select_related("dish").get(cart__user=user)
    if changed_field == "quantity":
        cart_item.quantity = 3
        cart_item.save(update_fields=("quantity", "updated_at"))
    elif changed_field == "price":
        cart_item.dish.price = Decimal("30.00")
        cart_item.dish.save(update_fields=("price",))
    else:
        user.address = "99 Changed Road, Bengaluru"
        user.save(update_fields=("address",))

    with pytest.raises(PendingActionError, match="preview changed"):
        confirm_order_placement(user, conversation, action)

    action.refresh_from_db()
    assert action.status == PendingAction.Status.INVALIDATED
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize("invalid_state", ["unavailable", "closed"])
def test_unavailable_dish_or_closed_restaurant_invalidates_confirmation(invalid_state):
    user = make_user(f"confirm-invalid-{invalid_state}")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("25.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)
    item = CartItem.objects.select_related("dish__restaurant").get(cart__user=user)
    if invalid_state == "unavailable":
        item.dish.is_available = False
        item.dish.save(update_fields=("is_available",))
    else:
        item.dish.restaurant.is_open = False
        item.dish.restaurant.save(update_fields=("is_open",))

    with pytest.raises(PendingActionError, match="preview changed"):
        confirm_order_placement(user, conversation, action)

    action.refresh_from_db()
    assert action.status == PendingAction.Status.INVALIDATED
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db
def test_duplicate_confirmation_is_single_use():
    user = make_user("confirm-duplicate")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("25.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)

    order, completed_action = confirm_order_placement(user, conversation, action)
    with pytest.raises(PendingActionError, match="not awaiting confirmation"):
        confirm_order_placement(user, conversation, action)

    assert completed_action.status == PendingAction.Status.COMPLETED
    assert Order.objects.count() == 1
    assert Order.objects.get(pk=order.pk) == completed_action.result_order
    assert OrderConfirmation.objects.count() == 1


@pytest.mark.django_db
def test_second_pending_action_for_same_cart_cannot_place_duplicate_order():
    user = make_user("confirm-multiple-pending")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("25.00"), quantity=2)
    first = create_order_placement_pending_action(user, conversation)
    second = create_order_placement_pending_action(user, conversation)

    first_order, _first_completed = confirm_order_placement(user, conversation, first)
    with pytest.raises(PendingActionError, match="preview changed"):
        confirm_order_placement(user, conversation, second)

    second.refresh_from_db()
    assert second.status == PendingAction.Status.INVALIDATED
    assert Order.objects.count() == 1
    assert Order.objects.get(pk=first_order.pk).items.count() == 1
    assert OrderConfirmation.objects.count() == 1


@pytest.mark.django_db
def test_failed_final_placement_rolls_back_confirmation_order_cart_and_action():
    user = make_user("confirm-rollback")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("25.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)

    def place_then_fail(placed_user, confirmation_id):
        place_confirmed_order(placed_user, confirmation_id)
        raise RuntimeError("simulated post-placement failure")

    with pytest.raises(RuntimeError, match="simulated post-placement failure"):
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setattr(
                "conversations.services.place_confirmed_order",
                place_then_fail,
            )
            confirm_order_placement(user, conversation, action)

    action.refresh_from_db()
    assert action.status == PendingAction.Status.AWAITING_CONFIRMATION
    assert action.result_order is None
    assert action.completed_at is None
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0
    assert CartItem.objects.filter(cart__user=user).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("different_conversations", [False, True])
@pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="Concurrent row-lock verification requires PostgreSQL.",
)
def test_concurrent_distinct_actions_for_same_cart_place_only_one_order(
    different_conversations,
):
    user = make_user("confirm-concurrent")
    conversation = make_conversation(user)
    second_conversation = (
        make_conversation(user, "Second concurrent conversation")
        if different_conversations
        else conversation
    )
    make_snapshot(user, price=Decimal("25.00"), quantity=2)
    first_action = create_order_placement_pending_action(user, conversation)
    second_action = create_order_placement_pending_action(user, second_conversation)
    barrier = Barrier(2)

    def attempt_confirmation(conversation_id, action_id):
        close_old_connections()
        try:
            set_postgres_concurrency_timeouts()
            thread_user = User.objects.get(pk=user.pk)
            thread_conversation = Conversation.objects.get(pk=conversation_id)
            barrier.wait(timeout=10)
            return confirm_order_placement(thread_user, thread_conversation, action_id)
        except PendingActionError:
            return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(attempt_confirmation, conversation.pk, first_action.pk),
            executor.submit(
                attempt_confirmation,
                second_conversation.pk,
                second_action.pk,
            ),
        ]
        results = [future.result(timeout=30) for future in futures]

    assert sum(result is not None for result in results) == 1
    assert Order.objects.count() == 1
    assert OrderConfirmation.objects.count() == 1
    first_action.refresh_from_db()
    second_action.refresh_from_db()
    actions = (first_action, second_action)
    assert sum(action.status == PendingAction.Status.COMPLETED for action in actions) == 1
    assert sum(action.status == PendingAction.Status.INVALIDATED for action in actions) == 1
    completed_action = next(
        action for action in actions if action.status == PendingAction.Status.COMPLETED
    )
    invalidated_action = next(
        action for action in actions if action.status == PendingAction.Status.INVALIDATED
    )
    assert completed_action.result_order_id is not None
    assert completed_action.completed_at is not None
    assert invalidated_action.result_order_id is None
    assert OrderConfirmation.objects.get(user=user).consumed_at is not None
    assert not CartItem.objects.filter(cart__user=user).exists()
    assert Cart.objects.get(user=user).restaurant_id is None


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="Concurrent row-lock verification requires PostgreSQL.",
)
def test_concurrent_confirmations_for_same_action_place_only_one_order():
    user = make_user("confirm-same-action-concurrent")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("25.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)
    barrier = Barrier(2)

    def attempt_confirmation():
        close_old_connections()
        try:
            set_postgres_concurrency_timeouts()
            thread_user = User.objects.get(pk=user.pk)
            thread_conversation = Conversation.objects.get(pk=conversation.pk)
            barrier.wait(timeout=10)
            return confirm_order_placement(thread_user, thread_conversation, action.pk)
        except PendingActionError:
            return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(attempt_confirmation) for _ in range(2)]
        results = [future.result(timeout=30) for future in futures]

    assert sum(result is not None for result in results) == 1
    assert Order.objects.count() == 1
    assert OrderConfirmation.objects.count() == 1
    action.refresh_from_db()
    assert action.status == PendingAction.Status.COMPLETED
    assert action.result_order_id == Order.objects.get().pk
    assert not CartItem.objects.filter(cart__user=user).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("status", [Order.Status.PLACED, Order.Status.ACCEPTED])
def test_confirm_order_cancellation_completes_eligible_order(status):
    user = make_user(f"cancel-success-{status.lower()}")
    conversation = make_conversation(user)
    order = make_order(user, status=status)
    action = create_order_cancellation_pending_action(user, conversation, order)

    cancelled, completed_action = confirm_order_cancellation(user, conversation, action)

    order.refresh_from_db()
    assert cancelled.pk == order.pk
    assert order.status == Order.Status.CANCELLED
    assert completed_action.status == PendingAction.Status.COMPLETED
    assert completed_action.completed_at is not None
    assert completed_action.target_order_id == order.pk
    assert completed_action.result_order_id is None


@pytest.mark.django_db
@pytest.mark.parametrize(
    "status",
    [Order.Status.PREPARING, Order.Status.OUT_FOR_DELIVERY, Order.Status.DELIVERED, Order.Status.CANCELLED],
)
def test_cancellation_preview_revalidation_invalidates_order_that_became_ineligible(status):
    user = make_user(f"cancel-stale-{status.lower()}")
    conversation = make_conversation(user)
    order = make_order(user)
    action = create_order_cancellation_pending_action(user, conversation, order)
    Order.objects.filter(pk=order.pk).update(status=status)

    with pytest.raises(PendingActionError, match="no longer available"):
        confirm_order_cancellation(user, conversation, action)

    action.refresh_from_db()
    order.refresh_from_db()
    assert action.status == PendingAction.Status.INVALIDATED
    assert order.status == status


@pytest.mark.django_db
def test_cancellation_rejects_wrong_action_ownership_and_type():
    user = make_user("cancel-ownership")
    other = make_user("cancel-ownership-other")
    conversation = make_conversation(user)
    other_conversation = make_conversation(user, "Other conversation")
    order = make_order(user)
    action = create_order_cancellation_pending_action(user, conversation, order)

    with pytest.raises(PendingActionError, match="Conversation not found"):
        confirm_order_cancellation(other, conversation, action)
    with pytest.raises(PendingActionError, match="Pending action not found"):
        confirm_order_cancellation(user, other_conversation, action)

    make_snapshot(user, price=Decimal("10.00"), quantity=1)
    placement = create_order_placement_pending_action(user, conversation)
    with pytest.raises(PendingActionError, match="not an order cancellation"):
        confirm_order_cancellation(user, conversation, placement)

    order.refresh_from_db()
    assert order.status == Order.Status.PLACED


@pytest.mark.django_db
def test_expired_and_invalidated_cancellation_actions_cannot_be_reused():
    user = make_user("cancel-expired")
    conversation = make_conversation(user)
    expired_order = make_order(user)
    expired = create_order_cancellation_pending_action(user, conversation, expired_order)
    PendingAction.objects.filter(pk=expired.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )

    with pytest.raises(PendingActionError, match="no longer available"):
        confirm_order_cancellation(user, conversation, expired)
    expired.refresh_from_db()
    assert expired.status == PendingAction.Status.EXPIRED
    expired_order.refresh_from_db()
    assert expired_order.status == Order.Status.PLACED

    invalid_order = make_order(user)
    invalid = create_order_cancellation_pending_action(user, conversation, invalid_order)
    invalidate_pending_action(user, conversation, invalid)
    with pytest.raises(PendingActionError, match="not awaiting confirmation"):
        confirm_order_cancellation(user, conversation, invalid)
    invalid_order.refresh_from_db()
    assert invalid_order.status == Order.Status.PLACED


@pytest.mark.django_db
def test_cancellation_expiring_while_order_lock_is_acquired_is_rejected():
    user = make_user("cancel-expiry-lock")
    conversation = make_conversation(user)
    order = make_order(user)
    action = create_order_cancellation_pending_action(user, conversation, order)
    times = iter(
        (
            action.expires_at - timedelta(microseconds=1),
            action.expires_at + timedelta(microseconds=1),
        )
    )

    with patch(
        "conversations.services.timezone",
        SimpleNamespace(now=lambda: next(times)),
    ):
        with pytest.raises(PendingActionError, match="no longer available"):
            confirm_order_cancellation(user, conversation, action)

    action.refresh_from_db()
    order.refresh_from_db()
    assert action.status == PendingAction.Status.EXPIRED
    assert order.status == Order.Status.PLACED


@pytest.mark.django_db
def test_cancellation_rolls_back_order_and_action_when_service_fails_after_update():
    user = make_user("cancel-rollback")
    conversation = make_conversation(user)
    order = make_order(user)
    action = create_order_cancellation_pending_action(user, conversation, order)

    from orders.services import OrderRuleViolation, cancel_order as real_cancel_order

    def cancel_then_fail(*args, **kwargs):
        real_cancel_order(*args, **kwargs)
        raise OrderRuleViolation("simulated downstream rejection")

    with patch("conversations.services.cancel_order", side_effect=cancel_then_fail):
        with pytest.raises(PendingActionError, match="could not be completed"):
            confirm_order_cancellation(user, conversation, action)

    action.refresh_from_db()
    order.refresh_from_db()
    assert action.status == PendingAction.Status.AWAITING_CONFIRMATION
    assert action.completed_at is None
    assert order.status == Order.Status.PLACED


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("distinct_actions", [False, True])
@pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="Concurrent row-lock verification requires PostgreSQL.",
)
def test_concurrent_cancellation_requests_cancel_order_once(distinct_actions):
    user = make_user(f"cancel-concurrent-{distinct_actions}")
    conversation = make_conversation(user)
    second_conversation = (
        make_conversation(user, "Second cancellation conversation")
        if distinct_actions
        else conversation
    )
    order = make_order(user)
    first = create_order_cancellation_pending_action(user, conversation, order)
    second = (
        create_order_cancellation_pending_action(user, second_conversation, order)
        if distinct_actions
        else first
    )
    barrier = Barrier(2)

    def attempt(conversation_id, action_id):
        close_old_connections()
        try:
            set_postgres_concurrency_timeouts()
            thread_user = User.objects.get(pk=user.pk)
            thread_conversation = Conversation.objects.get(pk=conversation_id)
            barrier.wait(timeout=10)
            return confirm_order_cancellation(thread_user, thread_conversation, action_id)
        except PendingActionError:
            return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(attempt, conversation.pk, first.pk),
            executor.submit(attempt, second_conversation.pk, second.pk),
        ]
        results = [future.result(timeout=30) for future in futures]

    assert sum(result is not None for result in results) == 1
    order.refresh_from_db()
    assert order.status == Order.Status.CANCELLED
    actions = [PendingAction.objects.get(pk=first.pk)]
    if distinct_actions:
        actions.append(PendingAction.objects.get(pk=second.pk))
        assert sum(item.status == PendingAction.Status.INVALIDATED for item in actions) == 1
    assert sum(item.status == PendingAction.Status.COMPLETED for item in actions) == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("advancement_first", [True, False])
@pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="Concurrent order-lock verification requires PostgreSQL.",
)
@override_settings(
    ORDER_STATUS_DURATIONS_SECONDS={
        "PLACED": 0,
        "ACCEPTED": 0,
        "PREPARING": 0,
        "OUT_FOR_DELIVERY": 0,
    }
)
def test_cancellation_serializes_with_real_order_status_advancement(advancement_first):
    user = make_user(f"cancel-advance-race-{advancement_first}")
    conversation = make_conversation(user)
    order = make_order(user, status=Order.Status.PLACED)
    action = create_order_cancellation_pending_action(user, conversation, order)
    advancement_locked = Event()
    cancellation_locked = Event()
    release_advancement = Event()
    release_cancellation = Event()
    future_time = timezone.now() + timedelta(days=1)

    def advance_and_hold_order_lock():
        close_old_connections()
        try:
            set_postgres_concurrency_timeouts("twiggy_status_advancer")
            with transaction.atomic():
                Order.objects.select_for_update().get(pk=order.pk)
                advance_due_orders(now=future_time)
                advanced_count = advance_due_orders(
                    now=future_time + timedelta(seconds=1)
                )
                assert advanced_count == 1
                advancement_locked.set()
                if not release_advancement.wait(timeout=10):
                    raise TimeoutError("Advancement lock release timed out.")
                return Order.objects.get(pk=order.pk).status
        finally:
            connections.close_all()

    def attempt_cancellation(application_name):
        close_old_connections()
        try:
            set_postgres_concurrency_timeouts(application_name)
            thread_user = User.objects.get(pk=user.pk)
            thread_conversation = Conversation.objects.get(pk=conversation.pk)
            try:
                return confirm_order_cancellation(
                    thread_user,
                    thread_conversation,
                    action.pk,
                )
            except PendingActionError:
                return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        if advancement_first:
            advancement_future = executor.submit(advance_and_hold_order_lock)
            assert advancement_locked.wait(timeout=10)
            cancellation_future = executor.submit(
                attempt_cancellation,
                "twiggy_cancel_waiter",
            )
            try:
                wait_for_postgres_lock_wait("twiggy_cancel_waiter")
            finally:
                release_advancement.set()
            assert advancement_future.result(timeout=15) == Order.Status.PREPARING
            assert cancellation_future.result(timeout=15) is None
        else:
            from orders.services import cancel_order as real_cancel_order

            def cancel_and_hold_order_lock(cancel_user, order_id):
                cancelled = real_cancel_order(cancel_user, order_id)
                cancellation_locked.set()
                if not release_cancellation.wait(timeout=10):
                    raise TimeoutError("Cancellation lock release timed out.")
                return cancelled

            with patch(
                "conversations.services.cancel_order",
                side_effect=cancel_and_hold_order_lock,
            ):
                cancellation_future = executor.submit(
                    attempt_cancellation,
                    "twiggy_cancel_holder",
                )
                assert cancellation_locked.wait(timeout=10)
                try:
                    # advance_due_orders uses SKIP LOCKED, so it must leave the
                    # in-flight cancelled row untouched and return zero updates.
                    assert advance_due_orders(now=future_time) == 0
                finally:
                    release_cancellation.set()
                result = cancellation_future.result(timeout=15)
                assert result is not None

    order.refresh_from_db()
    action.refresh_from_db()
    if advancement_first:
        assert order.status == Order.Status.PREPARING
        assert action.status == PendingAction.Status.INVALIDATED
        assert action.completed_at is None
    else:
        assert order.status == Order.Status.CANCELLED
        assert action.status == PendingAction.Status.COMPLETED
        assert action.completed_at is not None


@pytest.mark.django_db
@override_settings(EXECUTION_GRANT_LIFETIME_SECONDS=60)
def test_issue_low_value_placement_grant_is_one_time_and_does_not_mutate_commerce():
    user = make_user("grant-low-value")
    conversation = make_conversation(user)
    snapshot = make_snapshot(user, price=Decimal("25.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)
    context = make_execution_credential_context(user)
    cart_item = CartItem.objects.get(cart__user=user)

    issued = issue_execution_grant(
        user,
        conversation,
        action,
        credential_context=context,
    )

    assert isinstance(issued, IssuedExecutionGrant)
    assert len(issued.credential) >= 40
    assert issued.pending_action.status == PendingAction.Status.EXECUTION_AUTHORIZED
    assert issued.pending_action.execution_grant_operation == "place_order"
    assert issued.pending_action.execution_grant_hash == hashlib.sha256(
        issued.credential.encode("ascii")
    ).hexdigest()
    assert issued.pending_action.execution_grant_hash != issued.credential
    assert issued.pending_action.execution_grant_consumed_at is None
    assert issued.pending_action.execution_grant_expires_at <= (
        timezone.now() + timedelta(seconds=60)
    )
    assert issued.pending_action.execution_grant_expires_at <= action.expires_at
    assert issued.pending_action.execution_grant_expires_at <= context.parent_application_expires_at
    assert issued.pending_action.execution_grant_expires_at <= context.delegated_mcp_expires_at
    assert issued.credential not in repr(issued)
    assert CartItem.objects.get(pk=cart_item.pk).quantity == 2
    assert Cart.objects.filter(user=user).exists()
    assert Order.objects.filter(user=user).count() == 0
    assert OrderConfirmation.objects.filter(user=user).count() == 0
    assert snapshot.total == action.total_snapshot


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("100.00"))
def test_issue_approved_high_value_placement_grant():
    user = make_user("grant-high-value")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("100.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)
    assert action.status == PendingAction.Status.AWAITING_HIGH_VALUE_APPROVAL

    with pytest.raises(PendingActionError, match="awaiting confirmation"):
        issue_execution_grant(
            user,
            conversation,
            action,
            credential_context=make_execution_credential_context(user),
        )

    approved = record_high_value_approval(user, conversation, action)
    issued = issue_execution_grant(
        user,
        conversation,
        approved,
        credential_context=make_execution_credential_context(user),
    )
    assert issued.pending_action.status == PendingAction.Status.EXECUTION_AUTHORIZED
    assert issued.pending_action.high_value_approved_at is not None
    assert issued.pending_action.execution_grant_operation == "place_order"
    assert Order.objects.filter(user=user).count() == 0
    assert OrderConfirmation.objects.filter(user=user).count() == 0


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("100.00"))
def test_issue_invalidates_high_value_action_missing_approval():
    user = make_user("grant-high-value-unapproved")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("100.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)
    PendingAction.objects.filter(pk=action.pk).update(
        status=PendingAction.Status.AWAITING_CONFIRMATION
    )

    with pytest.raises(PendingActionError, match="invalidated"):
        issue_execution_grant(
            user,
            conversation,
            action,
            credential_context=make_execution_credential_context(user),
        )

    action.refresh_from_db()
    assert action.status == PendingAction.Status.INVALIDATED
    assert action.execution_grant_hash is None


@pytest.mark.django_db
def test_issue_invalidates_placement_when_current_threshold_requires_approval():
    user = make_user("grant-threshold-change")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("100.00"), quantity=2)
    with override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("1000.00")):
        action = create_order_placement_pending_action(user, conversation)
    assert action.high_value_approval_required is False

    with override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("100.00")):
        with pytest.raises(PendingActionError, match="invalidated"):
            issue_execution_grant(
                user,
                conversation,
                action,
                credential_context=make_execution_credential_context(user),
            )

    action.refresh_from_db()
    assert action.status == PendingAction.Status.INVALIDATED


@pytest.mark.django_db
def test_issue_eligible_cancellation_grant_does_not_cancel_order():
    user = make_user("grant-cancel-eligible")
    conversation = make_conversation(user)
    order = make_order(user, status=Order.Status.ACCEPTED)
    action = create_order_cancellation_pending_action(user, conversation, order)

    issued = issue_execution_grant(
        user,
        conversation,
        action,
        credential_context=make_execution_credential_context(user),
    )

    assert issued.pending_action.status == PendingAction.Status.EXECUTION_AUTHORIZED
    assert issued.pending_action.execution_grant_operation == "cancel_order"
    order.refresh_from_db()
    assert order.status == Order.Status.ACCEPTED
    assert Order.objects.filter(user=user).count() == 1


@pytest.mark.django_db
def test_issue_grant_enforces_user_conversation_and_action_ownership():
    owner = make_user("grant-owner")
    other = make_user("grant-other")
    conversation = make_conversation(owner)
    other_conversation = make_conversation(owner, "Another conversation")
    make_snapshot(owner)
    action = create_order_placement_pending_action(owner, conversation)
    context = make_execution_credential_context(owner)

    with pytest.raises(PendingActionError, match="Conversation not found"):
        issue_execution_grant(other, conversation, action, credential_context=context)
    with pytest.raises(PendingActionError, match="Pending action not found"):
        issue_execution_grant(owner, other_conversation, action, credential_context=context)
    with pytest.raises(PendingActionError, match="credential context is invalid"):
        issue_execution_grant(
            owner,
            conversation,
            action,
            credential_context=make_execution_credential_context(other),
        )

    action.refresh_from_db()
    assert action.status == PendingAction.Status.AWAITING_CONFIRMATION
    assert action.execution_grant_hash is None


@pytest.mark.django_db
def test_issue_expired_action_persists_expired_status():
    user = make_user("grant-expired-action")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)
    PendingAction.objects.filter(pk=action.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )

    with pytest.raises(PendingActionError, match="expired"):
        issue_execution_grant(
            user,
            conversation,
            action,
            credential_context=make_execution_credential_context(user),
        )

    action.refresh_from_db()
    assert action.status == PendingAction.Status.EXPIRED
    assert action.execution_grant_hash is None


@pytest.mark.django_db
@pytest.mark.parametrize(
    "change_cart",
    ("quantity", "price", "address", "unavailable_dish", "closed_restaurant"),
)
def test_issue_invalidates_changed_or_unavailable_placement_cart(change_cart):
    user = make_user(f"grant-cart-change-{change_cart}")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)
    cart_item = CartItem.objects.get(cart__user=user)
    if change_cart == "quantity":
        CartItem.objects.filter(pk=cart_item.pk).update(quantity=cart_item.quantity + 1)
    elif change_cart == "price":
        Dish.objects.filter(pk=cart_item.dish_id).update(price=Decimal("101.00"))
    elif change_cart == "address":
        User.objects.filter(pk=user.pk).update(address="Changed delivery address")
    elif change_cart == "unavailable_dish":
        Dish.objects.filter(pk=cart_item.dish_id).update(is_available=False)
    else:
        Restaurant.objects.filter(pk=cart_item.dish.restaurant_id).update(is_open=False)

    with pytest.raises(PendingActionError, match="invalidated"):
        issue_execution_grant(
            user,
            conversation,
            action,
            credential_context=make_execution_credential_context(user),
        )

    action.refresh_from_db()
    assert action.status == PendingAction.Status.INVALIDATED
    assert action.execution_grant_hash is None


@pytest.mark.django_db
def test_issue_invalidates_cancellation_if_order_is_no_longer_eligible():
    user = make_user("grant-cancel-status-changed")
    conversation = make_conversation(user)
    order = make_order(user, status=Order.Status.PLACED)
    action = create_order_cancellation_pending_action(user, conversation, order)
    Order.objects.filter(pk=order.pk).update(status=Order.Status.PREPARING)

    with pytest.raises(PendingActionError, match="invalidated"):
        issue_execution_grant(
            user,
            conversation,
            action,
            credential_context=make_execution_credential_context(user),
        )

    action.refresh_from_db()
    order.refresh_from_db()
    assert action.status == PendingAction.Status.INVALIDATED
    assert action.execution_grant_hash is None
    assert order.status == Order.Status.PREPARING


@pytest.mark.django_db
@override_settings(EXECUTION_GRANT_LIFETIME_SECONDS=60)
@pytest.mark.parametrize(
    ("parent_seconds", "delegated_seconds", "action_seconds", "expected_cap"),
    (
        (300, 300, 300, "configured"),
        (10, 300, 300, "parent"),
        (300, 10, 300, "delegated"),
        (300, 300, 10, "action"),
    ),
)
def test_issue_grant_expiry_is_bounded_by_every_credential_and_action(
    parent_seconds,
    delegated_seconds,
    action_seconds,
    expected_cap,
):
    user = make_user(f"grant-expiry-{expected_cap}")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)
    PendingAction.objects.filter(pk=action.pk).update(
        expires_at=timezone.now() + timedelta(seconds=action_seconds)
    )
    action.refresh_from_db()
    context = make_execution_credential_context(
        user,
        parent_seconds=parent_seconds,
        delegated_seconds=delegated_seconds,
    )

    grant = issue_execution_grant(
        user,
        conversation,
        action,
        credential_context=context,
    )

    now = timezone.now()
    expected_lifetime = {
        "configured": 60,
        "parent": parent_seconds,
        "delegated": delegated_seconds,
        "action": action_seconds,
    }[expected_cap]
    assert grant.pending_action.execution_grant_expires_at <= now + timedelta(
        seconds=expected_lifetime
    )
    assert grant.pending_action.execution_grant_expires_at <= action.expires_at
    assert grant.pending_action.execution_grant_expires_at <= context.parent_application_expires_at
    assert grant.pending_action.execution_grant_expires_at <= context.delegated_mcp_expires_at


@pytest.mark.django_db
def test_issue_grant_rejects_unusable_validated_credential_lifetime():
    user = make_user("grant-expired-credential-context")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)
    context = make_execution_credential_context(user, parent_seconds=-1)

    with pytest.raises(PendingActionError, match="usable execution grant lifetime"):
        issue_execution_grant(user, conversation, action, credential_context=context)

    action.refresh_from_db()
    assert action.status == PendingAction.Status.AWAITING_CONFIRMATION
    assert action.execution_grant_hash is None


@pytest.mark.django_db
def test_issue_grant_rechecks_expiry_after_preview_locks_are_acquired():
    user = make_user("grant-expiry-lock-acquired")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)
    before_expiry = action.expires_at - timedelta(microseconds=1)
    after_expiry = action.expires_at + timedelta(microseconds=1)

    with patch(
        "conversations.services.timezone.now",
        side_effect=[before_expiry, after_expiry, after_expiry],
    ):
        with pytest.raises(PendingActionError, match="expired"):
            issue_execution_grant(
                user,
                conversation,
                action,
                credential_context=make_execution_credential_context(user),
            )

    action.refresh_from_db()
    assert action.status == PendingAction.Status.EXPIRED
    assert action.execution_grant_hash is None


@pytest.mark.django_db
def test_unexpected_failure_after_grant_update_rolls_back_authorization():
    user = make_user("grant-issue-rollback")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)
    real_save = PendingAction.save

    def save_then_fail(instance, *args, **kwargs):
        real_save(instance, *args, **kwargs)
        if instance.status == PendingAction.Status.EXECUTION_AUTHORIZED:
            raise RuntimeError("simulated post-write failure")

    with patch.object(PendingAction, "save", autospec=True, side_effect=save_then_fail):
        with pytest.raises(RuntimeError, match="simulated post-write failure"):
            issue_execution_grant(
                user,
                conversation,
                action,
                credential_context=make_execution_credential_context(user),
            )

    action.refresh_from_db()
    assert action.status == PendingAction.Status.AWAITING_CONFIRMATION
    assert action.execution_grant_hash is None
    assert action.execution_grant_operation is None
    assert action.execution_grant_expires_at is None
    assert Order.objects.filter(user=user).count() == 0
    assert OrderConfirmation.objects.filter(user=user).count() == 0


@pytest.mark.django_db
def test_issue_grant_rejects_duplicate_issuance_and_revocation_is_terminal():
    user = make_user("grant-revoke-terminal")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)
    first = issue_execution_grant(
        user,
        conversation,
        action,
        credential_context=make_execution_credential_context(user),
    )
    original_hash = first.pending_action.execution_grant_hash

    with pytest.raises(PendingActionError, match="awaiting confirmation"):
        issue_execution_grant(
            user,
            conversation,
            action,
            credential_context=make_execution_credential_context(user),
        )

    revoked = revoke_execution_grant(user, conversation, action)
    assert revoked.status == PendingAction.Status.INVALIDATED
    assert revoked.execution_grant_hash == original_hash
    assert revoked.execution_grant_operation == "place_order"
    assert revoked.execution_grant_expires_at is not None
    with pytest.raises(PendingActionError, match="awaiting confirmation"):
        issue_execution_grant(
            user,
            conversation,
            action,
            credential_context=make_execution_credential_context(user),
        )
    with pytest.raises(PendingActionError, match="execution-authorized"):
        revoke_execution_grant(user, conversation, action)
    action.refresh_from_db()
    assert action.status == PendingAction.Status.INVALIDATED
    assert action.execution_grant_hash == original_hash


@pytest.mark.django_db
def test_completed_action_cannot_be_revoked():
    user = make_user("grant-revoke-completed")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("25.00"), quantity=1)
    action = create_order_placement_pending_action(user, conversation)
    _order, completed = confirm_order_placement(user, conversation, action)

    with pytest.raises(PendingActionError, match="execution-authorized"):
        revoke_execution_grant(user, conversation, completed)


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="Concurrent grant issuance requires PostgreSQL row locks.",
)
def test_concurrent_grant_issuance_creates_exactly_one_grant():
    user = make_user("grant-concurrent-issue")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)
    barrier = Barrier(2)
    context = make_execution_credential_context(user)

    def attempt_issue():
        close_old_connections()
        try:
            set_postgres_concurrency_timeouts("twiggy_grant_issuer")
            worker_user = User.objects.get(pk=user.pk)
            worker_conversation = Conversation.objects.get(pk=conversation.pk)
            barrier.wait(timeout=8)
            try:
                grant = issue_execution_grant(
                    worker_user,
                    worker_conversation,
                    action.pk,
                    credential_context=context,
                )
                return grant.credential
            except PendingActionError:
                return None
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(attempt_issue) for _ in range(2)]
        results = [future.result(timeout=30) for future in futures]

    assert sum(result is not None for result in results) == 1
    action.refresh_from_db()
    assert action.status == PendingAction.Status.EXECUTION_AUTHORIZED
    assert action.execution_grant_hash is not None
    assert Order.objects.filter(user=user).count() == 0
    assert OrderConfirmation.objects.filter(user=user).count() == 0


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="Direct confirmation race requires PostgreSQL row locks.",
)
def test_direct_confirmation_and_grant_issuance_cannot_both_succeed():
    user = make_user("grant-direct-confirm-race")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("25.00"), quantity=1)
    action = create_order_placement_pending_action(user, conversation)
    barrier = Barrier(2)
    context = make_execution_credential_context(user)

    def worker(operation):
        close_old_connections()
        try:
            set_postgres_concurrency_timeouts(f"twiggy_{operation}_race")
            worker_user = User.objects.get(pk=user.pk)
            worker_conversation = Conversation.objects.get(pk=conversation.pk)
            barrier.wait(timeout=8)
            try:
                if operation == "issue":
                    result = issue_execution_grant(
                        worker_user,
                        worker_conversation,
                        action.pk,
                        credential_context=context,
                    )
                    return "issued", result.credential
                result_order, _completed = confirm_order_placement(
                    worker_user,
                    worker_conversation,
                    action.pk,
                )
                return "completed", result_order.pk
            except PendingActionError:
                return "rejected", None
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        issue_future = executor.submit(worker, "issue")
        confirm_future = executor.submit(worker, "confirm")
        issue_result = issue_future.result(timeout=30)
        confirm_result = confirm_future.result(timeout=30)

    assert not (issue_result[0] == "issued" and confirm_result[0] == "completed")
    action.refresh_from_db()
    if issue_result[0] == "issued":
        assert confirm_result[0] == "rejected"
        assert action.status == PendingAction.Status.EXECUTION_AUTHORIZED
        assert Order.objects.filter(user=user).count() == 0
        assert OrderConfirmation.objects.filter(user=user).count() == 0
    else:
        assert issue_result[0] == "rejected"
        assert confirm_result[0] == "completed"
        assert action.status == PendingAction.Status.COMPLETED
        assert Order.objects.filter(user=user).count() == 1
        assert OrderConfirmation.objects.filter(user=user).count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="Direct cancellation race requires PostgreSQL row locks.",
)
def test_direct_cancellation_and_grant_issuance_cannot_both_succeed():
    user = make_user("grant-cancel-confirm-race")
    conversation = make_conversation(user)
    order = make_order(user, status=Order.Status.ACCEPTED)
    action = create_order_cancellation_pending_action(user, conversation, order)
    barrier = Barrier(2)
    context = make_execution_credential_context(user)

    def worker(operation):
        close_old_connections()
        try:
            set_postgres_concurrency_timeouts(f"twiggy_{operation}_cancel_race")
            worker_user = User.objects.get(pk=user.pk)
            worker_conversation = Conversation.objects.get(pk=conversation.pk)
            barrier.wait(timeout=8)
            try:
                if operation == "issue":
                    grant = issue_execution_grant(
                        worker_user,
                        worker_conversation,
                        action.pk,
                        credential_context=context,
                    )
                    return "issued", grant.credential
                cancelled, _completed = confirm_order_cancellation(
                    worker_user,
                    worker_conversation,
                    action.pk,
                )
                return "cancelled", cancelled.pk
            except PendingActionError:
                return "rejected", None
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        issue_future = executor.submit(worker, "issue")
        cancel_future = executor.submit(worker, "cancel")
        issue_result = issue_future.result(timeout=30)
        cancel_result = cancel_future.result(timeout=30)

    assert not (issue_result[0] == "issued" and cancel_result[0] == "cancelled")
    action.refresh_from_db()
    order.refresh_from_db()
    if issue_result[0] == "issued":
        assert cancel_result[0] == "rejected"
        assert action.status == PendingAction.Status.EXECUTION_AUTHORIZED
        assert order.status == Order.Status.ACCEPTED
    else:
        assert issue_result[0] == "rejected"
        assert cancel_result[0] == "cancelled"
        assert action.status == PendingAction.Status.COMPLETED
        assert order.status == Order.Status.CANCELLED


@pytest.mark.django_db
@override_settings(
    ORDER_HIGH_VALUE_THRESHOLD=Decimal("1000.00"),
    ORDER_DELIVERY_FEE=Decimal("5.00"),
)
def test_consume_low_value_placement_atomically_places_and_consumes():
    user = make_user("grant-consume-low")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("25.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)
    grant = issue_test_grant(user, conversation, action)

    order, completed = consume_execution_grant(
        user,
        conversation,
        action,
        grant.credential,
        "place_order",
        credential_context=make_execution_credential_context(user),
    )

    assert order.status == Order.Status.PLACED
    assert completed.status == PendingAction.Status.COMPLETED
    assert completed.result_order_id == order.pk
    assert completed.completed_at is not None
    assert completed.execution_grant_consumed_at is not None
    assert completed.execution_grant_hash == grant.pending_action.execution_grant_hash
    assert not CartItem.objects.filter(cart__user=user).exists()
    confirmation = OrderConfirmation.objects.get(user=user)
    assert confirmation.consumed_at is not None
    assert grant.credential not in repr((order, completed))


@pytest.mark.django_db
@override_settings(
    ORDER_HIGH_VALUE_THRESHOLD=Decimal("100.00"),
    ORDER_DELIVERY_FEE=Decimal("5.00"),
)
def test_consume_approved_high_value_placement():
    user = make_user("grant-consume-high")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("100.00"), quantity=2)
    action = create_order_placement_pending_action(user, conversation)
    approved = record_high_value_approval(user, conversation, action)
    grant = issue_test_grant(user, conversation, approved)

    order, completed = consume_execution_grant(
        user,
        conversation,
        approved,
        grant.credential,
        "place_order",
        credential_context=make_execution_credential_context(user),
    )

    assert order.total == Decimal("205.00")
    assert order.status == Order.Status.PLACED
    assert completed.status == PendingAction.Status.COMPLETED
    assert completed.execution_grant_consumed_at is not None
    assert Order.objects.filter(user=user).count() == 1
    assert OrderConfirmation.objects.get(user=user).consumed_at is not None


@pytest.mark.django_db
def test_consume_eligible_cancellation_grant_atomically_cancels_and_consumes():
    user = make_user("grant-consume-cancel")
    conversation = make_conversation(user)
    order = make_order(user, status=Order.Status.ACCEPTED)
    action = create_order_cancellation_pending_action(user, conversation, order)
    grant = issue_test_grant(user, conversation, action)

    cancelled, completed = consume_execution_grant(
        user,
        conversation,
        action,
        grant.credential,
        "cancel_order",
        credential_context=make_execution_credential_context(user),
        target_order_id=order.pk,
    )

    order.refresh_from_db()
    assert cancelled.pk == order.pk
    assert order.status == Order.Status.CANCELLED
    assert completed.status == PendingAction.Status.COMPLETED
    assert completed.target_order_id == order.pk
    assert completed.result_order_id is None
    assert completed.execution_grant_consumed_at is not None
    assert OrderConfirmation.objects.filter(user=user).count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize("raw_credential", ("wrong-token", "", None, "\ud800"))
def test_consume_rejects_incorrect_or_malformed_credential_without_invalidation(raw_credential):
    user = make_user(f"grant-consume-bad-{raw_credential!r}"[:40])
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)
    grant = issue_test_grant(user, conversation, action)
    original_hash = grant.pending_action.execution_grant_hash

    with pytest.raises(PendingActionError, match="invalid"):
        consume_execution_grant(
            user,
            conversation,
            action,
            raw_credential,
            "place_order",
            credential_context=make_execution_credential_context(user),
        )

    action.refresh_from_db()
    assert action.status == PendingAction.Status.EXECUTION_AUTHORIZED
    assert action.execution_grant_hash == original_hash
    assert action.execution_grant_consumed_at is None


@pytest.mark.django_db
def test_consume_rejects_wrong_operation_action_reference_and_target_without_invalidation():
    user = make_user("grant-consume-reference")
    other = make_user("grant-consume-reference-other")
    conversation = make_conversation(user)
    other_conversation = make_conversation(user, "Other")
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)
    grant = issue_test_grant(user, conversation, action)

    attempts = (
        (other, conversation, action, grant.credential, "place_order", None),
        (user, other_conversation, action, grant.credential, "place_order", None),
        (user, conversation, action, grant.credential, "cancel_order", None),
        (user, conversation, action, grant.credential, "place_order", 5),
    )
    for attempt_user, attempt_conversation, attempt_action, credential, operation, order_id in attempts:
        with pytest.raises(PendingActionError):
            consume_execution_grant(
                attempt_user,
                attempt_conversation,
                attempt_action,
                credential,
                operation,
                credential_context=make_execution_credential_context(attempt_user),
                target_order_id=order_id,
            )

    action.refresh_from_db()
    assert action.status == PendingAction.Status.EXECUTION_AUTHORIZED
    assert action.execution_grant_hash == grant.pending_action.execution_grant_hash
    assert action.execution_grant_consumed_at is None


@pytest.mark.django_db
def test_consume_cancellation_requires_exact_authorized_order_id():
    user = make_user("grant-consume-wrong-order")
    conversation = make_conversation(user)
    target = make_order(user)
    other_order = make_order(user)
    action = create_order_cancellation_pending_action(user, conversation, target)
    grant = issue_test_grant(user, conversation, action)

    with pytest.raises(PendingActionError, match="invalid"):
        consume_execution_grant(
            user,
            conversation,
            action,
            grant.credential,
            "cancel_order",
            credential_context=make_execution_credential_context(user),
            target_order_id=other_order.pk,
        )

    target.refresh_from_db()
    other_order.refresh_from_db()
    action.refresh_from_db()
    assert target.status == Order.Status.PLACED
    assert other_order.status == Order.Status.PLACED
    assert action.status == PendingAction.Status.EXECUTION_AUTHORIZED
    assert action.execution_grant_consumed_at is None


@pytest.mark.django_db
def test_consume_rejects_expired_mcp_context_without_consuming_grant():
    user = make_user("grant-consume-expired-mcp")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)
    grant = issue_test_grant(user, conversation, action)

    with pytest.raises(PendingActionError, match="expired"):
        consume_execution_grant(
            user,
            conversation,
            action,
            grant.credential,
            "place_order",
            credential_context=make_execution_credential_context(user, delegated_seconds=-1),
        )

    action.refresh_from_db()
    assert action.status == PendingAction.Status.EXECUTION_AUTHORIZED
    assert action.execution_grant_consumed_at is None
    assert Order.objects.filter(user=user).count() == 0


@pytest.mark.django_db
def test_consume_expired_grant_persists_expired_status():
    user = make_user("grant-consume-expired-grant")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)
    grant = issue_test_grant(user, conversation, action)
    PendingAction.objects.filter(pk=action.pk).update(
        execution_grant_expires_at=timezone.now() - timedelta(seconds=1)
    )

    with pytest.raises(PendingActionError, match="expired"):
        consume_execution_grant(
            user,
            conversation,
            action,
            grant.credential,
            "place_order",
            credential_context=make_execution_credential_context(user),
        )

    action.refresh_from_db()
    assert action.status == PendingAction.Status.EXPIRED
    assert action.execution_grant_consumed_at is None
    assert Order.objects.filter(user=user).count() == 0


@pytest.mark.django_db
def test_consume_rechecks_grant_expiry_after_cart_locks_are_acquired():
    user = make_user("grant-consume-expiry-after-lock")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)
    grant = issue_test_grant(user, conversation, action)
    grant_expiry = timezone.now() + timedelta(seconds=5)
    PendingAction.objects.filter(pk=action.pk).update(
        execution_grant_expires_at=grant_expiry
    )
    before_expiry = grant_expiry - timedelta(microseconds=1)
    after_expiry = grant_expiry + timedelta(microseconds=1)
    context = make_execution_credential_context(user)

    with patch(
        "conversations.services.timezone.now",
        side_effect=[before_expiry, after_expiry, after_expiry],
    ):
        with pytest.raises(PendingActionError, match="expired"):
            consume_execution_grant(
                user,
                conversation,
                action,
                grant.credential,
                "place_order",
                credential_context=context,
            )

    action.refresh_from_db()
    assert action.status == PendingAction.Status.EXPIRED
    assert action.execution_grant_consumed_at is None
    assert Order.objects.filter(user=user).count() == 0
    assert OrderConfirmation.objects.filter(user=user).count() == 0


@pytest.mark.django_db
def test_consume_stale_cart_persists_invalidation_without_commerce_changes():
    user = make_user("grant-consume-stale-cart")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)
    grant = issue_test_grant(user, conversation, action)
    cart_item = CartItem.objects.get(cart__user=user)
    CartItem.objects.filter(pk=cart_item.pk).update(quantity=cart_item.quantity + 1)

    with pytest.raises(PendingActionError, match="invalidated"):
        consume_execution_grant(
            user,
            conversation,
            action,
            grant.credential,
            "place_order",
            credential_context=make_execution_credential_context(user),
        )

    action.refresh_from_db()
    assert action.status == PendingAction.Status.INVALIDATED
    assert action.execution_grant_consumed_at is None
    assert CartItem.objects.get(pk=cart_item.pk).quantity == cart_item.quantity + 1
    assert Order.objects.filter(user=user).count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize("change", ("price", "delivery_address"))
def test_consume_invalidates_when_price_or_delivery_details_change(change):
    user = make_user(f"grant-consume-{change}")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)
    grant = issue_test_grant(user, conversation, action)

    if change == "price":
        cart_item = CartItem.objects.get(cart__user=user)
        Dish.objects.filter(pk=cart_item.dish_id).update(price=Decimal("101.00"))
    else:
        User.objects.filter(pk=user.pk).update(address="Changed delivery address")

    with pytest.raises(PendingActionError, match="invalidated"):
        consume_execution_grant(
            user,
            conversation,
            action,
            grant.credential,
            "place_order",
            credential_context=make_execution_credential_context(user),
        )

    action.refresh_from_db()
    assert action.status == PendingAction.Status.INVALIDATED
    assert action.execution_grant_consumed_at is None
    assert Order.objects.filter(user=user).count() == 0
    assert OrderConfirmation.objects.filter(user=user).count() == 0


@pytest.mark.django_db
def test_consume_invalidates_if_current_high_value_threshold_changes():
    user = make_user("grant-consume-threshold-change")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("100.00"), quantity=2)
    with override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("1000.00")):
        action = create_order_placement_pending_action(user, conversation)
    grant = issue_test_grant(user, conversation, action)

    with override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("100.00")):
        with pytest.raises(PendingActionError, match="invalidated"):
            consume_execution_grant(
                user,
                conversation,
                action,
                grant.credential,
                "place_order",
                credential_context=make_execution_credential_context(user),
            )

    action.refresh_from_db()
    assert action.status == PendingAction.Status.INVALIDATED
    assert Order.objects.filter(user=user).count() == 0


@pytest.mark.django_db
def test_consume_invalidates_cancellation_if_order_status_advanced():
    user = make_user("grant-consume-cancel-status")
    conversation = make_conversation(user)
    order = make_order(user, status=Order.Status.PLACED)
    action = create_order_cancellation_pending_action(user, conversation, order)
    grant = issue_test_grant(user, conversation, action)
    Order.objects.filter(pk=order.pk).update(status=Order.Status.PREPARING)

    with pytest.raises(PendingActionError, match="invalidated"):
        consume_execution_grant(
            user,
            conversation,
            action,
            grant.credential,
            "cancel_order",
            credential_context=make_execution_credential_context(user),
            target_order_id=order.pk,
        )

    action.refresh_from_db()
    order.refresh_from_db()
    assert action.status == PendingAction.Status.INVALIDATED
    assert order.status == Order.Status.PREPARING


@pytest.mark.django_db
def test_consume_same_grant_rejects_replay():
    user = make_user("grant-consume-replay")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)
    grant = issue_test_grant(user, conversation, action)
    consume_execution_grant(
        user,
        conversation,
        action,
        grant.credential,
        "place_order",
        credential_context=make_execution_credential_context(user),
    )

    with pytest.raises(PendingActionError, match="invalid"):
        consume_execution_grant(
            user,
            conversation,
            action,
            grant.credential,
            "place_order",
            credential_context=make_execution_credential_context(user),
        )
    action.refresh_from_db()
    assert action.status == PendingAction.Status.COMPLETED
    assert action.execution_grant_consumed_at is not None
    assert Order.objects.filter(user=user).count() == 1


@pytest.mark.django_db
def test_consume_revoked_grant_rejected():
    user = make_user("grant-consume-revoked")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)
    grant = issue_test_grant(user, conversation, action)
    revoke_execution_grant(user, conversation, action)

    with pytest.raises(PendingActionError, match="invalid"):
        consume_execution_grant(
            user,
            conversation,
            action,
            grant.credential,
            "place_order",
            credential_context=make_execution_credential_context(user),
        )
    assert Order.objects.filter(user=user).count() == 0


@pytest.mark.django_db
def test_consume_rolls_back_confirmation_order_and_cart_on_execution_failure():
    user = make_user("grant-consume-rollback")
    conversation = make_conversation(user)
    make_snapshot(user)
    action = create_order_placement_pending_action(user, conversation)
    grant = issue_test_grant(user, conversation, action)
    real_place = place_confirmed_order

    def place_then_fail(placement_user, confirmation_id):
        real_place(placement_user, confirmation_id)
        raise RuntimeError("simulated placement failure")

    with patch("conversations.services.place_confirmed_order", side_effect=place_then_fail):
        with pytest.raises(RuntimeError, match="simulated placement failure"):
            consume_execution_grant(
                user,
                conversation,
                action,
                grant.credential,
                "place_order",
                credential_context=make_execution_credential_context(user),
            )

    action.refresh_from_db()
    assert action.status == PendingAction.Status.EXECUTION_AUTHORIZED
    assert action.execution_grant_consumed_at is None
    assert Order.objects.filter(user=user).count() == 0
    assert OrderConfirmation.objects.filter(user=user).count() == 0
    assert CartItem.objects.filter(cart__user=user).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="Concurrent grant consumption requires PostgreSQL row locks.",
)
def test_concurrent_consumption_of_one_grant_places_exactly_one_order():
    user = make_user("grant-consume-concurrent")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("25.00"), quantity=1)
    action = create_order_placement_pending_action(user, conversation)
    grant = issue_test_grant(user, conversation, action)
    context = make_execution_credential_context(user)
    barrier = Barrier(2)

    def attempt_consume():
        close_old_connections()
        try:
            set_postgres_concurrency_timeouts("twiggy_grant_consumer")
            worker_user = User.objects.get(pk=user.pk)
            worker_conversation = Conversation.objects.get(pk=conversation.pk)
            barrier.wait(timeout=8)
            try:
                consume_execution_grant(
                    worker_user,
                    worker_conversation,
                    action.pk,
                    grant.credential,
                    "place_order",
                    credential_context=context,
                )
                return True
            except PendingActionError:
                return False
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(attempt_consume) for _ in range(2)]
        results = [future.result(timeout=30) for future in futures]

    assert sum(results) == 1
    action.refresh_from_db()
    assert action.status == PendingAction.Status.COMPLETED
    assert action.execution_grant_consumed_at is not None
    assert Order.objects.filter(user=user).count() == 1
    assert OrderConfirmation.objects.filter(user=user).count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="Concurrent grant consumption requires PostgreSQL row locks.",
)
def test_distinct_grants_for_same_cart_create_at_most_one_order():
    user = make_user("grant-consume-distinct-cart")
    first_conversation = make_conversation(user, "First")
    second_conversation = make_conversation(user, "Second")
    make_snapshot(user, price=Decimal("25.00"), quantity=1)
    first_action = create_order_placement_pending_action(user, first_conversation)
    second_action = create_order_placement_pending_action(user, second_conversation)
    first_grant = issue_test_grant(user, first_conversation, first_action)
    second_grant = issue_test_grant(user, second_conversation, second_action)
    context = make_execution_credential_context(user)
    barrier = Barrier(2)

    def attempt_consume(conversation_id, action_id, credential, name):
        close_old_connections()
        try:
            set_postgres_concurrency_timeouts(name)
            worker_user = User.objects.get(pk=user.pk)
            worker_conversation = Conversation.objects.get(pk=conversation_id)
            barrier.wait(timeout=8)
            try:
                return consume_execution_grant(
                    worker_user,
                    worker_conversation,
                    action_id,
                    credential,
                    "place_order",
                    credential_context=context,
                )
            except PendingActionError:
                return None
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        first_future = executor.submit(
            attempt_consume,
            first_conversation.pk,
            first_action.pk,
            first_grant.credential,
            "twiggy_distinct_grant_one",
        )
        second_future = executor.submit(
            attempt_consume,
            second_conversation.pk,
            second_action.pk,
            second_grant.credential,
            "twiggy_distinct_grant_two",
        )
        results = [first_future.result(timeout=30), second_future.result(timeout=30)]

    assert sum(result is not None for result in results) == 1
    first_action.refresh_from_db()
    second_action.refresh_from_db()
    assert sum(
        item.status == PendingAction.Status.COMPLETED
        for item in (first_action, second_action)
    ) == 1
    assert sum(
        item.status == PendingAction.Status.INVALIDATED
        for item in (first_action, second_action)
    ) == 1
    assert Order.objects.filter(user=user).count() == 1
    assert OrderConfirmation.objects.filter(user=user).count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="Concurrent cancellation grants require PostgreSQL row locks.",
)
def test_distinct_cancellation_grants_for_same_order_cancel_once():
    user = make_user("grant-consume-distinct-cancel")
    first_conversation = make_conversation(user, "First")
    second_conversation = make_conversation(user, "Second")
    order = make_order(user, status=Order.Status.ACCEPTED)
    first_action = create_order_cancellation_pending_action(user, first_conversation, order)
    second_action = create_order_cancellation_pending_action(user, second_conversation, order)
    first_grant = issue_test_grant(user, first_conversation, first_action)
    second_grant = issue_test_grant(user, second_conversation, second_action)
    context = make_execution_credential_context(user)
    barrier = Barrier(2)

    def attempt_consume(conversation_id, action_id, credential, name):
        close_old_connections()
        try:
            set_postgres_concurrency_timeouts(name)
            worker_user = User.objects.get(pk=user.pk)
            worker_conversation = Conversation.objects.get(pk=conversation_id)
            barrier.wait(timeout=8)
            try:
                return consume_execution_grant(
                    worker_user,
                    worker_conversation,
                    action_id,
                    credential,
                    "cancel_order",
                    credential_context=context,
                    target_order_id=order.pk,
                )
            except PendingActionError:
                return None
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        first_future = executor.submit(
            attempt_consume,
            first_conversation.pk,
            first_action.pk,
            first_grant.credential,
            "twiggy_cancel_grant_one",
        )
        second_future = executor.submit(
            attempt_consume,
            second_conversation.pk,
            second_action.pk,
            second_grant.credential,
            "twiggy_cancel_grant_two",
        )
        results = [first_future.result(timeout=30), second_future.result(timeout=30)]

    assert sum(result is not None for result in results) == 1
    order.refresh_from_db()
    first_action.refresh_from_db()
    second_action.refresh_from_db()
    assert order.status == Order.Status.CANCELLED
    assert sum(
        item.status == PendingAction.Status.COMPLETED
        for item in (first_action, second_action)
    ) == 1
    assert sum(
        item.status == PendingAction.Status.INVALIDATED
        for item in (first_action, second_action)
    ) == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="Grant revocation race requires PostgreSQL row locks.",
)
def test_grant_consumption_competing_with_revocation_has_one_winner():
    user = make_user("grant-consume-revoke-race")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("25.00"), quantity=1)
    action = create_order_placement_pending_action(user, conversation)
    grant = issue_test_grant(user, conversation, action)
    context = make_execution_credential_context(user)
    barrier = Barrier(2)

    def worker(operation):
        close_old_connections()
        try:
            set_postgres_concurrency_timeouts(f"twiggy_grant_{operation}_race")
            worker_user = User.objects.get(pk=user.pk)
            worker_conversation = Conversation.objects.get(pk=conversation.pk)
            barrier.wait(timeout=8)
            try:
                if operation == "consume":
                    consume_execution_grant(
                        worker_user,
                        worker_conversation,
                        action.pk,
                        grant.credential,
                        "place_order",
                        credential_context=context,
                    )
                else:
                    revoke_execution_grant(worker_user, worker_conversation, action.pk)
                return operation
            except PendingActionError:
                return None
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        consume_future = executor.submit(worker, "consume")
        revoke_future = executor.submit(worker, "revoke")
        results = [consume_future.result(timeout=30), revoke_future.result(timeout=30)]

    assert sum(result is not None for result in results) == 1
    action.refresh_from_db()
    if "consume" in results:
        assert action.status == PendingAction.Status.COMPLETED
        assert action.execution_grant_consumed_at is not None
        assert Order.objects.filter(user=user).count() == 1
    else:
        assert action.status == PendingAction.Status.INVALIDATED
        assert action.execution_grant_consumed_at is None
        assert Order.objects.filter(user=user).count() == 0


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="Direct confirmation race requires PostgreSQL row locks.",
)
def test_grant_consumption_competing_with_direct_confirmation_executes_once():
    user = make_user("grant-consume-direct-race")
    conversation = make_conversation(user)
    make_snapshot(user, price=Decimal("25.00"), quantity=1)
    action = create_order_placement_pending_action(user, conversation)
    grant = issue_test_grant(user, conversation, action)
    context = make_execution_credential_context(user)
    barrier = Barrier(2)

    def worker(operation):
        close_old_connections()
        try:
            set_postgres_concurrency_timeouts(f"twiggy_consume_direct_{operation}")
            worker_user = User.objects.get(pk=user.pk)
            worker_conversation = Conversation.objects.get(pk=conversation.pk)
            barrier.wait(timeout=8)
            try:
                if operation == "consume":
                    consume_execution_grant(
                        worker_user,
                        worker_conversation,
                        action.pk,
                        grant.credential,
                        "place_order",
                        credential_context=context,
                    )
                else:
                    confirm_order_placement(worker_user, worker_conversation, action.pk)
                return operation
            except PendingActionError:
                return None
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        consume_future = executor.submit(worker, "consume")
        direct_future = executor.submit(worker, "direct")
        results = [consume_future.result(timeout=30), direct_future.result(timeout=30)]

    assert results.count("consume") == 1
    assert results.count("direct") == 0
    action.refresh_from_db()
    assert action.status == PendingAction.Status.COMPLETED
    assert action.execution_grant_consumed_at is not None
    assert Order.objects.filter(user=user).count() == 1
    assert OrderConfirmation.objects.filter(user=user).count() == 1
