import asyncio
import json
import threading
from contextlib import asynccontextmanager, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from django.test import SimpleTestCase, override_settings

from genie.mcp_client import (
    ALLOWED_TOOL_NAMES,
    MCPAuthenticationError,
    MCPConfigurationError,
    MCPClient,
    MCPConnectionError,
    MCPTool,
    MCPToolExecutionError,
    MCPToolValidationError,
    MCPProtocolError,
    TrustedExecutionTransportContext,
    _ExecutionGrantAuth,
    TOOL_ACCESS,
    _validated_django_api_origin,
    _normalize_tool,
    _validate_arguments,
    to_gemini_declarations,
)


def fake_tools():
    result = []
    for name in sorted(ALLOWED_TOOL_NAMES):
        properties = {}
        required = []
        if name == "place_order":
            properties = {"confirmation_id": {"type": "string"}}
            required = ["confirmation_id"]
        elif name == "cancel_order":
            properties = {"order_id": {"type": "integer"}}
            required = ["order_id"]
        result.append(SimpleNamespace(
            name=name,
            description=f"Description {name}",
            inputSchema={"type": "object", "properties": properties, "required": required},
        ))
    return result


def normalized_fake_tools():
    return [_normalize_tool(tool) for tool in fake_tools()]


@contextmanager
def local_exchange_server(*, status=200, location=None, response_body=None):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.server.requests_seen.append((self.path, self.headers.get("Authorization")))
            self.server.request_body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.send_response(self.server.response_status)
            if self.server.redirect_location is not None:
                self.send_header("Location", self.server.redirect_location)
            body = self.server.response_body
            if self.server.response_status not in {301, 302, 303, 307, 308}:
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.server.response_status not in {301, 302, 303, 307, 308}:
                self.wfile.write(body)

        def log_message(self, *_args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.response_status = status
    server.redirect_location = location
    server.response_body = json.dumps(response_body or {"access": "synthetic-mcp-token"}).encode()
    server.requests_seen = []
    server.request_body = b""
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", server
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


class MCPClientTests(SimpleTestCase):
    def test_application_token_is_exchanged_for_mcp_purpose_before_use(self):
        with local_exchange_server() as (origin, server):
            client = MCPClient()
            with override_settings(DJANGO_API_BASE_URL=origin):
                delegated = asyncio.run(
                    client.get_delegated_token(application_token="synthetic-application-token")
                )

        self.assertEqual(delegated, "synthetic-mcp-token")
        self.assertEqual(
            server.requests_seen,
            [("/api/auth/mcp-token/", "Bearer synthetic-application-token")],
        )
        self.assertEqual(server.request_body, b"{}")

    def test_delegation_failures_are_safe(self):
        client = MCPClient(timeout_seconds=0.5)
        with override_settings(DJANGO_API_BASE_URL="http://127.0.0.1:1"):
            with self.assertRaises(MCPAuthenticationError) as caught:
                asyncio.run(
                    client.get_delegated_token(application_token="synthetic-application-token")
                )
        self.assertEqual(str(caught.exception), "Could not obtain a restricted MCP credential.")
        self.assertNotIn("synthetic-application-token", str(caught.exception))

    def test_cross_origin_redirects_are_rejected_for_all_supported_status_codes(self):
        for redirect_status in (301, 302, 303, 307, 308):
            with self.subTest(status=redirect_status):
                with local_exchange_server() as (destination_origin, destination):
                    location = f"{destination_origin}/collect"
                    with local_exchange_server(status=redirect_status, location=location) as (
                        origin,
                        issuer,
                    ):
                        client = MCPClient()
                        with override_settings(DJANGO_API_BASE_URL=origin):
                            with self.assertRaises(MCPAuthenticationError) as caught:
                                asyncio.run(
                                    client.get_delegated_token(
                                        application_token="synthetic-sensitive-token"
                                    )
                                )

                self.assertEqual(
                    str(caught.exception), "Could not obtain a restricted MCP credential."
                )
                self.assertEqual(len(issuer.requests_seen), 1)
                self.assertEqual(destination.requests_seen, [])
                self.assertNotIn("synthetic-sensitive-token", repr(destination.requests_seen))
                self.assertNotIn("synthetic-sensitive-token", str(caught.exception))

    def test_same_origin_redirect_is_rejected_without_retry(self):
        with local_exchange_server(status=302, location="/api/auth/mcp-token/") as (
            origin,
            issuer,
        ):
            with override_settings(DJANGO_API_BASE_URL=origin):
                with self.assertRaises(MCPAuthenticationError):
                    asyncio.run(
                        MCPClient().get_delegated_token(
                            application_token="synthetic-application-token"
                        )
                    )
        self.assertEqual(len(issuer.requests_seen), 1)

    def test_origin_policy_accepts_only_https_or_explicit_loopback_http(self):
        for host in ("localhost", "127.0.0.1", "[::1]"):
            with self.subTest(host=host):
                self.assertEqual(_validated_django_api_origin(f"http://{host}:8000"), f"http://{host}:8000")

        self.assertEqual(
            _validated_django_api_origin("https://api.example.test:8443/"),
            "https://api.example.test:8443",
        )
        self.assertEqual(
            _validated_django_api_origin("https://127.0.0.1:8443"),
            "https://127.0.0.1:8443",
        )

        for origin in (
            "http://10.0.0.5:8000",
            "http://192.168.1.10:8000",
            "http://api.example.test",
            "ftp://localhost:8000",
            "file:///etc/passwd",
            "https:///missing-host",
            "https://user:password@api.example.test",
            "https://api.example.test:invalid",
            "https://api.example.test/api",
            "https://api.example.test?query=1",
            "https://api.example.test#fragment",
        ):
            with self.subTest(origin=origin):
                with self.assertRaises(ValueError):
                    _validated_django_api_origin(origin)

    def test_invalid_origin_is_rejected_before_sending_application_token(self):
        with override_settings(DJANGO_API_BASE_URL="http://10.0.0.8:8000"):
            with patch("genie.mcp_client.build_opener") as build_opener:
                with self.assertRaises(MCPConfigurationError) as caught:
                    asyncio.run(
                        MCPClient().get_delegated_token(
                            application_token="synthetic-application-token"
                        )
                    )
        build_opener.assert_not_called()
        self.assertNotIn("synthetic-application-token", str(caught.exception))

    def test_allowlist_and_state_classification(self):
        self.assertEqual(len(ALLOWED_TOOL_NAMES), 8)
        self.assertEqual(TOOL_ACCESS["search_restaurants"], "read_only")
        self.assertEqual(TOOL_ACCESS["add_to_cart"], "state_changing")
        self.assertEqual(TOOL_ACCESS["preview_order"], "consequential")
        self.assertEqual(TOOL_ACCESS["place_order"], "consequential")
        self.assertEqual(TOOL_ACCESS["cancel_order"], "consequential")

    def test_server_url_environment_override(self):
        with patch.dict("os.environ", {"MCP_SERVER_URL": "https://mcp.example.test/mcp"}):
            self.assertEqual(MCPClient().server_url, "https://mcp.example.test/mcp")
        with self.assertRaises(MCPConfigurationError):
            MCPClient(server_url="http://mcp.example.test/mcp")
        self.assertEqual(
            MCPClient(server_url="http://localhost:8001/mcp").server_url,
            "http://localhost:8001/mcp",
        )

        with override_settings(DJANGO_ENV="production"):
            self.assertEqual(
                MCPClient(server_url="http://mcp:8001/mcp").server_url,
                "http://mcp:8001/mcp",
            )
            for url in ("http://mcp:8002/mcp", "http://other-service:8001/mcp"):
                with self.subTest(url=url), self.assertRaises(MCPConfigurationError):
                    MCPClient(server_url=url)
        with override_settings(DJANGO_ENV="development"):
            with self.assertRaises(MCPConfigurationError):
                MCPClient(server_url="http://mcp:8001/mcp")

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

    def test_valid_call_decodes_json_text_content_when_structured_content_is_absent(self):
        client = MCPClient()
        expected = [
            {"external_id": "R-SYN-001", "name": "Synthetic Kitchen"},
            {"external_id": "R-SYN-002", "name": "Another Synthetic Kitchen"},
        ]
        session = SimpleNamespace(
            list_tools=AsyncMock(return_value=SimpleNamespace(tools=fake_tools())),
            call_tool=AsyncMock(
                return_value=SimpleNamespace(
                    isError=False,
                    structuredContent=None,
                    content=[SimpleNamespace(type="text", text=json.dumps(expected))],
                )
            ),
        )

        @asynccontextmanager
        async def session_context(user_token):
            yield session

        client._session = session_context
        value = asyncio.run(
            client.call_tool(
                tool_name="search_restaurants",
                arguments={"city": "Synthetic City"},
                user_token="user-a",
            )
        )
        self.assertEqual(value, expected)

    def test_valid_call_decodes_multiple_json_text_blocks_as_catalogue_list(self):
        client = MCPClient()
        expected = [
            {"external_id": "R-SYN-001", "name": "Synthetic Kitchen"},
            {"external_id": "R-SYN-002", "name": "Another Synthetic Kitchen"},
        ]
        session = SimpleNamespace(
            list_tools=AsyncMock(return_value=SimpleNamespace(tools=fake_tools())),
            call_tool=AsyncMock(
                return_value=SimpleNamespace(
                    isError=False,
                    structuredContent=None,
                    content=[
                        SimpleNamespace(type="text", text=json.dumps(item))
                        for item in expected
                    ],
                )
            ),
        )

        @asynccontextmanager
        async def session_context(user_token):
            yield session

        client._session = session_context
        value = asyncio.run(
            client.call_tool(
                tool_name="search_restaurants",
                arguments={"city": "Synthetic City"},
                user_token="user-a",
            )
        )
        self.assertEqual(value, expected)

    def test_valid_call_preserves_empty_catalogue_result(self):
        client = MCPClient()
        session = SimpleNamespace(
            list_tools=AsyncMock(return_value=SimpleNamespace(tools=fake_tools())),
            call_tool=AsyncMock(
                return_value=SimpleNamespace(
                    isError=False, structuredContent=None, content=[]
                )
            ),
        )

        @asynccontextmanager
        async def session_context(user_token):
            yield session

        client._session = session_context
        value = asyncio.run(
            client.call_tool(
                tool_name="search_restaurants",
                arguments={"city": "Synthetic City"},
                user_token="user-a",
            )
        )
        self.assertEqual(value, [])

    def test_call_rejects_non_json_text_content_without_exposing_it(self):
        client = MCPClient()
        session = SimpleNamespace(
            list_tools=AsyncMock(return_value=SimpleNamespace(tools=fake_tools())),
            call_tool=AsyncMock(
                return_value=SimpleNamespace(
                    isError=False,
                    structuredContent=None,
                    content=[SimpleNamespace(type="text", text="private-diagnostic-text")],
                )
            ),
        )

        @asynccontextmanager
        async def session_context(user_token):
            yield session

        client._session = session_context
        with self.assertRaises(MCPProtocolError) as caught:
            asyncio.run(
                client.call_tool(
                    tool_name="search_restaurants",
                    arguments={"city": "Synthetic City"},
                    user_token="user-a",
                )
            )
        self.assertNotIn("private-diagnostic-text", str(caught.exception))

    def test_execution_context_headers_are_scoped_to_one_tools_call(self):
        client = MCPClient()
        grant = "g" * 43
        context = TrustedExecutionTransportContext(
            execution_grant=grant,
            delegated_mcp_credential="delegated-mcp-token",
            conversation_id=17,
            pending_action_id=29,
            operation="place_order",
        )
        sent = []
        session = SimpleNamespace(
            call_tool=AsyncMock(
                return_value=SimpleNamespace(isError=False, structuredContent={"order_id": 55})
            ),
        )

        async def discovery(*, user_token):
            self.assertEqual(user_token, "delegated-mcp-token")
            return normalized_fake_tools()

        @asynccontextmanager
        async def session_context(
            user_token,
            *,
            execution_context=None,
            propagation_state=None,
        ):
            sent.append((user_token, execution_context))
            if propagation_state is not None:
                propagation_state["grant_header_propagated"] = True
            yield session

        client.discover_tools = discovery
        client._session = session_context
        result = asyncio.run(
            client.call_tool(
                tool_name="place_order",
                arguments={"confirmation_id": "synthetic-confirmation-reference"},
                user_token="delegated-mcp-token",
                execution_context=context,
            )
        )

        self.assertEqual(result, {"order_id": 55})
        self.assertEqual(sent, [("delegated-mcp-token", context)])
        session.call_tool.assert_awaited_once_with(
            "place_order", {"confirmation_id": "synthetic-confirmation-reference"}
        )
        self.assertNotIn(grant, repr(context))

    def test_execution_context_rejects_application_token_and_tool_binding_mismatch(self):
        client = MCPClient()
        context = TrustedExecutionTransportContext(
            execution_grant="g" * 43,
            delegated_mcp_credential="delegated-mcp-token",
            conversation_id=17,
            pending_action_id=29,
            operation="cancel_order",
            target_order_id=91,
        )
        with self.assertRaises(MCPAuthenticationError):
            asyncio.run(
                client.call_tool(
                    tool_name="cancel_order",
                    arguments={"order_id": 91},
                    user_token="application-token",
                    execution_context=context,
                )
            )
        with self.assertRaises(MCPToolValidationError):
            asyncio.run(
                client.call_tool(
                    tool_name="place_order",
                    arguments={"confirmation_id": "x"},
                    user_token="delegated-mcp-token",
                    execution_context=context,
                )
            )

    def test_structured_mcp_tool_error_exposes_only_safe_execution_diagnostics(self):
        client = MCPClient()
        context = TrustedExecutionTransportContext(
            execution_grant="g" * 43,
            delegated_mcp_credential="delegated-mcp-token",
            conversation_id=17,
            pending_action_id=29,
            operation="place_order",
        )
        session = SimpleNamespace(
            call_tool=AsyncMock(
                return_value=SimpleNamespace(
                    isError=False,
                    structuredContent={
                        "ok": False,
                        "error": {
                            "code": "application_confirmation_required",
                            "message": "do-not-log-this-message",
                        },
                    },
                )
            ),
        )

        async def discovery(*, user_token):
            return normalized_fake_tools()

        @asynccontextmanager
        async def session_context(
            user_token,
            *,
            execution_context=None,
            propagation_state=None,
        ):
            self.assertEqual(user_token, "delegated-mcp-token")
            self.assertIs(execution_context, context)
            propagation_state["grant_header_propagated"] = True
            yield session

        client.discover_tools = discovery
        client._session = session_context
        with self.assertRaises(MCPToolExecutionError) as caught:
            asyncio.run(
                client.call_tool(
                    tool_name="place_order",
                    arguments={"confirmation_id": "pending-action:17:29"},
                    user_token="delegated-mcp-token",
                    execution_context=context,
                )
            )

        self.assertEqual(caught.exception.diagnostic_category, "mcp_tool_result_error")
        self.assertEqual(caught.exception.tool_error_code, "application_confirmation_required")
        self.assertTrue(caught.exception.grant_header_propagated)
        self.assertFalse(caught.exception.callback_available)
        self.assertFalse(caught.exception.execution_endpoint_reached)
        self.assertNotIn("do-not-log-this-message", str(caught.exception))

    def test_insecure_compose_origin_reports_callback_but_not_backend_execution(self):
        client = MCPClient()
        context = TrustedExecutionTransportContext(
            execution_grant="g" * 43,
            delegated_mcp_credential="delegated-mcp-token",
            conversation_id=17,
            pending_action_id=29,
            operation="place_order",
        )
        session = SimpleNamespace(
            call_tool=AsyncMock(
                return_value=SimpleNamespace(
                    isError=False,
                    structuredContent={
                        "ok": False,
                        "error": {"code": "insecure_execution_origin"},
                    },
                )
            ),
        )

        async def discovery(*, user_token):
            return normalized_fake_tools()

        @asynccontextmanager
        async def session_context(
            user_token,
            *,
            execution_context=None,
            propagation_state=None,
        ):
            propagation_state["grant_header_propagated"] = True
            yield session

        client.discover_tools = discovery
        client._session = session_context
        with self.assertRaises(MCPToolExecutionError) as caught:
            asyncio.run(
                client.call_tool(
                    tool_name="place_order",
                    arguments={"confirmation_id": "pending-action:17:29"},
                    user_token="delegated-mcp-token",
                    execution_context=context,
                )
            )

        self.assertEqual(caught.exception.tool_error_code, "insecure_execution_origin")
        self.assertTrue(caught.exception.grant_header_propagated)
        self.assertTrue(caught.exception.callback_available)
        self.assertFalse(caught.exception.execution_endpoint_reached)

    def test_grant_contexts_are_isolated_across_concurrent_calls(self):
        client = MCPClient()
        sent_headers = []

        async def discovery(*, user_token):
            return normalized_fake_tools()

        class DummySession:
            def __init__(self, execution_context):
                self.execution_context = execution_context

            async def call_tool(self, _name, _arguments):
                sent_headers.append(self.execution_context.request_headers())
                return SimpleNamespace(isError=False, structuredContent={"ok": True})

        @asynccontextmanager
        async def session_context(
            _user_token,
            *,
            execution_context=None,
            propagation_state=None,
        ):
            self.assertIsNotNone(execution_context)
            yield DummySession(execution_context)

        client.discover_tools = discovery
        client._session = session_context

        async def concurrent_calls():
            calls = []
            for grant, conversation_id, action_id in (("a" * 43, 10, 100), ("b" * 43, 20, 200)):
                context = TrustedExecutionTransportContext(
                    execution_grant=grant,
                    delegated_mcp_credential="delegated-mcp-token",
                    conversation_id=conversation_id,
                    pending_action_id=action_id,
                    operation="place_order",
                )
                calls.append(
                    client.call_tool(
                        tool_name="place_order",
                        arguments={"confirmation_id": "model-argument"},
                        user_token="delegated-mcp-token",
                        execution_context=context,
                    )
                )
            return await asyncio.gather(*calls)

        self.assertEqual(asyncio.run(concurrent_calls()), [{"ok": True}, {"ok": True}])
        self.assertEqual(
            [headers["X-Twiggy-Execution-Grant"] for headers in sent_headers],
            ["a" * 43, "b" * 43],
        )
        self.assertEqual(
            [headers["X-Twiggy-Conversation-ID"] for headers in sent_headers],
            ["10", "20"],
        )

    def test_sensitive_redirect_response_is_rejected_without_location_disclosure(self):
        from genie.mcp_client import _reject_sensitive_redirect

        response = SimpleNamespace(status_code=307, headers={"location": "https://bad.example/secret"})
        with self.assertRaises(MCPConnectionError) as caught:
            asyncio.run(_reject_sensitive_redirect(response))
        self.assertNotIn("bad.example", str(caught.exception))

    def test_httpx2_auth_flow_attaches_grant_only_to_matching_tools_call(self):
        import httpx2

        context = TrustedExecutionTransportContext(
            execution_grant="j" * 43,
            delegated_mcp_credential="delegated-mcp-token",
            conversation_id=42,
            pending_action_id=84,
            operation="cancel_order",
            target_order_id=96,
        )
        seen = []
        propagation_state = {"grant_header_propagated": False}

        async def handler(request):
            seen.append((request.url.path, request.headers.get("x-twiggy-execution-grant")))
            return httpx2.Response(200, json={"ok": True})

        async def run():
            async with httpx2.AsyncClient(
                transport=httpx2.MockTransport(handler),
                base_url="http://127.0.0.1:8001",
                auth=_ExecutionGrantAuth(
                    "http://127.0.0.1:8001/mcp",
                    context,
                    propagation_state,
                ),
                headers={"Authorization": "Bearer delegated-mcp-token"},
            ) as client:
                await client.post("/mcp", json={"method": "initialize", "params": {}})
                await client.post("/mcp", json={"method": "tools/list", "params": {}})
                await client.post(
                    "/mcp",
                    json={
                        "method": "tools/call",
                        "params": {"name": "cancel_order", "arguments": {"order_id": 96}},
                    },
                )
                await client.post(
                    "/mcp",
                    json={
                        "method": "tools/call",
                        "params": {"name": "view_cart", "arguments": {}},
                    },
                )

        asyncio.run(run())
        self.assertEqual(
            seen,
            [
                ("/mcp", None),
                ("/mcp", None),
                ("/mcp", "j" * 43),
                ("/mcp", None),
            ],
        )
        self.assertTrue(propagation_state["grant_header_propagated"])

    def test_sensitive_execution_redirect_is_rejected_before_any_second_request(self):
        import httpx2
        from genie.mcp_client import _reject_sensitive_redirect

        seen = []
        context = TrustedExecutionTransportContext(
            execution_grant="k" * 43,
            delegated_mcp_credential="delegated-mcp-token",
            conversation_id=42,
            pending_action_id=84,
            operation="place_order",
        )

        async def handler(request):
            seen.append(request)
            return httpx2.Response(307, headers={"Location": "http://127.0.0.1:8002/collect"})

        async def run():
            async with httpx2.AsyncClient(
                transport=httpx2.MockTransport(handler),
                base_url="http://127.0.0.1:8001",
                follow_redirects=True,
                auth=_ExecutionGrantAuth("http://127.0.0.1:8001/mcp", context),
                headers={"Authorization": "Bearer delegated-mcp-token"},
                event_hooks={"response": [_reject_sensitive_redirect]},
            ) as client:
                await client.post(
                    "/mcp",
                    json={
                        "method": "tools/call",
                        "params": {"name": "place_order", "arguments": {}},
                    },
                )

        with self.assertRaises(MCPConnectionError):
            asyncio.run(run())
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].headers["X-Twiggy-Execution-Grant"], "k" * 43)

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
