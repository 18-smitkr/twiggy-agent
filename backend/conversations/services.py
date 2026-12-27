from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone as datetime_timezone
from decimal import Decimal
from typing import Any

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from audit import audit_event

from conversations.models import Conversation, PendingAction
from orders.models import Order
from orders.services import (
    CurrentCartSnapshot,
    MissingDeliveryAddressError,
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


@dataclass(frozen=True)
class ValidatedExecutionCredentialContext:
    """Trusted expiries from validated app and delegated MCP credentials.

    Internal callers must populate these values from the validated Django
    application token (for example, ``request.auth``) and the validated or
    freshly Django-issued delegated MCP token. Never build this context from
    request-body timestamps or unverified JWT payloads.
    """

    user_id: int
    parent_application_expires_at: datetime
    delegated_mcp_expires_at: datetime


@dataclass(frozen=True)
class IssuedExecutionGrant:
    """Raw one-time credential plus its action; hide it from repr/debug output."""

    credential: str = field(repr=False)
    pending_action: PendingAction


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


def _execution_grant_expiry(
    action: PendingAction,
    credential_context: ValidatedExecutionCredentialContext,
    *,
    user_id: int,
    now: datetime,
) -> datetime:
    lifetime_seconds = settings.EXECUTION_GRANT_LIFETIME_SECONDS
    if (
        isinstance(lifetime_seconds, bool)
        or not isinstance(lifetime_seconds, int)
        or lifetime_seconds <= 0
    ):
        raise PendingActionError("Execution grant lifetime is not configured.")
    if not isinstance(credential_context, ValidatedExecutionCredentialContext):
        raise PendingActionError("Validated credential context is required.")
    if (
        isinstance(credential_context.user_id, bool)
        or not isinstance(credential_context.user_id, int)
        or credential_context.user_id != user_id
    ):
        raise PendingActionError("Validated credential context is invalid.")
    credential_expiries = (
        credential_context.parent_application_expires_at,
        credential_context.delegated_mcp_expires_at,
    )
    if any(
        not isinstance(expiry, datetime) or not timezone.is_aware(expiry)
        for expiry in credential_expiries
    ):
        raise PendingActionError("Validated credential expiry is invalid.")
    if not timezone.is_aware(now):
        raise PendingActionError("Current time is invalid.")

    now_utc = now.astimezone(datetime_timezone.utc)
    expires_at = min(
        now_utc + timedelta(seconds=lifetime_seconds),
        action.expires_at.astimezone(datetime_timezone.utc),
        credential_context.parent_application_expires_at.astimezone(datetime_timezone.utc),
        credential_context.delegated_mcp_expires_at.astimezone(datetime_timezone.utc),
    )
    if expires_at <= now_utc:
        raise PendingActionError("No usable execution grant lifetime remains.")
    return expires_at


def _validate_execution_credential_context(
    credential_context: ValidatedExecutionCredentialContext,
    *,
    user_id: int,
    now: datetime,
    check_expiry: bool = True,
) -> None:
    if not isinstance(credential_context, ValidatedExecutionCredentialContext):
        raise PendingActionError("Validated MCP credential context is required.")
    if (
        isinstance(credential_context.user_id, bool)
        or not isinstance(credential_context.user_id, int)
        or credential_context.user_id != user_id
    ):
        raise PendingActionError("Execution authorization is invalid.")
    expiries = (
        credential_context.parent_application_expires_at,
        credential_context.delegated_mcp_expires_at,
    )
    if any(not isinstance(expiry, datetime) or not timezone.is_aware(expiry) for expiry in expiries):
        raise PendingActionError("Execution authorization is invalid.")
    if check_expiry and any(expiry <= now for expiry in expiries):
        raise PendingActionError("Execution credential is expired.")


def _execution_grant_hash_matches(action: PendingAction, credential: Any) -> bool:
    if not isinstance(credential, str) or not credential or len(credential) > 512:
        return False
    stored_hash = action.execution_grant_hash
    if not isinstance(stored_hash, str) or not _FINGERPRINT_PATTERN.fullmatch(stored_hash):
        return False
    try:
        candidate_hash = hashlib.sha256(credential.encode("utf-8")).hexdigest()
    except UnicodeEncodeError:
        return False
    return hmac.compare_digest(stored_hash, candidate_hash)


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
    except MissingDeliveryAddressError:
        raise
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
    audit_event("high_value_approval", outcome="success", user_id=user.pk, conversation_id=owned_conversation.pk, action_id=action.pk)
    return action


def issue_execution_grant(
    user: Any,
    conversation: Conversation | int,
    pending_action: PendingAction | int,
    *,
    credential_context: ValidatedExecutionCredentialContext,
) -> IssuedExecutionGrant:
    """Authorize one exact order action for a short, server-issued credential.

    This is an internal service contract. Credential expiries must come from
    validated authentication state; request data and unverified JWT claims are
    not acceptable sources. No commerce operation or network call occurs here.
    """
    _require_authenticated_user(user)
    expired = False
    invalidated = False
    issued_credential = None
    action = None

    with transaction.atomic():
        owned_conversation = _lock_owned_conversation(user, conversation)
        action = _lock_owned_action(user, owned_conversation, pending_action)
        if action.status != PendingAction.Status.AWAITING_CONFIRMATION:
            raise PendingActionError("Pending action is not awaiting confirmation.")
        if action.action_type not in {
            PendingAction.ActionType.ORDER_PLACEMENT,
            PendingAction.ActionType.ORDER_CANCELLATION,
        }:
            raise PendingActionError("Pending action type is not supported.")

        if action.expires_at <= timezone.now():
            action.status = PendingAction.Status.EXPIRED
            action.save(update_fields=("status", "updated_at"))
            expired = True
        else:
            if action.action_type == PendingAction.ActionType.ORDER_PLACEMENT:
                try:
                    current_snapshot = build_order_preview(user)
                except OrderRuleViolation:
                    current_snapshot = None

                # build_order_preview acquires user, cart, item, dish and
                # restaurant locks while this transaction holds conversation
                # and PendingAction locks.
                if action.expires_at <= timezone.now():
                    action.status = PendingAction.Status.EXPIRED
                    action.save(update_fields=("status", "updated_at"))
                    expired = True
                elif current_snapshot is None or (
                    current_snapshot.fingerprint != action.cart_fingerprint
                    or current_snapshot.subtotal != action.subtotal_snapshot
                    or current_snapshot.delivery_fee != action.delivery_fee_snapshot
                    or current_snapshot.total != action.total_snapshot
                ):
                    action.status = PendingAction.Status.INVALIDATED
                    action.save(update_fields=("status", "updated_at"))
                    invalidated = True
                else:
                    requires_high_value_approval = (
                        action.high_value_approval_required
                        or current_snapshot.total > settings.ORDER_HIGH_VALUE_THRESHOLD
                    )
                    if requires_high_value_approval and action.high_value_approved_at is None:
                        action.status = PendingAction.Status.INVALIDATED
                        action.save(update_fields=("status", "updated_at"))
                        invalidated = True
            else:
                try:
                    target_order = Order.objects.select_for_update().get(
                        pk=action.target_order_id,
                        user_id=user.pk,
                    )
                except Order.DoesNotExist:
                    target_order = None

                # Recheck after acquiring the target order lock.
                if action.expires_at <= timezone.now():
                    action.status = PendingAction.Status.EXPIRED
                    action.save(update_fields=("status", "updated_at"))
                    expired = True
                elif target_order is None or target_order.status not in (
                    Order.Status.PLACED,
                    Order.Status.ACCEPTED,
                ):
                    action.status = PendingAction.Status.INVALIDATED
                    action.save(update_fields=("status", "updated_at"))
                    invalidated = True

            if not expired and not invalidated:
                # Generate only after authoritative checks. The raw credential
                # remains local to this return value and is never persisted.
                issued_credential = secrets.token_urlsafe(32)
                grant_hash = hashlib.sha256(issued_credential.encode("ascii")).hexdigest()

                # This final check is adjacent to the state transition. It also
                # bounds the grant by both already-validated credential expiries.
                issue_time = timezone.now()
                if action.expires_at <= issue_time:
                    action.status = PendingAction.Status.EXPIRED
                    action.save(update_fields=("status", "updated_at"))
                    expired = True
                    issued_credential = None
                else:
                    grant_expires_at = _execution_grant_expiry(
                        action,
                        credential_context,
                        user_id=user.pk,
                        now=issue_time,
                    )
                    action.status = PendingAction.Status.EXECUTION_AUTHORIZED
                    action.execution_grant_hash = grant_hash
                    action.execution_grant_operation = (
                        "place_order"
                        if action.action_type == PendingAction.ActionType.ORDER_PLACEMENT
                        else "cancel_order"
                    )
                    action.execution_grant_expires_at = grant_expires_at
                    action.save(
                        update_fields=(
                            "status",
                            "execution_grant_hash",
                            "execution_grant_operation",
                            "execution_grant_expires_at",
                            "updated_at",
                        )
                    )

    # Raise after commit for stale/expired transitions so they persist.
    if expired:
        audit_event("execution_grant", outcome="failed", reason="expired", user_id=user.pk, conversation_id=action.conversation_id, action_id=action.pk)
        raise PendingActionError("Pending action has expired.")
    if invalidated:
        audit_event("execution_grant", outcome="failed", reason="stale_state", user_id=user.pk, conversation_id=action.conversation_id, action_id=action.pk)
        raise PendingActionError("Pending action is stale and was invalidated.")
    if action is None or issued_credential is None:
        raise PendingActionError("Execution authorization could not be issued.")
    audit_event("execution_grant", outcome="issued", operation=action.execution_grant_operation, user_id=user.pk, conversation_id=action.conversation_id, action_id=action.pk)
    return IssuedExecutionGrant(credential=issued_credential, pending_action=action)


@transaction.atomic
def revoke_execution_grant(
    user: Any,
    conversation: Conversation | int,
    pending_action: PendingAction | int,
) -> PendingAction:
    """Terminally invalidate an unconsumed grant without revealing its secret."""
    _require_authenticated_user(user)
    owned_conversation = _lock_owned_conversation(user, conversation)
    action = _lock_owned_action(user, owned_conversation, pending_action)
    if action.status != PendingAction.Status.EXECUTION_AUTHORIZED:
        raise PendingActionError("Pending action is not execution-authorized.")
    if action.execution_grant_consumed_at is not None:
        raise PendingActionError("Consumed execution grants cannot be revoked.")
    action.status = PendingAction.Status.INVALIDATED
    action.save(update_fields=("status", "updated_at"))
    audit_event("execution_grant", outcome="revoked", user_id=user.pk, conversation_id=owned_conversation.pk, action_id=action.pk)
    return action


class _GrantExpiredDuringExecution(Exception):
    """Roll back nested commerce writes, then persist grant expiry outside it."""


def consume_execution_grant(
    user: Any,
    conversation: Conversation | int,
    pending_action: PendingAction | int,
    raw_credential: str,
    expected_operation: str,
    *,
    credential_context: ValidatedExecutionCredentialContext,
    target_order_id: int | None = None,
) -> tuple[Order, PendingAction]:
    """Validate and atomically consume one trusted MCP execution grant.

    This internal service must only receive the raw grant from trusted MCP
    transport and a context built from validated credential authentication.
    It never returns either credential or any OrderConfirmation credential.
    """
    _require_authenticated_user(user)
    if not isinstance(expected_operation, str) or expected_operation not in {
        "place_order",
        "cancel_order",
    }:
        raise PendingActionError("Execution authorization is invalid.")

    expired = False
    invalidated = False
    completed_order = None
    action = None

    with transaction.atomic():
        owned_conversation = _lock_owned_conversation(user, conversation)
        action = _lock_owned_action(user, owned_conversation, pending_action)
        if action.status != PendingAction.Status.EXECUTION_AUTHORIZED:
            raise PendingActionError("Execution authorization is invalid.")
        if (
            action.action_type == PendingAction.ActionType.ORDER_PLACEMENT
            and action.execution_grant_operation == "place_order"
        ):
            action_operation = "place_order"
        elif (
            action.action_type == PendingAction.ActionType.ORDER_CANCELLATION
            and action.execution_grant_operation == "cancel_order"
        ):
            action_operation = "cancel_order"
        else:
            raise PendingActionError("Execution authorization is invalid.")
        if expected_operation != action_operation:
            raise PendingActionError("Execution authorization is invalid.")
        if action_operation == "place_order" and target_order_id is not None:
            raise PendingActionError("Execution authorization is invalid.")
        if action_operation == "cancel_order" and (
            isinstance(target_order_id, bool)
            or not isinstance(target_order_id, int)
            or target_order_id != action.target_order_id
        ):
            raise PendingActionError("Execution authorization is invalid.")
        if (
            action.execution_grant_consumed_at is not None
            or action.execution_grant_expires_at is None
            or action.execution_grant_hash is None
            or not _execution_grant_hash_matches(action, raw_credential)
        ):
            raise PendingActionError("Execution authorization is invalid.")

        now = timezone.now()
        _validate_execution_credential_context(
            credential_context,
            user_id=user.pk,
            now=now,
            check_expiry=False,
        )
        if action.expires_at <= now or action.execution_grant_expires_at <= now:
            action.status = PendingAction.Status.EXPIRED
            action.save(update_fields=("status", "updated_at"))
            expired = True
        else:
            _validate_execution_credential_context(
                credential_context,
                user_id=user.pk,
                now=now,
            )

        if not expired and action_operation == "place_order":
            try:
                current_snapshot = build_order_preview(user)
            except OrderRuleViolation:
                current_snapshot = None

            # Preview locks the user/cart/items/dishes/restaurant after the
            # conversation and action locks. Recheck every expiry after them.
            now = timezone.now()
            _validate_execution_credential_context(
                credential_context,
                user_id=user.pk,
                now=now,
                check_expiry=False,
            )
            if action.expires_at <= now or action.execution_grant_expires_at <= now:
                action.status = PendingAction.Status.EXPIRED
                action.save(update_fields=("status", "updated_at"))
                expired = True
            else:
                _validate_execution_credential_context(
                    credential_context,
                    user_id=user.pk,
                    now=now,
                )
            if not expired and (current_snapshot is None or (
                current_snapshot.fingerprint != action.cart_fingerprint
                or current_snapshot.subtotal != action.subtotal_snapshot
                or current_snapshot.delivery_fee != action.delivery_fee_snapshot
                or current_snapshot.total != action.total_snapshot
            )):
                action.status = PendingAction.Status.INVALIDATED
                action.save(update_fields=("status", "updated_at"))
                invalidated = True
            elif not expired:
                requires_high_value_approval = (
                    action.high_value_approval_required
                    or current_snapshot.total > settings.ORDER_HIGH_VALUE_THRESHOLD
                )
                if requires_high_value_approval and action.high_value_approved_at is None:
                    action.status = PendingAction.Status.INVALIDATED
                    action.save(update_fields=("status", "updated_at"))
                    invalidated = True
                else:
                    try:
                        # Nested savepoint keeps order, confirmation and cart
                        # writes reversible until grant consumption is stored.
                        with transaction.atomic():
                            confirmation_id, _confirmation = create_order_confirmation(
                                user,
                                current_snapshot,
                                high_value_approved=(
                                    action.high_value_approved_at is not None
                                ),
                            )
                            completed_order = place_confirmed_order(user, confirmation_id)
                            now = timezone.now()
                            if (
                                action.expires_at <= now
                                or action.execution_grant_expires_at <= now
                            ):
                                raise _GrantExpiredDuringExecution
                            _validate_execution_credential_context(
                                credential_context,
                                user_id=user.pk,
                                now=now,
                            )
                            action.status = PendingAction.Status.COMPLETED
                            action.execution_grant_consumed_at = now
                            action.result_order = completed_order
                            action.completed_at = now
                            action.save(
                                update_fields=(
                                    "status",
                                    "execution_grant_consumed_at",
                                    "result_order",
                                    "completed_at",
                                    "updated_at",
                                )
                            )
                    except _GrantExpiredDuringExecution:
                        completed_order = None
                        action.status = PendingAction.Status.EXPIRED
                        action.execution_grant_consumed_at = None
                        action.result_order = None
                        action.completed_at = None
                        action.save(update_fields=("status", "updated_at"))
                        expired = True
                    except OrderRuleViolation:
                        completed_order = None
                        action.status = PendingAction.Status.INVALIDATED
                        action.save(update_fields=("status", "updated_at"))
                        invalidated = True
        elif not expired:
            try:
                target_order = Order.objects.select_for_update().get(
                    pk=action.target_order_id,
                    user_id=user.pk,
                )
            except Order.DoesNotExist:
                target_order = None

            now = timezone.now()
            _validate_execution_credential_context(
                credential_context,
                user_id=user.pk,
                now=now,
                check_expiry=False,
            )
            if action.expires_at <= now or action.execution_grant_expires_at <= now:
                action.status = PendingAction.Status.EXPIRED
                action.save(update_fields=("status", "updated_at"))
                expired = True
            else:
                _validate_execution_credential_context(
                    credential_context,
                    user_id=user.pk,
                    now=now,
                )
            if not expired and (target_order is None or target_order.status not in (
                Order.Status.PLACED,
                Order.Status.ACCEPTED,
            )):
                action.status = PendingAction.Status.INVALIDATED
                action.save(update_fields=("status", "updated_at"))
                invalidated = True
            elif not expired:
                try:
                    with transaction.atomic():
                        completed_order = cancel_order(user, target_order.pk)
                        now = timezone.now()
                        if (
                            action.expires_at <= now
                            or action.execution_grant_expires_at <= now
                        ):
                            raise _GrantExpiredDuringExecution
                        _validate_execution_credential_context(
                            credential_context,
                            user_id=user.pk,
                            now=now,
                        )
                        action.status = PendingAction.Status.COMPLETED
                        action.execution_grant_consumed_at = now
                        action.completed_at = now
                        action.save(
                            update_fields=(
                                "status",
                                "execution_grant_consumed_at",
                                "completed_at",
                                "updated_at",
                            )
                        )
                except _GrantExpiredDuringExecution:
                    completed_order = None
                    action.status = PendingAction.Status.EXPIRED
                    action.execution_grant_consumed_at = None
                    action.completed_at = None
                    action.save(update_fields=("status", "updated_at"))
                    expired = True
                except OrderRuleViolation:
                    completed_order = None
                    action.status = PendingAction.Status.INVALIDATED
                    action.save(update_fields=("status", "updated_at"))
                    invalidated = True

    if expired:
        audit_event("execution_grant", outcome="failed", reason="expired", user_id=user.pk, conversation_id=action.conversation_id, action_id=action.pk)
        raise PendingActionError("Execution authorization has expired.")
    if invalidated:
        audit_event("execution_grant", outcome="failed", reason="stale_state", user_id=user.pk, conversation_id=action.conversation_id, action_id=action.pk)
        raise PendingActionError("Authorized commerce state changed; action was invalidated.")
    if completed_order is None or action is None:
        raise PendingActionError("Execution authorization could not be completed.")
    audit_event("execution_grant", outcome="consumed", operation=action.execution_grant_operation, user_id=user.pk, conversation_id=action.conversation_id, action_id=action.pk, order_id=completed_order.pk)
    audit_event("order_placed" if action.action_type == PendingAction.ActionType.ORDER_PLACEMENT else "order_cancelled", outcome="success", user_id=user.pk, action_id=action.pk, order_id=completed_order.pk)
    return completed_order, action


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
        audit_event("order_placed", outcome="failed", reason="stale_state", user_id=user.pk, conversation_id=action.conversation_id, action_id=action.pk)
        raise PendingActionError(
            "The order preview changed or requires renewed approval. Please preview again."
        )
    if order is None:
        raise PendingActionError("Order placement could not be completed.")
    audit_event("order_placed", outcome="success", user_id=user.pk, conversation_id=action.conversation_id, action_id=action.pk, order_id=order.pk)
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
        audit_event("order_cancelled", outcome="failed", reason="stale_state", user_id=user.pk, conversation_id=action.conversation_id, action_id=action.pk)
        raise PendingActionError("Order cancellation is no longer available.")
    audit_event("order_cancelled", outcome="success", user_id=user.pk, conversation_id=action.conversation_id, action_id=action.pk, order_id=cancelled_order.pk)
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
