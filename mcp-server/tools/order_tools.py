from typing import Any, Awaitable, Callable


def register_order_tools(server: Any, request: Callable[..., Awaitable[Any]]) -> None:
    @server.tool()
    async def preview_order(
        approve_high_value: bool = False,
        preview_fingerprint: str | None = None,
    ) -> Any:
        """Preview the cart and participate in the backend high-value approval flow."""
        body: dict[str, Any] = {"approve_high_value": approve_high_value}
        if preview_fingerprint is not None:
            body["preview_fingerprint"] = preview_fingerprint
        return await request("POST", "/api/orders/preview/", body=body)

    @server.tool()
    async def place_order(confirmation_id: str) -> Any:
        """Place the order using a confirmation ID issued by Django."""
        return await request("POST", "/api/orders/place/", body={"confirmation_id": confirmation_id})

    @server.tool()
    async def track_order(order_id: int) -> Any:
        """Track an order belonging to the authenticated user."""
        return await request("GET", f"/api/orders/{order_id}/track/")

    @server.tool()
    async def cancel_order(order_id: int) -> Any:
        """Request cancellation subject to Django's order rules."""
        return await request("POST", f"/api/orders/{order_id}/cancel/")
