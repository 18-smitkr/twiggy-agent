"""Twiggy's standalone, authenticated MCP HTTP server."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
import httpx
from starlette.responses import JSONResponse
from starlette.routing import Route

from auth import DjangoTokenVerifier
from commerce_client import DjangoCommerceClient
from tools import register_tools

load_dotenv(Path(__file__).resolve().parent / ".env")


def create_app(
    *,
    django_api_base_url: str | None = None,
    verifier_client: httpx.AsyncClient | None = None,
    commerce_client: httpx.AsyncClient | None = None,
    health_client: httpx.AsyncClient | None = None,
) -> object:
    api_base_url = (django_api_base_url or os.getenv("DJANGO_API_BASE_URL", "http://127.0.0.1:8000")).rstrip("/")
    public_url = os.getenv("MCP_PUBLIC_URL", "http://127.0.0.1:8001/mcp")
    public_endpoint = urlsplit(public_url)
    if public_endpoint.scheme not in {"http", "https"} or not public_endpoint.netloc:
        raise ValueError("MCP_PUBLIC_URL must be an absolute HTTP(S) URL.")
    public_origin = f"{public_endpoint.scheme}://{public_endpoint.netloc}"
    internal_host = os.getenv("MCP_INTERNAL_HOST", "mcp:8001").strip()
    if not internal_host or "/" in internal_host or "@" in internal_host:
        raise ValueError("MCP_INTERNAL_HOST must be a host and optional port only.")
    timeout_seconds = float(os.getenv("MCP_HTTP_TIMEOUT_SECONDS", "10"))

    commerce = DjangoCommerceClient(api_base_url, timeout_seconds=timeout_seconds, client=commerce_client)
    verifier = DjangoTokenVerifier(api_base_url, timeout_seconds=timeout_seconds, client=verifier_client)
    readiness_client = health_client or httpx.AsyncClient(
        base_url=api_base_url,
        timeout=httpx.Timeout(timeout_seconds, connect=min(timeout_seconds, 3)),
        follow_redirects=False,
    )

    @asynccontextmanager
    async def lifespan(_server):
        try:
            yield
        finally:
            await commerce.aclose()
            await verifier.aclose()
            if health_client is None:
                await readiness_client.aclose()

    server = MCPServer(
        "twiggy-commerce",
        token_verifier=verifier,
        lifespan=lifespan,
        auth=AuthSettings(
            # Manual Django bearer-token mode has no OAuth authorization server.
            # The SDK requires an issuer value, but resource_server_url=None keeps
            # it from advertising one or triggering OAuth discovery in Inspector.
            issuer_url=public_url,
            resource_server_url=None,
            validate_token_resource=False,
        ),
    )
    register_tools(server, commerce)
    app = server.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[public_endpoint.netloc, internal_host],
            allowed_origins=[public_origin],
        ),
    )

    async def live(_request):
        return JSONResponse({"status": "ok"})

    async def ready(_request):
        try:
            response = await readiness_client.get("/health/ready/")
        except httpx.HTTPError:
            return JSONResponse({"status": "not_ready"}, status_code=503)
        if response.status_code != 200:
            return JSONResponse({"status": "not_ready"}, status_code=503)
        return JSONResponse({"status": "ready"})

    app.routes.extend([
        Route("/health/live/", live, methods=["GET"]),
        Route("/health/ready/", ready, methods=["GET"]),
    ])
    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("server:app", host="127.0.0.1", port=8001, reload=False)
