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

Clients send `Authorization: Bearer <MCP-purpose access token>` to every MCP request. The verifier presents the token to Django's `GET /api/profile/`, then accepts it only when its signed `credential_purpose` claim is `mcp`. Tool handlers forward this restricted credential to Django. Application-purpose tokens are rejected by the MCP server. No JWT secret is copied to this service and no user ID is accepted from tool arguments. Django remains the authorization and business-rule authority.

For local evaluation and MCP Inspector, use the backend evaluation-token endpoint (`POST http://127.0.0.1:8000/api/eval/token/`) with its expected request body. It creates an evaluation user and returns a restricted MCP-purpose token. Regular application access tokens are no longer accepted by MCP. The application can exchange its own application token at `POST /api/auth/mcp-token/`; this returns a short-lived MCP-only `access` token and no refresh token.

## Tools

| Tool | Django API |
| --- | --- |
| `search_restaurants` | `GET /api/restaurants/` with city, cuisine, is_veg, max_price, min_rating, max_eta_minutes, latitude, longitude |
| `get_menu` | `GET /api/restaurants/{restaurant_id}/menu/` with is_veg, is_jain_friendly, cuisine, max_price, spice_level |
| `add_to_cart` | `POST /api/cart/items/` with dish_id and quantity |
| `view_cart` | `GET /api/cart/` |
| `preview_order` | `POST /api/mcp/order-preview/`; tokenless authoritative preview, never approval or placement |
| `place_order` | Dedicated grant execution API; `confirmation_id` carries a non-secret `pending-action:<conversation_id>:<action_id>` reference only in the trusted call |
| `track_order` | `GET /api/orders/{order_id}/track/` |
| `cancel_order` | Dedicated grant execution API; `order_id` must match the approved cancellation action |

The eight tool names and argument names/types remain available. `preview_order` always returns a safe tokenless preview. Passing `approve_high_value=true` returns an application-approval-required result and cannot authorize a charge. Model-originated `place_order` and `cancel_order` calls without the request-scoped grant are rejected. Only the trusted application confirmation endpoint can issue a single-use grant bound to one user, conversation, PendingAction, operation, and cancellation target; Django validates and consumes it. The legacy `/api/orders/preview/`, `/place/`, and `/{order_id}/cancel/` mutation routes return 409 and cannot bypass PendingAction approval. Direct application confirmation endpoints remain available.

For placement, the existing `place_order(confirmation_id)` argument is deliberately interpreted as the non-secret reference `pending-action:<conversation_id>:<action_id>` during a grant-backed call. Raw internal `OrderConfirmation` credentials are never passed through MCP. This semantic change may require evaluator/client updates for callers that previously passed raw confirmation IDs.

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
