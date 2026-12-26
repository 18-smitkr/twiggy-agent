import base64
import json
import time

import httpx
import pytest

from server import create_app


@pytest.mark.asyncio
async def test_public_health_routes_return_only_generic_status() -> None:
    state = {"status": 200}

    async def backend(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(state["status"], json={"status": "private backend detail"})

    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(backend), base_url="http://django"
    )
    app = create_app(
        django_api_base_url="http://django",
        verifier_client=backend_client,
        commerce_client=backend_client,
        health_client=backend_client,
    )
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://mcp"
    )
    try:
        live = await client.get("/health/live/")
        ready = await client.get("/health/ready/")
        assert live.status_code == 200
        assert live.json() == {"status": "ok"}
        assert ready.status_code == 200
        assert ready.json() == {"status": "ready"}

        state["status"] = 503
        unavailable = await client.get("/health/ready/")
        assert unavailable.status_code == 503
        assert unavailable.json() == {"status": "not_ready"}
        assert b"private backend detail" not in unavailable.content
    finally:
        await client.aclose()
        await backend_client.aclose()


@pytest.mark.asyncio
async def test_mcp_transport_allows_only_configured_public_host_and_origin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MCP_PUBLIC_URL", "https://mcp.example.test:8443/mcp")
    backend_client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json={"status": "ok"})),
        base_url="http://django",
    )
    app = create_app(
        django_api_base_url="http://django",
        verifier_client=backend_client,
        commerce_client=backend_client,
        health_client=backend_client,
    )
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://mcp.example.test:8443"
    )
    claims = {
        "credential_purpose": "mcp",
        "credential_scopes": ["mcp:profile:read"],
        "user_id": 1,
        "exp": int(time.time()) + 60,
    }
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    token = f"e30.{payload}.synthetic-signature"
    try:
        async with app.router.lifespan_context(app):
            allowed = await client.get(
                "/mcp",
                headers={"Host": "mcp.example.test:8443", "Authorization": f"Bearer {token}"},
            )
            internal = await client.get(
                "/mcp",
                headers={"Host": "mcp:8001", "Authorization": f"Bearer {token}"},
            )
            rejected_host = await client.post(
                "/mcp",
                headers={
                    "Host": "unexpected.example.test",
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            )
            rejected_origin = await client.post(
                "/mcp",
                headers={
                    "Host": "mcp.example.test:8443",
                    "Authorization": f"Bearer {token}",
                    "Origin": "https://unexpected.example.test",
                    "Content-Type": "application/json",
                },
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            )
            assert allowed.status_code != 421
            assert internal.status_code != 421
            assert rejected_host.status_code == 421
            assert rejected_origin.status_code == 403
    finally:
        await client.aclose()
        await backend_client.aclose()
