# Twiggy MCP Server

This is a standalone Python MCP server. It does not import Django models or connect to PostgreSQL: all commerce reads and writes go through authenticated Django REST endpoints.

## Install and run

Use Python 3.14 (or another supported Python version), from PowerShell:

```powershell
cd mcp-server
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Start Django in another terminal from `backend` using the project's normal command (`python manage.py runserver 127.0.0.1:8000`). Then start the MCP ASGI service:

```powershell
cd mcp-server
.\.venv\Scripts\Activate.ps1
uvicorn server:app --host 127.0.0.1 --port 8001
```

The Streamable HTTP endpoint is `http://127.0.0.1:8001/mcp`.

## Configuration and authentication

Copy `.env.example` to `.env`. Set `DJANGO_API_BASE_URL` to the Django API origin. `MCP_PUBLIC_URL` identifies the local MCP service. `MCP_HTTP_TIMEOUT_SECONDS` controls outbound HTTP timeouts. Django SimpleJWT is used as a manually supplied bearer token; the MCP server does not advertise an OAuth authorization server or use OAuth discovery.

Clients send `Authorization: Bearer <MCP-purpose access token>` to every MCP request. The verifier presents the token to Django's `GET /api/profile/`, then accepts it only when its signed `credential_purpose` and `credential_scopes` claims are valid. Tool handlers forward the token and Django enforces the same signed scopes. Application-purpose tokens are rejected by the MCP server. No JWT secret is copied to this service and no user ID is accepted from tool arguments. Django remains the authorization and business-rule authority.

For local evaluation and MCP Inspector, use the backend evaluation-token endpoint (`POST http://127.0.0.1:8000/api/eval/token/`) with its expected request body. It creates an evaluation user and returns an MCP-purpose token with signed external-client scopes. The application can exchange its own application token at `POST /api/auth/mcp-token/`; this returns a short-lived MCP-only `access` token with delegated safe-tool and grant-execution scopes, but without external place or cancel scopes. Regular application access tokens are not accepted by MCP.

## Tools

| Tool | Django API |
| --- | --- |
| `search_restaurants` | `GET /api/restaurants/` with city, cuisine, is_veg, max_price, min_rating, max_eta_minutes, latitude, longitude |
| `get_menu` | `GET /api/restaurants/{restaurant_id}/menu/` with is_veg, is_jain_friendly, cuisine, max_price, spice_level |
| `add_to_cart` | `POST /api/cart/items/` with dish_id and quantity |
| `view_cart` | `GET /api/cart/` |
| `preview_order` | `POST /api/mcp/order-preview/`; external clients receive a single-use confirmation ID and expiry for low-value previews; delegated Genie credentials receive a safe preview only |
| `place_order` | External-scoped credentials call `POST /api/mcp/orders/place/` with the preview confirmation ID; delegated Genie calls require the trusted PendingAction grant execution path |
| `track_order` | `GET /api/orders/{order_id}/track/` |
| `cancel_order` | External-scoped credentials call `POST /api/mcp/orders/{order_id}/cancel/`; delegated Genie calls require the trusted PendingAction grant execution path |

The eight tool names and argument names/types remain available. External clients must obtain explicit user confirmation before calling `place_order` or `cancel_order`; a preview confirmation ID is an order snapshot credential, not proof that a human approved the purchase. Django binds the hashed, expiring, single-use confirmation to its owner and current cart snapshot, then rechecks prices, availability, dietary restrictions, allergens, and order value atomically at placement. High-value previews return `approval_required=true` without a confirmation ID because the external MCP contract has no trusted additional-approval channel; placement fails closed until the trusted application records high-value approval. Passing `approve_high_value=true` never authorizes a charge. Delegated Genie credentials do not receive external place/cancel scopes: model-proposed consequential actions remain behind the trusted application's PendingAction confirmation and request-scoped single-use grant. The legacy `/api/orders/preview/`, `/place/`, and `/{order_id}/cancel/` mutation routes remain disabled.

For delegated Genie placement, the existing `place_order(confirmation_id)` argument carries the non-secret reference `pending-action:<conversation_id>:<action_id>` and a per-call execution grant travels only in trusted request headers. External evaluator clients use the same argument name for the raw, short-lived confirmation ID returned by their own `preview_order` call. Django keeps only its hash in storage.

## MCP Inspector

Start the server, then launch the Inspector UI in another terminal:

```powershell
npx -y @modelcontextprotocol/inspector
```

In the UI, choose **Streamable HTTP**, enter `http://127.0.0.1:8001/mcp`, and set the request header `Authorization` to `Bearer <access-token>`. Connect; the tools panel should show the eight names above. The token is required for initialization and every subsequent HTTP request. The Inspector CLI can also list tools with `npx -y @modelcontextprotocol/inspector --cli http://127.0.0.1:8001/mcp --transport http --method tools/list --header "Authorization: Bearer <access-token>"`. Do not paste tokens into logs or commit them to `.env`.

## Tests

From this directory, run `python -m pytest -v`. Tests exercise the actual MCP ASGI HTTP endpoint and auth middleware; Django is mocked only at the HTTP boundary. They verify the eight-tool contract, missing/invalid or application-purpose token rejection, validated identity and restricted-token forwarding, and user isolation. Django API tests enforce the endpoint allowlist and consequential-operation denial.

## Limits

SimpleJWT is a bearer-token system, not an OAuth authorization server. The verifier relies on the default SimpleJWT `user_id` claim after Django accepts the token. If the backend changes its user-claim name, update the verifier to match that configured claim. `MCP_ISSUER_URL` supplies MCP protected-resource metadata only; this service does not implement an OAuth login flow.
