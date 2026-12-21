from django.contrib import admin

from menu.models import Dish


@admin.register(Dish)
class DishAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "restaurant",
        "cuisine",
        "price",
        "rating",
        "is_veg",
        "is_available",
    )
    list_filter = (
        "cuisine",
        "is_veg",
        "contains_egg",
        "is_jain_friendly",
        "is_available",
    )
    search_fields = ("name", "external_id", "restaurant__name", "cuisine")
