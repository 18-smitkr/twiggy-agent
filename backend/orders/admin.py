from django.contrib import admin

from orders.models import Order, OrderConfirmation, OrderItem


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    readonly_fields = (
        "dish_name_snapshot",
        "unit_price_snapshot",
        "quantity",
        "line_total",
    )


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "restaurant", "status", "total", "created_at")
    list_filter = ("status", "restaurant")
    search_fields = ("user__username", "user__email", "restaurant__name")
    list_select_related = ("user", "restaurant")
    inlines = (OrderItemInline,)


@admin.register(OrderConfirmation)
class OrderConfirmationAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "user",
        "subtotal_snapshot",
        "high_value_approved",
        "expires_at",
        "consumed_at",
    )
    list_filter = ("high_value_approved",)
    search_fields = ("user__username", "user__email")
    readonly_fields = (
        "confirmation_token_hash",
        "cart_fingerprint",
        "subtotal_snapshot",
        "delivery_fee_snapshot",
        "total_snapshot",
        "delivery_address_snapshot",
        "high_value_approved",
        "expires_at",
        "consumed_at",
        "created_at",
    )
