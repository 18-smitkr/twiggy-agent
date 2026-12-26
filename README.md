# Twiggy Genie

Twiggy Genie is a food discovery and ordering application with a React chat
frontend, Django commerce and conversation APIs, and an authenticated MCP
Streamable HTTP server. Django owns user data, cart and order rules, and
confirmation. The model-facing agent can request tools, while consequential
actions remain subject to application-side approval and authorization.

## Features

- Restaurant and menu discovery with cuisine and dietary filters.
- Authenticated cart, order preview, confirmation, tracking, and cancellation.
- Genie chat with saved profile restrictions and bounded memory from the
  authenticated user's delivered orders.
- G1 incremental application progress and safe tool activity over SSE. This
  streams actual progress events and then a completed assistant response; it
  does **not** stream model tokens.
- G2 preference memory derived from the user's own delivered orders. Current
  requests and saved diet/allergen restrictions take precedence; memory never
  writes to the profile.
- G3 authenticated order status notifications over SSE, scoped to the user.
- A separate order simulator process for automatic order lifecycle transitions.
- An offline evaluation runner with deterministic mocked inference and
  sanitized reporting.

## Local setup

Requirements: Windows PowerShell (commands below), Python 3.11+, Node.js/npm
matching the committed lockfile, and Git. PostgreSQL is optional for ordinary
local development; Django uses local SQLite when `DB_NAME` is empty. Evaluation
and production use require explicitly isolated/configured databases.

```powershell
cd C:\Users\sumit\Twiggy
Copy-Item backend\.env.example backend\.env
cd backend
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py runserver 127.0.0.1:8000
```

In another terminal, start the MCP server and frontend:

```powershell
cd C:\Users\sumit\Twiggy\mcp-server
..\backend\.venv\Scripts\Activate.ps1
python server.py
```

```powershell
cd C:\Users\sumit\Twiggy\frontend
npm ci
npm run dev
```

The local UI is served by Vite (normally `http://localhost:5173`); Django is
normally `http://127.0.0.1:8000`. Set only local, synthetic configuration in
ignored environment files. `backend/.env.example` has placeholders, not usable
credentials. The current default provider setting is Gemini with model name
`gemini-3.5-flash-lite`; no live provider request was made for this audit, and
live availability, accuracy, latency, and cost remain unverified. Keep provider
keys out of source files and reports.

## Docker setup

The production topology is defined in `deploy/production/compose.yaml` and
`deploy/production/nginx.conf`. It includes Django ASGI, MCP, Nginx-served
frontend, and a separately supervised order simulator. It expects an external
persistent PostgreSQL service and deployment TLS files; it does not bundle a
local PostgreSQL service. Copy `deploy/production/production.env.example` to
the ignored `production.env`, fill it using a secret manager or local test-only
values, and follow `deploy/production/README.md` for configuration, build,
migration review, and startup commands.

The current pre-release audit built both images and ran an isolated stack with
a dedicated PostgreSQL TLS test volume, synthetic test data, and ports bound
only to `127.0.0.1:18080` and `127.0.0.1:18443`. Nginx syntax and health checks
passed. G1 progress and G3 status updates were observed through Nginx, and the
MCP workflow was exercised through the same proxy. No cloud service or live AI
provider was used. See `ARCHITECTURE.md` for the verification scope and
remaining deployment gates.

## MCP and evaluator access

The MCP endpoint is `http://127.0.0.1:8001/mcp` in local development and
`/mcp` behind the production Nginx route. The public evaluator token contract
is `POST /api/eval/token/`. The server exposes these eight tools:

1. `search_restaurants`
2. `get_menu`
3. `add_to_cart`
4. `view_cart`
5. `preview_order`
6. `place_order`
7. `track_order`
8. `cancel_order`

For safe local evaluator/demo access, use the public token endpoint with a
fresh synthetic account and test-only data. It creates a short-lived,
MCP-purpose token; it is not an application confirmation or high-value
approval credential. Local application-evaluation provisioning is a separate
opt-in command and is disabled unless debug mode, its explicit enable flag,
and an exact dedicated local evaluation database match are all present. See
`backend/evaluations/README.md`. Never point that command at development or
production data. External high-value MCP placement fails closed when a trusted
separate approval channel is not available.

## Budget behavior

The saved profile setting is a **per-dish** budget. Restaurant search and menu
filters apply it alongside any explicit `max_price` filter, using the tighter
per-dish value. The competition brief does not require this saved preference to
be a hard checkout cap. Cart and order preview still calculate quantity-based
subtotal, delivery charge, and final payable total; confirmation protects that
snapshot against later cart, price, or fee changes. The conversation and MCP
preview contracts do not carry a separate total-order-budget limit, so an
explicit request such as “keep the full order under ₹X” is not enforced as a
checkout cap. Review the displayed final total before confirming.

See [MANUAL_ACCEPTANCE.md](MANUAL_ACCEPTANCE.md) for isolated local startup
commands, synthetic fixtures, and the final acceptance checklist. Chat is
verified with a deterministic mocked provider; local server commands leave
provider keys blank and should not be used to send a real model request.

## Simulator and tests

Run the simulator separately from Django and MCP. From `backend` in a second
terminal:

```powershell
python manage.py simulate_order_status --interval 15
```

For one pass over currently due synthetic orders:

```powershell
python manage.py simulate_order_status --once
```

Backend application, evaluation, and MCP-facing regression tests run from
`backend` with the project virtual environment:

```powershell
python -m pytest -q accounts\tests.py cart\tests.py config\deployment_tests.py conversations\api_tests.py conversations\pending_action_tests.py conversations\tests.py evaluations\tests.py genie\agent_tests.py genie\mcp_client_tests.py genie\model_adapters_tests.py genie\preferences_tests.py genie\tests.py genie\test_openai_live_smoke.py menu\tests.py orders\tests.py restaurants\api_tests.py restaurants\tests.py test_official_dataset.py
python manage.py check
python manage.py makemigrations --check --dry-run
```

The live OpenAI smoke test remains opt-in and is skipped by default; do not set
its approval flag for an offline regression run. The two ignored pytest
scratch directories that cannot be traversed in this environment are
`backend/_pytest_tmp_m6` and `backend/_pytest_tmp_m65_verify`; discovery rooted
at the entire backend tree fails only when it tries to collect those
inaccessible folders. The explicit test-file command above excludes those
directories. They do not contain tracked project source.

Frontend checks, from `frontend`:

```powershell
npm test
npm run lint
npm run typecheck
npm run build
```

MCP server tests, from `mcp-server`:

```powershell
..\backend\.venv\Scripts\python.exe -m pytest -q tests
```

## Offline evaluation results and limits

The latest sanitized report is `backend/evaluations/reports/offline-evaluation.md`.
It is a **mocked end-to-end application evaluation**, not live-model task
success. Its recorded run covers 40 intents: 37 attempted (19 passed, 18
failed), 3 blocked/unobserved, and 0 skipped. Task success is 19/37 = 51.4%.
Average actual tool calls are 1.73 (n=40); application latency is 376.18 ms
(n=40); measured MCP latency is 266.41 ms (n=40). Mocked model latency, model
tokens, and live cost are N/A. Cause labels and unobservable expectations are
reported separately; a blocked check is not a pass. The historical Phase 2
baseline remains in its separate report and is not overwritten.

The report is a preserved result artifact, not a claim that this audit reran
the 40-case evaluator against a freshly prepared catalogue database. Real
model accuracy and cost, live inference availability, public hosting,
container startup, and streaming through an actual deployed proxy are not
verified. The current official fixtures are primarily single-turn; use the
backend/MCP integration suites for multi-step order lifecycle coverage.

## Feature completion status

| Area | Status | Evidence / limitation |
| --- | --- | --- |
| Core commerce, confirmation, ownership, diet/allergen checks | Implemented | Backend and MCP regression tests. Synthetic manual placement and eligible-order cancellation were verified; cancellation has its own success state. Saved-profile budget is per-dish guidance, not a hard checkout cap. |
| G1 progress streaming | Implemented | Deterministic adapter and actual local Nginx/MCP route verified. No model token streaming. |
| G2 delivered-order preference memory | Implemented | Owner-scoped, bounded, non-mutating preference tests. |
| G3 order status notifications | Implemented | Authenticated SSE, simulator progression, reconnect IDs, local Nginx path, and synthetic My Orders updates verified. Cloud deployment remains unverified. |
| Offline evaluation | Implemented | Mocked report only; 18 intents failed and 3 were unobservable in the recorded run. |
| Live model evaluation | Unverified | No live model request or real-model accuracy/cost measurement. |
| Local production Docker stack | Verified locally | Images, TLS PostgreSQL migrations, service health, Nginx, G1, G2, G3, and MCP were exercised with synthetic data. Cloud deployment remains unverified. |

Manual SSE acceptance uses Uvicorn ASGI (`python -m uvicorn
config.asgi:application --host 127.0.0.1 --port 8000 --no-proxy-headers`), not
Django's development server command. See
[`MANUAL_ACCEPTANCE.md`](MANUAL_ACCEPTANCE.md) for isolated synthetic setup
and the verified commerce, cancellation, and automatic tracking flows.

## Local pre-release verification record

The explicit backend application, MCP integration, evaluation, and dataset
loader regression modules most recently completed with **574 passed, 1
skipped, and 32 subtests passed**. Whole-directory pytest discovery was not used because only
the ignored scratch folders `backend/_pytest_tmp_m6` and
`backend/_pytest_tmp_m65_verify` are inaccessible; the explicit module command
above excludes those two paths. The single skipped case is the opt-in live
model smoke test; no live provider request was made. The full pending-action
module was also run separately against isolated TLS PostgreSQL and completed
with **133 passed**, including all 15 concurrency cases. The MCP server suite
completed with **16 passed**. Frontend checks completed with **46 tests
passed**, lint, typecheck, and production build successful. Django system checks and
`makemigrations --check --dry-run` reported no issues or pending migrations.

The isolated Docker run built the production app and web images, ran
PostgreSQL with TLS required by Django, applied all migrations, and reached
healthy state for Django, MCP, Nginx, PostgreSQL, and the simulator. Nginx
configuration syntax and `/health/live/` and `/health/ready/` through the
proxy passed. `manage.py check --deploy` emitted two advisories: SSL redirect
is performed by Nginx, and HSTS preload is not enabled. A one-sample idle
resource snapshot was approximately 76 MiB Django, 66 MiB MCP, 18 MiB Nginx,
52 MiB PostgreSQL, and 62 MiB simulator; these are local observations, not
production sizing benchmarks.

## AI usage log

- Product runtime: the Genie agent can use the configured provider adapter and
  call the application’s MCP tools. The checked-in example selects Gemini;
  OpenAI remains configurable. No provider request was made for this audit,
  and live provider behavior is unverified.
- Offline evaluation: deterministic mocked provider responses are used. The
  scorer is separate from the mock expectations; mock results are not
  represented as live AI results.
- Development assistance: Codex assisted with repository implementation and
  review work in this session, including the G1/G2/G3 and deployment-related
  audit/documentation tasks. All reported test evidence is from named local
  commands; no cloud service was accessed.
