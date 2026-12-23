import base64
import json
import time

import httpx
import pytest
import jwt as pyjwt

from server import create_app
from commerce_client import CommerceAPIError, DjangoCommerceClient


TEST_DJANGO_SIGNING_KEY = "test-only-simplejwt-signing-key-not-a-production-secret"


def jwt(user_id: int, purpose: str = "mcp") -> str:
    payload = base64.urlsafe_b64encode(json.dumps({"user_id": user_id, "exp": 4_000_000_000, "credential_purpose": purpose}).encode()).decode().rstrip("=")
    return f"header.{payload}.signature"


@pytest.mark.asyncio
async def test_exact_eight_tools_and_request_forwarding():
    requests: list[tuple[str, str, str | None, dict | None]] = []
    query_requests: list[tuple[str, dict[str, str]]] = []

    async def backend(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/profile/":
            return httpx.Response(200)
        query_requests.append((request.url.path, dict(request.url.params)))
        body = json.loads(request.content) if request.content else None
        requests.append((request.method, request.url.path, request.headers.get("authorization"), body))
        if request.url.path.endswith("/menu/"):
            return httpx.Response(200, json=[{"id": 5, "external_id": "D0005", "restaurant": "R001"}])
        if request.url.path in {
            "/api/orders/preview/",
            "/api/orders/place/",
        } or request.url.path.endswith("/cancel/"):
            return httpx.Response(403, json={"detail": "This credential cannot access the requested operation."})
        return httpx.Response(200, json={"ok": True})

    app = create_app(
        django_api_base_url="http://django",
        verifier_client=httpx.AsyncClient(transport=httpx.MockTransport(backend), base_url="http://django"),
        commerce_client=httpx.AsyncClient(transport=httpx.MockTransport(backend), base_url="http://django"),
    )
    async with app.router.lifespan_context(app):
      async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8001") as client:
        auth = {"Authorization": f"Bearer {jwt(5)}", "Accept": "application/json, text/event-stream"}
        initialized = await client.post("/mcp", headers=auth, json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}},
        })
        assert initialized.status_code == 200, initialized.text
        headers = {**auth, "mcp-session-id": initialized.headers["mcp-session-id"]}
        listed = await client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        names = {item["name"] for item in listed.json()["result"]["tools"]}
        assert names == {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order", "track_order", "cancel_order"}

        search = await client.post("/mcp", headers=headers, json={
            "jsonrpc": "2.0", "id": 21, "method": "tools/call",
            "params": {"name": "search_restaurants", "arguments": {"city": "Bengaluru"}},
        })
        assert search.status_code == 200, search.text
        assert query_requests[-1] == ("/api/restaurants/", {"city": "Bengaluru"})
        assert not {"request", "ctx", "context"}.intersection(query_requests[-1][1])
        assert all("<function" not in value for value in query_requests[-1][1].values())

        menu_call = await client.post("/mcp", headers=headers, json={
            "jsonrpc": "2.0", "id": 22, "method": "tools/call",
            "params": {"name": "get_menu", "arguments": {"restaurant_id": "R001"}},
        })
        assert menu_call.status_code == 200, menu_call.text
        assert requests[-1][1] == "/api/restaurants/R001/menu/"
        assert "R001" in menu_call.text and "D0005" in menu_call.text

        numeric_menu_call = await client.post("/mcp", headers=headers, json={
            "jsonrpc": "2.0", "id": 24, "method": "tools/call",
            "params": {"name": "get_menu", "arguments": {"restaurant_id": 1}},
        })
        assert numeric_menu_call.status_code == 200, numeric_menu_call.text
        assert requests[-1][1] == "/api/restaurants/1/menu/"

        add_call = await client.post("/mcp", headers=headers, json={
            "jsonrpc": "2.0", "id": 23, "method": "tools/call",
            "params": {"name": "add_to_cart", "arguments": {"dish_id": "D0001", "quantity": 1}},
        })
        assert add_call.status_code == 200, add_call.text
        assert requests[-1][1:] == ("/api/cart/items/", f"Bearer {jwt(5)}", {"dish_id": "D0001", "quantity": 1})

        call = await client.post("/mcp", headers=headers, json={
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "preview_order", "arguments": {"approve_high_value": True, "preview_fingerprint": "fingerprint-1"}},
        })
        assert call.status_code == 200, call.text
        assert requests[-1] == ("POST", "/api/orders/preview/", f"Bearer {jwt(5)}", {"approve_high_value": True, "preview_fingerprint": "fingerprint-1"})
        assert "backend_rejected_request" in call.text
        assert "confirmation-token" not in call.text

        place = await client.post("/mcp", headers=headers, json={
            "jsonrpc": "2.0", "id": 31, "method": "tools/call",
            "params": {"name": "place_order", "arguments": {"confirmation_id": "confirmed-by-django"}},
        })
        assert place.status_code == 200
        assert requests[-1] == ("POST", "/api/orders/place/", f"Bearer {jwt(5)}", {"confirmation_id": "confirmed-by-django"})
        assert "backend_rejected_request" in place.text

        cancel = await client.post("/mcp", headers=headers, json={
            "jsonrpc": "2.0", "id": 32, "method": "tools/call",
            "params": {"name": "cancel_order", "arguments": {"order_id": 12}},
        })
        assert cancel.status_code == 200
        assert requests[-1] == ("POST", "/api/orders/12/cancel/", f"Bearer {jwt(5)}", None)
        assert "backend_rejected_request" in cancel.text

        # Same MCP service, second authenticated request, separate user's token forwarded unchanged.
        init2 = await client.post("/mcp", headers={"Authorization": f"Bearer {jwt(6)}", "Accept": "application/json, text/event-stream"}, json={
            "jsonrpc": "2.0", "id": 4, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}},
        })
        assert init2.status_code == 200, init2.text
        h2 = {"Authorization": f"Bearer {jwt(6)}", "Accept": "application/json, text/event-stream", "mcp-session-id": init2.headers["mcp-session-id"]}
        await client.post("/mcp", headers=h2, json={"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "view_cart", "arguments": {}}})
        assert requests[-1][2] == f"Bearer {jwt(6)}"


@pytest.mark.asyncio
async def test_http_endpoint_rejects_missing_and_invalid_bearer():
    async def backend(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    app = create_app(
        django_api_base_url="http://django",
        verifier_client=httpx.AsyncClient(transport=httpx.MockTransport(backend), base_url="http://django"),
        commerce_client=httpx.AsyncClient(transport=httpx.MockTransport(backend), base_url="http://django"),
    )
    async with app.router.lifespan_context(app):
      async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8001") as client:
        payload = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}}
        missing = await client.post("/mcp", json=payload)
        invalid = await client.post("/mcp", headers={"Authorization": "Bearer invalid", "Accept": "application/json, text/event-stream"}, json=payload)
        assert missing.status_code == 401
        assert invalid.status_code == 401


@pytest.mark.asyncio
async def test_mcp_server_rejects_valid_application_credential():
    async def backend(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"username": "user"})

    app = create_app(
        django_api_base_url="http://django",
        verifier_client=httpx.AsyncClient(transport=httpx.MockTransport(backend), base_url="http://django"),
        commerce_client=httpx.AsyncClient(transport=httpx.MockTransport(backend), base_url="http://django"),
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://mcp") as client:
            response = await client.post(
                "/mcp",
                headers={"Authorization": f"Bearer {jwt(10, purpose='application')}", "Accept": "application/json, text/event-stream"},
                json={
                    "jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}},
                },
            )
            assert response.status_code == 401


@pytest.mark.asyncio
async def test_backend_http_errors_become_safe_structured_errors():
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(400, json={"quantity": ["Must be positive."]})),
        base_url="http://django",
    )
    commerce = DjangoCommerceClient("http://django", client=client)
    with pytest.raises(CommerceAPIError) as error:
        await commerce.request("POST", "/api/cart/items/", access_token="opaque-token", json_body={"quantity": 0})
    assert error.value.as_dict() == {
        "code": "backend_rejected_request",
        "message": "quantity: Must be positive.",
        "status_code": 400,
    }
    await client.aclose()


@pytest.mark.asyncio
async def test_valid_django_simplejwt_is_received_validated_and_forwarded():
    token = pyjwt.encode(
        {
            "user_id": 42,
            "token_type": "access",
            "credential_purpose": "mcp",
            "exp": int(time.time()) + 3600,
        },
        TEST_DJANGO_SIGNING_KEY,
        algorithm="HS256",
    )
    profile_auth_headers: list[bool] = []
    validated_users: list[int] = []
    commerce_auth_headers: list[str | None] = []

    async def backend(request: httpx.Request) -> httpx.Response:
        authorization = request.headers.get("authorization")
        if request.url.path == "/api/profile/":
            profile_auth_headers.append(bool(authorization and authorization.startswith("Bearer ")))
            if not authorization or not authorization.startswith("Bearer "):
                return httpx.Response(401)
            try:
                claims = pyjwt.decode(
                    authorization.removeprefix("Bearer "),
                    TEST_DJANGO_SIGNING_KEY,
                    algorithms=["HS256"],
                )
            except pyjwt.InvalidTokenError:
                return httpx.Response(401)
            if (
                claims.get("token_type") != "access"
                or claims.get("credential_purpose") != "mcp"
                or not claims.get("user_id")
            ):
                return httpx.Response(401)
            validated_users.append(int(claims["user_id"]))
            return httpx.Response(200, json={"username": "existing-user"})

        commerce_auth_headers.append(authorization)
        return httpx.Response(200, json={"user_id": 42, "order_ids": [1]})

    app = create_app(
        django_api_base_url="http://django",
        verifier_client=httpx.AsyncClient(
            transport=httpx.MockTransport(backend), base_url="http://django"
        ),
        commerce_client=httpx.AsyncClient(
            transport=httpx.MockTransport(backend), base_url="http://django"
        ),
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8001"
        ) as client:
            metadata = await client.get("/.well-known/oauth-protected-resource/mcp")
            auth = {
                "Authorization": f"Bearer {token}",
                "Accept": "application/json, text/event-stream",
            }
            initialized = await client.post(
                "/mcp",
                headers=auth,
                json={
                    "jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18", "capabilities": {},
                        "clientInfo": {"name": "simplejwt-regression", "version": "1"},
                    },
                },
            )
            assert initialized.status_code == 200, initialized.text
            headers = {**auth, "mcp-session-id": initialized.headers["mcp-session-id"]}
            called = await client.post(
                "/mcp", headers=headers,
                json={
                    "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "view_cart", "arguments": {}},
                },
            )

    assert metadata.status_code == 404
    assert called.status_code == 200, called.text
    assert profile_auth_headers == [True, True]
    assert validated_users == [42, 42]
    assert commerce_auth_headers == [f"Bearer {token}"]
