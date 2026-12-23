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
