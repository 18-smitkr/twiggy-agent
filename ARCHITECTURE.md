# Twiggy Genie architecture

## System overview

```mermaid
flowchart LR
  Browser[React app]
  Edge[Nginx TLS edge and static files]
  API[Django ASGI API and agent orchestration]
  MCP[MCP Streamable HTTP server]
  DB[(Persistent PostgreSQL)]
  Worker[Order status simulator worker]
  Provider[Gemini runtime provider\nProduction integration verified]

  Browser -->|HTTPS REST and SSE| Edge
  Edge -->|/api, /admin, /health| API
  Edge -->|/mcp| MCP
  Edge -->|frontend assets| Browser
  API -->|application/delegated credentials| MCP
  MCP -->|authenticated HTTP commerce APIs| API
  API --> DB
  MCP --> API
  Worker --> DB
  API -->|model input and tool declarations| Provider
```

In local development, Vite serves React, Django serves API routes, and the MCP
server and simulator run as separate processes. Production is deployed on AWS
EC2 with Docker Compose: Nginx serves the frontend and terminates HTTPS, Django
runs as ASGI, MCP serves Streamable HTTP, and the order simulator runs as a
separate worker. Persistent data is stored in RDS PostgreSQL. The model
provider is not a database or commerce authority.

Production URLs: [Twiggy Genie](https://twiggy-ai-agent.duckdns.org) and
[MCP Streamable HTTP](https://twiggy-ai-agent.duckdns.org/mcp).

## Data model and relationships

```mermaid
erDiagram
  USER ||--|| CART : owns
  CART ||--o{ CART_ITEM : contains
  RESTAURANT ||--o{ DISH : offers
  RESTAURANT ||--o{ CART : serves
  DISH ||--o{ CART_ITEM : selected
  USER ||--o{ ORDER : places
  RESTAURANT ||--o{ ORDER : receives
  ORDER ||--o{ ORDER_ITEM : snapshots
  DISH o|--o{ ORDER_ITEM : source
  USER ||--o{ ORDER_CONFIRMATION : owns
  USER ||--o{ CONVERSATION : starts
  CONVERSATION ||--o{ MESSAGE : stores
  USER ||--o{ PENDING_ACTION : authorizes
  CONVERSATION ||--o{ PENDING_ACTION : scopes
  ORDER o|--o{ PENDING_ACTION : result_or_target
```

- `User` stores authentication, saved diet/allergens, city, budget, and
  optional delivery coordinates. `Restaurant` and `Dish` hold the catalogue.
- A user's one-to-one `Cart` owns `CartItem` rows. A cart has at most one
  restaurant. Order item prices and names are copied as snapshots when an
  order is committed.
- `Order` is owned by one user and moves through the lifecycle states. An
  `OrderConfirmation` stores a hash of the confirmation secret, owner, expiry,
  cart and price snapshots, and consumption state.
- `Conversation`, `Message`, and `PendingAction` hold persisted chat, safe tool
  trace metadata, order confirmation state, and request-scoped execution
  grants. G1 uses existing message metadata; G2 is computed from existing
  delivered order rows; G3 emits status snapshots from existing orders. These
  features do not add a preference or event table.
- Restaurant and dish text is catalogue input and remains untrusted when it is
  included in model context.

## Authentication and authorization

1. A browser user authenticates at Django and receives an application-purpose
   signed access token. Django's `PurposeJWTAuthentication` and purpose
   permissions reject MCP-purpose tokens on application-only endpoints.
2. The public `POST /api/eval/token/` endpoint creates a fresh synthetic user
   and returns a short-lived, signed MCP-purpose credential with the external
   evaluation scopes. It does not issue an application confirmation token.
3. When Genie needs MCP access, Django exchanges the authenticated application
   token for a short-lived delegated MCP credential. Its server-signed scopes
   exclude external place/cancel permissions. Ownership is checked again by
   Django on every commerce operation.
4. For an application-approved consequential action, Django issues a
   single-use, expiring execution grant bound to user, conversation,
   `PendingAction`, operation, and (for cancellation) target order. Django
   consumes it atomically. Model arguments cannot mint or widen this grant.
5. G3's `/api/orders/events/` requires an application-purpose credential and
   returns only that user's order IDs and status fields. MCP tracking and
   cancellation are independently owner-scoped.

Local application-evaluation provisioning is a separate explicit opt-in and
requires debug mode plus an exact dedicated local database name. Production
settings disable this interface. The public evaluator token contract remains
available subject to its normal throttle and external scope limitations.

## MCP orchestration and confirmation

`POST /api/eval/token/` and `/mcp` remain the public evaluator contracts.
The Streamable HTTP server exposes exactly:

`search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`,
`place_order`, `track_order`, and `cancel_order`.

The MCP server validates the signed credential and tool request, then calls
Django over HTTP. It does not read the database or implement a parallel set of
commerce rules. Django validates tool inputs, current catalogue availability,
cart ownership, diet and allergens, price snapshots, order ownership, and
eligible lifecycle states.

For external MCP ordering, `preview_order` can return a server-generated,
owner-bound confirmation ID and expiry for an eligible low-value cart. The ID
is single-use and does not itself prove human consent. The external MCP client
must obtain explicit user confirmation before calling `place_order`. Placement
rechecks owner, expiry, replay state, current cart and prices, availability,
restrictions, and then creates the order atomically. A replay is rejected.
An external high-value preview has no confirmation ID and fails closed because
the public MCP contract has no trusted separate-approval channel.

Genie's application flow uses a persisted `PendingAction`: preview, separate
high-value approval when required, and final explicit confirmation. Approval
alone never places an order. The application confirmation flow revalidates
the snapshot and uses a one-time grant for any MCP-backed execution. Order
cancellation is similarly owner-scoped, state-limited, and concurrency-safe.

Normal application preview and placement both require a saved address with
non-whitespace content; latitude and longitude remain optional. Only the
server-issued external evaluation scope can preserve the simulated evaluator's
address-free workflow. No request field or user-controlled flag bypasses this
check.

## G1: incremental agent progress

`POST /api/conversations/{id}/messages/stream/` is an authenticated SSE wrapper
around the existing conversation turn. The agent emits provider-independent
progress events when credential exchange, MCP discovery, and actual tool
actions start, complete, or fail. Django stores an allowlisted trace with the
assistant message; the frontend renders safe labels separately from assistant
text. Tool arguments, raw tool results, prompts, credentials, and private
reasoning are not emitted. Request IDs prevent duplicate execution and
disconnects require history reconciliation rather than automatic resubmission.
After a failed stream, the frontend refreshes both conversation history and the
cart because a tool mutation may have persisted before the final assistant
response failed. The uncertain message is retained and no request is
automatically resent. Genie keeps a bounded eight-round tool-call ceiling; on
that limit it returns a cart-review recovery message without claiming an order
was placed.

This is genuine application/tool progress streaming. The final assistant text
arrives after the provider turn completes; provider-specific model token
streaming is not implemented or claimed. Nginx disables buffering for the G1
route.

## G2: preference memory

Before recommendation orchestration, Django derives a bounded summary from
the authenticated user's own delivered orders. It counts frequently ordered
dish and cuisine labels, limits the history read and summary size, and excludes
cancelled orders, missing dish rows, and dishes that conflict with the user's
current saved diet or allergen restrictions. It sends labels and counts only;
descriptions and other users' orders are excluded. The summary is treated as
untrusted input. The current request has priority, saved restrictions remain
authoritative, and a cold-start user receives no invented memory. Memory never
updates the profile.

## G3: order status updates

The separately supervised simulator advances due orders under database row
locks and never advances cancelled orders. `/api/orders/events/` streams an
initial owner-scoped status snapshot and later changes. Events are identified
by order ID, status, and `status_updated_at`; reconnects send a current
snapshot, and the frontend deduplicates stable event IDs before updating My
Orders or the linked conversation. Nginx disables buffering and allows a long
read timeout on this route. The feed polls PostgreSQL; it is not a broker-backed
push bus, so its update delay follows the poll interval.

## Security decisions and trade-offs

- Django is the authority for identity, ownership, diet/allergen validation,
  pricing, order confirmation, and lifecycle transitions. The MCP process is
  stateless and HTTP-only.
- External and delegated MCP credentials have different signed scopes. Genie
  receives a narrow delegated credential; external evaluator credentials
  cannot be substituted for application-purpose credentials.
- Confirmation IDs are random, hashed at rest, short-lived, owner-bound, and
  consumed once. Human intent is established by the client's explicit
  confirmation interaction, not by possession of a preview ID.
- High-value approval is a separate application step. Where that step cannot
  be trusted through an external client, ordering fails closed.
- Nginx is the public edge. Django accepts forwarded HTTPS only from the
  configured proxy network; Uvicorn proxy-header parsing is disabled. Health
  responses do not expose configuration or secrets.
- The simulator and web processes are separate to avoid one worker per web
  replica. Database locks protect concurrent status updates and order
  mutations.
- Preference memory is computed on demand rather than stored, which avoids a
  second profile store but adds bounded database reads to recommendation
  context construction.

## Deployment architecture and limitations

`deploy/production/compose.yaml` describes Nginx, Django ASGI, MCP, a separate
simulator worker, and an external PostgreSQL service. Nginx serves React assets,
terminates TLS, and routes `/api`, `/admin`, `/health`, and `/mcp`. PostgreSQL
must be persistent and explicitly configured with TLS. Django does not apply
migrations on web startup; operators review and apply them as a release step.
The simulator has a separate restart policy and health check. Named static
files are shared read-only with Nginx.

The deployed application runs on AWS EC2 with RDS PostgreSQL, Docker Compose,
Nginx, and HTTPS. Production verification reports all four application
containers healthy and the Gemini integration working. The official catalogue
was imported into the production database with 120 restaurants and 3,000
dishes; its source files remain private and are excluded from Git. The public
application and MCP URLs are listed above.

Manual SSE acceptance starts Django through Uvicorn ASGI rather than the
development server command. Synthetic local commerce checks covered preview,
explicit confirmation, placement, eligible-order cancellation, simulator
progression, and authenticated SSE updates. Separately, production placement,
order tracking, cancellation preview, and the explicit cancellation
confirmation modal have been tested. The production information in this
section is operator-verified; it is not a claim that the offline intent suite
or a live-model accuracy evaluation passed.

Known limits and release gates:

- The recorded offline evaluation is mocked and had 19 passes, 18 failures,
  and 3 blocked/unobservable intents out of 40. Live model accuracy, token
  usage, latency, cost, and availability are unverified.
- Nutrition-specific constraints such as calorie or protein targets cannot be
  validated: the catalogue has no structured nutrition facts. Do not treat
  dish descriptions or model-generated estimates as verified nutrition data.
- Allergen checks use structured catalogue values, a known-data flag, and a
  limited set of normalized aliases. They cannot verify shared-kitchen
  cross-contact, supplier changes, or inaccurate/incomplete restaurant data.
  Users with severe allergies should confirm ingredients and cross-contact
  directly with the restaurant.
- Delivery estimates are approximate. Restaurant discovery uses available
  dish preparation estimates, while a multi-dish order preview uses the
  longest dish preparation time plus straight-line travel time. Real kitchen
  sequencing, traffic, and restaurant delays are not modeled, so estimates can
  differ between discovery, checkout, and actual delivery. Missing coordinates
  result in no ETA; the application does not invent one.
- The Compose production topology requires a deployment-provided PostgreSQL
  endpoint and TLS files. Base image digests, resource limits, backup/restore,
  monitoring, and secret-manager integration still need deployment-specific
  review.
- Production is deployed and the operator reports successful Gemini
  integration and the placement/tracking/cancellation flows described above.
  These checks do not establish model accuracy, general availability, or
  end-to-end success across all 40 intents. External high-value MCP ordering
  remains unavailable without a trusted separate-approval channel.
- The competition brief defines a saved profile budget and price filters, but
  does not require a hard checkout cap from the saved budget. The saved value
  and explicit `max_price` are per-dish catalogue filters. The order preview
  calculates subtotal, delivery fee, and final total, but neither the
  conversation nor MCP preview contract carries a separate total-order budget
  limit. An explicit full-order budget in chat is therefore not enforced as a
  checkout cap; users must review the displayed total before confirming.
- G3 polls PostgreSQL rather than using a durable message broker. A managed
  host must support long-lived SSE connections and disable proxy buffering for
  `/api/conversations/{id}/messages/stream/` and `/api/orders/events/`.
- The local Docker verification used temporary self-signed TLS and synthetic
  users/orders; it is separate from production. The official dataset is not
  included in this repository. Dedicated evaluator browser login details are
  provisioned separately and are not stored here.
