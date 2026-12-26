from typing import Any, Awaitable, Callable

from mcp.server.mcpserver.context import Context

from execution_transport import MCPExecutionRequestContext, extract_execution_request_context


def register_order_tools(
    server: Any,
    request: Callable[..., Awaitable[Any]],
    execute: Callable[[MCPExecutionRequestContext], Awaitable[Any]] | None = None,
) -> None:
    @server.tool()
    async def preview_order(
        approve_high_value: bool = False,
        preview_fingerprint: str | None = None,
        ctx: Context | None = None,
    ) -> Any:
        """Preview with expiry; the client must obtain explicit user confirmation."""
        if ctx is not None:
            extract_execution_request_context(ctx, expected_operation="preview_order")
        if approve_high_value:
            return {
                "ok": False,
                "error": {
                    "code": "application_approval_required",
                    "message": "High-value approval must be completed in the trusted application.",
                },
            }
        # The fingerprint is informational only and never authorizes a charge.
        del preview_fingerprint
        return await request("POST", "/api/mcp/order-preview/", body={})

    @server.tool()
    async def place_order(confirmation_id: str, ctx: Context | None = None) -> Any:
        """Place a confirmed external order or an application-granted Genie action."""
        transport = (
            extract_execution_request_context(ctx, expected_operation="place_order")
            if ctx is not None
            else None
        )
        if transport is None:
            return await request(
                "POST",
                "/api/mcp/orders/place/",
                body={"confirmation_id": confirmation_id},
            )
        if execute is None:
            return _application_confirmation_required()
        expected_reference = f"pending-action:{transport.conversation_id}:{transport.pending_action_id}"
        if confirmation_id != expected_reference:
            return _invalid_authorized_action()
        return await execute(transport)

    @server.tool()
    async def track_order(order_id: int) -> Any:
        """Track an order belonging to the authenticated user."""
        return await request("GET", f"/api/orders/{order_id}/track/")

    @server.tool()
    async def cancel_order(order_id: int, ctx: Context | None = None) -> Any:
        """Cancel only the order bound to an application-authorized action."""
        transport = (
            extract_execution_request_context(
                ctx,
                expected_operation="cancel_order",
                target_order_id=order_id,
            )
            if ctx is not None
            else None
        )
        if transport is None:
            return await request("POST", f"/api/mcp/orders/{order_id}/cancel/", body={})
        if execute is None:
            return _application_confirmation_required()
        return await execute(transport)


def _application_confirmation_required() -> dict[str, Any]:
    return {
        "ok": False,
        "error": {
            "code": "application_confirmation_required",
            "message": "Confirm this action through the trusted application workflow.",
        },
    }


def _invalid_authorized_action() -> dict[str, Any]:
    return {
        "ok": False,
        "error": {
            "code": "authorized_action_mismatch",
            "message": "The requested action does not match its application authorization.",
        },
    }
