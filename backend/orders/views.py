from django.shortcuts import get_object_or_404
from rest_framework import generics, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from orders.models import Order
from orders.serializers import (
    OrderListSerializer,
    OrderSerializer,
    OrderTrackingSerializer,
)


class OrderPreviewView(APIView):
    def post(self, request: Request) -> Response:
        return Response(
            {
                "detail": (
                    "Legacy order previews no longer authorize placement. "
                    "Use the conversation preview and explicit confirmation workflow."
                )
            },
            status=status.HTTP_409_CONFLICT,
        )


class PlaceOrderView(APIView):
    def post(self, request: Request) -> Response:
        return Response(
            {"detail": "Use the trusted conversation confirmation workflow to place an order."},
            status=status.HTTP_409_CONFLICT,
        )


class OrderListView(generics.ListAPIView):
    serializer_class = OrderListSerializer

    def get_queryset(self):
        return Order.objects.filter(user=self.request.user).select_related("restaurant")


class OrderDetailView(generics.RetrieveAPIView):
    serializer_class = OrderSerializer
    lookup_url_kwarg = "order_id"

    def get_queryset(self):
        return (
            Order.objects.filter(user=self.request.user)
            .select_related("restaurant")
            .prefetch_related("items")
        )


class OrderTrackingView(APIView):
    def get(self, request: Request, order_id: int) -> Response:
        order = get_object_or_404(Order, pk=order_id, user=request.user)
        return Response(OrderTrackingSerializer(order).data)


class CancelOrderView(APIView):
    def post(self, request: Request, order_id: int) -> Response:
        return Response(
            {"detail": "Use the trusted conversation cancellation workflow to cancel an order."},
            status=status.HTTP_409_CONFLICT,
        )
