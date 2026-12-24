from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.core.exceptions import ValidationError
from sensitive_data import safe_tool_result, validate_no_sensitive_credential


class Conversation(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="conversations",
    )
    title = models.CharField(max_length=120)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    is_archived = models.BooleanField(default=False)

    class Meta:
        ordering = ("-updated_at", "-id")
        indexes = [
            models.Index(fields=("user", "-updated_at"), name="conv_user_updated_idx"),
        ]

    def save(self, *args, **kwargs):
        try:
            validate_no_sensitive_credential(self.title)
        except ValueError:
            raise ValidationError({"title": "Token-like credentials cannot be stored."}) from None
        return super().save(*args, **kwargs)

    def __str__(self) -> str:
        label = self.title or "Untitled conversation"
        return f"Conversation {self.pk}: {label}" if self.pk else label


class Message(models.Model):
    class Role(models.TextChoices):
        USER = "user", "User"
        ASSISTANT = "assistant", "Assistant"

    conversation = models.ForeignKey(
        Conversation,
        on_delete=models.CASCADE,
        related_name="messages",
    )
    role = models.CharField(max_length=10, choices=Role.choices)
    content = models.TextField()
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("created_at", "id")
        indexes = [
            models.Index(
                fields=("conversation", "created_at"),
                name="message_conv_created_idx",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(role__in=("user", "assistant")),
                name="message_role_valid",
            ),
        ]

    def save(self, *args, **kwargs):
        try:
            validate_no_sensitive_credential(self.content)
            safe_tool_result(self.metadata)
        except ValueError:
            raise ValidationError("Message content or metadata contains restricted data.") from None
        return super().save(*args, **kwargs)
    def __str__(self) -> str:
        return f"{self.get_role_display()} message in conversation {self.conversation_id}"


class PendingAction(models.Model):
    class ActionType(models.TextChoices):
        ORDER_PLACEMENT = "ORDER_PLACEMENT", "Order placement"
        ORDER_CANCELLATION = "ORDER_CANCELLATION", "Order cancellation"

    class Status(models.TextChoices):
        AWAITING_HIGH_VALUE_APPROVAL = (
            "AWAITING_HIGH_VALUE_APPROVAL",
            "Awaiting high-value approval",
        )
        AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION", "Awaiting confirmation"
        EXECUTION_AUTHORIZED = "EXECUTION_AUTHORIZED", "Execution authorized"
        COMPLETED = "COMPLETED", "Completed"
        INVALIDATED = "INVALIDATED", "Invalidated"
        EXPIRED = "EXPIRED", "Expired"
        CANCELLED = "CANCELLED", "Cancelled"
        FAILED = "FAILED", "Failed"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="conversation_pending_actions",
    )
    conversation = models.ForeignKey(
        "conversations.Conversation",
        on_delete=models.CASCADE,
        related_name="pending_actions",
    )
    action_type = models.CharField(max_length=24, choices=ActionType.choices)
    status = models.CharField(
        max_length=32,
        choices=Status.choices,
        default=Status.AWAITING_CONFIRMATION,
    )
    cart_fingerprint = models.CharField(max_length=64, null=True, blank=True)
    subtotal_snapshot = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
    )
    delivery_fee_snapshot = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
    )
    total_snapshot = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
    )
    high_value_approval_required = models.BooleanField(default=False)
    high_value_approved_at = models.DateTimeField(null=True, blank=True)
    execution_grant_hash = models.CharField(max_length=64, null=True, blank=True, unique=True)
    execution_grant_operation = models.CharField(
        max_length=16,
        choices=(("place_order", "Place order"), ("cancel_order", "Cancel order")),
        null=True,
        blank=True,
    )
    execution_grant_expires_at = models.DateTimeField(null=True, blank=True)
    execution_grant_consumed_at = models.DateTimeField(null=True, blank=True)
    target_order = models.ForeignKey(
        "orders.Order",
        on_delete=models.PROTECT,
        related_name="conversation_cancellation_actions",
        null=True,
        blank=True,
    )
    result_order = models.ForeignKey(
        "orders.Order",
        on_delete=models.PROTECT,
        related_name="conversation_result_actions",
        null=True,
        blank=True,
    )
    expires_at = models.DateTimeField(db_index=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at", "-id")
        indexes = [
            models.Index(
                fields=("user", "conversation", "status"),
                name="pending_user_conv_status_idx",
            ),
            models.Index(
                fields=("status", "expires_at"),
                name="pending_status_expiry_idx",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(
                    status__in=(
                        "AWAITING_HIGH_VALUE_APPROVAL",
                        "AWAITING_CONFIRMATION",
                        "EXECUTION_AUTHORIZED",
                        "COMPLETED",
                        "INVALIDATED",
                        "EXPIRED",
                        "CANCELLED",
                        "FAILED",
                    )
                ),
                name="pending_action_status_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        action_type="ORDER_PLACEMENT",
                        cart_fingerprint__isnull=False,
                        subtotal_snapshot__isnull=False,
                        delivery_fee_snapshot__isnull=False,
                        total_snapshot__isnull=False,
                        target_order__isnull=True,
                        subtotal_snapshot__gte=0,
                        delivery_fee_snapshot__gte=0,
                        total_snapshot__gte=0,
                    )
                    | Q(
                        action_type="ORDER_CANCELLATION",
                        cart_fingerprint__isnull=True,
                        subtotal_snapshot__isnull=True,
                        delivery_fee_snapshot__isnull=True,
                        total_snapshot__isnull=True,
                        target_order__isnull=False,
                        result_order__isnull=True,
                        high_value_approval_required=False,
                        high_value_approved_at__isnull=True,
                    )
                ),
                name="pending_action_shape_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(action_type="ORDER_CANCELLATION")
                    | Q(total_snapshot=F("subtotal_snapshot") + F("delivery_fee_snapshot"))
                ),
                name="pending_action_total_matches",
            ),
            models.CheckConstraint(
                condition=(
                    Q(high_value_approval_required=False)
                    | Q(action_type="ORDER_PLACEMENT")
                ),
                name="pending_high_value_placement_only",
            ),
            models.CheckConstraint(
                condition=(
                    Q(high_value_approved_at__isnull=True)
                    | Q(high_value_approval_required=True)
                ),
                name="pending_approval_requires_high_value",
            ),
            models.CheckConstraint(
                condition=Q(completed_at__isnull=True) | Q(status="COMPLETED"),
                name="pending_completed_at_status",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        execution_grant_hash__isnull=True,
                        execution_grant_operation__isnull=True,
                        execution_grant_expires_at__isnull=True,
                    )
                    | Q(
                        execution_grant_hash__isnull=False,
                        execution_grant_operation__isnull=False,
                        execution_grant_expires_at__isnull=False,
                    )
                ),
                name="pending_grant_metadata_together",
            ),
            models.CheckConstraint(
                condition=(
                    Q(execution_grant_consumed_at__isnull=True)
                    | Q(
                        execution_grant_hash__isnull=False,
                        execution_grant_operation__isnull=False,
                        execution_grant_expires_at__isnull=False,
                    )
                ),
                name="pending_grant_consumption_has_grant",
            ),
            models.CheckConstraint(
                condition=(
                    ~Q(status="EXECUTION_AUTHORIZED")
                    | Q(
                        execution_grant_hash__isnull=False,
                        execution_grant_operation__isnull=False,
                        execution_grant_expires_at__isnull=False,
                        execution_grant_consumed_at__isnull=True,
                    )
                ),
                name="pending_authorized_grant_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(execution_grant_operation__isnull=True)
                    | Q(
                        action_type="ORDER_PLACEMENT",
                        execution_grant_operation="place_order",
                    )
                    | Q(
                        action_type="ORDER_CANCELLATION",
                        execution_grant_operation="cancel_order",
                    )
                ),
                name="pending_grant_operation_matches",
            ),
            models.CheckConstraint(
                condition=(
                    Q(execution_grant_expires_at__isnull=True)
                    | Q(execution_grant_expires_at__lte=F("expires_at"))
                ),
                name="pending_grant_expires_with_action",
            ),
            models.CheckConstraint(
                condition=(
                    Q(execution_grant_hash__isnull=True)
                    | Q(execution_grant_hash__regex=r"\A[0-9a-f]{64}\Z")
                ),
                name="pending_grant_hash_sha256_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(execution_grant_consumed_at__isnull=True)
                    | Q(status="COMPLETED")
                ),
                name="pending_consumed_grant_completed",
            ),
            models.CheckConstraint(
                condition=(
                    ~Q(status="COMPLETED")
                    | Q(execution_grant_hash__isnull=True)
                    | Q(execution_grant_consumed_at__isnull=False)
                ),
                name="pending_completed_grant_consumed",
            ),
            models.CheckConstraint(
                condition=(
                    ~Q(
                        status__in=(
                            "AWAITING_HIGH_VALUE_APPROVAL",
                            "AWAITING_CONFIRMATION",
                        )
                    )
                    | Q(execution_grant_hash__isnull=True)
                ),
                name="pending_unconfirmed_has_no_grant",
            ),
            models.CheckConstraint(
                condition=(
                    ~Q(
                        action_type="ORDER_PLACEMENT",
                        high_value_approval_required=True,
                        status="EXECUTION_AUTHORIZED",
                    )
                    | Q(high_value_approved_at__isnull=False)
                ),
                name="pending_high_value_grant_approved",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.get_action_type_display()} pending action {self.pk} ({self.status})"
