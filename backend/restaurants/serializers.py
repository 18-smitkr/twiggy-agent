from decimal import Decimal
from typing import Any

from rest_framework import serializers

from menu.models import Dish
from restaurants.models import Restaurant


class StrictQuerySerializer(serializers.Serializer):
    def to_internal_value(self, data: Any) -> dict[str, Any]:
        if hasattr(data, "keys"):
            unknown_fields = set(data.keys()) - set(self.fields)
            errors: dict[str, list[str]] = {
                field: ["Unknown query parameter."] for field in sorted(unknown_fields)
            }
            if hasattr(data, "getlist"):
                for field in set(data.keys()) & set(self.fields):
                    if len(data.getlist(field)) > 1:
                        errors[field] = ["Provide this query parameter only once."]
            if errors:
                raise serializers.ValidationError(errors)
            if hasattr(data, "getlist"):
                data = data.dict()
        return super().to_internal_value(data)


class RestaurantSearchQuerySerializer(StrictQuerySerializer):
    city = serializers.CharField(required=False, max_length=100, trim_whitespace=True)
    cuisine = serializers.CharField(required=False, max_length=100, trim_whitespace=True)
    is_veg = serializers.BooleanField(required=False)
    diet_filter = serializers.ChoiceField(
        required=False,
        choices=("all", "veg", "nonveg", "eggetarian", "jain"),
    )
    max_price = serializers.DecimalField(
        required=False,
        max_digits=10,
        decimal_places=2,
        min_value=Decimal("0.00"),
    )
    min_rating = serializers.DecimalField(
        required=False,
        max_digits=3,
        decimal_places=2,
        min_value=Decimal("0.00"),
        max_value=Decimal("5.00"),
    )
    max_eta_minutes = serializers.IntegerField(required=False, min_value=1)
    latitude = serializers.DecimalField(
        required=False,
        max_digits=9,
        decimal_places=6,
        min_value=Decimal("-90"),
        max_value=Decimal("90"),
    )
    longitude = serializers.DecimalField(
        required=False,
        max_digits=9,
        decimal_places=6,
        min_value=Decimal("-180"),
        max_value=Decimal("180"),
    )

    def validate_city(self, value: str) -> str:
        if not value:
            raise serializers.ValidationError("This parameter cannot be blank.")
        return value

    def validate_cuisine(self, value: str) -> str:
        if not value:
            raise serializers.ValidationError("This parameter cannot be blank.")
        return value

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if ("latitude" in attrs) != ("longitude" in attrs):
            raise serializers.ValidationError(
                {"coordinates": "Provide both latitude and longitude."}
            )
        has_request_coordinates = "latitude" in attrs
        user = getattr(self.context.get("request"), "user", None)
        has_profile_coordinates = (
            user is not None
            and getattr(user, "delivery_latitude", None) is not None
            and getattr(user, "delivery_longitude", None) is not None
        )
        if "max_eta_minutes" in attrs and not (has_request_coordinates or has_profile_coordinates):
            raise serializers.ValidationError(
                {"coordinates": "Latitude and longitude are required for ETA filtering."}
            )
        return attrs


class RestaurantMenuQuerySerializer(StrictQuerySerializer):
    is_veg = serializers.BooleanField(required=False)
    is_jain_friendly = serializers.BooleanField(required=False)
    diet_filter = serializers.ChoiceField(
        required=False,
        choices=("all", "veg", "nonveg", "eggetarian", "jain"),
    )
    cuisine = serializers.CharField(required=False, max_length=100, trim_whitespace=True)
    max_price = serializers.DecimalField(
        required=False,
        max_digits=10,
        decimal_places=2,
        min_value=Decimal("0.00"),
    )
    spice_level = serializers.CharField(required=False, max_length=50, trim_whitespace=True)

    def validate_cuisine(self, value: str) -> str:
        if not value:
            raise serializers.ValidationError("This parameter cannot be blank.")
        return value

    def validate_spice_level(self, value: str) -> str:
        if not value:
            raise serializers.ValidationError("This parameter cannot be blank.")
        return value


class RestaurantListSerializer(serializers.ModelSerializer):
    available_dish_count = serializers.IntegerField(read_only=True)
    min_available_price = serializers.DecimalField(
        max_digits=10,
        decimal_places=2,
        read_only=True,
        allow_null=True,
    )
    distance_km = serializers.FloatField(read_only=True, allow_null=True)
    estimated_delivery_minutes = serializers.IntegerField(read_only=True, allow_null=True)

    class Meta:
        model = Restaurant
        fields = (
            "id",
            "external_id",
            "name",
            "cuisine",
            "city",
            "latitude",
            "longitude",
            "rating",
            "is_open",
            "price_band",
            "open_hours",
            "available_dish_count",
            "min_available_price",
            "distance_km",
            "estimated_delivery_minutes",
        )


class RestaurantDetailSerializer(serializers.ModelSerializer):
    available_dish_count = serializers.IntegerField(read_only=True)
    min_available_price = serializers.DecimalField(
        max_digits=10,
        decimal_places=2,
        read_only=True,
        allow_null=True,
    )
    max_available_price = serializers.DecimalField(
        max_digits=10,
        decimal_places=2,
        read_only=True,
        allow_null=True,
    )

    class Meta:
        model = Restaurant
        fields = (
            "id",
            "external_id",
            "name",
            "description",
            "cuisine",
            "address",
            "city",
            "latitude",
            "longitude",
            "rating",
            "is_open",
            "price_band",
            "open_hours",
            "opening_time",
            "closing_time",
            "available_dish_count",
            "min_available_price",
            "max_available_price",
            "created_at",
            "updated_at",
        )


class DishSerializer(serializers.ModelSerializer):
    restaurant = serializers.SerializerMethodField()

    class Meta:
        model = Dish
        fields = (
            "id",
            "external_id",
            "restaurant",
            "name",
            "description",
            "cuisine",
            "is_veg",
            "contains_egg",
            "is_jain_friendly",
            "spice_level",
            "allergens",
            "allergens_known",
            "price",
            "prep_time_minutes",
            "rating",
            "is_available",
        )

    def get_restaurant(self, dish: Dish) -> str | int:
        """Expose the competition ID while retaining a legacy fallback."""
        return dish.restaurant.external_id or dish.restaurant_id
