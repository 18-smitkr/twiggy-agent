from rest_framework import status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from cart.models import CartItem
from cart.serializers import (
    CartItemAddSerializer,
    CartItemSerializer,
    CartItemUpdateSerializer,
    CartSerializer,
)
from cart.services import (
    CartRuleViolation,
    add_dish_to_cart,
    clear_user_cart,
    load_cart_for_summary,
    remove_cart_item,
    update_cart_item_quantity,
)


class CartView(APIView):
    def get(self, request: Request) -> Response:
        cart = load_cart_for_summary(request.user)
        return Response(CartSerializer(cart).data)


class CartClearView(APIView):
    def delete(self, request: Request) -> Response:
        clear_user_cart(request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class CartItemListCreateView(APIView):
    def post(self, request: Request) -> Response:
        serializer = CartItemAddSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        dish = serializer.validated_data["dish"]
        try:
            item, created = add_dish_to_cart(
                request.user,
                dish,
                serializer.validated_data["quantity"],
            )
        except CartRuleViolation as exc:
            raise ValidationError({"detail": str(exc)}) from exc
        item = CartItem.objects.select_related("dish").get(pk=item.pk)
        response_status = status.HTTP_201_CREATED if created else status.HTTP_200_OK
        return Response(CartItemSerializer(item).data, status=response_status)


class CartItemDetailView(APIView):
    def patch(self, request: Request, item_id: int) -> Response:
        serializer = CartItemUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            item = update_cart_item_quantity(
                request.user,
                item_id,
                serializer.validated_data["quantity"],
            )
        except CartItem.DoesNotExist:
            raise NotFound("Cart item not found.") from None
        except CartRuleViolation as exc:
            raise ValidationError({"detail": str(exc)}) from exc
        item = CartItem.objects.select_related("dish").get(pk=item.pk)
        return Response(CartItemSerializer(item).data)

    def delete(self, request: Request, item_id: int) -> Response:
        try:
            remove_cart_item(request.user, item_id)
        except CartItem.DoesNotExist:
            raise NotFound("Cart item not found.") from None
        return Response(status=status.HTTP_204_NO_CONTENT)
