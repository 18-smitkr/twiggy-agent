"""JWT credential-purpose validation and MCP endpoint restrictions."""

from __future__ import annotations

import re

from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import BasePermission
from rest_framework_simplejwt.authentication import JWTAuthentication


APPLICATION_PURPOSE = "application"
MCP_PURPOSE = "mcp"
CREDENTIAL_PURPOSE_CLAIM = "credential_purpose"
MCP_SCOPES_CLAIM = "credential_scopes"

MCP_SCOPE_PROFILE = "mcp:profile:read"
MCP_SCOPE_CATALOG = "mcp:catalog:read"
MCP_SCOPE_CART = "mcp:cart:write"
MCP_SCOPE_ORDER_READ = "mcp:orders:read"
MCP_SCOPE_ORDER_PREVIEW = "mcp:orders:preview"
MCP_SCOPE_ORDER_PLACE = "mcp:orders:place"
MCP_SCOPE_ORDER_CANCEL = "mcp:orders:cancel"
MCP_SCOPE_GRANT_EXECUTE = "mcp:grant:execute"

MCP_EXTERNAL_SCOPES = frozenset({
    MCP_SCOPE_PROFILE,
    MCP_SCOPE_CATALOG,
    MCP_SCOPE_CART,
    MCP_SCOPE_ORDER_READ,
    MCP_SCOPE_ORDER_PREVIEW,
    MCP_SCOPE_ORDER_PLACE,
    MCP_SCOPE_ORDER_CANCEL,
})
MCP_DELEGATED_SCOPES = frozenset({
    MCP_SCOPE_PROFILE,
    MCP_SCOPE_CATALOG,
    MCP_SCOPE_CART,
    MCP_SCOPE_ORDER_READ,
    MCP_SCOPE_ORDER_PREVIEW,
    MCP_SCOPE_GRANT_EXECUTE,
})
MCP_KNOWN_SCOPES = MCP_EXTERNAL_SCOPES | MCP_DELEGATED_SCOPES

_MCP_ALLOWED_EXACT = frozenset(
    {
        ("GET", "/api/profile/"),
        ("GET", "/api/restaurants/"),
        ("GET", "/api/cart/"),
        ("POST", "/api/cart/items/"),
    }
)
_MCP_ALLOWED_PATTERNS = (
    ("GET", re.compile(r"\A/api/restaurants/[^/]+/menu/\Z")),
    ("GET", re.compile(r"\A/api/orders/[0-9]+/track/\Z")),
    (
        "POST",
        re.compile(
            r"\A/api/mcp/conversations/[0-9]+/pending-actions/[0-9]+/execute/\Z"
        ),
    ),
    ("POST", re.compile(r"\A/api/mcp/order-preview/\Z")),
    ("POST", re.compile(r"\A/api/mcp/orders/place/\Z")),
    ("POST", re.compile(r"\A/api/mcp/orders/[0-9]+/cancel/\Z")),
)


class PurposeJWTAuthentication(JWTAuthentication):
    """Accept only signed access credentials with a known server-issued purpose."""

    def authenticate(self, request):
        result = super().authenticate(request)
        if result is None:
            return None
        user, token = result
        purpose = token.get(CREDENTIAL_PURPOSE_CLAIM)
        if purpose not in {APPLICATION_PURPOSE, MCP_PURPOSE}:
            raise AuthenticationFailed("Access credential purpose is invalid.")
        return user, token


class CredentialPurposePermission(BasePermission):
    """Restrict delegated MCP credentials to the documented tool API surface."""

    message = "This credential cannot access the requested operation."

    def has_permission(self, request, view) -> bool:
        token = request.auth
        if token is None:
            # Supports non-JWT authenticators configured by a deployment; the
            # default project authenticator always supplies its validated token.
            return True
        purpose = token.get(CREDENTIAL_PURPOSE_CLAIM)
        if purpose == APPLICATION_PURPOSE:
            return True
        if purpose != MCP_PURPOSE:
            return False

        return _mcp_request_allowed(request) and _mcp_scope_allowed(request, token)


def _required_mcp_scope(request) -> str | None:
    method = request.method.upper()
    path = request.path
    if method == "GET" and path == "/api/profile/":
        return MCP_SCOPE_PROFILE
    if method == "GET" and (
        path == "/api/restaurants/"
        or re.fullmatch(r"/api/restaurants/[^/]+/menu/", path)
    ):
        return MCP_SCOPE_CATALOG
    if method == "GET" and path == "/api/cart/":
        return MCP_SCOPE_CART
    if method == "POST" and path == "/api/cart/items/":
        return MCP_SCOPE_CART
    if method == "GET" and re.fullmatch(r"/api/orders/[0-9]+/track/", path):
        return MCP_SCOPE_ORDER_READ
    if method == "POST" and path == "/api/mcp/order-preview/":
        return MCP_SCOPE_ORDER_PREVIEW
    if method == "POST" and path == "/api/mcp/orders/place/":
        return MCP_SCOPE_ORDER_PLACE
    if method == "POST" and re.fullmatch(r"/api/mcp/orders/[0-9]+/cancel/", path):
        return MCP_SCOPE_ORDER_CANCEL
    if method == "POST" and re.fullmatch(
        r"/api/mcp/conversations/[0-9]+/pending-actions/[0-9]+/execute/", path
    ):
        return MCP_SCOPE_GRANT_EXECUTE
    return None


def _mcp_scope_allowed(request, token) -> bool:
    raw_scopes = token.get(MCP_SCOPES_CLAIM)
    if (
        not isinstance(raw_scopes, list)
        or any(not isinstance(scope, str) for scope in raw_scopes)
        or len(raw_scopes) != len(set(raw_scopes))
        or not set(raw_scopes).issubset(MCP_KNOWN_SCOPES)
    ):
        return False
    required = _required_mcp_scope(request)
    return required is not None and required in raw_scopes


def _mcp_request_allowed(request) -> bool:
    method = request.method.upper()
    path = request.path
    if (method, path) in _MCP_ALLOWED_EXACT:
        return True
    return any(
        allowed_method == method and pattern.fullmatch(path)
        for allowed_method, pattern in _MCP_ALLOWED_PATTERNS
    )


class ApplicationPurposePermission(BasePermission):
    """Require an application credential for sensitive credential issuance."""

    message = "An application credential is required."

    def has_permission(self, request, view) -> bool:
        token = request.auth
        return token is not None and token.get(CREDENTIAL_PURPOSE_CLAIM) == APPLICATION_PURPOSE


class MCPExecutionPermission(BasePermission):
    """Allow only validated MCP credentials on the exact execution route."""

    message = "A restricted MCP credential is required for this operation."

    def has_permission(self, request, view) -> bool:
        token = request.auth
        return (
            token is not None
            and token.get(CREDENTIAL_PURPOSE_CLAIM) == MCP_PURPOSE
            and _mcp_request_allowed(request)
            and _mcp_scope_allowed(request, token)
        )


class RejectMCPCredentialPermission(BasePermission):
    """Keep restricted credentials out of AllowAny authentication/token routes."""

    message = "Restricted MCP credentials cannot access this operation."

    def has_permission(self, request, view) -> bool:
        token = request.auth
        return token is None or token.get(CREDENTIAL_PURPOSE_CLAIM) != MCP_PURPOSE
