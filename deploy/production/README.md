# Production deployment foundation

This directory defines a container-based production topology. It is a
deployment foundation only; no public deployment, database migration, provider
request, or service purchase was performed while preparing it.

## Process architecture

```text
Internet (HTTPS)
       |
       v
Nginx edge proxy -- serves the built React app
       |-- /api/*, /admin/*, /health/* --> Django ASGI
       |-- /mcp -----------------------> authenticated MCP ASGI server

Django ASGI ---- persistent PostgreSQL
MCP ASGI ------- Django API over the application network
Order simulator - Django models / PostgreSQL, as a separate restarted worker
```

The proxy is the only service with published ports. It redirects HTTP to
HTTPS, terminates TLS, serves the frontend, and preserves the `/mcp` and
`/api/eval/token/` paths. The Django and MCP health endpoints return only
`ok`, `ready`, or `not_ready`; they never return configuration or exception
details. Readiness verifies database connectivity and that migrations are
applied. The worker has a process health check and starts only after Django is
ready.

The proxy has a fixed address on the application network. Django's
`TrustedProxyForwardedProtoMiddleware` accepts `X-Forwarded-Proto` only from
the configured proxy CIDR and only for a single `http` or `https` value.
Uvicorn proxy-header parsing is disabled so the proxy's TCP address remains
available for that check. Do not broaden the trusted CIDR or publish the
Django/MCP container ports.

## Required environment

Copy `production.env.example` to the ignored local file `production.env` and
provide real values from the deployment secret/configuration manager. Required
values include:

- A persistent `DJANGO_SECRET_KEY` of at least 50 characters.
- `DJANGO_ALLOWED_HOSTS`, including the public host and the internal `django`
  service host used by MCP, plus loopback for container health checks.
- `PUBLIC_HOST`, the exact public DNS name. Nginx rejects unknown Host headers
  and redirects HTTP to this fixed host rather than reflecting the request Host.
- HTTPS-only `DJANGO_CSRF_TRUSTED_ORIGINS`.
- Explicit PostgreSQL `DB_ENGINE`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`,
  `DB_HOST`, and `DB_PORT`. Production requires `DB_SSLMODE=require` unless
  the database operator documents a stronger transport configuration.
- The public HTTPS MCP resource URL and read-only TLS certificate/key paths.

`DJANGO_ENV=production`, `DJANGO_DEBUG=false`, and local evaluation
provisioning disabled are set by Compose. Production settings reject missing
secrets, SQLite selection/fallback, empty host/origin lists, debug mode, and
local evaluation provisioning. The public `/api/eval/token/` contract remains
available and retains its existing throttle; it is distinct from the
local-only provisioning switch.

Provider variables are forwarded only to Django. Set `MODEL_PROVIDER` to
`gemini` or `openai`, and supply the selected provider's key through the
deployment secret/configuration manager (`GEMINI_API_KEY` or
`OPENAI_API_KEY`). Gemini defaults to `gemini-3.5-flash-lite`; OpenAI requires
an explicit `OPENAI_MODEL`. The keys are not forwarded to MCP or the order
simulator. Empty keys do not prevent health checks from starting, but chat
requests fail with a sanitized `provider_configuration_failed` diagnostic.
One bounded live Gemini smoke request succeeded in the isolated local stack;
this does not establish general availability, inference accuracy, latency,
token usage, or cost. OpenAI was not tested. Infrastructure health checks do
not claim model readiness.

The image installs the exact pins in `backend/requirements-production.lock`,
which includes runtime dependencies for Django and the MCP process and omits
test-only dependencies. Frontend dependencies use the committed npm lockfile.
The Dockerfile uses version tags for base images; pin reviewed image digests
before a production release.

## Build and start

From `deploy/production`, after the environment file and TLS files have been
prepared:

```powershell
docker compose --env-file production.env -f compose.yaml config --quiet
docker compose --env-file production.env -f compose.yaml build
```

Apply schema changes explicitly after reviewing the migration plan; the web
container does not migrate the database on startup:

```powershell
docker compose --env-file production.env -f compose.yaml run --rm django python manage.py showmigrations --plan
docker compose --env-file production.env -f compose.yaml run --rm django python manage.py migrate --noinput
docker compose --env-file production.env -f compose.yaml up -d
docker compose --env-file production.env -f compose.yaml ps
```

## Official catalogue import

The official catalogue is private and excluded from Git and the application
image. Transfer it to the EC2 host over an approved secure channel; do not put
it in the build context, image, or source repository. From this directory,
point `OFFICIAL_DATASET_DIR` at the private directory containing the expected
official files. Validate first; the dry run makes no database changes:

```bash
test -d "$OFFICIAL_DATASET_DIR"
docker compose --env-file production.env -f compose.yaml run --rm \
  -v "$OFFICIAL_DATASET_DIR:/app/dataset/official:ro" \
  django python manage.py import_official_dataset --dry-run
```

Back up PostgreSQL and review the dry-run counts before the transactional
upsert. This command does not delete unrelated catalogue rows:

```bash
docker compose --env-file production.env -f compose.yaml run --rm \
  -v "$OFFICIAL_DATASET_DIR:/app/dataset/official:ro" \
  django python manage.py import_official_dataset --apply
```

Run the 40-intent mocked evaluation only in its dedicated local evaluation
database, never against the production database. The exact isolation settings
and command are documented in `backend/evaluations/README.md`. Mocked results
are not live-model accuracy results.

## Public acceptance after startup

After `docker compose ps` reports every service healthy, check the public
HTTPS readiness endpoint and use an authenticated MCP client with a synthetic
evaluation account to exercise all eight tools. Verify one synthetic order's
status event through `/api/orders/events/`, its owner isolation, reconnection,
and simulator progression. Finally, submit a chat recommendation request to
verify actual G1 progress events; this requires the selected provider key to
be configured. Do not use a real customer order for acceptance testing.

The simulator is an independent Compose service using
`python manage.py simulate_order_status --interval ...` and `restart:
unless-stopped`; it is not run inside Django web workers. Existing synthetic
tests cover its `--once` startup and status transitions. Do not run a simulator
smoke command against real orders.

The Django readiness check is `GET /health/ready/`; liveness is
`GET /health/live/`. MCP has corresponding `/health/ready/` and
`/health/live/` routes. Readiness responses are deliberately generic. Check
container status and operator-controlled logs for diagnostics; never include
database passwords, bearer tokens, provider keys, or execution grants in logs.

## Remaining release gates

- Choose and review immutable digests for the Python, Node, and Nginx base
  images, and review container resource limits, backup/restore, monitoring, and
  secret-manager integration for the target platform.
- Provide a real PostgreSQL endpoint and deploy-specific host/origin/TLS
  values. No deployment database or network endpoint was inspected here.
- Decide separately whether to enable live model inference; this foundation
  deliberately supplies no provider key and has no evidence of live model
  availability or accuracy.
- High-value external MCP orders still fail closed because the public MCP
  contract has no trusted separate-approval channel.
