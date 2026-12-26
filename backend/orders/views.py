from django.shortcuts import get_object_or_404
from django.http import StreamingHttpResponse
from rest_framework import generics, status
from rest_framework.renderers import BaseRenderer
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from orders.models import Order
from orders.serializers import (
    OrderListSerializer,
    OrderSerializer,
    OrderTrackingSerializer,
)
from orders.status_stream import stream_order_status_events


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


class EventStreamRenderer(BaseRenderer):
    media_type = "text/event-stream"
    format = "event-stream"
    charset = None

    def render(self, data, accepted_media_type=None, renderer_context=None):
        return data


class OrderStatusStreamView(APIView):
    """Stream status snapshots scoped to the authenticated application user."""

    renderer_classes = [EventStreamRenderer]

    def get(self, request: Request) -> StreamingHttpResponse:
        response = StreamingHttpResponse(
            stream_order_status_events(request.user.pk),
            content_type="text/event-stream",
        )
        response["Cache-Control"] = "private, no-cache, no-store, must-revalidate"
        response["X-Accel-Buffering"] = "no"
        response["Vary"] = "Authorization"
        return response


class CancelOrderView(APIView):
    def post(self, request: Request, order_id: int) -> Response:
        return Response(
            {"detail": "Use the trusted conversation cancellation workflow to cancel an order."},
            status=status.HTTP_409_CONFLICT,
        )
