# Order confirmation and status simulator

## Preview and high-value approval contract

Genie must show the full response from `POST /api/orders/preview/` and ask the user to confirm the displayed order.

For a total at or below `ORDER_HIGH_VALUE_THRESHOLD` (default `2000.00`), the preview response contains a one-use `confirmation_id`. Submit it to `POST /api/orders/place/` only after the user confirms the preview.

For an order above the threshold, the first preview returns `approval_required: true`, `high_value_approved: false`, `confirmation_id: null`, and a `preview_fingerprint`. Genie must explicitly ask the user to approve the displayed high-value order. If the user says yes, Genie calls preview again with `{"approve_high_value": true, "preview_fingerprint": "<fingerprint from first preview>"}`. The server issues a usable confirmation ID only if that fingerprint still matches the current cart, prices, restrictions, restaurant availability, and delivery address. If anything changed, Genie must show a fresh preview and ask again. If the user declines, do not place the order. This is the required "Ask User: YES?" gate; placement itself never bypasses it.

```http
POST /api/orders/preview/
Authorization: Bearer <access token>
Content-Type: application/json

{}
```

```http
POST /api/orders/preview/
Authorization: Bearer <access token>
Content-Type: application/json

{"approve_high_value": true, "preview_fingerprint": "<fingerprint from first preview>"}
```

The preview also returns the stored profile delivery address, nullable delivery coordinates, `estimated_delivery_minutes`, the restaurant `external_id`, and each item's dish `external_id`. ETA is calculated by Django only when both user coordinates and restaurant coordinates exist. For a multi-dish cart, this implementation uses the longest dish preparation time plus the existing travel estimate; the competition dataset documentation does not specify aggregation semantics. Missing coordinates yield a null ETA.

After the final confirmation ID is issued:

```http
POST /api/orders/place/
Authorization: Bearer <access token>
Content-Type: application/json

{"confirmation_id": "<confirmation ID from preview>"}
```

The server stores only a SHA-256 hash of the random confirmation ID. It expires after `ORDER_CONFIRMATION_TTL_SECONDS` (default 600), can be consumed once, and is rejected if the cart fingerprint, user restrictions, delivery address or coordinates, ETA inputs, availability, restaurant status, dish identity, or current prices changed. Placement uses the confirmation's address, coordinate, and ETA snapshots.

## Order status simulator

Run one due-transition pass:

```powershell
python manage.py simulate_order_status --once
```

Run continuously with a 15-second pass interval:

```powershell
python manage.py simulate_order_status --interval 15
```

The default interval is `ORDER_SIMULATOR_INTERVAL_SECONDS` (30). Durations before each transition are configured independently with `ORDER_PLACED_AFTER_SECONDS`, `ORDER_ACCEPTED_AFTER_SECONDS`, `ORDER_PREPARING_AFTER_SECONDS`, and `ORDER_OUT_FOR_DELIVERY_AFTER_SECONDS`. Defaults are 60, 300, 600, and 900 seconds. Each pass advances an order by at most one state. Database row locks with `skip_locked` prevent two simulator workers from advancing the same order.

In deployment, run the continuous command as a managed background worker (for example, a dedicated process under the deployment process supervisor), not inside web workers. The one-pass mode can also be invoked periodically by a scheduler.
