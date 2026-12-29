import asyncio
import re
import json
import queue
import threading
from dataclasses import asdict
from datetime import datetime, timezone as datetime_timezone

from asgiref.sync import async_to_sync
from django.conf import settings
from django.db import close_old_connections, connections, transaction
from django.http import StreamingHttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import generics, status
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import IsAuthenticated
from rest_framework.serializers import ValidationError as SerializerValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import AccessToken

from accounts.authentication import (
    APPLICATION_PURPOSE,
    CREDENTIAL_PURPOSE_CLAIM,
    MCP_EXTERNAL_SCOPES,
    MCP_PURPOSE,
    MCP_SCOPES_CLAIM,
    ApplicationPurposePermission,
    CredentialPurposePermission,
    MCPExecutionPermission,
)
from genie.agent import AgentProgressEvent, MAX_HISTORY_MESSAGES, AgentOutcome, run_agent
from genie.diagnostics import (
    log_failure,
    log_mcp_execution_failure,
    request_correlation_id,
    safe_error_type,
    safe_http_status,
)
from genie.mcp_client import MCPClient, MCPClientError, TrustedExecutionTransportContext
from genie.preferences import build_order_preference_memory

from conversations.models import Conversation, Message, PendingAction
from conversations.services import (
    PendingActionError,
    ValidatedExecutionCredentialContext,
    confirm_order_cancellation,
    confirm_order_placement,
    consume_execution_grant,
    create_order_cancellation_pending_action,
    create_order_placement_pending_action,
    issue_execution_grant,
    record_high_value_approval,
    revoke_execution_grant,
)
from conversations.serializers import (
    ConversationCreateSerializer,
    ConversationSerializer,
    EmptyRequestSerializer,
    ExecutionGrantRequestSerializer,
    MessageCreateSerializer,
    MessageSerializer,
    MessageStreamCreateSerializer,
    SafeMCPOrderPreviewRequestSerializer,
    validate_no_sensitive_tokens,
)
from orders.services import (
    MissingDeliveryAddressError,
    OrderRuleViolation,
    build_order_preview,
    cancel_order,
    create_order_confirmation,
    place_confirmed_order,
    serialize_order_preview,
)
from orders.models import Order
from orders.serializers import OrderSerializer, PlaceOrderRequestSerializer


_EXECUTION_GRANT_HEADER_PATTERN = re.compile(r"\A[A-Za-z0-9_-]{43}\Z")
_TRACKING_CONTEXT_ORDER_STATUSES = (
    Order.Status.PLACED,
    Order.Status.ACCEPTED,
    Order.Status.PREPARING,
    Order.Status.OUT_FOR_DELIVERY,
    Order.Status.DELIVERED,
    Order.Status.CANCELLED,
)
_MAX_TRACKING_CONTEXT_ORDERS = 20
_STREAM_IDEMPOTENCY_LOCK = threading.Lock()
_CANCELLATION_ELIGIBLE_STATUSES = (Order.Status.PLACED, Order.Status.ACCEPTED)
_CANCELLATION_SELECTION_PROMPT_PREFIX = (
    "Which eligible order would you like to prepare a cancellation preview for?"
)
_LEGACY_CANCELLATION_SELECTION_MARKERS = (
    "haven't cancelled an order",
    "cancellation preview",
)


def _is_cancellation_selection_reply(
    message: str,
    history: list[dict[str, str]],
) -> bool:
    if not re.fullmatch(
        r"(?:order\s*(?:(?:number|no\.?)\s*)?#?\s*)?#?\s*\d+\.?",
        message.strip(),
        flags=re.IGNORECASE,
    ):
        return False
    if not history or history[-1].get("role") != Message.Role.ASSISTANT:
        return False
    previous_assistant_text = history[-1].get("content", "").casefold()
    return (
        previous_assistant_text.startswith(_CANCELLATION_SELECTION_PROMPT_PREFIX.casefold())
        or all(marker in previous_assistant_text for marker in _LEGACY_CANCELLATION_SELECTION_MARKERS)
    )


def _is_conversational_cancellation_request(
    message: str,
    history: list[dict[str, str]],
) -> bool:
    return bool(
        re.search(r"\bcancel\b|\bcancellation\s+preview\b", message, re.IGNORECASE)
        or _is_cancellation_selection_reply(message, history)
    )


def _requested_cancellation_order_id(message: str) -> int | None:
    match = re.search(
        r"\border(?:\s+(?:number|no\.?)\s*)?#?\s*(\d+)\b|#\s*(\d+)\b",
        message,
        re.IGNORECASE,
    )
    if match is None:
        return None
    return int(match.group(1) or match.group(2))


def _unsafe_conversation_response() -> Response:
    return Response(
        {"detail": "Conversation messages could not be safely processed."},
        status=status.HTTP_503_SERVICE_UNAVAILABLE,
    )


def _is_external_evaluation_credential(request: Request) -> bool:
    """Recognize only the exact server-issued evaluator MCP scope set."""
    token = request.auth
    if token is None or token.get(CREDENTIAL_PURPOSE_CLAIM) != MCP_PURPOSE:
        return False
    scopes = token.get(MCP_SCOPES_CLAIM)
    return isinstance(scopes, list) and frozenset(scopes) == MCP_EXTERNAL_SCOPES


def _genie_failure_response(
    request_id: str,
    *,
    stage: str,
    category: str,
    http_status: int | None = None,
    error_type: str | None = None,
    provider_code: str | None = None,
) -> Response:
    log_failure(
        request_id=request_id,
        stage=stage,
        category=category,
        http_status=http_status,
        error_type=error_type,
        provider_code=provider_code,
    )
    response = Response(
        {
            "detail": (
                "The assistant could not complete your request. "
                "Your message was saved; check your conversation and cart before retrying."
            ),
            "request_id": request_id,
        },
        status=status.HTTP_503_SERVICE_UNAVAILABLE,
    )
    response["X-Request-ID"] = request_id
    return response


def _create_preview(user, conversation):
    created = create_order_placement_pending_action(
        user,
        conversation,
        include_snapshot=True,
    )
    if not isinstance(created, tuple) or len(created) != 2:
        raise PendingActionError("Order preview could not be created.")
    return created


class ConversationOrderPreviewView(APIView):
    permission_classes = [IsAuthenticated, CredentialPurposePermission]

    def post(self, request: Request, conversation_id: int) -> Response:
        conversation = get_object_or_404(
            Conversation,
            pk=conversation_id,
            user=request.user,
        )
        try:
            pending_action, snapshot = _create_preview(request.user, conversation)
            serialized_preview = serialize_order_preview(snapshot)
        except MissingDeliveryAddressError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        except Exception:
            return Response(
                {"detail": "Order preview is unavailable. Please review your cart and try again."},
                status=status.HTTP_409_CONFLICT,
            )

        return Response(
            {
                "pending_action_id": pending_action.pk,
                "status": pending_action.status,
                "expires_at": pending_action.expires_at,
                "order_preview": serialized_preview,
            },
            status=status.HTTP_201_CREATED,
        )


class HighValueApprovalView(APIView):
    permission_classes = [IsAuthenticated, CredentialPurposePermission]

    def post(
        self,
        request: Request,
        conversation_id: int,
        action_id: int,
    ) -> Response:
        conversation = get_object_or_404(
            Conversation,
            pk=conversation_id,
            user=request.user,
        )
        serializer = EmptyRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        pending_action = get_object_or_404(
            PendingAction,
            pk=action_id,
            conversation_id=conversation.pk,
            user=request.user,
        )
        if pending_action.status != PendingAction.Status.AWAITING_HIGH_VALUE_APPROVAL:
            return Response(
                {"detail": "This action is not awaiting high-value approval."},
                status=status.HTTP_409_CONFLICT,
            )

        try:
            approved_action = record_high_value_approval(
                request.user,
                conversation,
                pending_action,
            )
        except PendingActionError:
            return Response(
                {"detail": "The order preview changed or is no longer available for approval."},
                status=status.HTTP_409_CONFLICT,
            )

        return Response(
            {
                "pending_action_id": approved_action.pk,
                "status": approved_action.status,
                "high_value_approved_at": approved_action.high_value_approved_at,
                "expires_at": approved_action.expires_at,
            },
            status=status.HTTP_200_OK,
        )


class OrderPlacementConfirmationView(APIView):
    permission_classes = [IsAuthenticated, CredentialPurposePermission]

    def post(
        self,
        request: Request,
        conversation_id: int,
        action_id: int,
    ) -> Response:
        conversation = get_object_or_404(
            Conversation,
            pk=conversation_id,
            user=request.user,
        )
        serializer = EmptyRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        pending_action = get_object_or_404(
            PendingAction,
            pk=action_id,
            conversation_id=conversation.pk,
            user=request.user,
        )

        try:
            order, completed_action = confirm_order_placement(
                request.user,
                conversation,
                pending_action,
            )
        except PendingActionError:
            return Response(
                {"detail": "This order preview is invalid, expired, or no longer confirmable."},
                status=status.HTTP_409_CONFLICT,
            )
        except Exception:
            return Response(
                {"detail": "Order placement could not be completed. Please try again."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        return Response(
            {
                "pending_action_id": completed_action.pk,
                "status": completed_action.status,
                "completed_at": completed_action.completed_at,
                "order": OrderSerializer(order).data,
            },
            status=status.HTTP_201_CREATED,
        )


class MCPOrderPreviewView(APIView):
    """Issue external confirmations only to the separately scoped evaluation client."""

    permission_classes = [IsAuthenticated, MCPExecutionPermission]

    def post(self, request: Request) -> Response:
        serializer = SafeMCPOrderPreviewRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        external_evaluation = _is_external_evaluation_credential(request)
        try:
            snapshot = build_order_preview(
                request.user,
                allow_missing_delivery_address=external_evaluation,
            )
        except OrderRuleViolation:
            return Response(
                {"detail": "The current cart cannot be previewed."},
                status=status.HTTP_409_CONFLICT,
            )
        approval_required = snapshot.total > settings.ORDER_HIGH_VALUE_THRESHOLD
        external_order_scope = external_evaluation
        if external_order_scope and not approval_required:
            try:
                confirmation_id, confirmation = create_order_confirmation(
                    request.user,
                    snapshot,
                    high_value_approved=False,
                    allow_missing_delivery_address=True,
                )
            except OrderRuleViolation:
                return Response(
                    {"detail": "The cart changed during preview. Preview again."},
                    status=status.HTTP_409_CONFLICT,
                )
            return Response(
                {
                    "approval_required": False,
                    "high_value_approved": False,
                    "preview_fingerprint": snapshot.fingerprint,
                    "confirmation_id": confirmation_id,
                    "expires_at": confirmation.expires_at,
                    "preview": serialize_order_preview(snapshot),
                    "user_confirmation_required": True,
                },
                status=status.HTTP_200_OK,
            )
        return Response(
            {
                "approval_required": approval_required,
                "high_value_approved": False,
                "preview_fingerprint": snapshot.fingerprint,
                "confirmation_id": None,
                "expires_at": None,
                "preview": serialize_order_preview(snapshot),
                "external_confirmation_unavailable": bool(
                    external_order_scope and approval_required
                ),
                "limitation": (
                    "High-value orders require separate approval through the trusted application."
                    if external_order_scope and approval_required
                    else None
                ),
            },
            status=status.HTTP_200_OK,
        )


class MCPExternalPlaceOrderView(APIView):
    """Place a user-confirmed external order through the existing atomic service."""

    permission_classes = [IsAuthenticated, CredentialPurposePermission]

    def post(self, request: Request) -> Response:
        serializer = PlaceOrderRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            order = place_confirmed_order(
                request.user,
                serializer.validated_data["confirmation_id"],
                allow_missing_delivery_address=_is_external_evaluation_credential(request),
            )
        except OrderRuleViolation as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        except Exception:
            return Response(
                {"detail": "Order placement could not be completed."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response(OrderSerializer(order).data, status=status.HTTP_201_CREATED)


class MCPExternalCancelOrderView(APIView):
    """Cancel an owned eligible order through the row-locked order service."""

    permission_classes = [IsAuthenticated, CredentialPurposePermission]

    def post(self, request: Request, order_id: int) -> Response:
        serializer = EmptyRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            order = cancel_order(request.user, order_id)
        except OrderRuleViolation as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        except Exception:
            return Response(
                {"detail": "Order cancellation could not be completed."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response(OrderSerializer(order).data, status=status.HTTP_200_OK)


class OrderCancellationPreviewView(APIView):
    permission_classes = [IsAuthenticated, CredentialPurposePermission]

    def post(
        self,
        request: Request,
        conversation_id: int,
        order_id: int,
    ) -> Response:
        conversation = get_object_or_404(
            Conversation,
            pk=conversation_id,
            user=request.user,
        )
        serializer = EmptyRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        order = get_object_or_404(Order, pk=order_id, user=request.user)

        try:
            pending_action = create_order_cancellation_pending_action(
                request.user,
                conversation,
                order,
            )
        except PendingActionError:
            return Response(
                {"detail": "This order is not eligible for cancellation."},
                status=status.HTTP_409_CONFLICT,
            )

        return Response(
            {
                "pending_action_id": pending_action.pk,
                "status": pending_action.status,
                "expires_at": pending_action.expires_at,
                "order": OrderSerializer(pending_action.target_order).data,
            },
            status=status.HTTP_201_CREATED,
        )


class OrderCancellationConfirmationView(APIView):
    permission_classes = [IsAuthenticated, CredentialPurposePermission]

    def post(
        self,
        request: Request,
        conversation_id: int,
        action_id: int,
    ) -> Response:
        conversation = get_object_or_404(
            Conversation,
            pk=conversation_id,
            user=request.user,
        )
        serializer = EmptyRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        pending_action = get_object_or_404(
            PendingAction,
            pk=action_id,
            conversation_id=conversation.pk,
            user=request.user,
        )

        try:
            order, completed_action = confirm_order_cancellation(
                request.user,
                conversation,
                pending_action,
            )
        except PendingActionError:
            return Response(
                {"detail": "This cancellation is invalid, expired, or no longer available."},
                status=status.HTTP_409_CONFLICT,
            )

        return Response(
            {
                "pending_action_id": completed_action.pk,
                "status": completed_action.status,
                "completed_at": completed_action.completed_at,
                "order": OrderSerializer(order).data,
            },
            status=status.HTTP_200_OK,
        )


class OrderConfirmationViaMCPView(APIView):
    """Explicit app confirmation dispatched once through the trusted MCP path."""

    permission_classes = [IsAuthenticated, ApplicationPurposePermission]

    def post(self, request: Request, conversation_id: int, action_id: int) -> Response:
        serializer = EmptyRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        conversation = get_object_or_404(
            Conversation, pk=conversation_id, user=request.user
        )
        action = get_object_or_404(
            PendingAction,
            pk=action_id,
            conversation_id=conversation.pk,
            user=request.user,
        )
        if (
            action.action_type == PendingAction.ActionType.ORDER_PLACEMENT
            and action.status == PendingAction.Status.COMPLETED
        ):
            try:
                order = Order.objects.select_related("restaurant").prefetch_related("items").get(
                    pk=action.result_order_id,
                    user=request.user,
                )
                assistant_message = _persist_order_confirmation_message(
                    conversation,
                    action,
                    order,
                )
            except Exception:
                return Response(
                    {"detail": "The completed order confirmation could not be safely retrieved."},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )
            return Response(
                {
                    "pending_action_id": action.pk,
                    "status": action.status,
                    "completed_at": action.completed_at,
                    "order": OrderSerializer(order).data,
                    "assistant_message": MessageSerializer(assistant_message).data,
                },
                status=status.HTTP_200_OK,
            )
        if action.action_type == PendingAction.ActionType.ORDER_PLACEMENT:
            operation = "place_order"
            arguments = {
                "confirmation_id": f"pending-action:{conversation.pk}:{action.pk}"
            }
            target_order_id = None
        elif action.action_type == PendingAction.ActionType.ORDER_CANCELLATION:
            if action.target_order_id is None:
                return self._not_confirmable()
            operation = "cancel_order"
            arguments = {"order_id": action.target_order_id}
            target_order_id = action.target_order_id
        else:
            return self._not_confirmable()

        parent_expiry = _validated_token_expiry(request.auth)
        if parent_expiry is None:
            raise AuthenticationFailed("A validated application credential is required.")

        try:
            mcp = MCPClient()
            # Exchange before issuing the grant. No outbound request occurs while
            # PendingAction or commerce locks are held.
            delegated_token = async_to_sync(mcp.get_delegated_token)(
                application_token=str(request.auth)
            )
            delegated_expiry = _validated_delegated_expiry(
                delegated_token,
                user_id=request.user.pk,
                parent_expiry=parent_expiry,
            )
            issued = issue_execution_grant(
                request.user,
                conversation,
                action,
                credential_context=ValidatedExecutionCredentialContext(
                    user_id=request.user.pk,
                    parent_application_expires_at=parent_expiry,
                    delegated_mcp_expires_at=delegated_expiry,
                ),
            )
        except PendingActionError:
            return Response(
                {"detail": "This action is stale, expired, or no longer confirmable."},
                status=status.HTTP_409_CONFLICT,
            )
        except Exception:
            return Response(
                {"detail": "The confirmed operation could not be authorized."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        try:
            transport = TrustedExecutionTransportContext(
                execution_grant=issued.credential,
                delegated_mcp_credential=delegated_token,
                conversation_id=conversation.pk,
                pending_action_id=issued.pending_action.pk,
                operation=operation,
                target_order_id=target_order_id,
            )
        except Exception:
            try:
                revoke_execution_grant(request.user, conversation, issued.pending_action)
            except Exception:
                pass
            return Response(
                {"detail": "The action could not be safely dispatched."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        dispatch_error = None
        dispatch_failure_logged = False
        dispatch_request_id = request_correlation_id(request)
        try:
            # Do not retry. A lost response is resolved from Django state below.
            tool_result = async_to_sync(mcp.call_tool)(
                tool_name=operation,
                arguments=arguments,
                user_token=delegated_token,
                execution_context=transport,
            )
            if isinstance(tool_result, dict) and tool_result.get("ok") is False:
                error = tool_result.get("error")
                error_code = error.get("code") if isinstance(error, dict) else None
                tool_status = error.get("status_code") if isinstance(error, dict) else None
                callback_available = (
                    False if error_code == "application_confirmation_required"
                    else True if error_code in {
                        "authorized_action_mismatch",
                        "backend_execution_rejected",
                    }
                    else None
                )
                execution_reached = (
                    True if error_code == "backend_execution_rejected"
                    else False if error_code in {
                        "application_confirmation_required",
                        "authorized_action_mismatch",
                        "backend_rejected_request",
                    }
                    else None
                )
                log_mcp_execution_failure(
                    request_id=dispatch_request_id,
                    category="mcp_tool_result_error",
                    tool=operation,
                    grant_header_propagated=None,
                    callback_available=callback_available,
                    execution_endpoint_reached=execution_reached,
                    tool_error_code=error_code if isinstance(error_code, str) else None,
                    http_status=tool_status if isinstance(tool_status, int) else None,
                    error_type=None,
                )
                dispatch_failure_logged = True
        except Exception as exc:
            dispatch_error = exc
            dispatch_failure_logged = True
            log_mcp_execution_failure(
                request_id=dispatch_request_id,
                category=(
                    exc.diagnostic_category
                    if isinstance(exc, MCPClientError)
                    and isinstance(exc.diagnostic_category, str)
                    else "mcp_tool_call_failed"
                ),
                tool=operation,
                grant_header_propagated=(
                    exc.grant_header_propagated
                    if isinstance(exc, MCPClientError)
                    else None
                ),
                callback_available=(
                    exc.callback_available if isinstance(exc, MCPClientError) else None
                ),
                execution_endpoint_reached=(
                    exc.execution_endpoint_reached
                    if isinstance(exc, MCPClientError)
                    else None
                ),
                tool_error_code=(
                    exc.tool_error_code if isinstance(exc, MCPClientError) else None
                ),
                http_status=safe_http_status(exc),
                error_type=safe_error_type(exc),
            )

        try:
            action = _fresh_action(request.user, conversation, issued.pending_action.pk)
        except Exception:
            return Response(
                {"detail": "The action outcome could not be safely resolved."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        if action.status != PendingAction.Status.COMPLETED:
            if action.status == PendingAction.Status.EXECUTION_AUTHORIZED:
                try:
                    revoke_execution_grant(request.user, conversation, action)
                except PendingActionError:
                    # Execution may have committed while revocation waited.
                    pass
                except Exception:
                    return Response(
                        {"detail": "The action outcome could not be safely resolved."},
                        status=status.HTTP_503_SERVICE_UNAVAILABLE,
                    )
                try:
                    action = _fresh_action(request.user, conversation, action.pk)
                except Exception:
                    return Response(
                        {"detail": "The action outcome could not be safely resolved."},
                        status=status.HTTP_503_SERVICE_UNAVAILABLE,
                    )
            if action.status != PendingAction.Status.COMPLETED:
                if not dispatch_failure_logged:
                    log_mcp_execution_failure(
                        request_id=dispatch_request_id,
                        category="execution_not_completed",
                        tool=operation,
                        grant_header_propagated=None,
                        callback_available=None,
                        execution_endpoint_reached=None,
                        error_type=None,
                    )
                response = Response(
                    {"detail": "The action did not complete. Review it and confirm again."},
                    status=(
                        status.HTTP_503_SERVICE_UNAVAILABLE
                        if action.status == PendingAction.Status.EXECUTION_AUTHORIZED
                        else status.HTTP_409_CONFLICT
                    ),
                )
                response["X-Request-ID"] = dispatch_request_id
                return response

        order = action.result_order if operation == "place_order" else action.target_order
        if order is None:
            return Response(
                {"detail": "The completed action could not be safely retrieved."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        try:
            order = Order.objects.select_related("restaurant").prefetch_related("items").get(
                pk=order.pk,
                user=request.user,
            )
        except Exception:
            return Response(
                {"detail": "The completed order could not be safely retrieved."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        assistant_message = None
        if operation == "place_order":
            try:
                assistant_message = _persist_order_confirmation_message(
                    conversation,
                    action,
                    order,
                )
            except Exception:
                return Response(
                    {"detail": "The order was placed, but its conversation confirmation could not be saved."},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )
        response_data = {
            "pending_action_id": action.pk,
            "status": action.status,
            "completed_at": action.completed_at,
            "order": OrderSerializer(order).data,
        }
        if assistant_message is not None:
            response_data["assistant_message"] = MessageSerializer(assistant_message).data
        return Response(
            response_data,
            status=(
                status.HTTP_201_CREATED
                if operation == "place_order"
                else status.HTTP_200_OK
            ),
        )

    @staticmethod
    def _not_confirmable() -> Response:
        return Response(
            {"detail": "This action is not available for confirmation."},
            status=status.HTTP_409_CONFLICT,
        )


def _persist_order_confirmation_message(
    conversation: Conversation,
    action: PendingAction,
    order: Order,
) -> Message:
    """Persist one model-free confirmation for a verified completed placement."""
    with transaction.atomic():
        locked_conversation = Conversation.objects.select_for_update().get(
            pk=conversation.pk,
            user_id=conversation.user_id,
        )
        existing = Message.objects.filter(
            conversation=locked_conversation,
            role=Message.Role.ASSISTANT,
            metadata__order_confirmation_action_id=action.pk,
        ).first()
        if existing is not None:
            return existing
        content = (
            f"Order #{order.pk} was placed at {order.restaurant.name}. "
            f"Total: INR {order.total}. Status: {order.get_status_display()}."
        )
        return Message.objects.create(
            conversation=locked_conversation,
            role=Message.Role.ASSISTANT,
            content=content,
            metadata={
                "order_confirmation_action_id": action.pk,
                "order_id": order.pk,
            },
        )

def _validated_token_expiry(token) -> datetime | None:
    if token is None or token.get(CREDENTIAL_PURPOSE_CLAIM) != APPLICATION_PURPOSE:
        return None
    raw_expiry = token.get("exp")
    if isinstance(raw_expiry, bool) or not isinstance(raw_expiry, int):
        return None
    try:
        expiry = datetime.fromtimestamp(raw_expiry, tz=datetime_timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
    return expiry if expiry > timezone.now() else None


def _validated_delegated_expiry(raw_token: str, *, user_id: int, parent_expiry):
    try:
        token = AccessToken(raw_token)
        raw_user_id = token.get("user_id")
        raw_expiry = token.get("exp")
        delegated_user_id = int(raw_user_id)
        delegated_expiry = datetime.fromtimestamp(
            raw_expiry,
            tz=datetime_timezone.utc,
        )
    except (TokenError, TypeError, ValueError, OverflowError, OSError):
        raise AuthenticationFailed("The delegated credential is invalid.") from None
    if (
        token.get(CREDENTIAL_PURPOSE_CLAIM) != MCP_PURPOSE
        or delegated_user_id != user_id
        or isinstance(raw_expiry, bool)
        or not isinstance(raw_expiry, int)
        or delegated_expiry <= timezone.now()
        or delegated_expiry > parent_expiry
    ):
        raise AuthenticationFailed("The delegated credential is invalid.")
    return delegated_expiry


def _fresh_action(user, conversation, action_id):
    return PendingAction.objects.select_related("result_order", "target_order").get(
        pk=action_id,
        conversation=conversation,
        user=user,
    )


class MCPExecutionGrantView(APIView):
    """Execute one action using a validated MCP JWT and single-use grant."""

    permission_classes = [IsAuthenticated, MCPExecutionPermission]

    def post(
        self,
        request: Request,
        conversation_id: int,
        action_id: int,
    ) -> Response:
        serializer = ExecutionGrantRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        raw_credential = request.headers.get("X-Twiggy-Execution-Grant")
        if (
            not isinstance(raw_credential, str)
            or _EXECUTION_GRANT_HEADER_PATTERN.fullmatch(raw_credential) is None
        ):
            return Response(
                {"detail": "A valid execution credential header is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        conversation = get_object_or_404(
            Conversation,
            pk=conversation_id,
            user=request.user,
        )
        pending_action = get_object_or_404(
            PendingAction,
            pk=action_id,
            conversation_id=conversation.pk,
            user=request.user,
        )
        credential_context = self._credential_context(request)

        try:
            order, completed_action = consume_execution_grant(
                request.user,
                conversation,
                pending_action,
                raw_credential,
                serializer.validated_data["operation"],
                credential_context=credential_context,
                target_order_id=serializer.validated_data.get("target_order_id"),
            )
        except PendingActionError:
            return Response(
                {
                    "detail": (
                        "The execution authorization is invalid, expired, or no longer usable."
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )
        except Exception:
            return Response(
                {"detail": "The authorized operation could not be completed."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        return Response(
            {
                "pending_action": {
                    "id": completed_action.pk,
                    "action_type": completed_action.action_type,
                    "status": completed_action.status,
                    "completed_at": completed_action.completed_at,
                },
                "order": OrderSerializer(order).data,
            },
            status=(
                status.HTTP_201_CREATED
                if completed_action.action_type == PendingAction.ActionType.ORDER_PLACEMENT
                else status.HTTP_200_OK
            ),
        )

    @staticmethod
    def _credential_context(request: Request) -> ValidatedExecutionCredentialContext:
        token = request.auth
        if token is None or token.get(CREDENTIAL_PURPOSE_CLAIM) != MCP_PURPOSE:
            raise AuthenticationFailed("A validated MCP credential is required.")
        expires_at_epoch = token.get("exp")
        if isinstance(expires_at_epoch, bool) or not isinstance(expires_at_epoch, int):
            raise AuthenticationFailed("The MCP credential context is invalid.")
        try:
            delegated_expiry = datetime.fromtimestamp(
                expires_at_epoch,
                tz=datetime_timezone.utc,
            )
        except (OverflowError, OSError, ValueError) as exc:
            raise AuthenticationFailed("The MCP credential context is invalid.") from exc

        # MCP credentials are issued with an expiry no later than their
        # validated application parent, so this shared bound is conservative.
        return ValidatedExecutionCredentialContext(
            user_id=request.user.pk,
            parent_application_expires_at=delegated_expiry,
            delegated_mcp_expires_at=delegated_expiry,
        )


class ConversationListCreateView(generics.ListCreateAPIView):
    permission_classes = [IsAuthenticated, CredentialPurposePermission]
    serializer_class = ConversationSerializer

    def get_queryset(self):
        return Conversation.objects.filter(user=self.request.user)

    def get_serializer_class(self):
        if self.request.method == "POST":
            return ConversationCreateSerializer
        return ConversationSerializer

    def create(self, request: Request, *args, **kwargs) -> Response:
        input_serializer = self.get_serializer(data=request.data)
        input_serializer.is_valid(raise_exception=True)
        conversation = input_serializer.save()
        output = ConversationSerializer(conversation)
        headers = self.get_success_headers(output.data)
        return Response(output.data, status=status.HTTP_201_CREATED, headers=headers)


class ConversationDetailView(generics.RetrieveAPIView):
    permission_classes = [IsAuthenticated, CredentialPurposePermission]
    serializer_class = ConversationSerializer
    lookup_url_kwarg = "conversation_id"

    def get_queryset(self):
        return Conversation.objects.filter(user=self.request.user)


def _process_agent_message(
    request: Request,
    conversation: Conversation,
    content: str,
    user_message: Message,
    user_token: str,
    request_id: str,
    *,
    progress_callback=None,
    stream_request_id: str | None = None,
) -> Response:
    previous_messages = list(
        conversation.messages.exclude(pk=user_message.pk)
        .order_by("-created_at", "-id")[:MAX_HISTORY_MESSAGES]
    )
    previous_messages.reverse()
    try:
        for message in previous_messages:
            validate_no_sensitive_tokens(message.content)
    except SerializerValidationError:
        return _genie_failure_response(
            request_id,
            stage="history_validation",
            category="unsafe_history",
        )

    history = [
        {"role": message.role, "content": message.content}
        for message in previous_messages
    ]
    progress_trace: list[dict[str, str]] = []

    def record_progress(event: AgentProgressEvent) -> None:
        if not isinstance(event, AgentProgressEvent):
            return
        safe_event = {"action": event.action, "label": event.label, "status": event.status}
        progress_trace.append(safe_event)

    def notify_progress(event: AgentProgressEvent) -> None:
        if progress_callback is None:
            return
        try:
            progress_callback(event)
        except Exception:
            return

    def capture_progress(event: AgentProgressEvent) -> None:
        record_progress(event)
        notify_progress(event)

    cancellation_preview_data = None
    try:
        active_orders = list(
            Order.objects.filter(
                user=request.user,
                status__in=_TRACKING_CONTEXT_ORDER_STATUSES,
            )
            .order_by("-id")
            .values("id", "status")
            [:_MAX_TRACKING_CONTEXT_ORDERS]
        )
        if _is_conversational_cancellation_request(content, history):
            eligible_orders = list(
                Order.objects.filter(
                    user=request.user,
                    status__in=_CANCELLATION_ELIGIBLE_STATUSES,
                )
                .select_related("restaurant")
                .order_by("-created_at", "-id")[:_MAX_TRACKING_CONTEXT_ORDERS]
            )
            requested_order_id = _requested_cancellation_order_id(content)
            latest_requested = re.search(
                r"\b(?:latest|most recent|newest)\b",
                content,
                re.IGNORECASE,
            ) is not None
            target_order = None
            if requested_order_id is not None:
                target_order = next(
                    (order for order in eligible_orders if order.pk == requested_order_id),
                    None,
                )
            elif latest_requested or len(eligible_orders) == 1:
                target_order = eligible_orders[0] if eligible_orders else None

            if target_order is None and requested_order_id is not None:
                assistant_content = (
                    f"I couldn't prepare a cancellation preview for order #{requested_order_id}. "
                    "It may no longer be eligible for cancellation, or it may not be in your orders."
                )
                agent_result = AgentOutcome(response=assistant_content, blocked_action=None)
            elif target_order is None and not eligible_orders:
                assistant_content = "You don't have an order that is currently eligible for cancellation."
                agent_result = AgentOutcome(response=assistant_content, blocked_action=None)
            elif target_order is None:
                eligible_summary = ", ".join(
                    f"#{order.pk} at {order.restaurant.name}" for order in eligible_orders
                )
                assistant_content = (
                    f"{_CANCELLATION_SELECTION_PROMPT_PREFIX} {eligible_summary}."
                )
                agent_result = AgentOutcome(response=assistant_content, blocked_action=None)
            else:
                event = AgentProgressEvent("cancel_order", "Checking cancellation", "started")
                record_progress(event)
                notify_progress(event)
                try:
                    pending_action = create_order_cancellation_pending_action(
                        request.user,
                        conversation,
                        target_order,
                    )
                except PendingActionError:
                    event = AgentProgressEvent("cancel_order", "Checking cancellation", "failed")
                    record_progress(event)
                    notify_progress(event)
                    assistant_content = (
                        f"Order #{target_order.pk} is no longer eligible for cancellation."
                    )
                    agent_result = AgentOutcome(response=assistant_content, blocked_action=None)
                else:
                    event = AgentProgressEvent("cancel_order", "Checking cancellation", "completed")
                    record_progress(event)
                    notify_progress(event)
                    cancellation_preview_data = {
                        "cancellation_preview": {
                            "pending_action_id": pending_action.pk,
                            "status": pending_action.status,
                            "expires_at": pending_action.expires_at,
                            "order": OrderSerializer(pending_action.target_order).data,
                        }
                    }
                    assistant_content = (
                        f"Cancellation preview for order #{target_order.pk} at "
                        f"{target_order.restaurant.name}, currently "
                        f"{target_order.get_status_display().lower()}. "
                        "Review it and confirm only if you want to cancel the order."
                    )
                    agent_result = AgentOutcome(response=assistant_content, blocked_action=None)
        else:
            preference_memory = build_order_preference_memory(request.user.pk)
            agent_result = async_to_sync(run_agent)(
                content,
                user_token=user_token,
                history=history,
                return_outcome=True,
                profile_city=request.user.city or None,
                delivery_coordinates_available=(
                    request.user.delivery_latitude is not None
                    and request.user.delivery_longitude is not None
                ),
                active_orders=active_orders,
                preference_memory=preference_memory,
                on_progress=capture_progress,
            )
    except Exception as exc:
        stage = getattr(exc, "stage", "agent_orchestration")
        category = getattr(exc, "category", "agent_failure")
        if category == "tool_round_limit":
            log_failure(
                request_id=request_id,
                stage=stage,
                category=category,
                http_status=safe_http_status(exc),
            )
            agent_result = AgentOutcome(
                response=(
                    "I couldn't finish checking that. Please review your cart before trying again."
                ),
                blocked_action=None,
            )
        else:
            return _genie_failure_response(
                request_id,
                stage=stage,
                category=category,
                http_status=(
                    getattr(exc, "http_status", None)
                    if getattr(exc, "http_status", None) is not None
                    else safe_http_status(exc)
                ),
                error_type=getattr(exc, "error_type", None),
                provider_code=getattr(exc, "provider_code", None),
            )

    preview_data = cancellation_preview_data
    if isinstance(agent_result, AgentOutcome):
        if agent_result.blocked_action == "preview_order":
            record_progress(
                AgentProgressEvent("preview_order", "Preparing order preview", "started")
            )
            notify_progress(
                AgentProgressEvent("preview_order", "Preparing order preview", "started")
            )
            try:
                pending_action, snapshot = _create_preview(request.user, conversation)
                record_progress(
                    AgentProgressEvent("preview_order", "Preparing order preview", "completed")
                )
                notify_progress(
                    AgentProgressEvent("preview_order", "Preparing order preview", "completed")
                )
                preview_data = {
                    "pending_action_id": pending_action.pk,
                    "status": pending_action.status,
                    "expires_at": pending_action.expires_at,
                    "order_preview": serialize_order_preview(snapshot),
                }
                assistant_content = (
                    "I've prepared your order preview. Please review it before confirming."
                )
            except MissingDeliveryAddressError:
                record_progress(
                    AgentProgressEvent("preview_order", "Preparing order preview", "failed")
                )
                notify_progress(
                    AgentProgressEvent("preview_order", "Preparing order preview", "failed")
                )
                assistant_content = (
                    "Add a delivery address in Profile settings before placing your order."
                )
            except Exception:
                record_progress(
                    AgentProgressEvent("preview_order", "Preparing order preview", "failed")
                )
                notify_progress(
                    AgentProgressEvent("preview_order", "Preparing order preview", "failed")
                )
                assistant_content = (
                    "I couldn't prepare an order preview because your cart is unavailable. "
                    "Please review your cart and try again."
                )
        elif agent_result.blocked_action == "place_order":
            assistant_content = (
                "Your order has not been placed. Please confirm the pending order preview "
                "through the explicit confirmation flow."
            )
        elif agent_result.blocked_action == "cancel_order":
            assistant_content = (
                "I haven't cancelled an order. Select one of your eligible orders and "
                "request a cancellation preview, then confirm that preview explicitly."
            )
        elif agent_result.blocked_action is None:
            assistant_content = agent_result.response
        else:
            return _genie_failure_response(
                request_id,
                stage="response_validation",
                category="assistant_output_invalid",
            )
    elif isinstance(agent_result, str):
        assistant_content = agent_result
    else:
        assistant_content = None

    try:
        if not isinstance(assistant_content, str) or not assistant_content.strip():
            return _genie_failure_response(
                request_id,
                stage="response_validation",
                category="assistant_output_invalid",
            )
        validate_no_sensitive_tokens(assistant_content)
    except SerializerValidationError:
        return _genie_failure_response(
            request_id,
            stage="response_validation",
            category="sensitive_provider_response",
        )

    assistant_metadata = {"tool_trace": progress_trace}
    if stream_request_id is not None:
        assistant_metadata["stream_request_id"] = stream_request_id
    assistant_message = Message.objects.create(
        conversation=conversation,
        role=Message.Role.ASSISTANT,
        content=assistant_content.strip(),
        metadata=assistant_metadata,
    )
    conversation.updated_at = timezone.now()
    conversation.save(update_fields=("updated_at",))

    response_data = {
        "user_message": MessageSerializer(user_message).data,
        "assistant_message": MessageSerializer(assistant_message).data,
    }
    if preview_data is not None:
        response_data.update(preview_data)
    return Response(response_data, status=status.HTTP_201_CREATED)


class ConversationMessagesView(APIView):
    permission_classes = [IsAuthenticated, CredentialPurposePermission]

    def get_conversation(self, request: Request, conversation_id: int) -> Conversation:
        return get_object_or_404(
            Conversation,
            pk=conversation_id,
            user=request.user,
        )

    def get(self, request: Request, conversation_id: int) -> Response:
        conversation = self.get_conversation(request, conversation_id)
        messages = list(conversation.messages.order_by("created_at", "id"))
        try:
            for message in messages:
                validate_no_sensitive_tokens(message.content)
        except SerializerValidationError:
            return _unsafe_conversation_response()
        return Response(MessageSerializer(messages, many=True).data)

    def post(self, request: Request, conversation_id: int) -> Response:
        request_id = request_correlation_id(request)
        conversation = self.get_conversation(request, conversation_id)
        serializer = MessageCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        content = serializer.validated_data["content"]

        if request.auth is None:
            raise AuthenticationFailed("Authentication credentials were not provided.")
        user_token = str(request.auth)

        # Persist the user turn before any external calls. This save commits
        # independently, so Gemini/MCP latency never holds a DB transaction.
        user_message = Message.objects.create(
            conversation=conversation,
            role=Message.Role.USER,
            content=content,
        )
        conversation.updated_at = timezone.now()
        conversation.save(update_fields=("updated_at",))

        return _process_agent_message(
            request,
            conversation,
            content,
            user_message,
            user_token,
            request_id,
        )


class ConversationMessageStreamView(ConversationMessagesView):
    """Authenticated SSE wrapper around the same persisted conversation turn."""

    def post(self, request: Request, conversation_id: int):
        conversation = self.get_conversation(request, conversation_id)
        serializer = MessageStreamCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        content = serializer.validated_data["content"]
        client_request_id = str(serializer.validated_data["request_id"])
        if request.auth is None:
            raise AuthenticationFailed("Authentication credentials were not provided.")
        user_token = str(request.auth)
        correlation_id = request_correlation_id(request)

        with _STREAM_IDEMPOTENCY_LOCK, transaction.atomic():
            conversation = Conversation.objects.select_for_update().get(
                pk=conversation.pk,
                user=request.user,
            )
            prior_user_message = Message.objects.filter(
                conversation=conversation,
                role=Message.Role.USER,
                metadata__stream_request_id=client_request_id,
            ).first()
            if prior_user_message is not None:
                if prior_user_message.content != content:
                    return Response(
                        {"detail": "This streaming request ID was already used."},
                        status=status.HTTP_409_CONFLICT,
                    )
                prior_assistant_message = Message.objects.filter(
                    conversation=conversation,
                    role=Message.Role.ASSISTANT,
                    metadata__stream_request_id=client_request_id,
                ).first()
                if prior_assistant_message is None:
                    return Response(
                        {
                            "detail": (
                                "This message was already submitted and may still be processing. "
                                "Check the conversation before retrying."
                            )
                        },
                        status=status.HTTP_409_CONFLICT,
                    )
                cached_data = {
                    "user_message": MessageSerializer(prior_user_message).data,
                    "assistant_message": MessageSerializer(prior_assistant_message).data,
                }
                def cached_stream():
                    yield ": connected\n\n"
                    yield (
                        "event: complete\n"
                        f"data: {json.dumps(cached_data, ensure_ascii=False, separators=(',', ':'), default=str)}\n\n"
                    )

                return self._stream_response(cached_stream(), correlation_id)

            user_message = Message.objects.create(
                conversation=conversation,
                role=Message.Role.USER,
                content=content,
                metadata={
                    "stream_request_id": client_request_id,
                    "stream_state": "processing",
                },
            )
            conversation.updated_at = timezone.now()
            conversation.save(update_fields=("updated_at",))

        events: queue.Queue[tuple[str, object]] = queue.Queue()

        def produce() -> None:
            close_old_connections()
            try:
                def send_progress(event: AgentProgressEvent) -> None:
                    events.put(("progress", asdict(event)))

                result = _process_agent_message(
                    request,
                    conversation,
                    content,
                    user_message,
                    user_token,
                    correlation_id,
                    progress_callback=send_progress,
                    stream_request_id=client_request_id,
                )
                state = "completed" if result.status_code == status.HTTP_201_CREATED else "failed"
                Message.objects.filter(pk=user_message.pk).update(
                    metadata={
                        "stream_request_id": client_request_id,
                        "stream_state": state,
                    }
                )
                if result.status_code == status.HTTP_201_CREATED:
                    events.put(("complete", result.data))
                else:
                    events.put(("error", {"status": result.status_code, "body": result.data}))
            except Exception:
                Message.objects.filter(pk=user_message.pk).update(
                    metadata={
                        "stream_request_id": client_request_id,
                        "stream_state": "failed",
                    }
                )
                log_failure(
                    request_id=correlation_id,
                    stage="stream_response",
                    category="stream_processing_failed",
                )
                events.put(
                    (
                        "error",
                        {
                            "status": status.HTTP_503_SERVICE_UNAVAILABLE,
                            "body": {
                                "detail": (
                                    "The assistant could not complete your request. "
                                    "Your message was saved; check your conversation and cart "
                                    "before retrying."
                                ),
                                "request_id": correlation_id,
                            },
                        },
                    )
                )
            finally:
                try:
                    connections.close_all()
                finally:
                    events.put(("end", None))

        worker = threading.Thread(target=produce, daemon=True)
        worker.start()

        is_asgi_request = hasattr(request._request, "scope")

        def format_event(event_name, payload, sequence):
            if event_name == "progress":
                sequence += 1
                payload = {"sequence": sequence, **payload}
            encoded = json.dumps(
                payload, ensure_ascii=False, separators=(",", ":"), default=str
            )
            return f"event: {event_name}\n" f"data: {encoded}\n\n", sequence

        if is_asgi_request:
            async def stream():
                sequence = 0
                yield ": connected\n\n"
                while True:
                    event_name, payload = await asyncio.to_thread(events.get)
                    if event_name == "end":
                        break
                    formatted, sequence = format_event(event_name, payload, sequence)
                    yield formatted
        else:
            def stream():
                sequence = 0
                yield ": connected\n\n"
                while True:
                    event_name, payload = events.get()
                    if event_name == "end":
                        break
                    formatted, sequence = format_event(event_name, payload, sequence)
                    yield formatted

        return self._stream_response(stream(), correlation_id)

    @staticmethod
    def _stream_response(body, correlation_id: str) -> StreamingHttpResponse:
        response = StreamingHttpResponse(body, content_type="text/event-stream; charset=utf-8")
        response["Cache-Control"] = "no-cache, no-transform"
        response["X-Accel-Buffering"] = "no"
        response["X-Request-ID"] = correlation_id
        response["Vary"] = "Authorization"
        return response
