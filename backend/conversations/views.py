from asgiref.sync import async_to_sync
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import generics, status
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import IsAuthenticated
from rest_framework.serializers import ValidationError as SerializerValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.authentication import CredentialPurposePermission
from genie.agent import MAX_HISTORY_MESSAGES, AgentOutcome, run_agent

from conversations.models import Conversation, Message, PendingAction
from conversations.services import (
    PendingActionError,
    confirm_order_cancellation,
    confirm_order_placement,
    create_order_cancellation_pending_action,
    create_order_placement_pending_action,
    record_high_value_approval,
)
from conversations.serializers import (
    ConversationCreateSerializer,
    ConversationSerializer,
    EmptyRequestSerializer,
    MessageCreateSerializer,
    MessageSerializer,
    validate_no_sensitive_tokens,
)
from orders.services import serialize_order_preview
from orders.models import Order
from orders.serializers import OrderSerializer


def _unsafe_conversation_response() -> Response:
    return Response(
        {"detail": "Conversation messages could not be safely processed."},
        status=status.HTTP_503_SERVICE_UNAVAILABLE,
    )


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

        previous_messages = list(
            conversation.messages.exclude(pk=user_message.pk)
            .order_by("-created_at", "-id")[:MAX_HISTORY_MESSAGES]
        )
        previous_messages.reverse()
        try:
            for message in previous_messages:
                validate_no_sensitive_tokens(message.content)
        except SerializerValidationError:
            return _unsafe_conversation_response()

        history = [
            {"role": message.role, "content": message.content}
            for message in previous_messages
        ]

        try:
            agent_result = async_to_sync(run_agent)(
                content,
                user_token=user_token,
                history=history,
                return_outcome=True,
            )
        except Exception:
            return Response(
                {
                    "detail": (
                        "The assistant could not complete your request. "
                        "Your message was saved; please try again."
                    )
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        preview_data = None
        if isinstance(agent_result, AgentOutcome):
            if agent_result.blocked_action == "preview_order":
                try:
                    pending_action, snapshot = _create_preview(request.user, conversation)
                    preview_data = {
                        "pending_action_id": pending_action.pk,
                        "status": pending_action.status,
                        "expires_at": pending_action.expires_at,
                        "order_preview": serialize_order_preview(snapshot),
                    }
                    assistant_content = (
                        "I've prepared your order preview. Please review it before confirming."
                    )
                except Exception:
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
                return Response(
                    {"detail": "The assistant could not safely complete your request."},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )
        elif isinstance(agent_result, str):
            # Preserve compatibility with existing integrations and test doubles
            # that still return the legacy response string.
            assistant_content = agent_result
        else:
            assistant_content = None

        try:
            if not isinstance(assistant_content, str) or not assistant_content.strip():
                raise SerializerValidationError("Assistant response is empty or invalid.")
            validate_no_sensitive_tokens(assistant_content)
        except SerializerValidationError:
            return Response(
                {
                    "detail": (
                        "The assistant could not complete your request. "
                        "Your message was saved; please try again."
                    )
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        assistant_message = Message.objects.create(
            conversation=conversation,
            role=Message.Role.ASSISTANT,
            content=assistant_content.strip(),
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
