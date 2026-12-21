# Twiggy system architecture

```mermaid
flowchart TD
    AI[External AI: Claude / ChatGPT] -->|MCP client, Bearer JWT| MCP[Twiggy MCP Server\nPython MCP SDK, Streamable HTTP /mcp]
    MCP -->|Authenticated REST requests\nBearer JWT forwarded| API[Django Commerce API\nDRF and SimpleJWT]
    API --> DB[(PostgreSQL)]
```

The MCP server is a separate application in `mcp-server/`. It exposes eight commerce tools and communicates with Django exclusively over HTTP. It has no model imports or direct database connection. Django validates the JWT at `GET /api/profile/`, owns user isolation and business rules, and accesses PostgreSQL. The MCP server forwards the validated bearer token with each per-user API request.

The public local MCP endpoint is `http://127.0.0.1:8001/mcp`; the Django API defaults to `http://127.0.0.1:8000`.
