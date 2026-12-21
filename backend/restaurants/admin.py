from django.contrib import admin

from restaurants.models import Restaurant


@admin.register(Restaurant)
class RestaurantAdmin(admin.ModelAdmin):
    list_display = ("name", "city", "cuisine", "rating", "is_open")
    list_filter = ("city", "cuisine", "is_open")
    search_fields = ("name", "external_id", "city", "cuisine", "address")
