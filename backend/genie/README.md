# Genie Gemini configuration

Genie uses the Google `google-genai` Python SDK and the Gemini Interactions API. The default model is `gemini-helium`; set `GEMINI_MODEL` to override it. Set `GEMINI_API_KEY` in the backend environment before calling the client or running `python manage.py test_gemini_connection`.

The client request uses `client.interactions.create(model=..., input=...)`, as in Google's [Gemini Helium model documentation](https://aistudio.google.com/docs/models/gemini-helium) and [Python getting-started guide](https://aistudio.google.com/docs/get-started).

## MCP client

`genie.mcp_client.MCPClient` connects to the authenticated Twiggy MCP server over Streamable HTTP. `MCP_SERVER_URL` can override the default `http://127.0.0.1:8001/mcp`. Pass `user_token` explicitly to every `discover_tools` and `call_tool` operation. Each operation creates and closes its own transport and MCP session, forwarding `Authorization: Bearer <user token>` only to the MCP server. Tokens are not cached, logged, or passed to Gemini.

The adapter initializes the MCP session before listing or invoking tools, checks the discovered tool set against the eight-name allowlist, validates arguments against each discovered JSON schema, and returns structured MCP results when available. Read-only tools are `search_restaurants`, `get_menu`, `view_cart`, and `track_order`; `add_to_cart`, `place_order`, and `cancel_order` are state-changing; `preview_order` is consequential because it can create confirmation state. The adapter does not retry calls or grant approval. Django remains responsible for authentication, ownership, dietary/allergen checks, and order confirmation.

`to_gemini_declarations` only converts MCP metadata into Google GenAI function declarations. It does not execute Gemini calls or MCP tool calls. Tool execution orchestration is reserved for the next milestone.

### Local MCP development

Install the backend requirements in `backend/.venv`, then start Django and the MCP server in separate terminals. In `mcp-server`, run `uvicorn server:app --host 127.0.0.1 --port 8001`. Set `MCP_SERVER_URL` only if the endpoint differs from the local default. Obtain a normal Django access token through the existing login flow and pass it to the client operation; do not put it in logs or source files.

Run mocked MCP client tests with `python -m pytest genie/mcp_client_tests.py -v`. A real local integration call requires a running Django API, running MCP server, and an explicitly supplied valid Django JWT. Unit tests do not require either service or a JWT.

## Agent orchestration (M6.4)

Call `await run_agent(message, user_token=..., mcp_client=..., authorized_actions=...)` from `genie.agent`. The orchestration discovers tools, calls Gemini with Interactions API function declarations, validates each returned call against the allowlist and discovered schemas through the MCP adapter, and returns tool results to Gemini with the matching function call ID. Gemini network requests run through `asyncio.to_thread`; MCP work remains asynchronous. The default maximum is five tool-calling rounds.

`preview_order`, `place_order`, and `cancel_order` require trusted application-layer grants in `authorized_actions`. One grant uses `{tool_name: exact_arguments}`; multiple grants for the same tool use `{tool_name: [arguments_1, arguments_2]}`. Each grant must exactly match the model's tool arguments and is consumed once across the entire agent invocation. Model text claiming the user approved something is never considered authorization. If any call lacks a matching grant, Genie returns a confirmation-required response without executing tools from that call batch. Django still validates confirmation IDs and order rules. `add_to_cart` is state-changing and must be requested by the user; application endpoints should only call the agent with the authenticated user's own token.

M6.4 does not provide an endpoint or persistence for collecting/recording approvals. The future application layer must show the relevant action or order preview, obtain user confirmation, and pass a one-turn exact-argument grant to `run_agent`.
