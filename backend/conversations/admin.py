from django.contrib import admin

from .models import Conversation, Message


@admin.register(Conversation)
class ConversationAdmin(admin.ModelAdmin):
    list_display = ("id", "title", "user", "is_archived", "created_at", "updated_at")
    list_filter = ("is_archived", "created_at", "updated_at")
    search_fields = ("title", "user__username", "user__email")
    ordering = ("-updated_at", "-id")


@admin.register(Message)
class MessageAdmin(admin.ModelAdmin):
    list_display = ("id", "conversation", "role", "created_at")
    list_filter = ("role", "created_at")
    search_fields = ("content", "conversation__title", "conversation__user__username")
    ordering = ("-created_at", "-id")
