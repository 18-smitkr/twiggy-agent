from decimal import Decimal
from typing import Any

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from accounts.models import User


class UserRegistrationSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, trim_whitespace=False)

    class Meta:
        model = User
        fields = (
            "username",
            "email",
            "password",
            "first_name",
            "last_name",
            "phone_number",
            "address",
            "city",
            "diet",
            "allergens",
            "budget",
        )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        candidate = User(**{key: value for key, value in attrs.items() if key != "password"})
        try:
            validate_password(attrs["password"], user=candidate)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"password": exc.messages}) from exc
        return attrs

    def create(self, validated_data: dict[str, Any]) -> User:
        password = validated_data.pop("password")
        return User.objects.create_user(password=password, **validated_data)


class UserProfileSerializer(serializers.ModelSerializer):
    delivery_latitude = serializers.DecimalField(
        max_digits=9, decimal_places=6, min_value=Decimal("-90"),
        max_value=Decimal("90"), required=False, allow_null=True,
    )
    delivery_longitude = serializers.DecimalField(
        max_digits=9, decimal_places=6, min_value=Decimal("-180"),
        max_value=Decimal("180"), required=False, allow_null=True,
    )

    class Meta:
        model = User
        fields = (
            "username",
            "email",
            "first_name",
            "last_name",
            "phone_number",
            "address",
            "delivery_latitude",
            "delivery_longitude",
            "city",
            "diet",
            "allergens",
            "budget",
        )
        read_only_fields = ("username",)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        current_lat = getattr(self.instance, "delivery_latitude", None)
        current_lon = getattr(self.instance, "delivery_longitude", None)
        latitude = attrs.get("delivery_latitude", current_lat)
        longitude = attrs.get("delivery_longitude", current_lon)
        if (latitude is None) != (longitude is None):
            raise serializers.ValidationError({
                "delivery_coordinates": "Provide both delivery_latitude and delivery_longitude, or clear both."
            })
        return attrs

class EvaluationTokenRequestSerializer(serializers.Serializer):
    diet = serializers.ChoiceField(choices=User.Diet.choices)
    allergens = serializers.ListField(
        child=serializers.CharField(max_length=100, trim_whitespace=True, allow_blank=False),
        allow_empty=True,
        max_length=50,
    )
    city = serializers.CharField(max_length=100, trim_whitespace=True, allow_blank=False)
    budget = serializers.DecimalField(
        max_digits=10,
        decimal_places=2,
        min_value=0,
    )

    def to_internal_value(self, data: Any) -> dict[str, Any]:
        if isinstance(data, dict):
            unknown_fields = set(data) - set(self.fields)
            if unknown_fields:
                raise serializers.ValidationError(
                    {field: ["Unknown field."] for field in sorted(unknown_fields)}
                )
            allergens = data.get("allergens")
            if "allergens" in data and (
                not isinstance(allergens, list)
                or any(not isinstance(allergen, str) for allergen in allergens)
            ):
                raise serializers.ValidationError(
                    {"allergens": ["Expected a list of strings."]}
                )
        return super().to_internal_value(data)
