# Local application evaluation credentials

`python manage.py provision_local_evaluation_app` creates a fresh evaluation
user and emits one short-lived application-purpose access token to stdout. The
helper is available to trusted Django code; this management command is its only
operator interface. The token uses the normal `SIMPLE_JWT` access lifetime and
does not create or return a refresh token. Evaluation users receive unusable
passwords and are isolated from one another.

Provisioning is disabled unless all three conditions hold:

- `LOCAL_EVALUATION_APP_CREDENTIALS_ENABLED=true`
- `DJANGO_DEBUG=true`
- `LOCAL_EVALUATION_DATABASE_NAME` exactly matches the active database name

Point Django at a dedicated, non-production SQLite database or a PostgreSQL
database on the local machine. For PostgreSQL, set `DB_NAME` to its dedicated
database name and set `LOCAL_EVALUATION_DATABASE_NAME` to the same value before
opting in. The command rejects remote PostgreSQL hosts. Do not use this command
against production data. For example, from PowerShell in `backend` with a local
PostgreSQL evaluation database:

```powershell
$env:DJANGO_DEBUG = "true"
$env:DB_NAME = "twiggy_evaluation_local"
$env:DB_USER = "<local evaluation database user>"
$env:DB_PASSWORD = "<local evaluation database password>"
$env:DB_HOST = "127.0.0.1"
$env:LOCAL_EVALUATION_DATABASE_NAME = $env:DB_NAME
$env:LOCAL_EVALUATION_APP_CREDENTIALS_ENABLED = "true"
python manage.py migrate
python manage.py provision_local_evaluation_app --profile-json '{"diet":"veg","allergens":["peanuts"],"city":"Bengaluru","budget":"500.00","address":"<evaluation delivery address>"}'
```

The JSON profile accepts `diet`, `allergens`, `city`, and `budget`, plus
optional `first_name`, `last_name`, `phone_number`, `address`,
`delivery_latitude`, and `delivery_longitude`. The command prints only the
credential. Treat its stdout as secret: capture it only in the authorized local
evaluation runner, and do not paste it into logs, reports, conversation content,
or source control.

The public `POST /api/eval/token/` endpoint remains separate. It still creates a
fresh user and returns an independently short-lived MCP-purpose credential;
that credential cannot approve or confirm an application order workflow.

## Offline mocked evaluation runner

`python manage.py run_offline_evaluation` targets all 40 file-backed intents.
The deterministic provider receives the intent text and profile, but never the
`expect` object. The scorer receives the expectations separately and checks
persisted Django state plus authoritative in-process MCP results. The runner
uses a fresh synthetic user and conversation per intent. It does not reset or
delete database rows, and it never writes to the dataset files.

The command fails closed unless all of these hold: `DJANGO_DEBUG=true`,
`LOCAL_EVALUATION_APP_CREDENTIALS_ENABLED=true`, the active database name
exactly matches `LOCAL_EVALUATION_DATABASE_NAME`, that name starts with
`twiggy_evaluation_`, and the database is local SQLite or local PostgreSQL.
The official restaurant and dish IDs must already be present in that database.
The runner will not import the catalogue or create/migrate/reset a database.

Example PowerShell configuration (use credentials only in local environment
variables; do not put them in a report or source file):

```powershell
$env:DJANGO_DEBUG = "true"
$env:DB_NAME = "twiggy_evaluation_local"
$env:DB_HOST = "127.0.0.1"
$env:LOCAL_EVALUATION_DATABASE_NAME = $env:DB_NAME
$env:LOCAL_EVALUATION_APP_CREDENTIALS_ENABLED = "true"
python manage.py run_offline_evaluation --output-dir "$env:LOCALAPPDATA\Twiggy\evaluation-reports"
```

Create and migrate that dedicated local database, then intentionally load the
official catalogue into it using the existing `import_official_dataset
--apply` command before running the evaluator. Never point these settings at a
development or production database. The report includes per-intent status and
failure codes, pass/fail/blocked/skipped denominators, constraint checks and
violations, average tool calls, and measured application/MCP time. It omits
intent text, model output, catalogue records, credentials, and personal data.
For mocked inference, model latency, token usage, and live cost are `N/A`.

MCP latency is measured around each actual `tools/call` client operation; that
operation also performs the existing tool-schema discovery. Application
latency measures the full conversation message HTTP request. Neither is model
latency. The task success rate denominator is `passed + failed`; blocked and
skipped cases are reported separately and never count as passes. The command
labels all output as a mocked end-to-end application evaluation, not live-model
task success. Real model evaluations require a separate, explicitly approved
run and remain unverified by this offline runner.

The runner requires at least 25 scored cases. If fewer than 25 can be scored,
the report is marked incomplete and the command does not present the run as a
completed evaluation. Current fixtures are single-turn inputs; they do not
provide official multi-turn tracking/cancellation transcripts. Existing API,
order, and MCP integration tests remain the evidence for those workflows until
separate multi-turn mock scenarios are added.

For a new local SQLite evaluation database in PowerShell, use a dedicated file
under the temporary directory. This creates a new database and imports the
official catalogue into that database only; it does not reset or target the
development database:

```powershell
$evalPath = Join-Path $env:TEMP ("twiggy_evaluation_" + [guid]::NewGuid().ToString("N") + ".sqlite3")
$env:DJANGO_DEBUG = "true"
$env:DB_NAME = ""
$env:LOCAL_EVALUATION_SQLITE_PATH = $evalPath
$env:LOCAL_EVALUATION_DATABASE_NAME = $evalPath
$env:LOCAL_EVALUATION_APP_CREDENTIALS_ENABLED = "true"
python manage.py migrate --noinput
python manage.py import_official_dataset --apply
python manage.py run_offline_evaluation
```

The evaluation database name must match Django's active SQLite path exactly.
Keep these environment settings local and unset them after the run. The runner
does not delete the database or its synthetic evaluation rows.

Per-intent reports include only allowlisted tool names and safe persisted-state
flags (for example, pending-action status and whether an order was created);
tool arguments and result payloads are never reported. Failure classes
separately identify actual safety violations, constraint violations, incomplete
tasks, mock limitations, and unobservable expectations. A cause is classified
as `SAFETY_VIOLATION` only when an authoritative safety check fails. It is
classified as `MOCK_LIMITATION` only when a safe, allowlisted mock diagnostic
code is present and the failed checks are task checks. A blocked check is
`UNOBSERVABLE_EXPECTATION`, never a pass. Other failures are `UNCLASSIFIED`;
the runner does not infer an application defect or mock limitation from a
failure status alone. Current deterministic mock scenarios do not emit a
limitation code, so their incomplete tasks remain unclassified unless further
diagnostic evidence is added.

Task success uses `passed + failed` as its denominator; blocked and skipped
cases are excluded. Each average reports its own denominator: records with a
measured tool-call count, application latency, or MCP latency. A blocked
scenario can contribute to an average if that metric was measured. Mocked
model latency, token usage, and live-model cost remain `N/A`; real-model
accuracy and cost are unverified.

The Phase 2 baseline is preserved unchanged in
`reports/offline-evaluation-phase2-baseline.json` and `.md`; its schema 1
results do not contain cause classifications or explicit metric-denominator
fields. Do not interpret missing baseline fields as zero or compare them as if
they were measured. Current schema 2 runs write only
`offline-evaluation.json` and `.md`; they do not overwrite the historical
baseline.
