"""Authenticated, per-operation client for Twiggy's MCP Streamable HTTP API."""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager
from urllib.error import HTTPError, URLError
from dataclasses import dataclass
from typing import Any, AsyncIterator
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.conf import settings


TOOL_ACCESS = {
    "search_restaurants": "read_only",
    "get_menu": "read_only",
    "view_cart": "read_only",
    "track_order": "read_only",
    "add_to_cart": "state_changing",
    "place_order": "consequential",
    "cancel_order": "consequential",
    "preview_order": "consequential",
}
ALLOWED_TOOL_NAMES = frozenset(TOOL_ACCESS)


class MCPClientError(RuntimeError):
    """Safe base class for MCP connection, protocol, and invocation failures."""


class MCPConfigurationError(MCPClientError):
    pass


class MCPAuthenticationError(MCPClientError):
    pass


class MCPConnectionError(MCPClientError):
    pass


class MCPProtocolError(MCPClientError):
    pass


class MCPToolExecutionError(MCPClientError):
    pass


class MCPToolValidationError(MCPClientError):
    pass


class _RejectRedirectHandler(HTTPRedirectHandler):
    """Reject every redirect instead of forwarding bearer headers elsewhere."""

    @staticmethod
    def _reject(request, response, code, message, headers):
        raise HTTPError(
            request.full_url,
            code,
            "Credential-exchange redirects are not accepted.",
            headers,
            response,
        )

    http_error_301 = _reject
    http_error_302 = _reject
    http_error_303 = _reject
    http_error_307 = _reject
    http_error_308 = _reject


def _validated_django_api_origin(value: str) -> str:
    """Accept HTTPS origins, or HTTP for the three explicit loopback names."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Invalid Django API origin.")
    origin = value.strip()
    try:
        parsed = urlsplit(origin)
        hostname = parsed.hostname
        _port = parsed.port
    except ValueError as exc:
        raise ValueError("Invalid Django API origin.") from exc

    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not parsed.netloc
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or "?" in origin
        or "#" in origin
        or parsed.netloc.endswith(":")
        or any(character.isspace() for character in hostname)
    ):
        raise ValueError("Invalid Django API origin.")

    scheme = parsed.scheme.lower()
    if scheme == "http" and hostname.lower() not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("HTTP is allowed only for supported loopback origins.")
    return f"{scheme}://{parsed.netloc}"


@dataclass(frozen=True)
class MCPTool:
    name: str
    description: str
    input_schema: dict[str, Any]
    access: str


def _server_url() -> str:
    return (os.environ.get("MCP_SERVER_URL") or getattr(
        settings, "MCP_SERVER_URL", "http://127.0.0.1:8001/mcp"
    )).strip().rstrip("/") or "http://127.0.0.1:8001/mcp"


def _validate_token(user_token: str) -> None:
    if not isinstance(user_token, str) or not user_token.strip() or any(c.isspace() for c in user_token):
        raise MCPAuthenticationError("A valid bearer credential is required for MCP access.")


def _normalize_tool(tool: Any) -> MCPTool:
    name = getattr(tool, "name", None)
    if name not in ALLOWED_TOOL_NAMES:
        raise MCPProtocolError("MCP server returned a tool outside the allowed tool set.")
    schema = getattr(tool, "inputSchema", None) or getattr(tool, "input_schema", None)
    if not isinstance(schema, dict):
        raise MCPProtocolError("MCP server returned an invalid tool input schema.")
    return MCPTool(
        name=name,
        description=getattr(tool, "description", None) or "",
        input_schema=schema,
        access=TOOL_ACCESS[name],
    )


def _validate_arguments(tool: MCPTool, arguments: dict[str, Any]) -> None:
    if not isinstance(arguments, dict):
        raise MCPToolValidationError("Tool arguments must be a JSON object.")
    try:
        from jsonschema import Draft202012Validator

        errors = list(Draft202012Validator(tool.input_schema).iter_errors(arguments))
    except Exception as exc:
        raise MCPProtocolError("MCP server returned an unusable tool schema.") from exc
    if errors:
        raise MCPToolValidationError("Tool arguments do not match the discovered input schema.")


class MCPClient:
    """Reusable facade; each operation creates an isolated token-bound session."""

    def __init__(self, *, timeout_seconds: float = 15.0, server_url: str | None = None):
        if timeout_seconds <= 0:
            raise MCPConfigurationError("MCP timeout must be greater than zero.")
        self.server_url = (server_url or _server_url()).strip().rstrip("/")
        if not self.server_url:
            raise MCPConfigurationError("MCP server URL is not configured.")
        self.timeout_seconds = timeout_seconds

    async def get_delegated_token(self, *, application_token: str) -> str:
        """Exchange an application token for a short-lived MCP-only token."""
        _validate_token(application_token)
        try:
            issuer_url = _validated_django_api_origin(
                getattr(settings, "DJANGO_API_BASE_URL", "http://127.0.0.1:8000")
            )
        except ValueError:
            raise MCPConfigurationError(
                "The Django credential issuer origin is invalid or insecure."
            ) from None

        def exchange() -> str:
            request = Request(
                f"{issuer_url}/api/auth/mcp-token/",
                data=b"{}",
                headers={
                    "Authorization": f"Bearer {application_token}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                method="POST",
            )
            try:
                opener = build_opener(_RejectRedirectHandler())
                with opener.open(request, timeout=min(self.timeout_seconds, 10.0)) as response:
                    payload = json.loads(response.read())
            except HTTPError as exc:
                exc.close()
                raise MCPAuthenticationError(
                    "Could not obtain a restricted MCP credential."
                ) from None
            except (URLError, TimeoutError, ValueError, OSError):
                raise MCPAuthenticationError(
                    "Could not obtain a restricted MCP credential."
                ) from None
            token = payload.get("access") if isinstance(payload, dict) else None
            if not isinstance(token, str) or not token.strip() or any(c.isspace() for c in token):
                raise MCPAuthenticationError("Django returned an invalid MCP credential.")
            return token

        return await asyncio.to_thread(exchange)

    @asynccontextmanager
    async def _session(self, user_token: str) -> AsyncIterator[Any]:
        _validate_token(user_token)
        try:
            from mcp import ClientSession
            from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
            import httpx2
        except ImportError as exc:
            raise MCPConfigurationError("MCP SDK is unavailable. Install backend requirements.") from None

        timeout = httpx2.Timeout(self.timeout_seconds, connect=min(self.timeout_seconds, 3.0))
        http_client = create_mcp_http_client(
            headers={"Authorization": f"Bearer {user_token}"},
            timeout=timeout,
        )
        try:
            async with http_client:
                async with streamable_http_client(self.server_url, http_client=http_client) as streams:
                    read_stream, write_stream = streams
                    async with ClientSession(read_stream, write_stream) as session:
                        await asyncio.wait_for(session.initialize(), timeout=self.timeout_seconds)
                        yield session
        except MCPClientError:
            raise
        except Exception as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in (401, 403):
                raise MCPAuthenticationError("MCP authentication failed. Sign in again and retry.") from None
            if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
                raise MCPConnectionError("MCP server connection timed out.") from None
            if status is not None:
                raise MCPConnectionError(f"MCP server rejected the connection (HTTP {status}).") from None
            raise MCPConnectionError("Could not connect to the MCP server.") from None

    async def discover_tools(self, *, user_token: str) -> list[MCPTool]:
        try:
            async with self._session(user_token) as session:
                result = await asyncio.wait_for(session.list_tools(), timeout=self.timeout_seconds)
        except MCPClientError:
            raise
        except Exception as exc:
            raise MCPProtocolError("MCP tool discovery failed.") from None
        tools = [_normalize_tool(item) for item in result.tools]
        names = {tool.name for tool in tools}
        if names != ALLOWED_TOOL_NAMES:
            raise MCPProtocolError("MCP server tool set does not match Twiggy's expected tools.")
        return tools

    async def call_tool(
        self, *, tool_name: str, arguments: dict[str, Any], user_token: str
    ) -> Any:
        if tool_name not in ALLOWED_TOOL_NAMES:
            raise MCPToolValidationError("Tool is not allowed.")
        tools = await self.discover_tools(user_token=user_token)
        tool = next(item for item in tools if item.name == tool_name)
        _validate_arguments(tool, arguments)
        try:
            async with self._session(user_token) as session:
                result = await asyncio.wait_for(
                    session.call_tool(tool_name, arguments), timeout=self.timeout_seconds
                )
        except MCPClientError:
            raise
        except Exception as exc:
            raise MCPToolExecutionError("MCP tool invocation failed.") from None
        if getattr(result, "isError", False):
            raise MCPToolExecutionError("MCP tool returned an execution error.")
        structured = getattr(result, "structuredContent", None)
        if structured is not None:
            return structured
        return getattr(result, "content", result)


async def to_gemini_declarations(tools: list[MCPTool]) -> list[Any]:
    """Convert allowlisted MCP definitions to Gemini declarations without execution."""
    try:
        from google.genai import types
    except ImportError as exc:
        raise MCPConfigurationError("Gemini SDK is unavailable. Install backend requirements.") from None
    declarations = []
    for tool in tools:
        if tool.name not in ALLOWED_TOOL_NAMES:
            raise MCPProtocolError("Cannot declare an unknown MCP tool to Gemini.")
        schema = {
            key: value
            for key, value in tool.input_schema.items()
            if key in {"type", "properties", "required", "description", "enum", "items", "additionalProperties"}
        }
        declarations.append(types.FunctionDeclaration(
            name=tool.name,
            description=tool.description,
            parameters=schema,
        ))
    return declarations
