from decimal import Decimal
from typing import Any, Awaitable, Callable


def register_restaurant_tools(server: Any, api_request: Callable[..., Awaitable[Any]]) -> None:
    @server.tool()
    async def search_restaurants(
        city: str | None = None,
        cuisine: str | None = None,
        is_veg: bool | None = None,
        max_price: Decimal | None = None,
        min_rating: Decimal | None = None,
        max_eta_minutes: int | None = None,
        latitude: Decimal | None = None,
        longitude: Decimal | None = None,
    ) -> Any:
        """Search open restaurants using the Django catalogue filters."""
        params = {
            "city": city,
            "cuisine": cuisine,
            "is_veg": is_veg,
            "max_price": max_price,
            "min_rating": min_rating,
            "max_eta_minutes": max_eta_minutes,
            "latitude": latitude,
            "longitude": longitude,
        }
        params = {
            key: str(value) if isinstance(value, Decimal) else value
            for key, value in params.items()
            if value is not None
        }
        return await api_request("GET", "/api/restaurants/", params=params)

    @server.tool()
    async def get_menu(
        restaurant_id: str | int,
        is_veg: bool | None = None,
        is_jain_friendly: bool | None = None,
        cuisine: str | None = None,
        max_price: Decimal | None = None,
        spice_level: str | None = None,
    ) -> Any:
        """Get available dishes for a restaurant, optionally filtered."""
        params = {
            "is_veg": is_veg,
            "is_jain_friendly": is_jain_friendly,
            "cuisine": cuisine,
            "max_price": max_price,
            "spice_level": spice_level,
        }
        params = {
            key: str(value) if isinstance(value, Decimal) else value
            for key, value in params.items()
            if value is not None
        }
        return await api_request("GET", f"/api/restaurants/{restaurant_id}/menu/", params=params)
