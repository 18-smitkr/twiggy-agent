# Twiggy Genie

Twiggy Genie is a food discovery and ordering application with a React chat
frontend, Django commerce and conversation APIs, and an authenticated MCP
Streamable HTTP server. Django owns user data, cart and order rules, and
confirmation. The model-facing agent can request tools, while consequential
actions remain subject to application-side approval and authorization.

**Production application:** [https://twiggy-ai-agent.duckdns.org](https://twiggy-ai-agent.duckdns.org)<br>
**Public MCP endpoint:** [https://twiggy-ai-agent.duckdns.org/mcp](https://twiggy-ai-agent.duckdns.org/mcp)

## Features

- Restaurant and menu discovery with cuisine and dietary filters.
- Authenticated cart, order preview, confirmation, tracking, and cancellation.
- Normal application checkout requires a non-empty saved delivery address;
  coordinates remain optional. The exact signed external evaluation scope
  preserves the synthetic evaluator workflow.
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
python -m uvicorn config.asgi:application --host 127.0.0.1 --port 8000 --no-proxy-headers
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
credentials. Production uses the configured Gemini integration, which has
been verified against the live application. That operational check does not
establish model accuracy, evaluation success rate, token usage, or cost. Keep
provider keys out of source files and reports.

## Docker setup

The production topology is defined in `deploy/production/compose.yaml` and
`deploy/production/nginx.conf`. It includes Django ASGI, MCP, Nginx-served
frontend, and a separately supervised order simulator. It expects an external
persistent PostgreSQL service and deployment TLS files; it does not bundle a
local PostgreSQL service. Copy `deploy/production/production.env.example` to
the ignored `production.env`, fill it using a secret manager or local test-only
values, and follow `deploy/production/README.md` for configuration, build,
migration review, and startup commands.

Production is deployed on AWS EC2 with Docker Compose, Nginx, HTTPS, and RDS
PostgreSQL. The four application containers (Django, MCP, frontend/Nginx, and
the order simulator) are reported healthy. The production database contains
the imported official catalogue (120 restaurants and 3,000 dishes); the source
dataset remains private and is excluded from Git. Live placement, order
tracking, cancellation preview, and the explicit cancellation confirmation
modal have been tested against production. See `ARCHITECTURE.md` for the
deployed topology and limitations. Local Docker validation is documented
separately from these production checks.

## MCP and evaluator access

The MCP endpoint is `http://127.0.0.1:8001/mcp` in local development and
`https://twiggy-ai-agent.duckdns.org/mcp` in production. The public evaluator token contract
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

### Test logins

Use this dedicated, verified, non-administrative demo account for browser
acceptance testing. These credentials are intended only for the demo and are
not production credentials.

- **Live application:** https://twiggy-ai-agent.duckdns.org
- **Email:** khushi1234@gmail.com
- **Username:** Khushi123
- **Demo-only password:** Happy@123

To sign in, open the live application, choose **Sign in**, enter the username
and demo-only password, then submit the form. The MCP evaluator token is
separate and cannot be used as a browser login.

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
python -m pytest -q --ignore=_pytest_tmp_m6 --ignore=_pytest_tmp_m65_verify
python manage.py check
python manage.py makemigrations --check --dry-run
```

The live OpenAI smoke test remains opt-in and is skipped by default; do not set
its approval flag for an offline regression run. Whole-tree pytest discovery
excludes only the two inaccessible scratch directories
`backend/_pytest_tmp_m6` and `backend/_pytest_tmp_m65_verify`; they contain no
tracked project source.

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

The report is a preserved result artifact, not a claim that this submission
reran the 40-case evaluator against a freshly prepared catalogue database.
It uses deterministic mocked inference and does not measure real-model task
accuracy, token usage, or cost. Production Gemini integration and production
commerce flows have been checked separately; those checks are not a live-model
40-intent evaluation. The official fixtures are primarily single-turn; use
the backend/MCP integration suites for multi-step order lifecycle coverage.

## Feature completion status

| Area | Status | Evidence / limitation |
| --- | --- | --- |
| Core commerce, confirmation, ownership, diet/allergen checks | Implemented | Backend and MCP regression coverage; live placement, tracking, cancellation preview, and cancellation confirmation modal have been tested in production. Saved-profile budget is per-dish guidance, not a hard checkout cap. |
| G1 progress streaming | Implemented | Deterministic provider-independent progress and local Nginx/MCP path verified. No model token streaming; production-specific G1 progress verification is not claimed here. |
| G2 delivered-order preference memory | Implemented | Owner-scoped, bounded, non-mutating preference tests. No separate production preference-memory acceptance result is claimed here. |
| G3 order status updates | Implemented | Authenticated SSE, simulator progression, reconnect IDs, and local proxy regression coverage; live order tracking has been tested in production. |
| Offline evaluation | Implemented | Mocked report only; 18 intents failed and 3 were unobservable in the recorded run. |
| Production Gemini integration | Operational | Live integration is working in the deployed application. This is not a model accuracy, token-usage, or cost evaluation. |
| Production deployment | Deployed | AWS EC2, RDS PostgreSQL, Docker Compose, Nginx, and HTTPS; all four application containers reported healthy. |

Manual SSE acceptance uses Uvicorn ASGI (`python -m uvicorn
config.asgi:application --host 127.0.0.1 --port 8000 --no-proxy-headers`), not
Django's development server command. See
[`MANUAL_ACCEPTANCE.md`](MANUAL_ACCEPTANCE.md) for isolated synthetic setup
and the verified commerce, cancellation, and automatic tracking flows.

## Known limitations

- The catalogue has no structured nutrition facts, so calorie, protein, or
  other nutrient targets cannot be verified. Do not treat estimates from dish
  descriptions as measured nutrition information.
- Allergen enforcement uses structured catalogue entries and a limited set of
  normalized aliases. It cannot establish shared-kitchen cross-contact,
  supplier changes, or whether restaurant-provided ingredient data is complete
  and current. For severe allergies, confirm ingredients and cross-contact
  directly with the restaurant.
- Delivery times are estimates. Restaurant discovery uses the fastest
  eligible dish preparation estimate; a multi-dish checkout estimate uses the
  longest dish preparation time plus straight-line travel time. Kitchen
  sequencing, traffic, and restaurant delays can make these estimates differ
  from each other and from actual delivery. Missing coordinates produce no
  ETA.
- Production is live and its reported flows have been tested, but continued
  availability through January 31, 2027 requires ongoing monitoring.

## Historical local pre-release verification record

The following test counts and container observations are historical local
validation results. They are not a fresh run for this documentation update.

The full backend application, MCP integration, evaluation, and dataset
loader suite completed with **593 passed, 1 skipped, and 35 subtests passed**.
Whole-directory pytest discovery was not used because only
the ignored scratch folders `backend/_pytest_tmp_m6` and
`backend/_pytest_tmp_m65_verify` are inaccessible; the explicit module command
above excludes those two paths. The single skipped case is the opt-in live
model smoke test; one bounded Gemini smoke request was separately performed
with one SDK attempt and a 15-second timeout. Django `check` and
`makemigrations --check --dry-run` passed with no pending migrations. The full pending-action
module was also run separately against isolated TLS PostgreSQL and completed
with **133 passed**, including all 15 concurrency cases. The MCP server suite
completed with **16 passed**. Frontend checks completed with **49 tests
passed**, lint, typecheck, and production build successful. Django system checks and
`makemigrations --check --dry-run` reported no issues or pending migrations.

The isolated local Docker run built the production app and web images, ran
PostgreSQL with TLS required by Django, applied all migrations, and reached
healthy state for Django, MCP, Nginx, PostgreSQL, and the simulator. Nginx
configuration syntax and `/health/live/` and `/health/ready/` through the
proxy passed. `manage.py check --deploy` emitted two advisories: SSL redirect
is performed by Nginx, and HSTS preload is not enabled. A one-sample idle
resource snapshot was approximately 76 MiB Django, 66 MiB MCP, 18 MiB Nginx,
52 MiB PostgreSQL, and 62 MiB simulator; these are local observations, not
production sizing benchmarks.

## AI usage log

- **ChatGPT planning and debugging:** used to discuss architecture, break work
  into implementation tasks, and diagnose reported application and deployment
  failures. Suggestions were reviewed against the source and test evidence.
- **Codex implementation and testing:** used to inspect and edit backend,
  frontend, MCP, evaluation, and deployment-related code; add and run targeted
  regression tests; and prepare documentation. Test counts above refer to
  named local runs, not unrun checks.
- **Human decisions and deployment:** the project owner set product and
  security requirements, reviewed changes, supplied production verification
  evidence, and performed/managed AWS EC2, RDS, Docker Compose, Nginx, HTTPS,
  and production acceptance work. AI did not provision the AWS services.
- **Gemini runtime:** Gemini is the configured live provider and its
  production integration is working. The offline evaluation uses deterministic
  mocked responses; the reported 19/37 task result is not Gemini accuracy.
  Real-model accuracy, token usage, and cost have not been measured.
