"""Trusted local provisioning for isolated application-evaluation users."""

import uuid
from typing import Any

from django.contrib.auth import get_user_model
from django.db import transaction
from rest_framework_simplejwt.tokens import AccessToken

from accounts.authentication import APPLICATION_PURPOSE, CREDENTIAL_PURPOSE_CLAIM
from accounts.serializers import LocalEvaluationProfileSerializer


def create_evaluation_user(data: dict[str, Any]):
    """Create a new isolated evaluation account from validated profile data."""
    user_model = get_user_model()
    identifier = uuid.uuid4().hex
    user = user_model(
        username=f"eval_{identifier}",
        email=f"eval-{identifier}@example.invalid",
        diet=data["diet"],
        allergens=data["allergens"],
        city=data["city"],
        budget=data["budget"],
        first_name=data.get("first_name", ""),
        last_name=data.get("last_name", ""),
        phone_number=data.get("phone_number", ""),
        address=data.get("address", ""),
        delivery_latitude=data.get("delivery_latitude"),
        delivery_longitude=data.get("delivery_longitude"),
    )
    user.set_unusable_password()
    user.save()
    return user


def provision_local_application_evaluation(profile: dict[str, Any]):
    """Validate a profile, create a fresh user, and return its access token.

    This helper has no HTTP entry point. Callers are trusted local application
    code; credentials use the normal SimpleJWT access lifetime and are never
    persisted. MCP-only users and credentials are not accepted or upgraded.
    """
    serializer = LocalEvaluationProfileSerializer(data=profile)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    with transaction.atomic():
        user = create_evaluation_user(data)

        token = AccessToken.for_user(user)
        token[CREDENTIAL_PURPOSE_CLAIM] = APPLICATION_PURPOSE

    return user, str(token)
