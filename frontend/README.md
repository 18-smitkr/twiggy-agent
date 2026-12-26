# Twiggy Genie frontend

React, TypeScript and Vite frontend for the existing Twiggy Django API. API calls
go through one authenticated client in `src/api.ts`. In development Vite proxies
`/api` to `http://127.0.0.1:8000`; set `VITE_API_BASE_URL` only when the browser
needs a different public API origin. No Gemini or MCP credentials belong here.

## Run locally

1. Start the Django API from `backend/` using its existing setup and synthetic
   local data. The API should be available at `http://127.0.0.1:8000`.
2. From this directory run `npm install`, then `npm run dev`.
3. Open the Vite URL shown in the terminal. Create an account or sign in.

## Verify

- `npm run typecheck`
- `npm run lint`
- `npm run build`

Checkout uses the conversation pending-action endpoints. A preview is built by
the API, high-value approval is separate, and the final order uses
`confirm-via-mcp`. The confirmation control is locked while the request runs;
after any failure, another attempt is blocked until a fresh server preview is
loaded. Success UI appears only after the API returns the created order.
