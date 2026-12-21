from typing import Any, Awaitable, Callable


def register_cart_tools(server: Any, request: Callable[..., Awaitable[Any]]) -> None:
    @server.tool()
    async def add_to_cart(dish_id: str | int, quantity: int = 1) -> Any:
        """Add or increment a dish in the authenticated user's cart."""
        return await request("POST", "/api/cart/items/", body={"dish_id": dish_id, "quantity": quantity})

    @server.tool()
    async def view_cart() -> Any:
        """View the authenticated user's cart and server-calculated totals."""
        return await request("GET", "/api/cart/")
