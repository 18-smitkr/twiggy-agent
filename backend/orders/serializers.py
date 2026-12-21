from typing import Any

from rest_framework import serializers

from orders.models import Order, OrderItem


class StrictInputSerializer(serializers.Serializer):
    def to_internal_value(self, data: Any) -> dict[str, Any]:
        if isinstance(data, dict):
            unknown_fields = set(data) - set(self.fields)
            if unknown_fields:
                raise serializers.ValidationError(
                    {field: ["Unknown field."] for field in sorted(unknown_fields)}
                )
        return super().to_internal_value(data)


class OrderPreviewRequestSerializer(StrictInputSerializer):
    approve_high_value = serializers.BooleanField(required=False, default=False)
    preview_fingerprint = serializers.CharField(required=False, min_length=64, max_length=64)


class PlaceOrderRequestSerializer(StrictInputSerializer):
    confirmation_id = serializers.CharField(min_length=20, max_length=128, trim_whitespace=False)


class OrderItemSerializer(serializers.ModelSerializer):
    dish_external_id = serializers.CharField(source="dish_external_id_snapshot", read_only=True)

    class Meta:
        model = OrderItem
        fields = (
            "id",
            "dish",
            "dish_name_snapshot",
            "dish_external_id",
            "unit_price_snapshot",
            "quantity",
            "line_total",
        )
        read_only_fields = fields


class OrderSerializer(serializers.ModelSerializer):
    restaurant_name = serializers.CharField(source="restaurant.name", read_only=True)
    restaurant_external_id = serializers.CharField(source="restaurant_external_id_snapshot", read_only=True)
    items = OrderItemSerializer(many=True, read_only=True)

    class Meta:
        model = Order
        fields = (
            "id",
            "restaurant",
            "restaurant_name",
            "restaurant_external_id",
            "status",
            "subtotal",
            "delivery_fee",
            "total",
            "delivery_address",
            "delivery_latitude",
            "delivery_longitude",
            "estimated_delivery_minutes",
            "items",
            "created_at",
            "updated_at",
            "status_updated_at",
        )
        read_only_fields = fields


class OrderListSerializer(serializers.ModelSerializer):
    restaurant_name = serializers.CharField(source="restaurant.name", read_only=True)
    restaurant_external_id = serializers.CharField(source="restaurant_external_id_snapshot", read_only=True)

    class Meta:
        model = Order
        fields = ("id", "restaurant", "restaurant_name", "restaurant_external_id", "status", "total", "created_at")
        read_only_fields = fields


class OrderTrackingSerializer(serializers.ModelSerializer):
    class Meta:
        model = Order
        fields = ("id", "status", "created_at", "status_updated_at", "updated_at")
        read_only_fields = fields
