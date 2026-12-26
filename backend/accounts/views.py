import math
from datetime import timedelta, timezone as datetime_timezone

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework import generics, status
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import AccessToken
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from accounts.authentication import (
    CREDENTIAL_PURPOSE_CLAIM,
    MCP_DELEGATED_SCOPES,
    MCP_EXTERNAL_SCOPES,
    MCP_SCOPES_CLAIM,
    MCP_PURPOSE,
    ApplicationPurposePermission,
    PurposeJWTAuthentication,
    RejectMCPCredentialPermission,
)
from accounts.evaluation_provisioning import create_evaluation_user
from accounts.models import User
from accounts.serializers import (
    ApplicationTokenObtainPairSerializer,
    ApplicationTokenRefreshSerializer,
    EmptyCredentialRequestSerializer,
    EvaluationTokenRequestSerializer,
    UserProfileSerializer,
    UserRegistrationSerializer,
)


class RegisterView(generics.CreateAPIView):
    serializer_class = UserRegistrationSerializer
    permission_classes = [AllowAny, RejectMCPCredentialPermission]


class LoginView(TokenObtainPairView):
    serializer_class = ApplicationTokenObtainPairSerializer
    authentication_classes = [PurposeJWTAuthentication]
    permission_classes = [AllowAny, RejectMCPCredentialPermission]


class ApplicationTokenRefreshView(TokenRefreshView):
    serializer_class = ApplicationTokenRefreshSerializer
    authentication_classes = [PurposeJWTAuthentication]
    permission_classes = [AllowAny, RejectMCPCredentialPermission]


class ProfileView(generics.RetrieveUpdateAPIView):
    serializer_class = UserProfileSerializer

    def get_object(self) -> User:
        return self.request.user


class EvaluationTokenThrottle(ScopedRateThrottle):
    """Read the endpoint-only configurable rate without changing other scopes."""

    def get_rate(self):
        return settings.EVALUATION_TOKEN_THROTTLE_RATE


class EvaluationTokenView(APIView):
    """Issue standalone, short-lived MCP credentials for evaluator-created users."""

    permission_classes = [AllowAny, RejectMCPCredentialPermission]
    throttle_classes = [EvaluationTokenThrottle]
    throttle_scope = "evaluation_token"

    def post(self, request: Request) -> Response:
        serializer = EvaluationTokenRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            user = create_evaluation_user(serializer.validated_data)
            # Evaluation credentials have no parent application token. Their
            # independently short lifetime is preserved here.
            token = _issue_mcp_access_token(user, scopes=MCP_EXTERNAL_SCOPES)
        return Response({"token": str(token)}, status=status.HTTP_200_OK)


def _issue_mcp_access_token(
    user: User,
    *,
    parent_expiry: int | float | None = None,
    scopes=frozenset(MCP_DELEGATED_SCOPES),
    now_fn=None,
) -> AccessToken:
    """Issue MCP access that cannot remain valid beyond its app-token parent."""
    configured_lifetime = settings.MCP_ACCESS_TOKEN_LIFETIME_SECONDS
    if configured_lifetime <= 0:
        raise RuntimeError("MCP access-token lifetime must be positive.")
    if (
        not isinstance(scopes, (set, frozenset, tuple, list))
        or any(not isinstance(scope, str) for scope in scopes)
    ):
        raise RuntimeError("MCP credential scopes are invalid.")

    token = AccessToken.for_user(user)
    now = (now_fn or timezone.now)()
    if timezone.is_naive(now):
        now = timezone.make_aware(now, datetime_timezone.utc)
    now = now.astimezone(datetime_timezone.utc)
    now_epoch = now.timestamp()
    lifetime = min(configured_lifetime, 300)
    delegated_expiry = math.floor((now + timedelta(seconds=lifetime)).timestamp())

    if parent_expiry is not None:
        if (
            isinstance(parent_expiry, bool)
            or not isinstance(parent_expiry, (int, float))
            or not math.isfinite(parent_expiry)
        ):
            raise AuthenticationFailed("Application credential expiry is invalid.")
        # JWT NumericDate values have second precision. Flooring a fractional
        # parent exp is conservative and can never extend the parent lifetime.
        validated_parent_expiry = math.floor(parent_expiry)
        if validated_parent_expiry <= now_epoch:
            raise AuthenticationFailed("Application credential has no usable lifetime remaining.")
        delegated_expiry = min(delegated_expiry, validated_parent_expiry)

    if delegated_expiry <= now_epoch:
        raise AuthenticationFailed("Application credential has no usable lifetime remaining.")

    token[CREDENTIAL_PURPOSE_CLAIM] = MCP_PURPOSE
    token[MCP_SCOPES_CLAIM] = sorted(set(scopes))
    token["exp"] = delegated_expiry
    return token


class MCPAccessTokenView(APIView):
    """Exchange an application access token for a short-lived MCP credential."""

    permission_classes = [IsAuthenticated, ApplicationPurposePermission]

    def post(self, request: Request) -> Response:
        serializer = EmptyCredentialRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        parent_expiry = request.auth.get("exp") if request.auth is not None else None
        token = _issue_mcp_access_token(
            request.user,
            parent_expiry=parent_expiry,
        )
        return Response({"access": str(token)}, status=status.HTTP_200_OK)
