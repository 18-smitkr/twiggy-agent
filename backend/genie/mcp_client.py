"""Authenticated, per-operation client for Twiggy's MCP Streamable HTTP API."""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from urllib.error import HTTPError, URLError
from dataclasses import dataclass
from typing import Any, AsyncIterator
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.conf import settings

try:
    import httpx2 as _httpx2
except ImportError:  # pragma: no cover - reported when an MCP connection is requested
    _HTTPX2AuthBase = object
else:
    _HTTPX2AuthBase = _httpx2.Auth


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

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        diagnostic_category: str | None = None,
        tool_error_code: str | None = None,
        grant_header_propagated: bool | None = None,
        callback_available: bool | None = None,
        execution_endpoint_reached: bool | None = None,
    ):
        super().__init__(message)
        self.status_code = (
            status_code
            if isinstance(status_code, int) and not isinstance(status_code, bool)
            and 100 <= status_code <= 599
            else None
        )
        self.diagnostic_category = diagnostic_category
        self.tool_error_code = tool_error_code
        self.grant_header_propagated = grant_header_propagated
        self.callback_available = callback_available
        self.execution_endpoint_reached = execution_endpoint_reached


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


@dataclass(frozen=True)
class TrustedExecutionTransportContext:
    """Single-call transport authority kept outside MCP arguments and reprs."""

    execution_grant: str = field(repr=False)
    delegated_mcp_credential: str = field(repr=False)
    conversation_id: int
    pending_action_id: int
    operation: str
    target_order_id: int | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.execution_grant, str)
            or re.fullmatch(r"[A-Za-z0-9_-]{43}", self.execution_grant) is None
            or not isinstance(self.delegated_mcp_credential, str)
            or not self.delegated_mcp_credential.strip()
            or any(character.isspace() for character in self.delegated_mcp_credential)
            or isinstance(self.conversation_id, bool)
            or not isinstance(self.conversation_id, int)
            or self.conversation_id <= 0
            or isinstance(self.pending_action_id, bool)
            or not isinstance(self.pending_action_id, int)
            or self.pending_action_id <= 0
            or not isinstance(self.operation, str)
            or self.operation not in {"place_order", "cancel_order"}
            or (
                self.operation == "place_order"
                and self.target_order_id is not None
            )
            or (
                self.operation == "cancel_order"
                and (
                    isinstance(self.target_order_id, bool)
                    or not isinstance(self.target_order_id, int)
                    or self.target_order_id <= 0
                )
            )
        ):
            raise MCPToolValidationError("Execution transport context is invalid.")

    def request_headers(self) -> dict[str, str]:
        """Return headers for one MCP tools/call POST only."""
        headers = {
            "X-Twiggy-Execution-Grant": self.execution_grant,
            "X-Twiggy-Conversation-ID": str(self.conversation_id),
            "X-Twiggy-Pending-Action-ID": str(self.pending_action_id),
            "X-Twiggy-Execution-Operation": self.operation,
        }
        if self.target_order_id is not None:
            headers["X-Twiggy-Target-Order-ID"] = str(self.target_order_id)
        return headers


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


async def _reject_sensitive_redirect(response: Any) -> None:
    """Reject every response redirect on a one-call grant-bearing MCP session."""
    if 300 <= response.status_code < 400:
        raise MCPConnectionError("Redirects are not accepted for authorized MCP execution.")


class _ExecutionGrantAuth(_HTTPX2AuthBase):
    """Apply one grant only to the matching MCP tools/call HTTP request."""

    requires_request_body = True

    def __init__(
        self,
        endpoint_url: str,
        context: TrustedExecutionTransportContext,
        propagation_state: dict[str, bool] | None = None,
    ):
        self._endpoint = urlsplit(endpoint_url)
        self._context = context
        self._propagation_state = propagation_state

    async def async_auth_flow(self, request: Any):
        if (
            request.method.upper() == "POST"
            and request.url.scheme == self._endpoint.scheme
            and request.url.host == self._endpoint.hostname
            and request.url.port == self._endpoint.port
            and request.url.path == (self._endpoint.path or "/")
        ):
            try:
                payload = json.loads(request.content)
                params = payload.get("params") if isinstance(payload, dict) else None
                matches = (
                    payload.get("method") == "tools/call"
                    and isinstance(params, dict)
                    and params.get("name") == self._context.operation
                )
            except (TypeError, UnicodeError, ValueError):
                matches = False
            if matches:
                for name, value in self._context.request_headers().items():
                    request.headers[name] = value
                if self._propagation_state is not None:
                    self._propagation_state["grant_header_propagated"] = True
        yield request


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


def _validated_mcp_server_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        _port = parsed.port
    except (TypeError, ValueError) as exc:
        raise MCPConfigurationError("MCP server origin is invalid or insecure.") from None
    loopback_http = hostname and hostname.lower() in {"localhost", "127.0.0.1", "::1"}
    compose_service_http = (
        settings.DJANGO_ENV == "production"
        and hostname is not None
        and hostname.lower() == "mcp"
        and _port == 8001
        and parsed.path == "/mcp"
    )
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not parsed.netloc
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.netloc.endswith(":")
        or (
            parsed.scheme.lower() == "http"
            and not loopback_http
            and not compose_service_http
        )
    ):
        raise MCPConfigurationError("MCP server origin is invalid or insecure.")
    return value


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
        configured_url = (server_url or _server_url()).strip().rstrip("/")
        self.server_url = _validated_mcp_server_url(configured_url)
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
                    "Could not obtain a restricted MCP credential.",
                    status_code=exc.code,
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
    async def _session(
        self,
        user_token: str,
        *,
        execution_context: TrustedExecutionTransportContext | None = None,
        propagation_state: dict[str, bool] | None = None,
    ) -> AsyncIterator[Any]:
        _validate_token(user_token)
        try:
            from mcp import ClientSession
            from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
            import httpx2
        except ImportError as exc:
            raise MCPConfigurationError("MCP SDK is unavailable. Install backend requirements.") from None

        timeout = httpx2.Timeout(self.timeout_seconds, connect=min(self.timeout_seconds, 3.0))
        headers = {"Authorization": f"Bearer {user_token}"}
        if execution_context is not None:
            # This client is private to one authorized invocation. The SDK's
            # supported per-message metadata adds the grant only to tools/call;
            # this response hook also rejects redirects before SDK same-origin
            # redirect handling can resend that sensitive header.
            http_client = httpx2.AsyncClient(
                headers=headers,
                timeout=timeout,
                auth=_ExecutionGrantAuth(
                    self.server_url,
                    execution_context,
                    propagation_state,
                ),
                event_hooks={"response": [_reject_sensitive_redirect]},
            )
        else:
            http_client = create_mcp_http_client(
                headers=headers,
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
                raise MCPAuthenticationError(
                    "MCP authentication failed. Sign in again and retry.",
                    status_code=status,
                ) from None
            if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
                raise MCPConnectionError("MCP server connection timed out.") from None
            if status is not None:
                raise MCPConnectionError(
                    f"MCP server rejected the connection (HTTP {status}).",
                    status_code=status,
                ) from None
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
        self,
        *,
        tool_name: str,
        arguments: dict[str, Any],
        user_token: str,
        execution_context: TrustedExecutionTransportContext | None = None,
    ) -> Any:
        if tool_name not in ALLOWED_TOOL_NAMES:
            raise MCPToolValidationError("Tool is not allowed.")
        _validate_token(user_token)
        if execution_context is not None:
            if not isinstance(execution_context, TrustedExecutionTransportContext):
                raise MCPToolValidationError("Execution transport context is invalid.")
            if not isinstance(arguments, dict):
                raise MCPToolValidationError("Tool arguments are invalid.")
            if execution_context.operation != tool_name:
                raise MCPToolValidationError("Execution transport operation does not match tool.")
            if tool_name == "cancel_order" and arguments.get("order_id") != execution_context.target_order_id:
                raise MCPToolValidationError("Execution transport target does not match tool.")
            if not hmac.compare_digest(user_token, execution_context.delegated_mcp_credential):
                raise MCPAuthenticationError("Execution transport credential does not match MCP access.")
        propagation_state = (
            {"grant_header_propagated": False}
            if execution_context is not None
            else None
        )
        try:
            tools = await self.discover_tools(user_token=user_token)
        except MCPClientError as exc:
            exc.diagnostic_category = "tool_discovery_failed"
            exc.grant_header_propagated = False if execution_context is not None else None
            exc.execution_endpoint_reached = False if execution_context is not None else None
            raise
        tool = next(item for item in tools if item.name == tool_name)
        try:
            _validate_arguments(tool, arguments)
        except MCPClientError as exc:
            exc.diagnostic_category = "tool_contract_failed"
            exc.grant_header_propagated = False if execution_context is not None else None
            exc.execution_endpoint_reached = False if execution_context is not None else None
            raise
        try:
            if execution_context is None:
                session_context = self._session(user_token)
            else:
                session_context = self._session(
                    user_token,
                    execution_context=execution_context,
                    propagation_state=propagation_state,
                )
            async with session_context as session:
                result = await asyncio.wait_for(
                    session.call_tool(tool_name, arguments), timeout=self.timeout_seconds
                )
        except MCPClientError as exc:
            if execution_context is not None:
                exc.diagnostic_category = "mcp_tool_call_failed"
                exc.grant_header_propagated = bool(
                    propagation_state and propagation_state.get("grant_header_propagated")
                )
                exc.execution_endpoint_reached = None
            raise
        except Exception as exc:
            raise MCPToolExecutionError(
                "MCP tool invocation failed.",
                diagnostic_category=(
                    "mcp_tool_call_failed" if execution_context is not None else None
                ),
                grant_header_propagated=bool(
                    propagation_state and propagation_state.get("grant_header_propagated")
                ) if execution_context is not None else None,
                execution_endpoint_reached=None,
            ) from None
        if getattr(result, "isError", False):
            raise MCPToolExecutionError(
                "MCP tool returned an execution error.",
                diagnostic_category=(
                    "mcp_tool_result_error" if execution_context is not None else None
                ),
                grant_header_propagated=bool(
                    propagation_state and propagation_state.get("grant_header_propagated")
                ) if execution_context is not None else None,
                execution_endpoint_reached=None,
            )
        structured = getattr(result, "structuredContent", None)
        if structured is not None:
            if execution_context is not None and isinstance(structured, dict):
                error = structured.get("error")
                if structured.get("ok") is False and isinstance(error, dict):
                    error_code = error.get("code")
                    if not isinstance(error_code, str) or re.fullmatch(
                        r"[a-z][a-z0-9_]{0,63}", error_code
                    ) is None:
                        error_code = None
                    raw_status = error.get("status_code")
                    error_status = (
                        raw_status
                        if isinstance(raw_status, int)
                        and not isinstance(raw_status, bool)
                        and 100 <= raw_status <= 599
                        else None
                    )
                    raise MCPToolExecutionError(
                        "MCP tool returned an execution error.",
                        status_code=error_status,
                        diagnostic_category="mcp_tool_result_error",
                        tool_error_code=error_code,
                        grant_header_propagated=bool(
                            propagation_state
                            and propagation_state.get("grant_header_propagated")
                        ),
                        callback_available=(
                            False
                            if error_code == "application_confirmation_required"
                            else True
                            if error_code in {
                                "authorized_action_mismatch",
                                "backend_execution_rejected",
                                "backend_redirect_rejected",
                                "backend_timeout",
                                "backend_unavailable",
                                "insecure_execution_origin",
                                "invalid_backend_response",
                                "invalid_execution_context",
                            }
                            else None
                        ),
                        execution_endpoint_reached=(
                            True
                            if error_code == "backend_execution_rejected"
                            else False
                            if error_code in {
                                "application_confirmation_required",
                                "authorized_action_mismatch",
                                "insecure_execution_origin",
                                "invalid_execution_context",
                                "backend_unavailable",
                                "backend_rejected_request",
                            }
                            else None
                        ),
                    )
            return structured
        content = getattr(result, "content", None)
        if not isinstance(content, list):
            raise MCPProtocolError("MCP tool returned an unsupported result shape.")
        decoded_content = []
        for block in content:
            if getattr(block, "type", None) != "text":
                raise MCPProtocolError("MCP tool returned an unsupported content block.")
            text = getattr(block, "text", None)
            if not isinstance(text, str):
                raise MCPProtocolError("MCP tool returned an invalid text result.")
            try:
                decoded_content.append(json.loads(text))
            except (json.JSONDecodeError, TypeError):
                raise MCPProtocolError("MCP tool returned a non-JSON result.") from None
        if not decoded_content:
            return []
        if len(decoded_content) == 1:
            return decoded_content[0]
        return decoded_content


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
