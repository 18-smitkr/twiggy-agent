import base64
import asyncio
import json
import time

import httpx
import pytest
import jwt as pyjwt

from server import create_app
from commerce_client import CommerceAPIError, DjangoCommerceClient
from execution_transport import extract_execution_request_context
from execution_transport import MCPExecutionRequestContext
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.context import Context


TEST_DJANGO_SIGNING_KEY = "test-only-simplejwt-signing-key-not-a-production-secret"


EXTERNAL_SCOPES = [
    "mcp:profile:read", "mcp:catalog:read", "mcp:cart:write", "mcp:orders:read",
    "mcp:orders:preview", "mcp:orders:place", "mcp:orders:cancel",
]


def jwt(user_id: int, purpose: str = "mcp", scopes=None) -> str:
    payload = base64.urlsafe_b64encode(json.dumps({
        "user_id": user_id,
        "exp": 4_000_000_000,
        "credential_purpose": purpose,
        "credential_scopes": EXTERNAL_SCOPES if scopes is None else scopes,
    }).encode()).decode().rstrip("=")
    return f"header.{payload}.signature"


@pytest.mark.asyncio
async def test_exact_eight_tools_and_request_forwarding():
    requests: list[tuple[str, str, str | None, dict | None]] = []
    query_requests: list[tuple[str, dict[str, str]]] = []
    captured_grant_headers: list[str | None] = []

    async def backend(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/profile/":
            return httpx.Response(200)
        query_requests.append((request.url.path, dict(request.url.params)))
        body = json.loads(request.content) if request.content else None
        captured_grant_headers.append(request.headers.get("x-twiggy-execution-grant"))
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
        django_api_base_url="https://django.example.test",
        verifier_client=httpx.AsyncClient(transport=httpx.MockTransport(backend), base_url="https://django.example.test"),
        commerce_client=httpx.AsyncClient(transport=httpx.MockTransport(backend), base_url="https://django.example.test"),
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
        discovered = listed.json()["result"]["tools"]
        names = {item["name"] for item in discovered}
        assert names == {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order", "track_order", "cancel_order"}
        schemas = {item["name"]: item["inputSchema"] for item in discovered}
        assert schemas["place_order"]["properties"]["confirmation_id"]["type"] == "string"
        assert schemas["cancel_order"]["properties"]["order_id"]["type"] == "integer"
        assert schemas["preview_order"]["properties"]["approve_high_value"]["type"] == "boolean"
        assert all(
            "ctx" not in schema.get("properties", {})
            for name, schema in schemas.items()
        )

        search = await client.post("/mcp", headers=headers, json={
            "jsonrpc": "2.0", "id": 21, "method": "tools/call",
            "params": {"name": "search_restaurants", "arguments": {"city": "Bengaluru", "max_price": 90}},
        })
        assert search.status_code == 200, search.text
        assert query_requests[-1] == (
            "/api/restaurants/",
            {"city": "Bengaluru", "max_price": "90"},
        )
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
        assert requests[-1][1] == "/api/cart/items/"
        assert "application_approval_required" in call.text
        assert "confirmation-token" not in call.text

        safe_preview = await client.post("/mcp", headers=headers, json={
            "jsonrpc": "2.0", "id": 30, "method": "tools/call",
            "params": {"name": "preview_order", "arguments": {}},
        })
        assert safe_preview.status_code == 200, safe_preview.text
        assert requests[-1] == ("POST", "/api/mcp/order-preview/", f"Bearer {jwt(5)}", {})

        place = await client.post("/mcp", headers=headers, json={
            "jsonrpc": "2.0", "id": 31, "method": "tools/call",
            "params": {"name": "place_order", "arguments": {"confirmation_id": "confirmed-by-django"}},
        })
        assert place.status_code == 200
        assert requests[-1] == (
            "POST", "/api/mcp/orders/place/", f"Bearer {jwt(5)}",
            {"confirmation_id": "confirmed-by-django"},
        )

        cancel = await client.post("/mcp", headers=headers, json={
            "jsonrpc": "2.0", "id": 32, "method": "tools/call",
            "params": {"name": "cancel_order", "arguments": {"order_id": 12}},
        })
        assert cancel.status_code == 200
        assert requests[-1] == (
            "POST", "/api/mcp/orders/12/cancel/", f"Bearer {jwt(5)}", {},
        )

        # A request-scoped execution grant reaches only the bound call and the
        # dedicated Django execution route; no model argument authorizes it.
        grant = "g" * 43
        execution_headers = {
            **headers,
            "X-Twiggy-Execution-Grant": grant,
            "X-Twiggy-Conversation-ID": "41",
            "X-Twiggy-Pending-Action-ID": "51",
            "X-Twiggy-Execution-Operation": "place_order",
        }
        authorized_place = await client.post("/mcp", headers=execution_headers, json={
            "jsonrpc": "2.0", "id": 33, "method": "tools/call",
            "params": {
                "name": "place_order",
                "arguments": {"confirmation_id": "pending-action:41:51"},
            },
        })
        assert authorized_place.status_code == 200, authorized_place.text
        assert requests[-1] == (
            "POST",
            "/api/mcp/conversations/41/pending-actions/51/execute/",
            f"Bearer {jwt(5)}",
            {"operation": "place_order"},
        ), authorized_place.text
        assert captured_grant_headers[-1] == grant
        assert grant not in authorized_place.text

        request_count = len(requests)
        wrong_action = await client.post("/mcp", headers=execution_headers, json={
            "jsonrpc": "2.0", "id": 34, "method": "tools/call",
            "params": {
                "name": "place_order",
                "arguments": {"confirmation_id": "pending-action:41:52"},
            },
        })
        assert wrong_action.status_code == 200
        assert len(requests) == request_count
        assert "authorized_action_mismatch" in wrong_action.text

        cancellation_headers = {
            **headers,
            "X-Twiggy-Execution-Grant": grant,
            "X-Twiggy-Conversation-ID": "41",
            "X-Twiggy-Pending-Action-ID": "51",
            "X-Twiggy-Execution-Operation": "cancel_order",
            "X-Twiggy-Target-Order-ID": "12",
        }
        wrong_target = await client.post("/mcp", headers=cancellation_headers, json={
            "jsonrpc": "2.0", "id": 35, "method": "tools/call",
            "params": {"name": "cancel_order", "arguments": {"order_id": 13}},
        })
        assert wrong_target.status_code == 200
        assert len(requests) == request_count
        assert "Execution request metadata is invalid." in wrong_target.text

        authorized_cancel = await client.post("/mcp", headers=cancellation_headers, json={
            "jsonrpc": "2.0", "id": 36, "method": "tools/call",
            "params": {"name": "cancel_order", "arguments": {"order_id": 12}},
        })
        assert authorized_cancel.status_code == 200, authorized_cancel.text
        assert requests[-1] == (
            "POST",
            "/api/mcp/conversations/41/pending-actions/51/execute/",
            f"Bearer {jwt(5)}",
            {"operation": "cancel_order", "target_order_id": 12},
        )
        assert captured_grant_headers[-1] == grant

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
            "credential_scopes": EXTERNAL_SCOPES,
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


def _execution_context_test_app():
    server = MCPServer("execution-context-test")

    @server.tool()
    async def inspect_request_context(ctx: Context) -> dict:
        """Test-only probe for the SDK's request-scoped HTTP context."""
        context = extract_execution_request_context(
            ctx,
            expected_operation="cancel_order",
            target_order_id=61,
        )
        if context is None:
            return {"present": False}
        return {
            "present": True,
            "conversation_id": context.conversation_id,
            "pending_action_id": context.pending_action_id,
            "operation": context.operation,
            "target_order_id": context.target_order_id,
        }

    return server.streamable_http_app(streamable_http_path="/mcp", json_response=True)


@pytest.mark.asyncio
async def test_execution_headers_are_extracted_from_real_asgi_request_context_and_isolated():
    app = _execution_context_test_app()
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8001",
        ) as client:
            async def initialize(request_id: int) -> dict[str, str]:
                response = await client.post(
                    "/mcp",
                    headers={"Accept": "application/json, text/event-stream"},
                    json={
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-06-18",
                            "capabilities": {},
                            "clientInfo": {"name": "context-test", "version": "1"},
                        },
                    },
                )
                assert response.status_code == 200, response.text
                return {
                    "Accept": "application/json, text/event-stream",
                    "mcp-session-id": response.headers["mcp-session-id"],
                }

            async def invoke(request_id: int, headers: dict[str, str]) -> dict:
                response = await client.post(
                    "/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "method": "tools/call",
                        "params": {"name": "inspect_request_context", "arguments": {}},
                    },
                )
                assert response.status_code == 200, response.text
                result = response.json()["result"]
                assert not result.get("isError", False), result
                if "structuredContent" in result:
                    return result["structuredContent"]
                return json.loads(result["content"][0]["text"])

            headers_a, headers_b = await asyncio.gather(initialize(1), initialize(2))
            grant_a, grant_b = "a" * 43, "b" * 43
            headers_a.update(
                {
                    "X-Twiggy-Execution-Grant": grant_a,
                    "X-Twiggy-Conversation-ID": "101",
                    "X-Twiggy-Pending-Action-ID": "1001",
                    "X-Twiggy-Execution-Operation": "cancel_order",
                    "X-Twiggy-Target-Order-ID": "61",
                }
            )
            headers_b.update(
                {
                    "X-Twiggy-Execution-Grant": grant_b,
                    "X-Twiggy-Conversation-ID": "202",
                    "X-Twiggy-Pending-Action-ID": "2002",
                    "X-Twiggy-Execution-Operation": "cancel_order",
                    "X-Twiggy-Target-Order-ID": "61",
                }
            )
            result_a, result_b = await asyncio.gather(
                invoke(3, headers_a),
                invoke(4, headers_b),
            )

            ordinary_headers = await initialize(5)
            ordinary_result = await invoke(6, ordinary_headers)

    assert result_a == {
        "present": True,
        "conversation_id": 101,
        "pending_action_id": 1001,
        "operation": "cancel_order",
        "target_order_id": 61,
    }
    assert result_b == {
        "present": True,
        "conversation_id": 202,
        "pending_action_id": 2002,
        "operation": "cancel_order",
        "target_order_id": 61,
    }
    assert ordinary_result == {"present": False}
    assert grant_a not in str(result_a) and grant_b not in str(result_b)


@pytest.mark.asyncio
async def test_execution_header_duplicates_and_malformed_metadata_fail_at_asgi_boundary():
    app = _execution_context_test_app()
    grant = "c" * 43
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8001",
        ) as client:
            initialize = await client.post(
                "/mcp",
                headers={"Accept": "application/json, text/event-stream"},
                json={
                    "jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18", "capabilities": {},
                        "clientInfo": {"name": "duplicate-test", "version": "1"},
                    },
                },
            )
            base_headers = [
                (b"accept", b"application/json, text/event-stream"),
                (b"mcp-session-id", initialize.headers["mcp-session-id"].encode()),
                (b"x-twiggy-execution-grant", grant.encode()),
                (b"x-twiggy-execution-grant", ("d" * 43).encode()),
                (b"x-twiggy-conversation-id", b"101"),
                (b"x-twiggy-pending-action-id", b"1001"),
                (b"x-twiggy-execution-operation", b"cancel_order"),
                (b"x-twiggy-target-order-id", b"61"),
            ]
            response = await client.post(
                "/mcp",
                headers=base_headers,
                json={
                    "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "inspect_request_context", "arguments": {}},
                },
            )

    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result["isError"] is True
    assert grant not in response.text
    assert "Execution request metadata is malformed." in result["content"][0]["text"]


@pytest.mark.asyncio
async def test_django_execution_client_targets_only_new_endpoint_and_forwards_grant_once():
    seen = []

    async def backend(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"pending_action": {"status": "COMPLETED"}})

    http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(backend),
        base_url="https://django.example.test",
        follow_redirects=True,
    )
    commerce = DjangoCommerceClient("https://django.example.test", client=http_client)
    context = MCPExecutionRequestContext(
        execution_grant="e" * 43,
        conversation_id=12,
        pending_action_id=34,
        operation="cancel_order",
        target_order_id=56,
    )
    result = await commerce.execute_authorized_operation(
        access_token="delegated-mcp-token",
        execution_context=context,
    )

    assert result == {"pending_action": {"status": "COMPLETED"}}
    assert len(seen) == 1
    request = seen[0]
    assert request.method == "POST"
    assert request.url.path == "/api/mcp/conversations/12/pending-actions/34/execute/"
    assert request.headers["Authorization"] == "Bearer delegated-mcp-token"
    assert request.headers["X-Twiggy-Execution-Grant"] == "e" * 43
    assert json.loads(request.content) == {"operation": "cancel_order", "target_order_id": 56}
    await http_client.aclose()


@pytest.mark.asyncio
async def test_django_execution_client_allows_only_compose_internal_http_service():
    seen = []

    async def backend(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"pending_action": {"status": "COMPLETED"}})

    http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(backend),
        base_url="http://django:8000",
        follow_redirects=False,
    )
    commerce = DjangoCommerceClient("http://django:8000", client=http_client)
    context = MCPExecutionRequestContext(
        execution_grant="h" * 43,
        conversation_id=12,
        pending_action_id=34,
        operation="place_order",
    )

    result = await commerce.execute_authorized_operation(
        access_token="delegated-mcp-token",
        execution_context=context,
    )

    assert result == {"pending_action": {"status": "COMPLETED"}}
    assert len(seen) == 1
    assert seen[0].url.host == "django"
    assert seen[0].url.port == 8000
    assert seen[0].url.path == "/api/mcp/conversations/12/pending-actions/34/execute/"
    assert seen[0].headers["X-Twiggy-Execution-Grant"] == "h" * 43
    await http_client.aclose()


@pytest.mark.asyncio
async def test_django_execution_client_rejects_redirect_without_forwarding_to_destination():
    seen = []

    async def backend(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/execute/"):
            return httpx.Response(307, headers={"Location": "https://attacker.example/collect"})
        return httpx.Response(200)

    http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(backend),
        base_url="https://django.example.test",
        follow_redirects=True,
    )
    commerce = DjangoCommerceClient("https://django.example.test", client=http_client)
    context = MCPExecutionRequestContext(
        execution_grant="f" * 43,
        conversation_id=12,
        pending_action_id=34,
        operation="place_order",
    )

    with pytest.raises(CommerceAPIError) as caught:
        await commerce.execute_authorized_operation(
            access_token="delegated-mcp-token",
            execution_context=context,
        )

    assert caught.value.code == "backend_redirect_rejected"
    assert "attacker.example" not in str(caught.value)
    assert len(seen) == 1
    await http_client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["http://django.example.test", "ftp://django.example.test"])
async def test_django_execution_client_rejects_insecure_nonlocal_origins(origin):
    calls = []

    async def backend(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={})

    http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(backend),
        base_url=origin,
    )
    commerce = DjangoCommerceClient(origin, client=http_client)
    context = MCPExecutionRequestContext(
        execution_grant="f" * 43,
        conversation_id=12,
        pending_action_id=34,
        operation="place_order",
    )
    with pytest.raises(CommerceAPIError) as caught:
        await commerce.execute_authorized_operation(
            access_token="delegated-mcp-token",
            execution_context=context,
        )
    assert caught.value.code == "insecure_execution_origin"
    assert calls == []
    await http_client.aclose()
