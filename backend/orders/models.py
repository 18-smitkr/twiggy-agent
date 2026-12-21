from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone

from restaurants.models import Restaurant


class Order(models.Model):
    class Status(models.TextChoices):
        PLACED = "PLACED", "Placed"
        ACCEPTED = "ACCEPTED", "Accepted"
        PREPARING = "PREPARING", "Preparing"
        OUT_FOR_DELIVERY = "OUT_FOR_DELIVERY", "Out for delivery"
        DELIVERED = "DELIVERED", "Delivered"
        CANCELLED = "CANCELLED", "Cancelled"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="orders")
    restaurant = models.ForeignKey(
        Restaurant,
        on_delete=models.PROTECT,
        related_name="orders",
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PLACED)
    subtotal = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    delivery_fee = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    total = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    delivery_address = models.TextField(blank=True)
    delivery_latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    delivery_longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    estimated_delivery_minutes = models.PositiveIntegerField(null=True, blank=True)
    restaurant_external_id_snapshot = models.CharField(max_length=255, blank=True)
    status_updated_at = models.DateTimeField(default=timezone.now, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at", "-id")
        indexes = [
            models.Index(fields=("user", "-created_at"), name="order_user_created_idx"),
            models.Index(fields=("status", "status_updated_at"), name="order_status_updated_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(
                    status__in=(
                        "PLACED",
                        "ACCEPTED",
                        "PREPARING",
                        "OUT_FOR_DELIVERY",
                        "DELIVERED",
                        "CANCELLED",
                    )
                ),
                name="order_status_valid",
            ),
            models.CheckConstraint(condition=Q(subtotal__gte=0), name="order_subtotal_nonnegative"),
            models.CheckConstraint(condition=Q(delivery_fee__gte=0), name="order_fee_nonnegative"),
            models.CheckConstraint(condition=Q(total__gte=0), name="order_total_nonnegative"),
            models.CheckConstraint(
                condition=(Q(delivery_latitude__isnull=True, delivery_longitude__isnull=True)
                           | Q(delivery_latitude__isnull=False, delivery_longitude__isnull=False)),
                name="order_delivery_coordinates_paired",
            ),
            models.CheckConstraint(
                condition=Q(delivery_latitude__isnull=True)
                | (Q(delivery_latitude__gte=-90) & Q(delivery_latitude__lte=90)),
                name="order_delivery_latitude_range",
            ),
            models.CheckConstraint(
                condition=Q(delivery_longitude__isnull=True)
                | (Q(delivery_longitude__gte=-180) & Q(delivery_longitude__lte=180)),
                name="order_delivery_longitude_range",
            ),
            models.CheckConstraint(
                condition=Q(estimated_delivery_minutes__isnull=True)
                | Q(estimated_delivery_minutes__gte=1),
                name="order_eta_positive_when_present",
            ),
            models.CheckConstraint(
                condition=Q(total=models.F("subtotal") + models.F("delivery_fee")),
                name="order_total_matches_parts",
            ),
        ]

    def __str__(self) -> str:
        return f"Order {self.pk} ({self.status})"


class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    dish = models.ForeignKey(
        "menu.Dish",
        on_delete=models.SET_NULL,
        related_name="order_items",
        null=True,
        blank=True,
    )
    dish_name_snapshot = models.CharField(max_length=255)
    unit_price_snapshot = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    line_total = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    dish_external_id_snapshot = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ("id",)
        constraints = [
            models.CheckConstraint(condition=Q(quantity__gte=1), name="order_item_quantity_gte_1"),
            models.CheckConstraint(
                condition=Q(unit_price_snapshot__gte=0),
                name="order_item_price_nonneg",
            ),
            models.CheckConstraint(
                condition=Q(line_total=models.F("unit_price_snapshot") * models.F("quantity")),
                name="order_item_total_matches_parts",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.quantity} × {self.dish_name_snapshot}"


class OrderConfirmation(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="order_confirmations",
    )
    confirmation_token_hash = models.CharField(max_length=64, unique=True)
    cart_fingerprint = models.CharField(max_length=64)
    subtotal_snapshot = models.DecimalField(max_digits=12, decimal_places=2)
    delivery_fee_snapshot = models.DecimalField(max_digits=10, decimal_places=2)
    total_snapshot = models.DecimalField(max_digits=12, decimal_places=2)
    delivery_address_snapshot = models.TextField(blank=True)
    delivery_latitude_snapshot = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    delivery_longitude_snapshot = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    estimated_delivery_minutes_snapshot = models.PositiveIntegerField(null=True, blank=True)
    high_value_approved = models.BooleanField(default=False)
    expires_at = models.DateTimeField(db_index=True)
    consumed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=("user", "created_at"), name="order_confirm_user_created_idx"),
            models.Index(fields=("user", "consumed_at", "expires_at"), name="order_confirm_valid_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(Q(delivery_latitude_snapshot__isnull=True, delivery_longitude_snapshot__isnull=True)
                           | Q(delivery_latitude_snapshot__isnull=False, delivery_longitude_snapshot__isnull=False)),
                name="order_confirm_delivery_coords_paired",
            ),
            models.CheckConstraint(
                condition=Q(delivery_latitude_snapshot__isnull=True)
                | (Q(delivery_latitude_snapshot__gte=-90) & Q(delivery_latitude_snapshot__lte=90)),
                name="order_confirm_delivery_latitude_range",
            ),
            models.CheckConstraint(
                condition=Q(delivery_longitude_snapshot__isnull=True)
                | (Q(delivery_longitude_snapshot__gte=-180) & Q(delivery_longitude_snapshot__lte=180)),
                name="order_confirm_delivery_longitude_range",
            ),
        ]

    def __str__(self) -> str:
        return f"Order confirmation for user {self.user_id}"
