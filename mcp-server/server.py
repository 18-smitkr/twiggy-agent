"""Twiggy's standalone, authenticated MCP HTTP server."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
import httpx

from auth import DjangoTokenVerifier
from commerce_client import DjangoCommerceClient
from tools import register_tools

load_dotenv(Path(__file__).resolve().parent / ".env")


def create_app(
    *,
    django_api_base_url: str | None = None,
    verifier_client: httpx.AsyncClient | None = None,
    commerce_client: httpx.AsyncClient | None = None,
) -> object:
    api_base_url = (django_api_base_url or os.getenv("DJANGO_API_BASE_URL", "http://127.0.0.1:8000")).rstrip("/")
    public_url = os.getenv("MCP_PUBLIC_URL", "http://127.0.0.1:8001/mcp")
    timeout_seconds = float(os.getenv("MCP_HTTP_TIMEOUT_SECONDS", "10"))

    commerce = DjangoCommerceClient(api_base_url, timeout_seconds=timeout_seconds, client=commerce_client)
    verifier = DjangoTokenVerifier(api_base_url, timeout_seconds=timeout_seconds, client=verifier_client)

    @asynccontextmanager
    async def lifespan(_server):
        try:
            yield
        finally:
            await commerce.aclose()
            await verifier.aclose()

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
    app = server.streamable_http_app(streamable_http_path="/mcp", json_response=True)
    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("server:app", host="127.0.0.1", port=8001, reload=False)
