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

Clients send `Authorization: Bearer <Django SimpleJWT access token>` to every MCP request. The MCP token verifier presents that same token to Django's `GET /api/profile/`; Django validates expiry and the active account. Only after Django returns HTTP 200 does the MCP server read the validated token's SimpleJWT `user_id` claim to set `AccessToken.subject`. Tool handlers use `get_access_token()` and forward the unchanged token to Django. No JWT secret is copied to this service and no user ID is accepted from tool arguments. Django remains the authorization and business-rule authority.

To get a token for local evaluation, use the existing backend evaluation-token endpoint (`POST http://127.0.0.1:8000/api/eval/token/`) with its expected request body. The endpoint creates an evaluation user; use the returned token as the Bearer token in an MCP client. A regular Django-issued access token also works.

## Tools

| Tool | Django API |
| --- | --- |
| `search_restaurants` | `GET /api/restaurants/` with city, cuisine, is_veg, max_price, min_rating, max_eta_minutes, latitude, longitude |
| `get_menu` | `GET /api/restaurants/{restaurant_id}/menu/` with is_veg, is_jain_friendly, cuisine, max_price, spice_level |
| `add_to_cart` | `POST /api/cart/items/` with dish_id and quantity |
| `view_cart` | `GET /api/cart/` |
| `preview_order` | `POST /api/orders/preview/` with approve_high_value and preview_fingerprint |
| `place_order` | `POST /api/orders/place/` with Django-issued confirmation_id |
| `track_order` | `GET /api/orders/{order_id}/track/` |
| `cancel_order` | `POST /api/orders/{order_id}/cancel/` |

Order confirmation, ownership, price checks, availability, and cancellation rules remain enforced by Django. For a high-value preview, pass the first preview's fingerprint with `approve_high_value=true` only after the user approves the unchanged preview.

## MCP Inspector

Start the server, then launch the Inspector UI in another terminal:

```powershell
npx -y @modelcontextprotocol/inspector
```

In the UI, choose **Streamable HTTP**, enter `http://127.0.0.1:8001/mcp`, and set the request header `Authorization` to `Bearer <access-token>`. Connect; the tools panel should show the eight names above. The token is required for initialization and every subsequent HTTP request. The Inspector CLI can also list tools with `npx -y @modelcontextprotocol/inspector --cli http://127.0.0.1:8001/mcp --transport http --method tools/list --header "Authorization: Bearer <access-token>"`. Do not paste tokens into logs or commit them to `.env`.

## Tests

From this directory, run `python -m pytest -v`. Tests exercise the actual MCP ASGI HTTP endpoint and auth middleware; Django is mocked only at the HTTP boundary. They verify the eight-tool contract, missing/invalid token rejection, validated identity and token forwarding, user isolation, and order approval forwarding.

## Limits

SimpleJWT is a bearer-token system, not an OAuth authorization server. The verifier relies on the default SimpleJWT `user_id` claim after Django accepts the token. If the backend changes its user-claim name, update the verifier to match that configured claim. `MCP_ISSUER_URL` supplies MCP protected-resource metadata only; this service does not implement an OAuth login flow.
