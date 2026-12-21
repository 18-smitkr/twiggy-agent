from decimal import Decimal
from typing import Any

from rest_framework import serializers

from cart.models import Cart, CartItem
from cart.services import CartRuleViolation, cart_totals, validate_dish_for_user
from menu.models import Dish


class StrictInputSerializer(serializers.Serializer):
    def to_internal_value(self, data: Any) -> dict[str, Any]:
        if isinstance(data, dict):
            unknown_fields = set(data) - set(self.fields)
            if unknown_fields:
                raise serializers.ValidationError(
                    {field: ["Unknown field."] for field in sorted(unknown_fields)}
                )
        return super().to_internal_value(data)


class DishIdentifierField(serializers.PrimaryKeyRelatedField):
    """Accept numeric primary keys and stable dataset external IDs."""

    def to_internal_value(self, data: Any) -> Dish:
        if isinstance(data, str) and not data.isdecimal():
            try:
                return self.get_queryset().get(external_id=data)
            except Dish.DoesNotExist as exc:
                self.fail("does_not_exist", pk_value=data)
            except (TypeError, ValueError):
                self.fail("incorrect_type", data_type=type(data).__name__)
        return super().to_internal_value(data)


class CartItemAddSerializer(StrictInputSerializer):
    dish_id = DishIdentifierField(
        source="dish",
        queryset=Dish.objects.select_related("restaurant"),
    )
    quantity = serializers.IntegerField(required=False, default=1, min_value=1)

    def validate_dish(self, dish: Dish) -> Dish:
        user = self.context["request"].user
        try:
            validate_dish_for_user(user, dish)
        except CartRuleViolation as exc:
            raise serializers.ValidationError(str(exc)) from exc
        return dish


class CartItemUpdateSerializer(StrictInputSerializer):
    quantity = serializers.IntegerField(min_value=1)


class CartDishSerializer(serializers.ModelSerializer):
    class Meta:
        model = Dish
        fields = ("id", "external_id", "name", "price", "is_available")
        read_only_fields = fields


class CartItemSerializer(serializers.ModelSerializer):
    dish = CartDishSerializer(read_only=True)
    subtotal = serializers.SerializerMethodField()

    class Meta:
        model = CartItem
        fields = ("id", "dish", "quantity", "subtotal", "created_at", "updated_at")
        read_only_fields = fields

    def get_subtotal(self, item: CartItem) -> str:
        return str(item.dish.price * item.quantity)


class CartSerializer(serializers.ModelSerializer):
    items = CartItemSerializer(many=True, read_only=True)
    subtotal = serializers.SerializerMethodField()
    total_item_count = serializers.SerializerMethodField()
    restaurant_name = serializers.CharField(source="restaurant.name", read_only=True, allow_null=True)

    class Meta:
        model = Cart
        fields = (
            "id",
            "restaurant",
            "restaurant_name",
            "items",
            "subtotal",
            "total_item_count",
            "created_at",
            "updated_at",
        )

    def _totals(self, cart: Cart) -> tuple[Decimal, int]:
        items = list(cart.items.all())
        return cart_totals(items)

    def get_subtotal(self, cart: Cart) -> str:
        subtotal, _ = self._totals(cart)
        return str(subtotal)

    def get_total_item_count(self, cart: Cart) -> int:
        _, count = self._totals(cart)
        return count
