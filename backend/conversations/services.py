from __future__ import annotations

import re
from datetime import timedelta
from decimal import Decimal
from typing import Any

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from conversations.models import Conversation, PendingAction
from orders.models import Order
from orders.services import (
    CurrentCartSnapshot,
    OrderRuleViolation,
    build_order_preview,
    create_order_confirmation,
    cancel_order,
    place_confirmed_order,
)


_FINGERPRINT_PATTERN = re.compile(r"[0-9a-f]{64}")
_ACTIVE_STATUSES = frozenset(
    {
        PendingAction.Status.AWAITING_HIGH_VALUE_APPROVAL,
        PendingAction.Status.AWAITING_CONFIRMATION,
    }
)


class PendingActionError(Exception):
    """A pending action cannot be created or transitioned as requested."""


def _require_authenticated_user(user: Any) -> None:
    if not getattr(user, "is_authenticated", False) or getattr(user, "pk", None) is None:
        raise PendingActionError("An authenticated user is required.")


def _lock_owned_conversation(user: Any, conversation: Conversation | int) -> Conversation:
    conversation_id = conversation.pk if isinstance(conversation, Conversation) else conversation
    try:
        return Conversation.objects.select_for_update().get(
            pk=conversation_id,
            user_id=user.pk,
        )
    except Conversation.DoesNotExist as exc:
        raise PendingActionError("Conversation not found.") from exc


def _lock_owned_action(
    user: Any,
    conversation: Conversation,
    pending_action: PendingAction | int,
) -> PendingAction:
    action_id = pending_action.pk if isinstance(pending_action, PendingAction) else pending_action
    try:
        return PendingAction.objects.select_for_update().get(
            pk=action_id,
            user_id=user.pk,
            conversation_id=conversation.pk,
        )
    except PendingAction.DoesNotExist as exc:
        raise PendingActionError("Pending action not found.") from exc


def _validate_snapshot(snapshot: CurrentCartSnapshot, user: Any) -> None:
    if not isinstance(snapshot, CurrentCartSnapshot):
        raise PendingActionError("A valid cart snapshot is required.")
    if snapshot.cart.user_id != user.pk:
        raise PendingActionError("Cart snapshot does not belong to this user.")
    if not isinstance(snapshot.fingerprint, str) or not _FINGERPRINT_PATTERN.fullmatch(
        snapshot.fingerprint
    ):
        raise PendingActionError("Cart snapshot fingerprint is invalid.")
    amounts = (snapshot.subtotal, snapshot.delivery_fee, snapshot.total)
    if any(not isinstance(amount, Decimal) or amount < 0 for amount in amounts):
        raise PendingActionError("Cart snapshot totals are invalid.")
    if snapshot.subtotal + snapshot.delivery_fee != snapshot.total:
        raise PendingActionError("Cart snapshot totals do not match.")


def _ensure_active_and_unexpired(action: PendingAction, now=None) -> None:
    current_time = now or timezone.now()
    if action.status not in _ACTIVE_STATUSES:
        raise PendingActionError("Pending action is not active.")
    if action.expires_at <= current_time:
        raise PendingActionError("Pending action has expired.")


def create_order_placement_pending_action(
    user: Any,
    conversation: Conversation | int,
    *,
    include_snapshot: bool = False,
) -> PendingAction | tuple[PendingAction, CurrentCartSnapshot]:
    """Create a placement action from a trusted preview.

    ``include_snapshot`` lets the preview API return the exact snapshot used for
    the action without performing a second cart read.
    """
    _require_authenticated_user(user)
    try:
        with transaction.atomic():
            owned_conversation = _lock_owned_conversation(user, conversation)
            # Keep the order service's user/cart/item/dish locks through the insert.
            snapshot = build_order_preview(user)
            _validate_snapshot(snapshot, user)

            ttl_seconds = settings.ORDER_CONFIRMATION_TTL_SECONDS
            if ttl_seconds <= 0:
                raise PendingActionError("Pending-action expiration is not configured.")
            requires_approval = snapshot.total > settings.ORDER_HIGH_VALUE_THRESHOLD
            action = PendingAction.objects.create(
                user=user,
                conversation=owned_conversation,
                action_type=PendingAction.ActionType.ORDER_PLACEMENT,
                status=(
                    PendingAction.Status.AWAITING_HIGH_VALUE_APPROVAL
                    if requires_approval
                    else PendingAction.Status.AWAITING_CONFIRMATION
                ),
                cart_fingerprint=snapshot.fingerprint,
                subtotal_snapshot=snapshot.subtotal,
                delivery_fee_snapshot=snapshot.delivery_fee,
                total_snapshot=snapshot.total,
                high_value_approval_required=requires_approval,
                expires_at=timezone.now() + timedelta(seconds=ttl_seconds),
            )
            if include_snapshot:
                return action, snapshot
            return action
    except OrderRuleViolation as exc:
        raise PendingActionError("The current cart cannot be previewed.") from exc


@transaction.atomic
def create_order_cancellation_pending_action(
    user: Any,
    conversation: Conversation | int,
    order: Order | int,
) -> PendingAction:
    _require_authenticated_user(user)
    owned_conversation = _lock_owned_conversation(user, conversation)
    order_id = order.pk if isinstance(order, Order) else order
    try:
        target_order = Order.objects.select_for_update().get(
            pk=order_id,
            user_id=user.pk,
        )
    except Order.DoesNotExist as exc:
        raise PendingActionError("Order not found.") from exc
    if target_order.status not in (Order.Status.PLACED, Order.Status.ACCEPTED):
        raise PendingActionError("Order is not eligible for cancellation.")

    ttl_seconds = settings.ORDER_CONFIRMATION_TTL_SECONDS
    if ttl_seconds <= 0:
        raise PendingActionError("Pending-action expiration is not configured.")
    return PendingAction.objects.create(
        user=user,
        conversation=owned_conversation,
        action_type=PendingAction.ActionType.ORDER_CANCELLATION,
        status=PendingAction.Status.AWAITING_CONFIRMATION,
        target_order=target_order,
        expires_at=timezone.now() + timedelta(seconds=ttl_seconds),
    )


def record_high_value_approval(
    user: Any,
    conversation: Conversation | int,
    pending_action: PendingAction | int,
) -> PendingAction:
    _require_authenticated_user(user)
    mismatch = False
    with transaction.atomic():
        owned_conversation = _lock_owned_conversation(user, conversation)
        action = _lock_owned_action(user, owned_conversation, pending_action)
        _ensure_active_and_unexpired(action)
        if (
            action.action_type != PendingAction.ActionType.ORDER_PLACEMENT
            or action.status != PendingAction.Status.AWAITING_HIGH_VALUE_APPROVAL
            or not action.high_value_approval_required
        ):
            raise PendingActionError("Pending action is not awaiting high-value approval.")
        try:
            # The preview service locks user, cart, cart items, and dishes. Its
            # nested transaction remains protected by this outer transaction.
            current_snapshot = build_order_preview(user)
        except OrderRuleViolation:
            current_snapshot = None

        if current_snapshot is None or (
            current_snapshot.fingerprint != action.cart_fingerprint
            or current_snapshot.subtotal != action.subtotal_snapshot
            or current_snapshot.delivery_fee != action.delivery_fee_snapshot
            or current_snapshot.total != action.total_snapshot
        ):
            action.status = PendingAction.Status.INVALIDATED
            action.save(update_fields=("status", "updated_at"))
            mismatch = True
        else:
            action.status = PendingAction.Status.AWAITING_CONFIRMATION
            action.high_value_approved_at = timezone.now()
            action.save(update_fields=("status", "high_value_approved_at", "updated_at"))

    # Raise only after the transaction commits so an invalidated action stays invalidated.
    if mismatch:
        raise PendingActionError("Cart changed after preview; pending action was invalidated.")
    return action


def confirm_order_placement(
    user: Any,
    conversation: Conversation | int,
    pending_action: PendingAction | int,
) -> tuple[Order, PendingAction]:
    """Atomically confirm and place a current, explicitly approved preview."""
    _require_authenticated_user(user)
    invalidated = False
    order = None

    with transaction.atomic():
        owned_conversation = _lock_owned_conversation(user, conversation)
        action = _lock_owned_action(user, owned_conversation, pending_action)
        if action.action_type != PendingAction.ActionType.ORDER_PLACEMENT:
            raise PendingActionError("Pending action is not an order placement.")
        if action.status != PendingAction.Status.AWAITING_CONFIRMATION:
            raise PendingActionError("Pending action is not awaiting confirmation.")
        if action.expires_at <= timezone.now():
            raise PendingActionError("Pending action has expired.")

        try:
            current_snapshot = build_order_preview(user)
        except OrderRuleViolation:
            current_snapshot = None

        # The preview call may have waited for the user/cart locks long enough
        # for this action to expire. Recheck only after those locks are held.
        if action.expires_at <= timezone.now():
            raise PendingActionError("Pending action has expired.")

        if current_snapshot is None or (
            current_snapshot.fingerprint != action.cart_fingerprint
            or current_snapshot.subtotal != action.subtotal_snapshot
            or current_snapshot.delivery_fee != action.delivery_fee_snapshot
            or current_snapshot.total != action.total_snapshot
        ):
            action.status = PendingAction.Status.INVALIDATED
            action.save(update_fields=("status", "updated_at"))
            invalidated = True
        else:
            current_threshold_requires_approval = (
                current_snapshot.total > settings.ORDER_HIGH_VALUE_THRESHOLD
            )
            approval_missing = (
                (action.high_value_approval_required and action.high_value_approved_at is None)
                or (current_threshold_requires_approval and action.high_value_approved_at is None)
            )
            if approval_missing:
                # A changed threshold can turn a previously low-value preview
                # into a high-value one. Require a fresh preview and approval.
                action.status = PendingAction.Status.INVALIDATED
                action.save(update_fields=("status", "updated_at"))
                invalidated = True
            else:
                # Keep the final check adjacent to confirmation creation so a
                # slow snapshot comparison cannot consume an expired action.
                if action.expires_at <= timezone.now():
                    raise PendingActionError("Pending action has expired.")
                try:
                    confirmation_id, _confirmation = create_order_confirmation(
                        user,
                        current_snapshot,
                        high_value_approved=action.high_value_approved_at is not None,
                    )
                    order = place_confirmed_order(user, confirmation_id)
                except OrderRuleViolation:
                    # The outer transaction rolls back the internally-created
                    # confirmation, any order writes, and any cart changes.
                    raise PendingActionError(
                        "Order placement could not be completed. Please review the preview."
                    ) from None

                action.status = PendingAction.Status.COMPLETED
                action.result_order = order
                action.completed_at = timezone.now()
                action.save(
                    update_fields=(
                        "status",
                        "result_order",
                        "completed_at",
                        "updated_at",
                    )
                )

    if invalidated:
        raise PendingActionError(
            "The order preview changed or requires renewed approval. Please preview again."
        )
    if order is None:
        raise PendingActionError("Order placement could not be completed.")
    return order, action


def confirm_order_cancellation(
    user: Any,
    conversation: Conversation | int,
    pending_action: PendingAction | int,
) -> tuple[Order, PendingAction]:
    """Atomically cancel an owned order after explicit conversation confirmation."""
    _require_authenticated_user(user)
    rejected = False
    cancelled_order = None

    try:
        with transaction.atomic():
            owned_conversation = _lock_owned_conversation(user, conversation)
            action = _lock_owned_action(user, owned_conversation, pending_action)
            if action.action_type != PendingAction.ActionType.ORDER_CANCELLATION:
                raise PendingActionError("Pending action is not an order cancellation.")
            if action.status != PendingAction.Status.AWAITING_CONFIRMATION:
                raise PendingActionError("Pending action is not awaiting confirmation.")
            if action.expires_at <= timezone.now():
                action.status = PendingAction.Status.EXPIRED
                action.save(update_fields=("status", "updated_at"))
                rejected = True
            else:
                try:
                    order = Order.objects.select_for_update().get(
                        pk=action.target_order_id,
                        user_id=user.pk,
                    )
                except Order.DoesNotExist:
                    action.status = PendingAction.Status.INVALIDATED
                    action.save(update_fields=("status", "updated_at"))
                    rejected = True
                else:
                    # Acquiring the order lock can take time; expiry is checked again
                    # before the current order status is trusted or cancellation runs.
                    if action.expires_at <= timezone.now():
                        action.status = PendingAction.Status.EXPIRED
                        action.save(update_fields=("status", "updated_at"))
                        rejected = True
                    elif order.status not in (Order.Status.PLACED, Order.Status.ACCEPTED):
                        action.status = PendingAction.Status.INVALIDATED
                        action.save(update_fields=("status", "updated_at"))
                        rejected = True
                    else:
                        cancelled_order = cancel_order(user, order.pk)
                        action.status = PendingAction.Status.COMPLETED
                        action.completed_at = timezone.now()
                        action.save(update_fields=("status", "completed_at", "updated_at"))
    except OrderRuleViolation:
        # Let the outer transaction roll back any partial service work.
        raise PendingActionError("Order cancellation could not be completed.") from None

    # Raise after commit so stale/expired action transitions persist.
    if rejected:
        raise PendingActionError("Order cancellation is no longer available.")
    return cancelled_order, action


@transaction.atomic
def invalidate_pending_action(
    user: Any,
    conversation: Conversation | int,
    pending_action: PendingAction | int,
) -> PendingAction:
    _require_authenticated_user(user)
    owned_conversation = _lock_owned_conversation(user, conversation)
    action = _lock_owned_action(user, owned_conversation, pending_action)
    _ensure_active_and_unexpired(action)
    action.status = PendingAction.Status.INVALIDATED
    action.save(update_fields=("status", "updated_at"))
    return action


@transaction.atomic
def mark_expired_pending_action(
    user: Any,
    conversation: Conversation | int,
    pending_action: PendingAction | int,
) -> PendingAction:
    _require_authenticated_user(user)
    owned_conversation = _lock_owned_conversation(user, conversation)
    action = _lock_owned_action(user, owned_conversation, pending_action)
    if action.status not in _ACTIVE_STATUSES:
        raise PendingActionError("Pending action is not active.")
    if action.expires_at > timezone.now():
        raise PendingActionError("Pending action has not expired.")
    action.status = PendingAction.Status.EXPIRED
    action.save(update_fields=("status", "updated_at"))
    return action
