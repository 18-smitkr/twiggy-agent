from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from accounts.models import User


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    list_display = ("username", "email", "city", "diet", "is_staff")
    fieldsets = UserAdmin.fieldsets + (
        (
            "Food preferences",
            {
                "fields": (
                    "phone_number",
                    "address",
                    "city",
                    "diet",
                    "allergens",
                    "budget",
                )
            },
        ),
    )
    add_fieldsets = UserAdmin.add_fieldsets + (
        (
            "Food preferences",
            {
                "fields": (
                    "email",
                    "phone_number",
                    "address",
                    "city",
                    "diet",
                    "allergens",
                    "budget",
                )
            },
        ),
    )
