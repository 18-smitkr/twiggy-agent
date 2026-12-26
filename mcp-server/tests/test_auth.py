import base64
import json

import httpx
import pytest

from auth import DjangoTokenVerifier


EXTERNAL_SCOPES = [
    "mcp:profile:read", "mcp:catalog:read", "mcp:cart:write", "mcp:orders:read",
    "mcp:orders:preview", "mcp:orders:place", "mcp:orders:cancel",
]


def token(user_id: int, purpose: str = "mcp", scopes=None) -> str:
    payload = base64.urlsafe_b64encode(json.dumps({
        "user_id": user_id,
        "exp": 4_000_000_000,
        "credential_purpose": purpose,
        "credential_scopes": EXTERNAL_SCOPES if scopes is None else scopes,
    }).encode()).decode().rstrip("=")
    return f"header.{payload}.signature"


@pytest.mark.asyncio
async def test_verifier_delegates_validation_to_django_and_sets_subject():
    seen = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("authorization"))
        return httpx.Response(200, json={"username": "user"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://django")
    verifier = DjangoTokenVerifier("http://django", client=client)
    verified = await verifier.verify_token(token(41))
    assert verified is not None
    assert verified.subject == "41"
    assert verified.token == token(41)
    assert verified.scopes == sorted(EXTERNAL_SCOPES)
    assert seen == [f"Bearer {token(41)}"]
    await client.aclose()


@pytest.mark.asyncio
async def test_verifier_rejects_backend_rejection_and_malformed_claims():
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(401)), base_url="http://django")
    verifier = DjangoTokenVerifier("http://django", client=client)
    assert await verifier.verify_token("not-a-jwt") is None
    assert await verifier.verify_token("a.eyJ1c2VyX2lkIjozfQ.c") is None
    await client.aclose()


@pytest.mark.asyncio
async def test_verifier_rejects_application_purpose_even_after_django_validation():
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200)),
        base_url="http://django",
    )
    verifier = DjangoTokenVerifier("http://django", client=client)
    assert await verifier.verify_token(token(41, purpose="application")) is None
    assert await verifier.verify_token(token(41, purpose="unknown")) is None
    assert await verifier.verify_token(token(41, scopes=["mcp:admin"])) is None
    assert await verifier.verify_token(token(41, scopes=["mcp:orders:place", "mcp:orders:place"])) is None
    await client.aclose()
