from django.urls import path

from conversations.views import (
    ConversationDetailView,
    ConversationListCreateView,
    ConversationMessagesView,
    OrderCancellationConfirmationView,
    OrderCancellationPreviewView,
    ConversationOrderPreviewView,
    HighValueApprovalView,
    MCPExecutionGrantView,
    MCPOrderPreviewView,
    OrderConfirmationViaMCPView,
    OrderPlacementConfirmationView,
)


urlpatterns = [
    path(
        "mcp/order-preview/",
        MCPOrderPreviewView.as_view(),
        name="mcp-safe-order-preview",
    ),
    path(
        "mcp/conversations/<int:conversation_id>/pending-actions/<int:action_id>/execute/",
        MCPExecutionGrantView.as_view(),
        name="mcp-conversation-pending-action-execute",
    ),
    path("conversations/", ConversationListCreateView.as_view(), name="conversation-list"),
    path(
        "conversations/<int:conversation_id>/",
        ConversationDetailView.as_view(),
        name="conversation-detail",
    ),
    path(
        "conversations/<int:conversation_id>/messages/",
        ConversationMessagesView.as_view(),
        name="conversation-messages",
    ),
    path(
        "conversations/<int:conversation_id>/order-previews/",
        ConversationOrderPreviewView.as_view(),
        name="conversation-order-previews",
    ),
    path(
        "conversations/<int:conversation_id>/pending-actions/<int:action_id>/approve-high-value/",
        HighValueApprovalView.as_view(),
        name="conversation-pending-action-approve-high-value",
    ),
    path(
        "conversations/<int:conversation_id>/pending-actions/<int:action_id>/confirm/",
        OrderPlacementConfirmationView.as_view(),
        name="conversation-pending-action-confirm",
    ),
    path(
        "conversations/<int:conversation_id>/pending-actions/<int:action_id>/confirm-via-mcp/",
        OrderConfirmationViaMCPView.as_view(),
        name="conversation-pending-action-confirm-via-mcp",
    ),
    path(
        "conversations/<int:conversation_id>/orders/<int:order_id>/cancellation-previews/",
        OrderCancellationPreviewView.as_view(),
        name="conversation-order-cancellation-previews",
    ),
    path(
        "conversations/<int:conversation_id>/pending-actions/<int:action_id>/confirm-cancellation/",
        OrderCancellationConfirmationView.as_view(),
        name="conversation-pending-action-confirm-cancellation",
    ),
]
