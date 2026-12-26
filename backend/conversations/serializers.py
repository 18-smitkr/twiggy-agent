from typing import Any

from rest_framework import serializers

from conversations.models import Conversation, Message
from sensitive_data import validate_no_sensitive_credential


_SAFE_TOOL_TRACE_LABELS = {
    "credential_exchange": "Checking secure commerce access",
    "tool_discovery": "Preparing available commerce tools",
    "search_restaurants": "Searching restaurants",
    "get_menu": "Checking menu availability and dietary restrictions",
    "view_cart": "Checking your cart",
    "add_to_cart": "Updating your cart",
    "preview_order": "Preparing order preview",
    "place_order": "Placing confirmed order",
    "track_order": "Checking order status",
    "cancel_order": "Checking cancellation",
}


def validate_no_sensitive_tokens(value: str) -> str:
    """Reject token-like credentials anywhere in persisted conversation text."""
    try:
        validate_no_sensitive_credential(value)
    except ValueError:
        raise serializers.ValidationError(
            "Token-like credentials cannot be stored in conversation text."
        ) from None
    return value


class StrictInputSerializer(serializers.Serializer):
    """Reject fields not explicitly exposed by an API request serializer."""

    def to_internal_value(self, data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise serializers.ValidationError({"detail": "Expected a JSON object."})
        unknown = set(data) - set(self.fields)
        if unknown:
            raise serializers.ValidationError(
                {field: ["Unknown field."] for field in sorted(unknown)}
            )
        return super().to_internal_value(data)


class EmptyRequestSerializer(StrictInputSerializer):
    """Accept an empty object and reject all client-supplied control fields."""

    pass


class ExecutionGrantRequestSerializer(StrictInputSerializer):
    """Untrusted operation reference supplied to the restricted MCP route."""

    operation = serializers.ChoiceField(choices=("place_order", "cancel_order"))
    target_order_id = serializers.IntegerField(min_value=1, required=False)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        operation = attrs["operation"]
        has_target = "target_order_id" in attrs
        if operation == "cancel_order" and not has_target:
            raise serializers.ValidationError(
                {"target_order_id": "This field is required for cancellation."}
            )
        if operation == "place_order" and has_target:
            raise serializers.ValidationError(
                {"target_order_id": "This field is not accepted for placement."}
            )
        return attrs


class SafeMCPOrderPreviewRequestSerializer(StrictInputSerializer):
    """Legacy MCP preview arguments accepted without granting approval."""

    approve_high_value = serializers.BooleanField(required=False, default=False)
    preview_fingerprint = serializers.CharField(required=False, allow_blank=False)

    def validate_approve_high_value(self, value: bool) -> bool:
        if value:
            raise serializers.ValidationError(
                "High-value approval requires the trusted application workflow."
            )
        return value


class ConversationCreateSerializer(StrictInputSerializer):
    title = serializers.CharField(
        max_length=120,
        required=False,
        trim_whitespace=True,
        allow_blank=False,
    )

    def validate_title(self, value: str) -> str:
        return validate_no_sensitive_tokens(value)

    def create(self, validated_data: dict[str, Any]) -> Conversation:
        return Conversation.objects.create(
            user=self.context["request"].user,
            title=validated_data.get("title", "New conversation"),
        )


class MessageCreateSerializer(StrictInputSerializer):
    content = serializers.CharField(
        max_length=10_000,
        trim_whitespace=True,
        allow_blank=False,
    )

    def validate_content(self, value: str) -> str:
        return validate_no_sensitive_tokens(value)


class MessageStreamCreateSerializer(MessageCreateSerializer):
    request_id = serializers.UUIDField()


class ConversationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Conversation
        fields = ("id", "title", "created_at", "updated_at", "is_archived")
        read_only_fields = fields


class MessageSerializer(serializers.ModelSerializer):
    tool_trace = serializers.SerializerMethodField()

    class Meta:
        model = Message
        fields = ("id", "role", "content", "created_at", "tool_trace")
        read_only_fields = fields

    def get_tool_trace(self, instance: Message) -> list[dict[str, str]]:
        trace = instance.metadata.get("tool_trace") if isinstance(instance.metadata, dict) else None
        if not isinstance(trace, list):
            return []
        return [
            {
                "action": item["action"],
                "label": _SAFE_TOOL_TRACE_LABELS[item["action"]],
                "status": item["status"],
            }
            for item in trace
            if isinstance(item, dict)
            and item.get("action") in _SAFE_TOOL_TRACE_LABELS
            and item.get("status") in {"started", "completed", "failed"}
        ]
