from django.contrib import admin

from cart.models import Cart, CartItem


class CartItemInline(admin.TabularInline):
    model = CartItem
    extra = 0
    readonly_fields = ("created_at", "updated_at")


@admin.register(Cart)
class CartAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "restaurant", "created_at", "updated_at")
    search_fields = ("user__username", "user__email", "restaurant__name")
    list_select_related = ("user", "restaurant")
    inlines = (CartItemInline,)


@admin.register(CartItem)
class CartItemAdmin(admin.ModelAdmin):
    list_display = ("id", "cart", "dish", "quantity", "created_at", "updated_at")
    search_fields = ("cart__user__username", "dish__name", "dish__restaurant__name")
    list_select_related = ("cart__user", "dish__restaurant")
