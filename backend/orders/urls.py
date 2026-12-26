from django.urls import path

from orders.views import (
    CancelOrderView,
    OrderDetailView,
    OrderListView,
    OrderPreviewView,
    OrderStatusStreamView,
    OrderTrackingView,
    PlaceOrderView,
)


urlpatterns = [
    path("orders/preview/", OrderPreviewView.as_view(), name="order-preview"),
    path("orders/place/", PlaceOrderView.as_view(), name="order-place"),
    path("orders/", OrderListView.as_view(), name="order-list"),
    path("orders/events/", OrderStatusStreamView.as_view(), name="order-status-events"),
    path("orders/<int:order_id>/", OrderDetailView.as_view(), name="order-detail"),
    path("orders/<int:order_id>/track/", OrderTrackingView.as_view(), name="order-track"),
    path("orders/<int:order_id>/cancel/", CancelOrderView.as_view(), name="order-cancel"),
]
