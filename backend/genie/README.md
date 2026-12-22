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
