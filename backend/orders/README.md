# Order confirmation and status simulator

## Preview and confirmation contract

Order preview and consequential confirmation now run through the conversation PendingAction workflow. `POST /api/conversations/<conversation_id>/order-previews/` creates the authoritative preview. For a total above `ORDER_HIGH_VALUE_THRESHOLD` (default `2000.00`), the user must first approve the unchanged preview through `approve-high-value/`, then explicitly confirm placement through `confirm/` or `confirm-via-mcp/`. The confirmation endpoint revalidates cart fingerprint and price snapshots. High-value approval never places an order.

MCP `preview_order` calls `POST /api/mcp/order-preview/`, which returns a tokenless preview and never creates `OrderConfirmation`. `approve_high_value=true` cannot authorize an order. During a grant-backed placement, the existing MCP `place_order(confirmation_id)` argument carries a non-secret `pending-action:<conversation_id>:<action_id>` reference, never a raw confirmation credential.

Legacy `POST /api/orders/preview/`, `/api/orders/place/`, and `/api/orders/<order_id>/cancel/` mutation requests return 409 and cannot bypass the conversation confirmation workflow. Use the conversation placement or cancellation preview and confirmation endpoints instead. The application-purpose `/confirm/` and `/confirm-cancellation/` endpoints still perform their existing direct Django service flow. The optional `/confirm-via-mcp/` endpoint dispatches one single-use grant-backed MCP operation and then returns state read from Django.

The safe preview includes the stored profile delivery address, nullable delivery coordinates, `estimated_delivery_minutes`, restaurant external ID, and dish external IDs. ETA is calculated by Django only when the necessary coordinates exist. For a multi-dish cart, this implementation uses the longest dish preparation time plus the travel estimate; missing coordinates yield a null ETA.

For MCP-backed execution, the raw grant travels only in `X-Twiggy-Execution-Grant` on the one matching MCP tool-call request and then to the exact Django execution API. The MCP server does not authorize from model arguments; Django binds the credential to the authenticated user, PendingAction, operation, expiry, and target order and consumes it atomically.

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
