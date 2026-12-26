# Final manual acceptance checklist

This runbook uses a dedicated SQLite file under `%TEMP%` and synthetic
catalogue rows. It does not import the official catalogue or touch the normal
development database. Change the dated database filename below if that file
already exists; do not delete an existing file to make the commands work.

Chat verification uses the deterministic mocked provider in the existing
integration test. The local web server is deliberately started with blank
provider keys. Do not submit a chat message through the running UI: that server
does not have a runtime mock-provider switch, and the test command below is the
safe way to verify chat without a live provider request.

## Start the isolated local application

### Terminal 1: Django and synthetic catalogue

```powershell
cd C:\Users\sumit\Twiggy\backend
.\.venv\Scripts\Activate.ps1
$env:DJANGO_ENV = 'development'
$env:DJANGO_DEBUG = 'true'
$env:DB_NAME = ''
$env:LOCAL_EVALUATION_SQLITE_PATH = Join-Path $env:TEMP 'twiggy-manual-acceptance-2026-12-27-final.sqlite3'
if (Test-Path -LiteralPath $env:LOCAL_EVALUATION_SQLITE_PATH) { throw 'Choose a different new acceptance database filename; no existing file was changed.' }
$env:MODEL_PROVIDER = 'gemini'
$env:GEMINI_API_KEY = ''
$env:OPENAI_API_KEY = ''
python manage.py migrate --noinput
@'
from decimal import Decimal
from restaurants.models import Restaurant
from menu.models import Dish

restaurant = Restaurant.objects.create(
    external_id="SYNTHETIC-ACCEPTANCE-R1",
    name="Acceptance Kitchen",
    city="Bengaluru",
    cuisine="South Indian",
    rating=Decimal("4.50"),
    is_open=True,
    price_band=1,
)
Dish.objects.create(
    external_id="SYNTHETIC-ACCEPTANCE-D1",
    restaurant=restaurant,
    name="Synthetic Lentil Bowl",
    cuisine="South Indian",
    is_veg=True,
    contains_egg=False,
    is_jain_friendly=True,
    allergens=[],
    allergens_known=True,
    spice_level="Mild",
    price=Decimal("45.00"),
    prep_time_minutes=10,
    is_available=True,
)
Dish.objects.create(
    external_id="SYNTHETIC-ACCEPTANCE-D2",
    restaurant=restaurant,
    name="Synthetic Peanut Bowl",
    cuisine="South Indian",
    is_veg=True,
    contains_egg=False,
    is_jain_friendly=False,
    allergens=["peanuts"],
    allergens_known=True,
    spice_level="Mild",
    price=Decimal("35.00"),
    prep_time_minutes=10,
    is_available=True,
)
Dish.objects.create(
    external_id="SYNTHETIC-ACCEPTANCE-D3",
    restaurant=restaurant,
    name="Synthetic Chicken Bowl",
    cuisine="South Indian",
    is_veg=False,
    contains_egg=False,
    is_jain_friendly=False,
    allergens=[],
    allergens_known=True,
    spice_level="Medium",
    price=Decimal("65.00"),
    prep_time_minutes=12,
    is_available=True,
)
print("Synthetic acceptance restaurant and dishes are ready.")
'@ | python manage.py shell
python -m uvicorn config.asgi:application --host 127.0.0.1 --port 8000 --no-proxy-headers
```

### Terminal 2: local MCP server

Use the same temporary database path and blank provider values for consistency.

```powershell
cd C:\Users\sumit\Twiggy\mcp-server
$env:DB_NAME = ''
$env:LOCAL_EVALUATION_SQLITE_PATH = Join-Path $env:TEMP 'twiggy-manual-acceptance-2026-12-27-final.sqlite3'
$env:GEMINI_API_KEY = ''
$env:OPENAI_API_KEY = ''
$env:DJANGO_API_BASE_URL = 'http://127.0.0.1:8000'
$env:MCP_PUBLIC_URL = 'http://127.0.0.1:8001/mcp'
..\backend\.venv\Scripts\python.exe -m uvicorn server:app --host 127.0.0.1 --port 8001
```

### Terminal 3: frontend

```powershell
cd C:\Users\sumit\Twiggy\frontend
npm.cmd run dev -- --host 127.0.0.1
```

Open `http://127.0.0.1:5173`. Register a synthetic account using an
`example.invalid` email and a test-only password. Set diet to vegetarian,
allergen to peanuts, and saved budget to ₹50 per dish. Keep these test values
local.

### Terminal 4: optional accelerated order simulator

Start this only after placing a synthetic test order that you want to watch
progress. It advances local synthetic orders quickly; keep the simulator
stopped while checking cancellation eligibility.

```powershell
cd C:\Users\sumit\Twiggy\backend
.\.venv\Scripts\Activate.ps1
$env:DB_NAME = ''
$env:LOCAL_EVALUATION_SQLITE_PATH = Join-Path $env:TEMP 'twiggy-manual-acceptance-2026-12-27-final.sqlite3'
$env:ORDER_SIMULATOR_INTERVAL_SECONDS = '2'
$env:ORDER_PLACED_AFTER_SECONDS = '1'
$env:ORDER_ACCEPTED_AFTER_SECONDS = '1'
$env:ORDER_PREPARING_AFTER_SECONDS = '1'
$env:ORDER_OUT_FOR_DELIVERY_AFTER_SECONDS = '1'
python manage.py simulate_order_status --interval 2
```

## Acceptance checklist

1. **Saved and explicit per-dish price filters:** confirm the ₹45 synthetic
   bowl appears with the ₹50 saved budget. Confirm the ₹65 bowl is absent for
   price and diet reasons. Set a lower `max_price` through the API/MCP search
   and confirm the stricter per-dish limit wins. Verify changing a browse
   dietary filter does not change the saved profile.
2. **Allergen and diet guardrails:** with vegetarian and peanut restrictions,
   confirm the peanut and chicken dishes cannot be added. Attempting a direct
   add by dish ID should still be rejected by the backend restrictions.
3. **Cart arithmetic:** add quantity 2 of the ₹45 synthetic bowl. Confirm the
   cart subtotal is ₹90. Preview the order and verify it displays the server
   subtotal, configured delivery charge, and final payable total. This test
   does not expect the saved per-dish budget to cap the full cart total.
4. **Confirmation and stale preview:** place a low-value synthetic order only
   after reviewing and explicitly confirming the preview. For a separate
   preview, change the dish price or configured delivery fee before confirming;
   confirm the stale preview is rejected and a fresh preview is required.
5. **High-value approval:** run the existing high-value test cases; verify
   approval updates the preview but does not place the order until the separate
   final confirmation succeeds.
6. **Cancellation:** with the simulator stopped, cancel an owned order in an
   eligible state through the normal confirmation UI. Verify the order is
   cancelled and cannot be cancelled twice. Confirm another account cannot
   access it.
7. **G1 deterministic chat and real local MCP integration:** from a separate
   backend terminal, run the command below. It creates a synthetic test
   database, uses a deterministic mocked provider, invokes the in-process MCP
   server and checks the streamed conversation. No provider key or live model
   request is used.
8. **External MCP price filters:** obtain an MCP-purpose test credential with
   `POST http://127.0.0.1:8000/api/eval/token/` using only synthetic profile
   values (`diet=veg`, `allergens=[]`, `city=Bengaluru`, `budget=100.00`), then
   use MCP Inspector at `http://127.0.0.1:8001/mcp`. Discover all eight tools
   and call `search_restaurants` and `get_menu` with `max_price=50`. The ₹45
   dish may appear and the ₹65 dish must not. Keep the short-lived token in
   the local Inspector session only; do not save it in a file or screenshot.
9. **G3 notifications:** place another synthetic order, start Terminal 4, and
   confirm My Orders updates through the lifecycle. Reconnect and confirm
   events are not duplicated. Use the existing order-stream tests for owner
   isolation and replay behavior.
10. **Simulator isolation:** stop the simulator and web processes with `Ctrl+C`.
   Leave the isolated temporary database intact; do not point cleanup commands
   at a development or production database.

## Locally verified workflows

The following workflows have been manually exercised with synthetic users,
catalogue rows, carts, and orders in the isolated local environment above:

- Commerce: discover a synthetic restaurant and menu, add a compatible dish,
  review the calculated cart and order preview, and place the order after the
  separate explicit confirmation.
- Cancellation: cancel an owned order while it is in an eligible state. The
  backend records `CANCELLED`; the UI shows a cancellation-specific
  confirmation and does not show the placement success modal, delivery ETA, or
  active delivery timeline.
- Automatic tracking: run the separate order simulator and observe backend
  lifecycle updates in My Orders through authenticated SSE. Reconnecting does
  not repeat already delivered status notifications. Cancelled orders do not
  advance.

These results cover only the local synthetic environment. They do not verify
public deployment, managed-host behavior, or live model responses.

Deterministic chat command, from a fresh PowerShell terminal:

```powershell
cd C:\Users\sumit\Twiggy\backend
.\.venv\Scripts\Activate.ps1
$env:DB_NAME = ''
$env:LOCAL_EVALUATION_SQLITE_PATH = Join-Path $env:TEMP ("twiggy-chat-mock-" + [guid]::NewGuid().ToString('N') + '.sqlite3')
$env:MODEL_PROVIDER = 'gemini'
$env:GEMINI_API_KEY = ''
$env:OPENAI_API_KEY = ''
python -m pytest -q conversations\api_tests.py::test_streaming_with_deterministic_provider_calls_real_local_mcp_asgi
```

Expected result: `1 passed`. This test's synthetic Django database and provider
mock are isolated from the running local application database.

## Budget scope

The saved profile budget and `max_price` are per-dish catalogue filters. The
competition brief does not require a hard checkout cap from the saved default.
Order preview and placement calculate and protect the actual subtotal, delivery
charge, and final total, but the current conversation and MCP preview contracts
do not carry a separate full-order budget. Always review the displayed final
total before confirming an order.
