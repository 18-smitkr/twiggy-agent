from decimal import Decimal
from typing import Any

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer, TokenRefreshSerializer
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.authentication import APPLICATION_PURPOSE, CREDENTIAL_PURPOSE_CLAIM
from accounts.models import User


class ApplicationTokenObtainPairSerializer(TokenObtainPairSerializer):
    """Login issues a user credential explicitly scoped to application use."""

    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        token[CREDENTIAL_PURPOSE_CLAIM] = APPLICATION_PURPOSE
        return token


class ApplicationTokenRefreshSerializer(TokenRefreshSerializer):
    """Refresh application credentials without accepting MCP credentials."""

    def validate(self, attrs):
        try:
            refresh = RefreshToken(attrs["refresh"])
        except TokenError as exc:
            raise AuthenticationFailed("Refresh credential is invalid.") from exc
        if refresh.get(CREDENTIAL_PURPOSE_CLAIM) != APPLICATION_PURPOSE:
            raise AuthenticationFailed("Refresh credential purpose is invalid.")
        return super().validate(attrs)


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
        if "allergens" in attrs:
            attrs["allergens"] = _validated_allergen_list(attrs["allergens"])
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
        if "allergens" in attrs:
            attrs["allergens"] = _validated_allergen_list(attrs["allergens"])
        current_lat = getattr(self.instance, "delivery_latitude", None)
        current_lon = getattr(self.instance, "delivery_longitude", None)
        latitude = attrs.get("delivery_latitude", current_lat)
        longitude = attrs.get("delivery_longitude", current_lon)
        if (latitude is None) != (longitude is None):
            raise serializers.ValidationError({
                "delivery_coordinates": "Provide both delivery_latitude and delivery_longitude, or clear both."
            })
        return attrs


def _validated_allergen_list(value: Any) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise serializers.ValidationError("Allergens must be a list of non-empty names.")
    normalized = [item.strip() for item in value]
    if any(not item or len(item) > 100 for item in normalized):
        raise serializers.ValidationError("Allergens must be a list of non-empty names.")
    return list(dict.fromkeys(normalized))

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

class LocalEvaluationProfileSerializer(EvaluationTokenRequestSerializer):
    """Evaluation profile plus optional local delivery and contact details."""

    first_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    last_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    phone_number = serializers.CharField(max_length=32, required=False, allow_blank=True)
    address = serializers.CharField(required=False, allow_blank=True)
    delivery_latitude = serializers.DecimalField(
        max_digits=9, decimal_places=6, min_value=-90, max_value=90,
        required=False, allow_null=True,
    )
    delivery_longitude = serializers.DecimalField(
        max_digits=9, decimal_places=6, min_value=-180, max_value=180,
        required=False, allow_null=True,
    )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        latitude = attrs.get("delivery_latitude")
        longitude = attrs.get("delivery_longitude")
        if (latitude is None) != (longitude is None):
            raise serializers.ValidationError({
                "delivery_coordinates": "Provide both delivery_latitude and delivery_longitude, or clear both."
            })
        return attrs


class EmptyCredentialRequestSerializer(serializers.Serializer):
    """Reject caller-supplied fields on the MCP credential exchange endpoint."""

    def to_internal_value(self, data: Any) -> dict[str, Any]:
        if hasattr(data, "keys"):
            unknown_fields = set(data.keys()) - set(self.fields)
            if unknown_fields:
                raise serializers.ValidationError(
                    {field: ["Unknown field."] for field in sorted(unknown_fields)}
                )
        return super().to_internal_value(data)
