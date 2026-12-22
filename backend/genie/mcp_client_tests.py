import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from django.test import SimpleTestCase

from genie.mcp_client import (
    ALLOWED_TOOL_NAMES,
    MCPAuthenticationError,
    MCPClient,
    MCPConnectionError,
    MCPTool,
    MCPToolExecutionError,
    MCPToolValidationError,
    TOOL_ACCESS,
    _validate_arguments,
    to_gemini_declarations,
)


def fake_tools():
    return [SimpleNamespace(name=name, description=f"Description {name}", inputSchema={
        "type": "object", "properties": {}, "required": [],
    }) for name in sorted(ALLOWED_TOOL_NAMES)]


class MCPClientTests(SimpleTestCase):
    def test_allowlist_and_state_classification(self):
        self.assertEqual(len(ALLOWED_TOOL_NAMES), 8)
        self.assertEqual(TOOL_ACCESS["search_restaurants"], "read_only")
        self.assertEqual(TOOL_ACCESS["add_to_cart"], "state_changing")
        self.assertEqual(TOOL_ACCESS["preview_order"], "consequential")
        self.assertEqual(TOOL_ACCESS["place_order"], "consequential")
        self.assertEqual(TOOL_ACCESS["cancel_order"], "consequential")

    def test_server_url_environment_override(self):
        with patch.dict("os.environ", {"MCP_SERVER_URL": "http://example.test/mcp"}):
            self.assertEqual(MCPClient().server_url, "http://example.test/mcp")

    def test_discovery_returns_all_eight_allowlisted_tools(self):
        client = MCPClient()
        session = SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=fake_tools())))

        @asynccontextmanager
        async def session_context(user_token):
            self.assertEqual(user_token, "user-a")
            yield session

        client._session = session_context
        tools = asyncio.run(client.discover_tools(user_token="user-a"))
        self.assertEqual({tool.name for tool in tools}, ALLOWED_TOOL_NAMES)
        self.assertTrue(all(tool.input_schema and tool.description for tool in tools))

    def test_unknown_tool_rejected_without_connection(self):
        with self.assertRaises(MCPToolValidationError):
            asyncio.run(MCPClient().call_tool(tool_name="unknown", arguments={}, user_token="user-a"))

    def test_valid_call_preserves_structured_result(self):
        client = MCPClient()
        tools = fake_tools()
        session = SimpleNamespace(
            list_tools=AsyncMock(return_value=SimpleNamespace(tools=tools)),
            call_tool=AsyncMock(return_value=SimpleNamespace(isError=False, structuredContent={"ok": True})),
        )

        @asynccontextmanager
        async def session_context(user_token):
            yield session

        client._session = session_context
        value = asyncio.run(client.call_tool(tool_name="view_cart", arguments={}, user_token="user-a"))
        self.assertEqual(value, {"ok": True})
        session.call_tool.assert_awaited_once_with("view_cart", {})

    def test_invalid_arguments_rejected(self):
        tool = MCPTool("get_menu", "menu", {
            "type": "object", "properties": {"restaurant_id": {"type": "integer"}},
            "required": ["restaurant_id"], "additionalProperties": False,
        }, "read_only")
        with self.assertRaises(MCPToolValidationError):
            _validate_arguments(tool, {"restaurant_id": "bad", "extra": 1})

    def test_auth_error_does_not_expose_token(self):
        client = MCPClient()
        with self.assertRaises(MCPAuthenticationError) as caught:
            asyncio.run(client.discover_tools(user_token="bad token"))
        self.assertNotIn("bad token", str(caught.exception))

    def test_connection_errors_are_redacted(self):
        client = MCPClient()

        @asynccontextmanager
        async def broken_session(user_token):
            raise MCPConnectionError("Could not connect to the MCP server.")
            yield

        client._session = broken_session
        with self.assertRaises(MCPConnectionError) as caught:
            asyncio.run(client.discover_tools(user_token="secret-jwt"))
        self.assertNotIn("secret-jwt", str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)

    def test_mcp_tool_execution_error(self):
        client = MCPClient()
        session = SimpleNamespace(
            list_tools=AsyncMock(return_value=SimpleNamespace(tools=fake_tools())),
            call_tool=AsyncMock(return_value=SimpleNamespace(isError=True)),
        )

        @asynccontextmanager
        async def session_context(user_token):
            yield session

        client._session = session_context
        with self.assertRaises(MCPToolExecutionError):
            asyncio.run(client.call_tool(tool_name="view_cart", arguments={}, user_token="user-a"))

    def test_two_user_sessions_forward_isolated_authorization_headers(self):
        client = MCPClient()
        headers_seen = []

        class DummyHTTP:
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False

        @asynccontextmanager
        async def transport(url, *, http_client):
            yield (object(), object())

        class DummySession:
            def __init__(self, *args): pass
            async def __aenter__(self): return SimpleNamespace(initialize=AsyncMock())
            async def __aexit__(self, *args): return False

        def http_factory(**kwargs):
            headers_seen.append(kwargs["headers"]["Authorization"])
            return DummyHTTP()

        with patch("mcp.client.streamable_http.create_mcp_http_client", side_effect=http_factory), \
             patch("mcp.client.streamable_http.streamable_http_client", side_effect=transport), \
             patch("mcp.ClientSession", DummySession):
            async def connect_both():
                async with client._session("token-a"): pass
                async with client._session("token-b"): pass
            asyncio.run(connect_both())
        self.assertEqual(headers_seen, ["Bearer token-a", "Bearer token-b"])

    def test_gemini_declaration_conversion(self):
        tool = MCPTool("view_cart", "Get the user's cart", {
            "type": "object", "properties": {"verbose": {"type": "boolean"}},
            "required": ["verbose"], "$schema": "discarded",
        }, "read_only")
        declaration = asyncio.run(to_gemini_declarations([tool]))[0]
        self.assertEqual(declaration.name, "view_cart")
        self.assertEqual(declaration.description, "Get the user's cart")
        self.assertEqual(declaration.parameters.required, ["verbose"])

    def test_mcp_authentication_exception_classification(self):
        client = MCPClient()

        @asynccontextmanager
        async def unauthorized(user_token):
            raise MCPAuthenticationError("MCP authentication failed.")
            yield

        client._session = unauthorized
        with self.assertRaises(MCPAuthenticationError):
            asyncio.run(client.discover_tools(user_token="user-a"))
