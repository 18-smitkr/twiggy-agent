from django.conf import settings
from django.shortcuts import get_object_or_404
from rest_framework import generics, status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from orders.models import Order
from orders.serializers import (
    OrderListSerializer,
    OrderPreviewRequestSerializer,
    OrderSerializer,
    OrderTrackingSerializer,
    PlaceOrderRequestSerializer,
)
from orders.services import (
    OrderRuleViolation,
    build_order_preview,
    cancel_order,
    create_order_confirmation,
    place_confirmed_order,
    serialize_order_preview,
)


class OrderPreviewView(APIView):
    def post(self, request: Request) -> Response:
        serializer = OrderPreviewRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        approved = serializer.validated_data["approve_high_value"]
        try:
            snapshot = build_order_preview(request.user)
        except OrderRuleViolation as exc:
            raise ValidationError({"detail": str(exc)}) from exc

        approval_required = snapshot.total > settings.ORDER_HIGH_VALUE_THRESHOLD
        provided_fingerprint = serializer.validated_data.get("preview_fingerprint")
        if approval_required and approved and provided_fingerprint != snapshot.fingerprint:
            raise ValidationError(
                {
                    "preview_fingerprint": (
                        "The high-value approval must match the unchanged preview. "
                        "Preview the order again and ask for approval."
                    )
                }
            )
        confirmation_id = None
        expires_at = None
        high_value_approved = approval_required and approved
        if not approval_required or approved:
            try:
                confirmation_id, confirmation = create_order_confirmation(
                    request.user,
                    snapshot,
                    high_value_approved=high_value_approved,
                )
            except OrderRuleViolation as exc:
                raise ValidationError({"detail": str(exc)}) from exc
            expires_at = confirmation.expires_at

        return Response(
            {
                "approval_required": approval_required,
                "high_value_approved": high_value_approved,
                "preview_fingerprint": snapshot.fingerprint,
                "confirmation_id": confirmation_id,
                "expires_at": expires_at,
                "preview": serialize_order_preview(snapshot),
            },
            status=status.HTTP_200_OK,
        )


class PlaceOrderView(APIView):
    def post(self, request: Request) -> Response:
        serializer = PlaceOrderRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            order = place_confirmed_order(
                request.user,
                serializer.validated_data["confirmation_id"],
            )
        except OrderRuleViolation as exc:
            raise ValidationError({"detail": str(exc)}) from exc
        order = Order.objects.select_related("restaurant").prefetch_related("items").get(pk=order.pk)
        return Response(OrderSerializer(order).data, status=status.HTTP_201_CREATED)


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
        try:
            order = cancel_order(request.user, order_id)
        except OrderRuleViolation as exc:
            if str(exc) == "Order not found.":
                raise NotFound(str(exc)) from exc
            raise ValidationError({"detail": str(exc)}) from exc
        return Response(OrderSerializer(order).data)
