# Genie Gemini configuration

Genie uses the Google `google-genai` Python SDK and the Gemini Interactions API. The default model is `gemini-helium`; set `GEMINI_MODEL` to override it. Set `GEMINI_API_KEY` in the backend environment before calling the client or running `python manage.py test_gemini_connection`.

The client request uses `client.interactions.create(model=..., input=...)`, as in Google's [Gemini Helium model documentation](https://aistudio.google.com/docs/models/gemini-helium) and [Python getting-started guide](https://aistudio.google.com/docs/get-started).

## MCP client

`genie.mcp_client.MCPClient` connects to the authenticated Twiggy MCP server over Streamable HTTP. `MCP_SERVER_URL` can override the default `http://127.0.0.1:8001/mcp`. Genie exchanges the authenticated application token at Django's `/api/auth/mcp-token/` endpoint and forwards only the returned short-lived MCP-purpose token to MCP. Each operation creates and closes its own transport and MCP session. Neither credential is sent to Gemini or logged.

The adapter initializes the MCP session before listing or invoking tools, checks the discovered tool set against the eight-name allowlist, validates arguments against each discovered JSON schema, and returns structured MCP results when available. Read-only tools are `search_restaurants`, `get_menu`, `view_cart`, and `track_order`; `add_to_cart` is state-changing; `preview_order`, `place_order`, and `cancel_order` are consequential. The adapter does not retry consequential calls or grant approval. Safe MCP previews are tokenless; placement and cancellation require request-scoped grants issued by the trusted application and consumed by Django. Django remains responsible for authentication, ownership, dietary/allergen checks, and order confirmation.

`to_gemini_declarations` only converts MCP metadata into Google GenAI function declarations. `run_agent()` implements Gemini function-call orchestration and manually dispatches validated MCP tool calls. It exchanges the application credential for a restricted MCP credential before communicating with MCP. Model-originated placement and cancellation calls fail closed without an application-issued, request-scoped execution grant. The authenticated `confirm-via-mcp` endpoint issues a grant only after the explicit application POST, dispatches one matching MCP call without invoking Gemini, and returns order state read back from Django. Application direct confirmation endpoints remain available.

### Local MCP development

Install the backend requirements in `backend/.venv`, then start Django and the MCP server in separate terminals. In `mcp-server`, run `uvicorn server:app --host 127.0.0.1 --port 8001`. Set `MCP_SERVER_URL` only if the endpoint differs from the local default. Genie requires an application-purpose JWT; it exchanges that credential with Django before MCP access.

Run mocked MCP client tests with `python -m pytest genie/mcp_client_tests.py -v`. A real local integration call requires a running Django API, running MCP server, and an explicitly supplied valid Django JWT. Unit tests do not require either service or a JWT.

## Agent orchestration (M6.4)

Call `await run_agent(message, user_token=..., mcp_client=..., authorized_actions=...)` from `genie.agent`. The orchestration discovers tools, calls Gemini with Interactions API function declarations, validates each returned call against the allowlist and discovered schemas through the MCP adapter, and returns tool results to Gemini with the matching function call ID. Gemini network requests run through `asyncio.to_thread`; MCP work remains asynchronous. The default maximum is five tool-calling rounds.

`run_agent()` retains the M6.4 whole-batch preflight and exact-argument `authorized_actions` gate for application callers. Model text cannot create those grants. It does not receive or transport raw execution credentials. In the current conversation flow, a blocked placement/cancellation proposal is handled by application-owned PendingAction APIs. After the user explicitly posts to `confirm-via-mcp/`, Django issues a single-use grant and calls the MCP tool directly without another Gemini turn. The tool's placement argument is a non-secret PendingAction reference; Django still verifies the actual operation and target. `add_to_cart` remains permitted through the restricted MCP credential.

Direct application confirmation endpoints remain available. The optional `confirm-via-mcp/` route provides the equivalent grant-backed MCP execution path. Legacy order preview, placement, and cancellation routes return 409 and cannot bypass the conversation workflow.
