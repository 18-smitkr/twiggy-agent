import base64
import json
from typing import Any

import httpx
from mcp.server.auth.provider import AccessToken, TokenVerifier

MCP_CREDENTIAL_PURPOSE = "mcp"
MCP_KNOWN_SCOPES = frozenset({
    "mcp:profile:read",
    "mcp:catalog:read",
    "mcp:cart:write",
    "mcp:orders:read",
    "mcp:orders:preview",
    "mcp:orders:place",
    "mcp:orders:cancel",
    "mcp:grant:execute",
})


def _decode_validated_claims(token: str) -> dict[str, Any] | None:
    """Read claims only after Django has accepted the token; never verify JWTs here."""
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        payload = parts[1]
        payload += "=" * (-len(payload) % 4)
        decoded = base64.urlsafe_b64decode(payload.encode("ascii"))
        claims = json.loads(decoded)
    except (ValueError, UnicodeError, json.JSONDecodeError):
        return None
    return claims if isinstance(claims, dict) else None


class DjangoTokenVerifier(TokenVerifier):
    """Delegate access-token validity and active-user checks to Django's profile API."""

    def __init__(
        self,
        django_api_base_url: str,
        *,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 10,
    ) -> None:
        self._client = client or httpx.AsyncClient(
            base_url=django_api_base_url.rstrip("/"),
            timeout=httpx.Timeout(timeout_seconds, connect=min(timeout_seconds, 3)),
            follow_redirects=False,
        )
        self._owns_client = client is None

    async def verify_token(self, token: str) -> AccessToken | None:
        if not token or any(character.isspace() for character in token):
            return None
        try:
            response = await self._client.get(
                "/api/profile/",
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx.HTTPError:
            return None
        if response.status_code != 200:
            return None

        claims = _decode_validated_claims(token)
        if claims is None or claims.get("credential_purpose") != MCP_CREDENTIAL_PURPOSE:
            return None
        credential_scopes = claims.get("credential_scopes")
        if (
            not isinstance(credential_scopes, list)
            or any(not isinstance(scope, str) for scope in credential_scopes)
            or len(credential_scopes) != len(set(credential_scopes))
            or not set(credential_scopes).issubset(MCP_KNOWN_SCOPES)
        ):
            return None
        raw_user_id = claims.get("user_id")
        try:
            user_id = int(raw_user_id)
        except (TypeError, ValueError):
            return None
        if user_id <= 0:
            return None

        expires_at_claim = claims.get("exp")
        expires_at = int(expires_at_claim) if isinstance(expires_at_claim, (int, float)) else None
        return AccessToken(
            token=token,
            client_id=f"django-user-{user_id}",
            scopes=sorted(credential_scopes),
            subject=str(user_id),
            expires_at=expires_at,
            claims={"user_id": user_id},
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
