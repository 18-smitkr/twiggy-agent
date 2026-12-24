from typing import Any

from mcp.server.auth.middleware.auth_context import get_access_token

from commerce_client import CommerceAPIError, DjangoCommerceClient
from tools.cart_tools import register_cart_tools
from tools.order_tools import register_order_tools
from tools.restaurant_tools import register_restaurant_tools


def register_tools(server: Any, commerce: DjangoCommerceClient) -> None:
    async def api_request(method: str, path: str, *, params=None, body=None):
        access_token = get_access_token()
        if access_token is None:
            return {"ok": False, "error": {"code": "unauthenticated", "message": "Authentication is required."}}
        try:
            return await commerce.request(
                method, path, access_token=access_token.token, params=params, json_body=body
            )
        except CommerceAPIError as exc:
            return {"ok": False, "error": exc.as_dict()}

    async def authorized_execution(execution_context):
        access_token = get_access_token()
        if access_token is None:
            return {"ok": False, "error": {"code": "unauthenticated", "message": "Authentication is required."}}
        try:
            return await commerce.execute_authorized_operation(
                access_token=access_token.token,
                execution_context=execution_context,
            )
        except CommerceAPIError as exc:
            return {"ok": False, "error": exc.as_dict()}

    register_restaurant_tools(server, api_request)
    register_cart_tools(server, api_request)
    register_order_tools(server, api_request, authorized_execution)
