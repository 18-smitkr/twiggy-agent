from datetime import timedelta
from decimal import Decimal
import json
import importlib.util
from pathlib import Path
import sys
from uuid import uuid4
from unittest.mock import AsyncMock, Mock, patch

import pytest
from django.test import AsyncClient
from asgiref.sync import sync_to_async
from django.core.exceptions import ValidationError
from django.contrib.auth import get_user_model
from django.db import connections
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from accounts.authentication import MCP_DELEGATED_SCOPES, MCP_SCOPES_CLAIM

from cart.models import Cart, CartItem
from conversations.models import Conversation, Message, PendingAction
from conversations.services import (
    ValidatedExecutionCredentialContext,
    create_order_cancellation_pending_action,
    create_order_placement_pending_action,
    issue_execution_grant,
    record_high_value_approval,
    revoke_execution_grant,
)
from genie.agent import AgentOutcome, AgentProgressEvent, GenieAgentError
from menu.models import Dish
from orders.models import Order, OrderConfirmation
from restaurants.models import Restaurant


User = get_user_model()


def make_user(username: str):
    return User.objects.create_user(
        username=username,
        email=f"{username}@example.com",
        password="StrongPassword!42",
        address="10 Test Road, Bengaluru",
    )


def authenticated_client(user):
    client = APIClient()
    access = AccessToken.for_user(user)
    access["credential_purpose"] = "application"
    token = str(access)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return client, token


def read_stream(response):
    if hasattr(response.streaming_content, "__aiter__"):
        from asgiref.sync import async_to_sync

        async def collect():
            return b"".join([chunk async for chunk in response.streaming_content])

        return async_to_sync(collect)().decode("utf-8")
    return b"".join(
        chunk if isinstance(chunk, bytes) else chunk.encode("utf-8")
        for chunk in response.streaming_content
    ).decode("utf-8")


def mcp_authenticated_client(user, *, expired=False):
    client = APIClient()
    access = AccessToken.for_user(user)
    access["credential_purpose"] = "mcp"
    access[MCP_SCOPES_CLAIM] = sorted(MCP_DELEGATED_SCOPES)
    if expired:
        access["exp"] = int(timezone.now().timestamp()) - 10
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
    return client, str(access)


def issue_api_execution_grant(user, conversation, action):
    now = timezone.now()
    return issue_execution_grant(
        user,
        conversation,
        action,
        credential_context=ValidatedExecutionCredentialContext(
            user_id=user.pk,
            parent_application_expires_at=now + timedelta(minutes=10),
            delegated_mcp_expires_at=now + timedelta(minutes=5),
        ),
    )


@pytest.mark.django_db
def test_mcp_credentials_are_rejected_by_conversation_approval_and_confirmation_routes():
    owner = make_user("mcp-conversation-owner")
    conversation = Conversation.objects.create(user=owner, title="Order")
    mcp_token = AccessToken.for_user(owner)
    mcp_token["credential_purpose"] = "mcp"
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {mcp_token}")

    paths = [
        ("post", f"/api/conversations/{conversation.pk}/order-previews/", {}),
        (
            "post",
            f"/api/conversations/{conversation.pk}/pending-actions/99/approve-high-value/",
            {},
        ),
        ("post", f"/api/conversations/{conversation.pk}/pending-actions/99/confirm/", {}),
        (
            "post",
            f"/api/conversations/{conversation.pk}/orders/99/cancellation-previews/",
            {},
        ),
        (
            "post",
            f"/api/conversations/{conversation.pk}/pending-actions/99/confirm-cancellation/",
            {},
        ),
        ("post", f"/api/conversations/{conversation.pk}/messages/", {"content": "cancel it"}),
        (
            "post",
            f"/api/conversations/{conversation.pk}/messages/stream/",
            {"content": "Find lunch", "request_id": str(uuid4())},
        ),
    ]
    for method, path, body in paths:
        assert getattr(client, method)(path, body, format="json").status_code == 403
    assert PendingAction.objects.count() == 0


def add_cart_item(user, *, price=Decimal("25.00"), available=True):
    restaurant = Restaurant.objects.create(
        name=f"Preview restaurant {user.username}",
        city="Bengaluru",
        is_open=True,
    )
    dish = Dish.objects.create(
        restaurant=restaurant,
        name="Vegetable Bowl",
        is_veg=True,
        contains_egg=False,
        is_jain_friendly=True,
        allergens=[],
        allergens_known=True,
        price=price,
        prep_time_minutes=10,
        is_available=available,
    )
    cart = Cart.objects.create(user=user, restaurant=restaurant)
    CartItem.objects.create(cart=cart, dish=dish, quantity=2)
    return cart, dish


@pytest.mark.django_db
def test_conversation_title_and_message_metadata_reject_credentials():
    user = make_user("sensitive-chat")
    client, _token = authenticated_client(user)
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJ1c2VyX2lkIjoxfQ.signature_payload_value"
    title = client.post("/api/conversations/", {"title": f"Dinner {jwt}"}, format="json")
    assert title.status_code == 400
    conversation = Conversation.objects.create(user=user, title="Safe title")
    # Message metadata is currently not accepted by the public API; the model
    # guard also protects internal and admin persistence paths.
    with pytest.raises(ValidationError):
        Message.objects.create(
            conversation=conversation,
            role=Message.Role.ASSISTANT,
            content="Safe response",
            metadata={"execution_grant": "A" * 43},
        )
    assert Message.objects.filter(conversation=conversation).count() == 0


@pytest.mark.django_db
def test_authenticated_conversation_creation_and_user_scoped_listing():
    owner = make_user("api-owner")
    other = make_user("api-other")
    owner_client, _token = authenticated_client(owner)
    other_client, _other_token = authenticated_client(other)

    created = owner_client.post(
        "/api/conversations/", {"title": "Dinner"}, format="json"
    )
    default_title = owner_client.post("/api/conversations/", {}, format="json")
    owner_override = owner_client.post(
        "/api/conversations/", {"title": "Invalid", "user": other.pk}, format="json"
    )
    Conversation.objects.create(user=other, title="Private")

    assert created.status_code == 201
    assert created.data["title"] == "Dinner"
    assert Conversation.objects.get(pk=created.data["id"]).user == owner
    assert default_title.data["title"] == "New conversation"
    assert owner_override.status_code == 400
    listed = owner_client.get("/api/conversations/")
    assert listed.status_code == 200
    assert {item["id"] for item in listed.data} == {
        created.data["id"],
        default_title.data["id"],
    }
    assert other_client.get("/api/conversations/").data[0]["title"] == "Private"


@pytest.mark.django_db
def test_owned_detail_and_cross_user_conversation_access_is_404():
    owner = make_user("detail-owner")
    other = make_user("detail-other")
    conversation = Conversation.objects.create(user=owner, title="Private")
    owner_client, _token = authenticated_client(owner)
    other_client, _other_token = authenticated_client(other)

    assert owner_client.get(f"/api/conversations/{conversation.pk}/").status_code == 200
    assert other_client.get(f"/api/conversations/{conversation.pk}/").status_code == 404


@pytest.mark.django_db
def test_message_listing_is_chronological_and_cross_user_access_is_404():
    owner = make_user("messages-owner")
    other = make_user("messages-other")
    conversation = Conversation.objects.create(user=owner, title="History")
    first = Message.objects.create(conversation=conversation, role="user", content="First")
    second = Message.objects.create(
        conversation=conversation, role="assistant", content="Second"
    )
    client, _token = authenticated_client(owner)
    other_client, _other_token = authenticated_client(other)

    response = client.get(f"/api/conversations/{conversation.pk}/messages/")
    assert response.status_code == 200
    assert [item["id"] for item in response.data] == [first.pk, second.pk]
    assert (
        other_client.get(f"/api/conversations/{conversation.pk}/messages/").status_code
        == 404
    )


@pytest.mark.django_db
def test_message_creation_saves_user_and_assistant_and_forwards_validated_jwt():
    user = make_user("chat-owner")
    conversation = Conversation.objects.create(user=user, title="Chat")
    client, token = authenticated_client(user)
    with patch(
        "conversations.views.run_agent", new=AsyncMock(return_value="Hello back.")
    ) as agent:
        response = client.post(
            f"/api/conversations/{conversation.pk}/messages/",
            {"content": " Hello "},
            format="json",
        )

    assert response.status_code == 201
    assert response.data["user_message"]["content"] == "Hello"
    assert response.data["user_message"]["role"] == Message.Role.USER
    assert response.data["assistant_message"]["content"] == "Hello back."
    assert response.data["assistant_message"]["role"] == Message.Role.ASSISTANT
    assert list(conversation.messages.values_list("role", flat=True)) == [
        Message.Role.USER,
        Message.Role.ASSISTANT,
    ]
    agent.assert_awaited_once_with(
        "Hello",
        user_token=token,
        history=[],
        return_outcome=True,
        profile_city=None,
        delivery_coordinates_available=False,
        active_orders=[],
        preference_memory=None,
        on_progress=agent.await_args.kwargs["on_progress"],
    )
    assert token not in repr(response.data)


@pytest.mark.django_db
def test_user_message_exists_before_agent_execution():
    user = make_user("pre-agent-save")
    conversation = Conversation.objects.create(user=user, title="Chat")
    client, _token = authenticated_client(user)

    async def inspect_saved_message(*_args, **_kwargs):
        exists = await sync_to_async(
            lambda: Message.objects.filter(
                conversation=conversation,
                role=Message.Role.USER,
                content="persist before agent",
            ).exists()
        )()
        assert exists
        return "Saved and answered."

    with patch(
        "conversations.views.run_agent",
        new=AsyncMock(side_effect=inspect_saved_message),
    ):
        response = client.post(
            f"/api/conversations/{conversation.pk}/messages/",
            {"content": "persist before agent"},
            format="json",
        )

    assert response.status_code == 201


@pytest.mark.django_db
def test_cross_user_message_creation_is_404_and_does_not_call_agent():
    owner = make_user("send-owner")
    other = make_user("send-other")
    conversation = Conversation.objects.create(user=owner, title="Private")
    client, _token = authenticated_client(other)
    with patch("conversations.views.run_agent", new=AsyncMock()) as agent:
        response = client.post(
            f"/api/conversations/{conversation.pk}/messages/",
            {"content": "Hello"},
            format="json",
        )

    assert response.status_code == 404
    assert not conversation.messages.exists()
    agent.assert_not_awaited()


@pytest.mark.django_db
@pytest.mark.parametrize("content", ["", "   ", "x" * 10_001])
def test_empty_or_oversized_message_is_rejected(content):
    user = make_user(f"invalid-{len(content)}-{content[:1] or 'blank'}")
    conversation = Conversation.objects.create(user=user, title="Chat")
    client, _token = authenticated_client(user)
    with patch("conversations.views.run_agent", new=AsyncMock()) as agent:
        response = client.post(
            f"/api/conversations/{conversation.pk}/messages/",
            {"content": content},
            format="json",
        )

    assert response.status_code == 400
    assert not conversation.messages.exists()
    agent.assert_not_awaited()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "extra",
    [
        {"role": "assistant"},
        {"metadata": {"access_token": "secret"}},
        {"user": 99},
        {"authorized_actions": {"place_order": {}}},
    ],
)
def test_message_api_rejects_client_controlled_fields(extra):
    user = make_user(f"extra-{next(iter(extra))}")
    conversation = Conversation.objects.create(user=user, title="Chat")
    client, _token = authenticated_client(user)
    with patch("conversations.views.run_agent", new=AsyncMock()) as agent:
        response = client.post(
            f"/api/conversations/{conversation.pk}/messages/",
            {"content": "Hello", **extra},
            format="json",
        )

    assert response.status_code == 400
    assert not conversation.messages.exists()
    agent.assert_not_awaited()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "secret_text",
    ["eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signaturevalue1234567890", "A" * 43],
)
@pytest.mark.parametrize(
    "placement",
    [
        "{token}",
        "please use {token} for this request",
        "x{token}",
        "{token}y",
        "({token})!",
    ],
)
def test_message_api_rejects_tokens_standalone_embedded_adjoining_and_punctuated(
    secret_text, placement
):
    user = make_user(f"token-text-{len(secret_text)}-{len(placement)}")
    conversation = Conversation.objects.create(user=user, title="Chat")
    client, _token = authenticated_client(user)
    content = placement.format(token=secret_text)

    response = client.post(
        f"/api/conversations/{conversation.pk}/messages/",
        {"content": content},
        format="json",
    )

    assert response.status_code == 400
    assert not conversation.messages.exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "title",
    [
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signaturevalue1234567890",
        "A" * 43,
        "Dinner plans: eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signaturevalue1234567890",
        "Dinner plans: " + "A" * 43 + " today",
        "x" + "A" * 43,
        "A" * 43 + "y",
        "(" + "A" * 43 + ")!",
    ],
)
def test_conversation_title_rejects_standalone_and_embedded_tokens(title):
    user = make_user(f"title-token-{len(title)}-{title[:1]}")
    client, _token = authenticated_client(user)

    response = client.post("/api/conversations/", {"title": title}, format="json")

    assert response.status_code == 400
    assert not Conversation.objects.filter(user=user).exists()


@pytest.mark.django_db
def test_agent_failure_is_safe_and_keeps_user_message(caplog):
    user = make_user("failing-agent")
    conversation = Conversation.objects.create(user=user, title="Chat")
    client, token = authenticated_client(user)
    with patch(
        "conversations.views.run_agent",
        new=AsyncMock(side_effect=GenieAgentError(
            f"internal failure {token}",
            stage="provider_request",
            category="provider_request_failed",
            http_status=503,
            error_type="APIConnectionError",
            provider_code="UNAVAILABLE",
        )),
    ):
        response = client.post(
            f"/api/conversations/{conversation.pk}/messages/",
            {"content": "Please help"},
            format="json",
            HTTP_X_REQUEST_ID="trace-synthetic-01",
        )

    assert response.status_code == 503
    assert token not in response.content.decode()
    assert "check your conversation and cart before retrying" in response.data["detail"]
    assert response.data["request_id"] == "trace-synthetic-01"
    assert response["X-Request-ID"] == "trace-synthetic-01"
    assert "genie_failure stage=provider_request category=provider_request_failed http_status=503 error_type=APIConnectionError provider_code=UNAVAILABLE request_id=trace-synthetic-01" in caplog.text
    assert token not in caplog.text
    assert list(conversation.messages.values_list("role", "content")) == [
        (Message.Role.USER, "Please help")
    ]


@pytest.mark.django_db
def test_sensitive_token_in_agent_response_is_not_persisted(caplog):
    user = make_user("token-response")
    conversation = Conversation.objects.create(user=user, title="Chat")
    client, _token = authenticated_client(user)
    with patch(
        "conversations.views.run_agent", new=AsyncMock(return_value="A" * 43)
    ):
        response = client.post(
            f"/api/conversations/{conversation.pk}/messages/",
            {"content": "Please help"},
            format="json",
        )

    assert response.status_code == 503
    assert "A" * 43 not in response.content.decode()
    assert response.data["request_id"]
    assert "stage=response_validation category=sensitive_provider_response" in caplog.text
    assert "A" * 43 not in caplog.text
    assert list(conversation.messages.values_list("role", "content")) == [
        (Message.Role.USER, "Please help")
    ]


@pytest.mark.django_db
def test_recent_history_is_bounded_and_keeps_roles_in_order():
    user = make_user("history-owner")
    conversation = Conversation.objects.create(user=user, title="Long chat")
    for index in range(15):
        Message.objects.create(
            conversation=conversation,
            role=Message.Role.USER if index % 2 == 0 else Message.Role.ASSISTANT,
            content=f"turn-{index}",
        )
    client, _token = authenticated_client(user)
    with patch(
        "conversations.views.run_agent", new=AsyncMock(return_value="response")
    ) as agent:
        response = client.post(
            f"/api/conversations/{conversation.pk}/messages/",
            {"content": "current turn"},
            format="json",
        )

    assert response.status_code == 201
    history = agent.await_args.kwargs["history"]
    assert len(history) == 12
    assert [turn["content"] for turn in history] == [f"turn-{i}" for i in range(3, 15)]
    assert [turn["role"] for turn in history] == [
        Message.Role.ASSISTANT if i % 2 else Message.Role.USER for i in range(3, 15)
    ]
    assert "authorized_actions" not in agent.await_args.kwargs


@pytest.mark.django_db
@pytest.mark.parametrize("coordinates_available", [False, True])
def test_message_passes_saved_city_and_coordinate_availability_to_agent(coordinates_available):
    user = make_user(f"profile-context-{coordinates_available}")
    user.city = "Bengaluru"
    if coordinates_available:
        user.delivery_latitude = Decimal("12.971600")
        user.delivery_longitude = Decimal("77.594600")
    user.save()
    conversation = Conversation.objects.create(user=user, title="Chat")
    client, _token = authenticated_client(user)

    with patch(
        "conversations.views.run_agent",
        new=AsyncMock(
            return_value=AgentOutcome(response="I found options.", blocked_action=None)
        ),
    ) as agent:
        response = client.post(
            f"/api/conversations/{conversation.pk}/messages/",
            {"content": "Find me a quick lunch"},
            format="json",
        )

    assert response.status_code == 201
    assert agent.await_args.kwargs["profile_city"] == "Bengaluru"
    assert agent.await_args.kwargs["delivery_coordinates_available"] is coordinates_available
    assert agent.await_args.kwargs["active_orders"] == []
    assert "delivery_latitude" not in agent.await_args.kwargs
    assert "delivery_longitude" not in agent.await_args.kwargs


@pytest.mark.django_db
def test_message_supplies_owned_terminal_orders_for_current_status_tracking():
    user = make_user("terminal-order-context")
    restaurant = Restaurant.objects.create(
        name="Status Context Kitchen", city="Bengaluru", is_open=True
    )
    delivered = Order.objects.create(
        user=user,
        restaurant=restaurant,
        status=Order.Status.DELIVERED,
        subtotal=Decimal("20.00"),
        delivery_fee=Decimal("0.00"),
        total=Decimal("20.00"),
        delivery_address=user.address,
    )
    cancelled = Order.objects.create(
        user=user,
        restaurant=restaurant,
        status=Order.Status.CANCELLED,
        subtotal=Decimal("30.00"),
        delivery_fee=Decimal("0.00"),
        total=Decimal("30.00"),
        delivery_address=user.address,
    )
    conversation = Conversation.objects.create(user=user, title="Order status")
    client, _token = authenticated_client(user)

    with patch(
        "conversations.views.run_agent",
        new=AsyncMock(return_value=AgentOutcome(response="Checked.", blocked_action=None)),
    ) as agent:
        response = client.post(
            f"/api/conversations/{conversation.pk}/messages/",
            {"content": "What is the status of my orders?"},
            format="json",
        )

    assert response.status_code == 201
    assert {row["id"]: row["status"] for row in agent.await_args.kwargs["active_orders"]} == {
        delivered.pk: Order.Status.DELIVERED,
        cancelled.pk: Order.Status.CANCELLED,
    }


@pytest.mark.django_db
def test_message_passes_only_current_users_delivered_order_preferences_to_agent():
    from menu.models import Dish
    from orders.models import OrderItem

    user = make_user("preference-context-owner")
    other_user = make_user("preference-context-other")
    restaurant = Restaurant.objects.create(
        name="Preference Kitchen", city="Bengaluru", cuisine="South Indian", is_open=True
    )
    dish = Dish.objects.create(
        restaurant=restaurant,
        name="Lemon Rice",
        cuisine="South Indian",
        is_veg=True,
        contains_egg=False,
        is_jain_friendly=True,
        allergens=[],
        allergens_known=True,
        price=Decimal("50.00"),
        prep_time_minutes=10,
        is_available=True,
    )
    delivered = Order.objects.create(
        user=user,
        restaurant=restaurant,
        status=Order.Status.DELIVERED,
        subtotal=Decimal("50.00"),
        delivery_fee=Decimal("0.00"),
        total=Decimal("50.00"),
    )
    OrderItem.objects.create(
        order=delivered,
        dish=dish,
        dish_name_snapshot="Lemon Rice",
        unit_price_snapshot=Decimal("50.00"),
        quantity=1,
        line_total=Decimal("50.00"),
    )
    cancelled = make_api_order(user, Order.Status.CANCELLED)
    OrderItem.objects.create(
        order=cancelled,
        dish=dish,
        dish_name_snapshot="Cancelled Dish",
        unit_price_snapshot=Decimal("50.00"),
        quantity=1,
        line_total=Decimal("50.00"),
    )
    other_order = make_api_order(other_user, Order.Status.DELIVERED)
    OrderItem.objects.create(
        order=other_order,
        dish=dish,
        dish_name_snapshot="Private Dish",
        unit_price_snapshot=Decimal("50.00"),
        quantity=1,
        line_total=Decimal("50.00"),
    )
    conversation = Conversation.objects.create(user=user, title="Preference context")
    client, _token = authenticated_client(user)

    with patch(
        "conversations.views.run_agent",
        new=AsyncMock(
            return_value=AgentOutcome(response="A current suggestion.", blocked_action=None)
        ),
    ) as agent:
        response = client.post(
            f"/api/conversations/{conversation.pk}/messages/",
            {"content": "Find a quick lunch"},
            format="json",
        )

    assert response.status_code == 201
    assert agent.await_args.kwargs["preference_memory"] == {
        "frequently_ordered_dishes": [
            {"name": "Lemon Rice", "delivered_order_count": 1}
        ],
        "frequently_ordered_cuisines": [
            {"name": "South Indian", "delivered_order_count": 1}
        ],
    }


@pytest.mark.django_db(transaction=True)
def test_streaming_message_reports_real_progress_and_persists_safe_trace():
    user = make_user("stream-owner")
    conversation = Conversation.objects.create(user=user, title="Streaming chat")
    client, _token = authenticated_client(user)
    request_id = uuid4()

    async def fake_agent(_content, *, on_progress, **_kwargs):
        on_progress(AgentProgressEvent("search_restaurants", "Searching restaurants", "started"))
        on_progress(AgentProgressEvent("search_restaurants", "Searching restaurants", "completed"))
        return AgentOutcome(response="A grounded restaurant suggestion.", blocked_action=None)

    with patch(
        "conversations.views.run_agent", new=AsyncMock(side_effect=fake_agent)
    ) as agent:
        response = client.post(
            f"/api/conversations/{conversation.pk}/messages/stream/",
            {"content": "Find lunch", "request_id": str(request_id)},
            format="json",
        )
        stream = read_stream(response)

    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/event-stream")
    assert response["X-Accel-Buffering"] == "no"
    events = [
        (line.split(": ", 1)[0], line.split(": ", 1)[1])
        for line in stream.splitlines()
        if line.startswith(("event: ", "data: "))
    ]
    event_names = [value for kind, value in events if kind == "event"]
    event_data = [json.loads(value) for kind, value in events if kind == "data"]
    assert event_names == ["progress", "progress", "complete"]
    assert event_data[0] == {
        "sequence": 1,
        "action": "search_restaurants",
        "label": "Searching restaurants",
        "status": "started",
    }
    assert event_data[1]["status"] == "completed"
    assert event_data[2]["assistant_message"]["content"] == "A grounded restaurant suggestion."
    assert agent.await_count == 1
    history = client.get(f"/api/conversations/{conversation.pk}/messages/")
    assert history.status_code == 200
    assert history.data[-1]["tool_trace"] == [
        {"action": "search_restaurants", "label": "Searching restaurants", "status": "started"},
        {"action": "search_restaurants", "label": "Searching restaurants", "status": "completed"},
    ]
    assert "Find lunch" in [message["content"] for message in history.data]
    assert "credential" not in stream.lower()


@pytest.mark.django_db(transaction=True)
def test_duplicate_stream_request_reuses_persisted_messages_without_rerunning_agent():
    user = make_user("stream-idempotent")
    conversation = Conversation.objects.create(user=user, title="Streaming chat")
    client, _token = authenticated_client(user)
    request_id = str(uuid4())
    with patch(
        "conversations.views.run_agent",
        new=AsyncMock(return_value=AgentOutcome(response="One response only.", blocked_action=None)),
    ) as agent:
        first = client.post(
            f"/api/conversations/{conversation.pk}/messages/stream/",
            {"content": "Hello Genie", "request_id": request_id},
            format="json",
        )
        first_stream = read_stream(first)
        second = client.post(
            f"/api/conversations/{conversation.pk}/messages/stream/",
            {"content": "Hello Genie", "request_id": request_id},
            format="json",
        )
        second_stream = read_stream(second)

    assert first_stream.count("event: complete") == 1
    assert second_stream.count("event: complete") == 1
    assert agent.await_count == 1
    assert conversation.messages.filter(role=Message.Role.USER).count() == 1
    assert conversation.messages.filter(role=Message.Role.ASSISTANT).count() == 1


@pytest.mark.django_db
def test_pending_duplicate_stream_request_fails_closed_without_agent_call():
    user = make_user("stream-pending")
    conversation = Conversation.objects.create(user=user, title="Streaming chat")
    request_id = str(uuid4())
    Message.objects.create(
        conversation=conversation,
        role=Message.Role.USER,
        content="Already submitted",
        metadata={"stream_request_id": request_id, "stream_state": "processing"},
    )
    client, _token = authenticated_client(user)
    with patch("conversations.views.run_agent", new=AsyncMock()) as agent:
        response = client.post(
            f"/api/conversations/{conversation.pk}/messages/stream/",
            {"content": "Already submitted", "request_id": request_id},
            format="json",
        )

    assert response.status_code == 409
    assert agent.await_count == 0
    assert conversation.messages.count() == 1


@pytest.mark.django_db(transaction=True)
def test_streaming_order_preview_reports_real_service_progress_and_keeps_confirmation_payload():
    user = make_user("stream-preview")
    conversation = Conversation.objects.create(user=user, title="Streaming preview")
    add_cart_item(user, price=Decimal("45.00"))
    client, _token = authenticated_client(user)
    with patch(
        "conversations.views.run_agent",
        new=AsyncMock(return_value=AgentOutcome(response=None, blocked_action="preview_order")),
    ):
        response = client.post(
            f"/api/conversations/{conversation.pk}/messages/stream/",
            {"content": "Review my order", "request_id": str(uuid4())},
            format="json",
        )
        stream = read_stream(response)

    assert "Preparing order preview" in stream
    assert '"status":"started"' in stream
    assert '"status":"completed"' in stream
    assert "event: complete" in stream
    assert "pending_action_id" in stream
    assert "order_preview" in stream


@pytest.mark.django_db(transaction=True)
def test_streaming_cancellation_preview_keeps_pending_action_in_complete_event():
    user = make_user("stream-cancel-preview")
    conversation = Conversation.objects.create(user=user, title="Streaming cancellation")
    restaurant = Restaurant.objects.create(name="Chaat Hub 1", city="Bengaluru", is_open=True)
    order = Order.objects.create(
        pk=3,
        user=user,
        restaurant=restaurant,
        status=Order.Status.ACCEPTED,
        subtotal=Decimal("75.00"),
        delivery_fee=Decimal("10.00"),
        total=Decimal("85.00"),
        delivery_address=user.address,
    )
    client, _token = authenticated_client(user)
    with patch("conversations.views.run_agent", new=AsyncMock()) as agent:
        response = client.post(
            f"/api/conversations/{conversation.pk}/messages/stream/",
            {
                "content": "Generate a cancellation preview for order #3 from Chaat Hub 1.",
                "request_id": str(uuid4()),
            },
            format="json",
        )
        stream = read_stream(response)

    complete_frame = next(frame for frame in stream.split("\n\n") if frame.startswith("event: complete"))
    complete_data = next(line[6:] for line in complete_frame.splitlines() if line.startswith("data: "))
    payload = json.loads(complete_data)
    preview = payload["cancellation_preview"]
    action = PendingAction.objects.get(pk=preview["pending_action_id"])

    assert response.status_code == 200
    assert "Checking cancellation" in stream
    assert preview["order"]["id"] == order.pk
    assert preview["order"]["status"] == Order.Status.ACCEPTED
    assert action.action_type == PendingAction.ActionType.ORDER_CANCELLATION
    assert action.status == PendingAction.Status.AWAITING_CONFIRMATION
    assert Order.objects.get(pk=order.pk).status == Order.Status.ACCEPTED
    agent.assert_not_awaited()


@pytest.mark.django_db(transaction=True)
def test_streaming_provider_failure_returns_sanitized_error_and_keeps_user_message():
    user = make_user("stream-failure")
    conversation = Conversation.objects.create(user=user, title="Streaming chat")
    client, _token = authenticated_client(user)
    with patch(
        "conversations.views.connections.close_all", wraps=connections.close_all
    ) as close_all, patch(
        "conversations.views.run_agent",
        new=AsyncMock(side_effect=GenieAgentError("Never expose provider details", stage="provider_request")),
    ):
        response = client.post(
            f"/api/conversations/{conversation.pk}/messages/stream/",
            {"content": "Find a meal", "request_id": str(uuid4())},
            format="json",
        )
        stream = read_stream(response)

    assert "event: error" in stream
    assert "assistant could not complete" in stream
    assert "Never expose provider details" not in stream
    assert "event: complete" not in stream
    assert conversation.messages.filter(role=Message.Role.USER, content="Find a meal").exists()
    close_all.assert_called_once_with()


@pytest.mark.django_db(transaction=True)
def test_streaming_provider_failure_after_completed_cart_action_preserves_cart_without_replay(caplog):
    user = make_user("stream-cart-provider-failure")
    conversation = Conversation.objects.create(user=user, title="Streaming cart recovery")
    client, _token = authenticated_client(user)
    request_id = "90e259fb965d40479335d4538e995b47"

    async def fail_after_persisted_cart_action(_content, *, on_progress, **_kwargs):
        cart_action = AgentProgressEvent("add_to_cart", "Updating your cart", "started")
        on_progress(cart_action)
        await sync_to_async(add_cart_item)(user)
        on_progress(AgentProgressEvent("add_to_cart", "Updating your cart", "completed"))
        raise GenieAgentError(
            "Synthetic provider continuation failure",
            stage="provider_request",
            category="provider_request_failed",
            http_status=503,
            error_type="APIConnectionError",
            provider_code="UNAVAILABLE",
        )

    with patch(
        "conversations.views.run_agent", new=AsyncMock(side_effect=fail_after_persisted_cart_action)
    ):
        response = client.post(
            f"/api/conversations/{conversation.pk}/messages/stream/",
            {"content": "Add the synthetic bowl", "request_id": request_id},
            format="json",
            HTTP_X_REQUEST_ID=request_id,
        )
        stream = read_stream(response)

    assert response.status_code == 200
    assert stream.count('"action":"add_to_cart"') == 2
    assert '"status":"completed"' in stream
    assert stream.count("event: error") == 1
    assert "event: complete" not in stream
    assert CartItem.objects.filter(cart__user=user).count() == 1
    assert CartItem.objects.get(cart__user=user).quantity == 2
    assert conversation.messages.filter(role=Message.Role.USER).count() == 1
    assert not conversation.messages.filter(role=Message.Role.ASSISTANT).exists()
    assert (
        "genie_failure stage=provider_request category=provider_request_failed "
        "http_status=503 error_type=APIConnectionError provider_code=UNAVAILABLE "
        f"request_id={request_id}"
    ) in caplog.text


@pytest.mark.django_db(transaction=True)
def test_streaming_tool_round_limit_returns_safe_recovery_instead_of_generic_503(caplog):
    user = make_user("stream-round-limit")
    conversation = Conversation.objects.create(user=user, title="Streaming recovery")
    client, _token = authenticated_client(user)
    request_id = str(uuid4())

    async def limited_agent(_content, *, on_progress, **_kwargs):
        on_progress(AgentProgressEvent("add_to_cart", "Updating your cart", "completed"))
        raise GenieAgentError(
            "Internal tool round limit detail",
            category="tool_round_limit",
        )

    with patch("conversations.views.run_agent", new=AsyncMock(side_effect=limited_agent)):
        response = client.post(
            f"/api/conversations/{conversation.pk}/messages/stream/",
            {"content": "Add the synthetic bowl", "request_id": request_id},
            format="json",
            HTTP_X_REQUEST_ID=request_id,
        )
        stream = read_stream(response)

    assert response.status_code == 200
    assert stream.count("event: complete") == 1
    assert "event: error" not in stream
    assert "Please review your cart before trying again." in stream
    assert "Internal tool round limit detail" not in stream
    assert (
        f"genie_failure stage=agent_orchestration category=tool_round_limit "
        f"http_status=None error_type=None provider_code=None request_id={request_id}"
    ) in caplog.text
    assert conversation.messages.filter(role=Message.Role.ASSISTANT).count() == 1


@pytest.mark.django_db(transaction=True)
@override_settings(MODEL_PROVIDER="gemini")
def test_streaming_with_deterministic_provider_calls_real_local_mcp_asgi(monkeypatch):
    import httpx
    import httpx2
    from types import SimpleNamespace

    mcp_root = Path(__file__).resolve().parents[2] / "mcp-server"
    monkeypatch.syspath_prepend(str(mcp_root))
    spec = importlib.util.spec_from_file_location(
        "twiggy_mcp_stream_e2e", mcp_root / "server.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    from config.asgi import application as django_application
    from genie.mcp_client import MCPClient

    user = make_user("stream-local-mcp")
    conversation = Conversation.objects.create(user=user, title="Local MCP stream")
    restaurant = Restaurant.objects.create(
        name="Synthetic Streaming Kitchen",
        city="Bengaluru",
        cuisine="South Indian",
        is_open=True,
    )
    Dish.objects.create(
        restaurant=restaurant,
        name="Synthetic Pongal",
        cuisine="South Indian",
        is_veg=True,
        contains_egg=False,
        is_jain_friendly=True,
        allergens=[],
        allergens_known=True,
        price=Decimal("40.00"),
        prep_time_minutes=10,
        is_available=True,
    )
    application_client, application_token = authenticated_client(user)
    app_claims = AccessToken(application_token)
    delegated = AccessToken.for_user(user)
    delegated["credential_purpose"] = "mcp"
    delegated[MCP_SCOPES_CLAIM] = sorted(MCP_DELEGATED_SCOPES)
    delegated["exp"] = app_claims["exp"] - 30
    delegated_token = str(delegated)

    verifier_http_client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=django_application),
        base_url="http://127.0.0.1:8000",
    )
    commerce_http_client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=django_application),
        base_url="http://127.0.0.1:8000",
    )
    mcp_app = module.create_app(
        django_api_base_url="http://127.0.0.1:8000",
        verifier_client=verifier_http_client,
        commerce_client=commerce_http_client,
    )
    monkeypatch.setattr(verifier_http_client, "aclose", AsyncMock())
    monkeypatch.setattr(commerce_http_client, "aclose", AsyncMock())
    original_async_client = httpx2.AsyncClient

    def mcp_asgi_client(*args, **kwargs):
        kwargs["transport"] = httpx2.ASGITransport(app=mcp_app)
        kwargs["base_url"] = "http://127.0.0.1:8001"
        return original_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx2, "AsyncClient", mcp_asgi_client)
    monkeypatch.setenv("MCP_SERVER_URL", "http://127.0.0.1:8001/mcp")
    monkeypatch.setattr(MCPClient, "get_delegated_token", AsyncMock(return_value=delegated_token))

    original_discover = MCPClient.discover_tools
    original_call = MCPClient.call_tool
    mcp_errors = []
    active_lifespans = []

    async def ensure_mcp_lifespan():
        if not active_lifespans:
            context = mcp_app.router.lifespan_context(mcp_app)
            await context.__aenter__()
            active_lifespans.append(context)

    async def discover_with_lifespan(self, **kwargs):
        await ensure_mcp_lifespan()
        return await original_discover(self, **kwargs)

    async def call_with_lifespan(self, **kwargs):
        try:
            await ensure_mcp_lifespan()
            return await original_call(self, **kwargs)
        except Exception as exc:
            mcp_errors.append((type(exc).__name__, str(exc)))
            raise
        finally:
            if active_lifespans:
                context = active_lifespans.pop()
                await context.__aexit__(None, None, None)

    monkeypatch.setattr(MCPClient, "discover_tools", discover_with_lifespan)
    monkeypatch.setattr(MCPClient, "call_tool", call_with_lifespan)
    search_call = SimpleNamespace(
        type="function_call",
        name="search_restaurants",
        arguments={"city": "Bengaluru"},
        id="synthetic-search-call",
    )
    provider_calls = []

    def deterministic_provider(**kwargs):
        provider_calls.append(kwargs)
        if len(provider_calls) == 1:
            return SimpleNamespace(id="synthetic-turn-1", steps=[search_call], output_text=None)
        tool_text = kwargs["input"][0]["result"][0]["text"]
        answer = (
            "Synthetic Streaming Kitchen appears in the search results."
            if "Synthetic Streaming Kitchen" in tool_text
            else "No matching synthetic restaurant appeared in the search results."
        )
        return SimpleNamespace(
            id="synthetic-turn-2",
            steps=[],
            output_text=answer,
        )

    provider = SimpleNamespace(interactions=SimpleNamespace(create=Mock(side_effect=deterministic_provider)))
    monkeypatch.setattr("genie.agent.get_client", lambda: provider)
    monkeypatch.setattr(
        "genie.agent.to_gemini_declarations",
        AsyncMock(return_value=[{
            "name": "search_restaurants",
            "description": "Search restaurants",
            "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
        }]),
    )

    response = application_client.post(
        f"/api/conversations/{conversation.pk}/messages/stream/",
        {"content": "Find restaurants in Bengaluru", "request_id": str(uuid4())},
        format="json",
    )
    stream = read_stream(response)
    assert response.status_code == 200
    assert stream.count('"action":"search_restaurants"') == 4, (stream, mcp_errors)
    assert "Synthetic Streaming Kitchen" in stream
    assert '"available_dish_count"' not in stream
    assert "event: complete" in stream
    assert provider.interactions.create.call_count == 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_streaming_response_uses_async_iterator_under_asgi():
    user = await sync_to_async(make_user)(f"stream-asgi-{uuid4().hex}")
    conversation = await sync_to_async(Conversation.objects.create)(
        user=user, title="ASGI stream iterator"
    )
    access = await sync_to_async(lambda: AccessToken.for_user(user))()
    access["credential_purpose"] = "application"
    client = AsyncClient()

    with patch(
        "conversations.views.connections.close_all", wraps=connections.close_all
    ) as close_all, patch(
        "conversations.views.run_agent",
        new=AsyncMock(
            return_value=AgentOutcome(response="Synthetic ASGI response", blocked_action=None)
        ),
    ):
        response = await client.post(
            f"/api/conversations/{conversation.pk}/messages/stream/",
            data=json.dumps({"content": "Hello", "request_id": str(uuid4())}),
            content_type="application/json",
            headers={"Authorization": f"Bearer {str(access)}"},
        )
        assert response.status_code == 200
        assert hasattr(response.streaming_content, "__aiter__")
        chunks = [chunk async for chunk in response.streaming_content]

    stream = b"".join(chunks).decode("utf-8")
    assert "event: complete" in stream
    assert "Synthetic ASGI response" in stream
    close_all.assert_called_once_with()


@pytest.mark.django_db
def test_message_includes_recent_owned_orders_across_conversations():
    user = make_user("order-context-owner")
    current_conversation = Conversation.objects.create(user=user, title="Current chat")
    Conversation.objects.create(user=user, title="Earlier chat")
    other_user = make_user("order-context-other-owner")
    Conversation.objects.create(user=other_user, title="Other user's chat")
    owned_placed = make_api_order(user, Order.Status.PLACED)
    owned_delivery = make_api_order(user, Order.Status.OUT_FOR_DELIVERY)
    owned_cancelled = make_api_order(user, Order.Status.CANCELLED)
    make_api_order(other_user, Order.Status.ACCEPTED)
    client, _token = authenticated_client(user)

    with patch(
        "conversations.views.run_agent",
        new=AsyncMock(
            return_value=AgentOutcome(response="I found your active orders.", blocked_action=None)
        ),
    ) as agent:
        response = client.post(
            f"/api/conversations/{current_conversation.pk}/messages/",
            {"content": "What is the status of my order?"},
            format="json",
        )

    assert response.status_code == 201
    assert agent.await_args.kwargs["active_orders"] == [
        {"id": owned_cancelled.pk, "status": Order.Status.CANCELLED},
        {"id": owned_delivery.pk, "status": Order.Status.OUT_FOR_DELIVERY},
        {"id": owned_placed.pk, "status": Order.Status.PLACED},
    ]


@pytest.mark.django_db
def test_history_is_isolated_to_requested_conversation():
    user = make_user("isolated-history-owner")
    requested = Conversation.objects.create(user=user, title="Requested")
    other = Conversation.objects.create(user=user, title="Other")
    Message.objects.create(
        conversation=requested, role=Message.Role.USER, content="requested-user"
    )
    Message.objects.create(
        conversation=requested,
        role=Message.Role.ASSISTANT,
        content="requested-assistant",
    )
    Message.objects.create(conversation=other, role=Message.Role.USER, content="other-user")
    Message.objects.create(
        conversation=other,
        role=Message.Role.ASSISTANT,
        content="other-assistant",
    )
    client, _token = authenticated_client(user)
    with patch(
        "conversations.views.run_agent", new=AsyncMock(return_value="response")
    ) as agent:
        response = client.post(
            f"/api/conversations/{requested.pk}/messages/",
            {"content": "requested-current"},
            format="json",
        )

    assert response.status_code == 201
    assert agent.await_args.kwargs["history"] == [
        {"role": Message.Role.USER, "content": "requested-user"},
        {"role": Message.Role.ASSISTANT, "content": "requested-assistant"},
    ]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "secret_text",
    [
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signaturevalue1234567890",
        "A" * 43,
    ],
)
def test_contaminated_history_is_not_sent_to_agent_or_returned(secret_text):
    user = make_user(f"bad-history-{len(secret_text)}")
    conversation = Conversation.objects.create(user=user, title="Chat")
    contaminated_content = f"Old note with an embedded credential: {secret_text}!"
    contaminated = Message.objects.create(
        conversation=conversation,
        role=Message.Role.USER,
        content="Previously accepted safe message",
    )
    Message.objects.filter(pk=contaminated.pk).update(content=contaminated_content)
    client, _token = authenticated_client(user)
    with patch("conversations.views.run_agent", new=AsyncMock()) as agent:
        response = client.post(
            f"/api/conversations/{conversation.pk}/messages/",
            {"content": "A new safe turn"},
            format="json",
        )

    assert response.status_code == 503
    assert contaminated_content not in response.content.decode()
    assert secret_text not in response.content.decode()
    agent.assert_not_awaited()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "secret_text",
    [
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signaturevalue1234567890",
        "A" * 43,
    ],
)
def test_get_messages_does_not_expose_contaminated_message_content(secret_text):
    user = make_user(f"bad-get-{len(secret_text)}")
    conversation = Conversation.objects.create(user=user, title="Chat")
    contaminated_content = f"Old note with embedded credential {secret_text}."
    contaminated = Message.objects.create(
        conversation=conversation,
        role=Message.Role.ASSISTANT,
        content="Previously accepted safe message",
    )
    Message.objects.filter(pk=contaminated.pk).update(content=contaminated_content)
    client, _token = authenticated_client(user)

    response = client.get(f"/api/conversations/{conversation.pk}/messages/")

    assert response.status_code == 503
    assert contaminated_content not in response.content.decode()
    assert secret_text not in response.content.decode()


@pytest.mark.django_db
def test_authenticated_order_preview_uses_one_trusted_snapshot_and_creates_no_order():
    user = make_user("order-preview-api")
    conversation = Conversation.objects.create(user=user, title="Preview")
    add_cart_item(user)
    client, _token = authenticated_client(user)

    from orders.services import build_order_preview

    with (
        patch(
            "conversations.services.build_order_preview",
            wraps=build_order_preview,
        ) as preview_builder,
        patch("conversations.views.run_agent", new=AsyncMock()) as agent,
        patch("genie.mcp_client.MCPClient.call_tool", new=AsyncMock()) as mcp_call,
    ):
        response = client.post(
            f"/api/conversations/{conversation.pk}/order-previews/",
            {},
            format="json",
        )

    assert response.status_code == 201
    assert preview_builder.call_count == 1
    agent.assert_not_awaited()
    mcp_call.assert_not_awaited()
    action = PendingAction.objects.get(pk=response.data["pending_action_id"])
    assert response.data["status"] == PendingAction.Status.AWAITING_CONFIRMATION
    assert action.cart_fingerprint
    assert Decimal(response.data["order_preview"]["subtotal"]) == action.subtotal_snapshot
    assert Decimal(response.data["order_preview"]["delivery_fee"]) == action.delivery_fee_snapshot
    assert Decimal(response.data["order_preview"]["total"]) == action.total_snapshot
    assert response.data["order_preview"]["items"][0]["quantity"] == 2
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0
    response_text = response.content.decode()
    assert "confirmation_id" not in response_text
    assert "confirmation_token_hash" not in response_text
    assert "authorized_actions" not in response_text


@pytest.mark.django_db
def test_application_order_preview_requires_address_and_keeps_cart_intact():
    user = make_user("missing-address-preview")
    user.address = " \t\n "
    user.save(update_fields=("address",))
    conversation = Conversation.objects.create(user=user, title="Preview")
    cart, _dish = add_cart_item(user)
    client, _token = authenticated_client(user)

    response = client.post(
        f"/api/conversations/{conversation.pk}/order-previews/",
        {},
        format="json",
    )

    assert response.status_code == 409
    assert "delivery address" in response.data["detail"].lower()
    assert cart.items.get().quantity == 2
    assert not PendingAction.objects.filter(conversation=conversation).exists()
    assert not Order.objects.filter(user=user).exists()


@pytest.mark.django_db
def test_delegated_mcp_preview_cannot_use_evaluator_missing_address_exception():
    user = make_user("delegated-missing-address")
    user.address = "   "
    user.save(update_fields=("address",))
    cart, _dish = add_cart_item(user)
    client, _token = mcp_authenticated_client(user)

    response = client.post("/api/mcp/order-preview/", {}, format="json")

    assert response.status_code == 409
    assert response.data["detail"] == "The current cart cannot be previewed."
    assert cart.items.get().quantity == 2
    assert not OrderConfirmation.objects.filter(user=user).exists()


@pytest.mark.django_db
def test_order_preview_is_404_for_another_users_conversation():
    owner = make_user("preview-owner")
    other = make_user("preview-other")
    conversation = Conversation.objects.create(user=owner, title="Private")
    add_cart_item(other)
    client, _token = authenticated_client(other)

    response = client.post(
        f"/api/conversations/{conversation.pk}/order-previews/",
        {},
        format="json",
    )

    assert response.status_code == 404
    assert not PendingAction.objects.exists()


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("40.00"))
def test_high_value_order_preview_requires_separate_approval():
    user = make_user("high-preview-api")
    conversation = Conversation.objects.create(user=user, title="Preview")
    add_cart_item(user, price=Decimal("25.00"))
    client, _token = authenticated_client(user)

    response = client.post(
        f"/api/conversations/{conversation.pk}/order-previews/",
        {},
        format="json",
    )

    assert response.status_code == 201
    action = PendingAction.objects.get(pk=response.data["pending_action_id"])
    assert action.status == PendingAction.Status.AWAITING_HIGH_VALUE_APPROVAL
    assert response.data["status"] == PendingAction.Status.AWAITING_HIGH_VALUE_APPROVAL
    assert action.high_value_approved_at is None
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize("cart_state", ["missing", "invalid"])
def test_order_preview_handles_missing_or_invalid_cart_safely(cart_state):
    user = make_user(f"preview-{cart_state}-cart")
    conversation = Conversation.objects.create(user=user, title="Preview")
    if cart_state == "invalid":
        add_cart_item(user, available=False)
    client, _token = authenticated_client(user)

    response = client.post(
        f"/api/conversations/{conversation.pk}/order-previews/",
        {},
        format="json",
    )

    assert response.status_code == 409
    assert "cart cannot be previewed" not in response.content.decode().lower()
    assert not PendingAction.objects.exists()
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db
def test_blocked_preview_order_is_resolved_by_conversations_without_mcp():
    user = make_user("blocked-preview-chat")
    conversation = Conversation.objects.create(user=user, title="Chat")
    add_cart_item(user)
    client, _token = authenticated_client(user)
    blocked = AgentOutcome(response=None, blocked_action="preview_order")

    with (
        patch("conversations.views.run_agent", new=AsyncMock(return_value=blocked)) as agent,
        patch("genie.mcp_client.MCPClient.call_tool", new=AsyncMock()) as mcp_call,
    ):
        response = client.post(
            f"/api/conversations/{conversation.pk}/messages/",
            {"content": "Prepare my order"},
            format="json",
        )

    assert response.status_code == 201
    assert response.data["status"] == PendingAction.Status.AWAITING_CONFIRMATION
    assert response.data["order_preview"]["items"][0]["quantity"] == 2
    assert response.data["assistant_message"]["content"] == (
        "I've prepared your order preview. Please review it before confirming."
    )
    agent.assert_awaited_once()
    assert agent.await_args.kwargs["return_outcome"] is True
    assert "authorized_actions" not in agent.await_args.kwargs
    mcp_call.assert_not_awaited()
    assert list(conversation.messages.values_list("role", flat=True)) == [
        Message.Role.USER,
        Message.Role.ASSISTANT,
    ]
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize("blocked_action", ["place_order", "cancel_order"])
def test_blocked_place_or_cancel_proposal_stays_unexecuted(blocked_action):
    user = make_user(f"blocked-{blocked_action}")
    conversation = Conversation.objects.create(user=user, title="Chat")
    client, _token = authenticated_client(user)
    blocked = AgentOutcome(response=None, blocked_action=blocked_action)

    with (
        patch("conversations.views.run_agent", new=AsyncMock(return_value=blocked)),
        patch("genie.mcp_client.MCPClient.call_tool", new=AsyncMock()) as mcp_call,
    ):
        response = client.post(
            f"/api/conversations/{conversation.pk}/messages/",
            {"content": "Do it"},
            format="json",
        )

    assert response.status_code == 201
    response_text = response.data["assistant_message"]["content"]
    if blocked_action == "place_order":
        assert "not been placed" in response_text
        assert "explicit confirmation flow" in response_text
    else:
        assert "haven't cancelled an order" in response_text.lower()
        assert "select one of your eligible orders" in response_text.lower()
        assert "confirm that preview explicitly" in response_text.lower()
    assert PendingAction.objects.count() == 0
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0
    mcp_call.assert_not_awaited()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "content,prior_assistant",
    [
        ("Cancel my latest order.", None),
        (
            "Order #3.",
            "I haven't cancelled an order. Select one of your eligible orders and request a cancellation preview, then confirm that preview explicitly.",
        ),
        ("Generate a cancellation preview for order #3 from Chaat Hub 1.", None),
    ],
)
def test_conversational_cancellation_prompts_create_owned_preview_without_cancelling(
    content,
    prior_assistant,
):
    user = make_user(f"chat-cancel-preview-{uuid4().hex[:8]}")
    conversation = Conversation.objects.create(user=user, title="Chat cancellation")
    restaurant = Restaurant.objects.create(name="Chaat Hub 1", city="Bengaluru", is_open=True)
    order = Order.objects.create(
        pk=3,
        user=user,
        restaurant=restaurant,
        status=Order.Status.ACCEPTED,
        subtotal=Decimal("75.00"),
        delivery_fee=Decimal("10.00"),
        total=Decimal("85.00"),
        delivery_address=user.address,
    )
    if prior_assistant is not None:
        Message.objects.create(
            conversation=conversation,
            role=Message.Role.ASSISTANT,
            content=prior_assistant,
        )
    client, _token = authenticated_client(user)
    with patch("conversations.views.run_agent", new=AsyncMock()) as agent:
        response = client.post(
            f"/api/conversations/{conversation.pk}/messages/",
            {"content": content},
            format="json",
        )

    assert response.status_code == 201
    preview = response.data["cancellation_preview"]
    assert preview["order"]["id"] == order.pk
    assert preview["order"]["status"] == Order.Status.ACCEPTED
    action = PendingAction.objects.get(pk=preview["pending_action_id"])
    assert action.action_type == PendingAction.ActionType.ORDER_CANCELLATION
    assert action.status == PendingAction.Status.AWAITING_CONFIRMATION
    assert action.user_id == user.pk
    assert action.target_order_id == order.pk
    assert "cancellation preview" in response.data["assistant_message"]["content"].lower()
    order.refresh_from_db()
    assert order.status == Order.Status.ACCEPTED
    assert Order.objects.filter(user=user).count() == 1
    agent.assert_not_awaited()


@pytest.mark.django_db
def test_conversational_cancellation_clarifies_ambiguity_without_leaking_foreign_orders():
    user = make_user("chat-cancel-ambiguous-owner")
    other_user = make_user("chat-cancel-ambiguous-other")
    conversation = Conversation.objects.create(user=user, title="Chat cancellation")
    owner_restaurant = Restaurant.objects.create(
        name="Owner Kitchen", city="Bengaluru", is_open=True
    )
    other_restaurant = Restaurant.objects.create(
        name="Private Kitchen", city="Bengaluru", is_open=True
    )
    first = Order.objects.create(
        pk=3,
        user=user,
        restaurant=owner_restaurant,
        status=Order.Status.PLACED,
        subtotal=Decimal("50.00"),
        delivery_fee=Decimal("10.00"),
        total=Decimal("60.00"),
    )
    second = Order.objects.create(
        user=user,
        restaurant=owner_restaurant,
        status=Order.Status.ACCEPTED,
        subtotal=Decimal("75.00"),
        delivery_fee=Decimal("10.00"),
        total=Decimal("85.00"),
    )
    Order.objects.create(
        user=other_user,
        restaurant=other_restaurant,
        status=Order.Status.ACCEPTED,
        subtotal=Decimal("90.00"),
        delivery_fee=Decimal("10.00"),
        total=Decimal("100.00"),
    )
    client, _token = authenticated_client(user)

    response = client.post(
        f"/api/conversations/{conversation.pk}/messages/",
        {"content": "Cancel my order."},
        format="json",
    )

    assert response.status_code == 201
    assert "Which eligible order" in response.data["assistant_message"]["content"]
    assert f"#{first.pk}" in response.data["assistant_message"]["content"]
    assert f"#{second.pk}" in response.data["assistant_message"]["content"]
    assert "Private Kitchen" not in response.data["assistant_message"]["content"]
    assert "cancellation_preview" not in response.data
    assert PendingAction.objects.filter(user=user).count() == 0


@pytest.mark.django_db
def test_sensitive_validation_still_blocks_unsafe_structured_agent_response():
    user = make_user("unsafe-structured-response")
    conversation = Conversation.objects.create(user=user, title="Chat")
    client, _token = authenticated_client(user)
    unsafe = "Stored text: " + "A" * 43

    with patch(
        "conversations.views.run_agent",
        new=AsyncMock(return_value=AgentOutcome(response=unsafe, blocked_action=None)),
    ):
        response = client.post(
            f"/api/conversations/{conversation.pk}/messages/",
            {"content": "Please help"},
            format="json",
        )

    assert response.status_code == 503
    assert "A" * 43 not in response.content.decode()
    assert list(conversation.messages.values_list("role", flat=True)) == [Message.Role.USER]


def approval_url(conversation, action):
    return (
        f"/api/conversations/{conversation.pk}/pending-actions/"
        f"{action.pk}/approve-high-value/"
    )


def confirmation_url(conversation, action):
    return (
        f"/api/conversations/{conversation.pk}/pending-actions/"
        f"{action.pk}/confirm/"
    )


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("40.00"))
def test_authenticated_high_value_approval_advances_only_to_confirmation():
    user = make_user("approve-high-api")
    conversation = Conversation.objects.create(user=user, title="Preview")
    add_cart_item(user, price=Decimal("25.00"))
    pending_action = create_order_placement_pending_action(user, conversation)
    client, _token = authenticated_client(user)

    with (
        patch("conversations.views.run_agent", new=AsyncMock()) as agent,
        patch("genie.mcp_client.MCPClient.call_tool", new=AsyncMock()) as mcp_call,
    ):
        response = client.post(approval_url(conversation, pending_action), {}, format="json")

    assert response.status_code == 200
    pending_action.refresh_from_db()
    assert pending_action.status == PendingAction.Status.AWAITING_CONFIRMATION
    assert pending_action.high_value_approved_at is not None
    assert response.data["pending_action_id"] == pending_action.pk
    assert response.data["status"] == PendingAction.Status.AWAITING_CONFIRMATION
    assert response.data["high_value_approved_at"] is not None
    assert response.data["expires_at"] is not None
    assert set(response.data) == {
        "pending_action_id",
        "status",
        "high_value_approved_at",
        "expires_at",
    }
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0
    agent.assert_not_awaited()
    mcp_call.assert_not_awaited()


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("40.00"))
def test_high_value_approval_endpoint_requires_authentication():
    user = make_user("approve-unauth")
    conversation = Conversation.objects.create(user=user, title="Preview")
    add_cart_item(user, price=Decimal("25.00"))
    pending_action = create_order_placement_pending_action(user, conversation)
    client = APIClient()

    response = client.post(approval_url(conversation, pending_action), {}, format="json")

    assert response.status_code in {401, 403}
    pending_action.refresh_from_db()
    assert pending_action.status == PendingAction.Status.AWAITING_HIGH_VALUE_APPROVAL


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("40.00"))
def test_high_value_approval_hides_another_users_conversation():
    owner = make_user("approve-owner")
    other = make_user("approve-other")
    conversation = Conversation.objects.create(user=owner, title="Private")
    add_cart_item(owner, price=Decimal("25.00"))
    pending_action = create_order_placement_pending_action(owner, conversation)
    client, _token = authenticated_client(other)

    response = client.post(approval_url(conversation, pending_action), {}, format="json")

    assert response.status_code == 404
    pending_action.refresh_from_db()
    assert pending_action.status == PendingAction.Status.AWAITING_HIGH_VALUE_APPROVAL


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("40.00"))
def test_high_value_approval_hides_action_from_another_conversation():
    user = make_user("approve-foreign-action")
    requested_conversation = Conversation.objects.create(user=user, title="Requested")
    owning_conversation = Conversation.objects.create(user=user, title="Other")
    add_cart_item(user, price=Decimal("25.00"))
    pending_action = create_order_placement_pending_action(user, owning_conversation)
    client, _token = authenticated_client(user)

    response = client.post(
        approval_url(requested_conversation, pending_action), {}, format="json"
    )

    assert response.status_code == 404
    pending_action.refresh_from_db()
    assert pending_action.status == PendingAction.Status.AWAITING_HIGH_VALUE_APPROVAL


@pytest.mark.django_db
def test_low_value_action_cannot_use_high_value_approval_endpoint():
    user = make_user("approve-low-value")
    conversation = Conversation.objects.create(user=user, title="Preview")
    add_cart_item(user, price=Decimal("10.00"))
    pending_action = create_order_placement_pending_action(user, conversation)
    assert pending_action.status == PendingAction.Status.AWAITING_CONFIRMATION
    client, _token = authenticated_client(user)

    response = client.post(approval_url(conversation, pending_action), {}, format="json")

    assert response.status_code == 409
    pending_action.refresh_from_db()
    assert pending_action.status == PendingAction.Status.AWAITING_CONFIRMATION
    assert pending_action.high_value_approved_at is None


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("40.00"))
def test_expired_high_value_action_cannot_be_approved():
    user = make_user("approve-expired")
    conversation = Conversation.objects.create(user=user, title="Preview")
    add_cart_item(user, price=Decimal("25.00"))
    pending_action = create_order_placement_pending_action(user, conversation)
    PendingAction.objects.filter(pk=pending_action.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    client, _token = authenticated_client(user)

    response = client.post(approval_url(conversation, pending_action), {}, format="json")

    assert response.status_code == 409
    pending_action.refresh_from_db()
    assert pending_action.status == PendingAction.Status.AWAITING_HIGH_VALUE_APPROVAL
    assert pending_action.high_value_approved_at is None


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("40.00"))
def test_changed_cart_invalidates_action_through_approval_endpoint():
    user = make_user("approve-changed-cart")
    conversation = Conversation.objects.create(user=user, title="Preview")
    _cart, dish = add_cart_item(user, price=Decimal("25.00"))
    pending_action = create_order_placement_pending_action(user, conversation)
    dish.price = Decimal("30.00")
    dish.save(update_fields=("price",))
    client, _token = authenticated_client(user)

    response = client.post(approval_url(conversation, pending_action), {}, format="json")

    assert response.status_code == 409
    pending_action.refresh_from_db()
    assert pending_action.status == PendingAction.Status.INVALIDATED
    assert pending_action.high_value_approved_at is None
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("40.00"))
def test_changed_delivery_price_invalidates_action_through_approval_endpoint():
    user = make_user("approve-changed-fee")
    conversation = Conversation.objects.create(user=user, title="Preview")
    add_cart_item(user, price=Decimal("25.00"))
    pending_action = create_order_placement_pending_action(user, conversation)
    client, _token = authenticated_client(user)
    with override_settings(ORDER_DELIVERY_FEE=Decimal("5.00")):
        response = client.post(
            approval_url(conversation, pending_action), {}, format="json"
        )

    assert response.status_code == 409
    pending_action.refresh_from_db()
    assert pending_action.status == PendingAction.Status.INVALIDATED
    assert pending_action.high_value_approved_at is None


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("40.00"))
@pytest.mark.parametrize(
    "extra",
    [
        {"cart_fingerprint": "f" * 64},
        {"high_value_approved": True},
        {"user": 123},
        {"authorized_actions": {"place_order": {}}},
    ],
)
def test_high_value_approval_rejects_frontend_control_fields(extra):
    user = make_user(f"approve-extra-{next(iter(extra))}")
    conversation = Conversation.objects.create(user=user, title="Preview")
    add_cart_item(user, price=Decimal("25.00"))
    pending_action = create_order_placement_pending_action(user, conversation)
    client, _token = authenticated_client(user)

    response = client.post(
        approval_url(conversation, pending_action), extra, format="json"
    )

    assert response.status_code == 400
    pending_action.refresh_from_db()
    assert pending_action.status == PendingAction.Status.AWAITING_HIGH_VALUE_APPROVAL
    assert pending_action.high_value_approved_at is None


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("40.00"))
def test_high_value_approval_cannot_be_reused_after_transition():
    user = make_user("approve-reuse")
    conversation = Conversation.objects.create(user=user, title="Preview")
    add_cart_item(user, price=Decimal("25.00"))
    pending_action = create_order_placement_pending_action(user, conversation)
    client, _token = authenticated_client(user)

    first = client.post(approval_url(conversation, pending_action), {}, format="json")
    second = client.post(approval_url(conversation, pending_action), {}, format="json")

    assert first.status_code == 200
    assert second.status_code == 409
    pending_action.refresh_from_db()
    assert pending_action.status == PendingAction.Status.AWAITING_CONFIRMATION
    assert pending_action.high_value_approved_at is not None
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("1000.00"))
def test_low_value_confirmation_places_order_and_returns_safe_order_serializer():
    user = make_user("confirm-low-api")
    conversation = Conversation.objects.create(user=user, title="Preview")
    add_cart_item(user, price=Decimal("25.00"))
    pending_action = create_order_placement_pending_action(user, conversation)
    client, _token = authenticated_client(user)

    with (
        patch("conversations.views.run_agent", new=AsyncMock()) as agent,
        patch("genie.mcp_client.MCPClient.call_tool", new=AsyncMock()) as mcp_call,
    ):
        response = client.post(confirmation_url(conversation, pending_action), {}, format="json")

    assert response.status_code == 201
    pending_action.refresh_from_db()
    assert pending_action.status == PendingAction.Status.COMPLETED
    assert pending_action.result_order_id == response.data["order"]["id"]
    assert pending_action.completed_at is not None
    assert response.data["order"]["status"] == Order.Status.PLACED
    assert response.data["order"]["items"][0]["quantity"] == 2
    assert Order.objects.count() == 1
    confirmation = OrderConfirmation.objects.get(user=user)
    assert confirmation.consumed_at is not None
    assert not CartItem.objects.filter(cart__user=user).exists()
    agent.assert_not_awaited()
    mcp_call.assert_not_awaited()
    body = response.content.decode()
    for forbidden in (
        "confirmation_id",
        "confirmation_token_hash",
        "cart_fingerprint",
        "authorized_actions",
        "user_token",
    ):
        assert forbidden not in body


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("40.00"))
def test_high_value_confirmation_succeeds_only_after_explicit_approval():
    user = make_user("confirm-high-api")
    conversation = Conversation.objects.create(user=user, title="Preview")
    add_cart_item(user, price=Decimal("25.00"))
    pending_action = create_order_placement_pending_action(user, conversation)
    record_high_value_approval(user, conversation, pending_action)
    pending_action.refresh_from_db()
    client, _token = authenticated_client(user)

    response = client.post(confirmation_url(conversation, pending_action), {}, format="json")

    assert response.status_code == 201
    pending_action.refresh_from_db()
    assert pending_action.status == PendingAction.Status.COMPLETED
    assert pending_action.result_order_id == response.data["order"]["id"]
    assert Order.objects.count() == 1
    confirmation = OrderConfirmation.objects.get(user=user)
    assert confirmation.high_value_approved is True
    assert confirmation.consumed_at is not None


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("40.00"))
def test_confirmation_rejects_high_value_action_without_approval():
    user = make_user("confirm-unapproved-high")
    conversation = Conversation.objects.create(user=user, title="Preview")
    add_cart_item(user, price=Decimal("25.00"))
    pending_action = create_order_placement_pending_action(user, conversation)
    PendingAction.objects.filter(pk=pending_action.pk).update(
        status=PendingAction.Status.AWAITING_CONFIRMATION
    )
    client, _token = authenticated_client(user)

    response = client.post(confirmation_url(conversation, pending_action), {}, format="json")

    assert response.status_code == 409
    pending_action.refresh_from_db()
    assert pending_action.status == PendingAction.Status.INVALIDATED
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("1000.00"))
def test_confirmation_endpoint_requires_authentication():
    user = make_user("confirm-unauth-api")
    conversation = Conversation.objects.create(user=user, title="Preview")
    add_cart_item(user)
    pending_action = create_order_placement_pending_action(user, conversation)
    client = APIClient()

    response = client.post(confirmation_url(conversation, pending_action), {}, format="json")

    assert response.status_code in {401, 403}
    pending_action.refresh_from_db()
    assert pending_action.status == PendingAction.Status.AWAITING_CONFIRMATION
    assert Order.objects.count() == 0


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("1000.00"))
def test_confirmation_endpoint_returns_404_for_foreign_conversation_and_action():
    owner = make_user("confirm-api-owner")
    other = make_user("confirm-api-other")
    private_conversation = Conversation.objects.create(user=owner, title="Private")
    owner_action_conversation = Conversation.objects.create(user=owner, title="Owner action")
    add_cart_item(owner)
    pending_action = create_order_placement_pending_action(owner, owner_action_conversation)
    other_client, _token = authenticated_client(other)

    response = other_client.post(
        confirmation_url(private_conversation, pending_action), {}, format="json"
    )

    assert response.status_code == 404
    owner_client, _token = authenticated_client(owner)
    cross_conversation = owner_client.post(
        confirmation_url(private_conversation, pending_action), {}, format="json"
    )
    assert cross_conversation.status_code == 404
    pending_action.refresh_from_db()
    assert pending_action.status == PendingAction.Status.AWAITING_CONFIRMATION
    assert Order.objects.count() == 0


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("1000.00"))
def test_confirmation_endpoint_rejects_foreign_action_type_and_unexpected_fields():
    user = make_user("confirm-api-invalid-action")
    conversation = Conversation.objects.create(user=user, title="Preview")
    restaurant = Restaurant.objects.create(
        name="Cancellation Kitchen",
        city="Bengaluru",
        is_open=True,
    )
    order = Order.objects.create(
        user=user,
        restaurant=restaurant,
        status=Order.Status.PLACED,
        subtotal=Decimal("20.00"),
        delivery_fee=Decimal("0.00"),
        total=Decimal("20.00"),
        delivery_address=user.address,
    )
    cancellation = create_order_cancellation_pending_action(user, conversation, order)
    client, _token = authenticated_client(user)

    wrong_type = client.post(confirmation_url(conversation, cancellation), {}, format="json")
    assert wrong_type.status_code == 409
    assert Order.objects.get(pk=order.pk).status == Order.Status.PLACED

    add_cart_item(user)
    placement = create_order_placement_pending_action(user, conversation)
    invalid_input = client.post(
        confirmation_url(conversation, placement),
        {"authorized_actions": {"place_order": {}}, "confirmation_id": "forged"},
        format="json",
    )
    assert invalid_input.status_code == 400
    placement.refresh_from_db()
    assert placement.status == PendingAction.Status.AWAITING_CONFIRMATION
    assert Order.objects.count() == 1
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("1000.00"))
def test_expired_or_stale_confirmation_is_conflict_and_stale_action_is_invalidated():
    user = make_user("confirm-api-expired-stale")
    conversation = Conversation.objects.create(user=user, title="Preview")
    add_cart_item(user)
    expired = create_order_placement_pending_action(user, conversation)
    PendingAction.objects.filter(pk=expired.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    client, _token = authenticated_client(user)

    expired_response = client.post(confirmation_url(conversation, expired), {}, format="json")
    assert expired_response.status_code == 409
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0

    PendingAction.objects.filter(pk=expired.pk).update(
        status=PendingAction.Status.INVALIDATED,
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    invalidated_response = client.post(
        confirmation_url(conversation, expired), {}, format="json"
    )
    assert invalidated_response.status_code == 409
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("1000.00"))
def test_cart_change_returns_conflict_and_persists_invalidation():
    user = make_user("confirm-api-changed-cart")
    conversation = Conversation.objects.create(user=user, title="Preview")
    _cart, dish = add_cart_item(user)
    pending_action = create_order_placement_pending_action(user, conversation)
    dish.price = Decimal("30.00")
    dish.save(update_fields=("price",))
    client, _token = authenticated_client(user)

    response = client.post(confirmation_url(conversation, pending_action), {}, format="json")

    assert response.status_code == 409
    pending_action.refresh_from_db()
    assert pending_action.status == PendingAction.Status.INVALIDATED
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("1000.00"))
def test_duplicate_api_confirmation_places_only_one_order():
    user = make_user("confirm-api-duplicate")
    conversation = Conversation.objects.create(user=user, title="Preview")
    add_cart_item(user)
    pending_action = create_order_placement_pending_action(user, conversation)
    client, _token = authenticated_client(user)

    first = client.post(confirmation_url(conversation, pending_action), {}, format="json")
    second = client.post(confirmation_url(conversation, pending_action), {}, format="json")

    assert first.status_code == 201
    assert second.status_code == 409
    assert Order.objects.count() == 1
    assert OrderConfirmation.objects.count() == 1


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("1000.00"))
def test_confirmation_api_rolls_back_all_order_work_on_placement_failure():
    user = make_user("confirm-api-rollback")
    conversation = Conversation.objects.create(user=user, title="Preview")
    add_cart_item(user)
    pending_action = create_order_placement_pending_action(user, conversation)
    client, _token = authenticated_client(user)

    def place_then_fail(placed_user, confirmation_id):
        from orders.services import place_confirmed_order

        place_confirmed_order(placed_user, confirmation_id)
        raise RuntimeError("simulated placement failure")

    with patch("conversations.services.place_confirmed_order", side_effect=place_then_fail):
        response = client.post(
            confirmation_url(conversation, pending_action), {}, format="json"
        )

    assert response.status_code == 503
    assert "simulated placement failure" not in response.content.decode()
    pending_action.refresh_from_db()
    assert pending_action.status == PendingAction.Status.AWAITING_CONFIRMATION
    assert pending_action.result_order is None
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0
    assert CartItem.objects.filter(cart__user=user).exists()


def cancellation_preview_url(conversation, order):
    return f"/api/conversations/{conversation.pk}/orders/{order.pk}/cancellation-previews/"


def cancellation_confirmation_url(conversation, action):
    return (
        f"/api/conversations/{conversation.pk}/pending-actions/{action.pk}/"
        "confirm-cancellation/"
    )


def make_api_order(user, status=Order.Status.PLACED):
    restaurant = Restaurant.objects.create(
        name=f"Cancellation restaurant {user.username}",
        city="Bengaluru",
        is_open=True,
    )
    return Order.objects.create(
        user=user,
        restaurant=restaurant,
        status=status,
        subtotal=Decimal("50.00"),
        delivery_fee=Decimal("0.00"),
        total=Decimal("50.00"),
        delivery_address="Safe address",
    )


@pytest.mark.django_db
@pytest.mark.parametrize("order_status", [Order.Status.PLACED, Order.Status.ACCEPTED])
def test_cancellation_preview_is_authenticated_and_does_not_cancel_order(order_status):
    user = make_user(f"cancel-preview-{order_status.lower()}")
    conversation = Conversation.objects.create(user=user, title="Cancellation")
    order = make_api_order(user, order_status)
    client, _token = authenticated_client(user)

    with (
        patch("conversations.views.run_agent", new=AsyncMock()) as agent,
        patch("genie.mcp_client.MCPClient.call_tool", new=AsyncMock()) as mcp_call,
    ):
        response = client.post(cancellation_preview_url(conversation, order), {}, format="json")

    assert response.status_code == 201
    action = PendingAction.objects.get(pk=response.data["pending_action_id"])
    assert action.action_type == PendingAction.ActionType.ORDER_CANCELLATION
    assert action.status == PendingAction.Status.AWAITING_CONFIRMATION
    assert action.target_order_id == order.pk
    assert action.expires_at > timezone.now()
    assert response.data["order"]["status"] == order_status
    order.refresh_from_db()
    assert order.status == order_status
    agent.assert_not_awaited()
    mcp_call.assert_not_awaited()


@pytest.mark.django_db
def test_cancellation_preview_serializes_order_status_from_locked_pending_action():
    user = make_user("cancel-preview-authoritative-status")
    conversation = Conversation.objects.create(user=user, title="Cancellation")
    order = make_api_order(user, Order.Status.PLACED)
    client, _token = authenticated_client(user)
    real_create = create_order_cancellation_pending_action

    def advance_before_locked_preview(preview_user, preview_conversation, initial_order):
        # This runs after the view's initial lookup but before the service locks
        # and reads the authoritative order row.
        Order.objects.filter(pk=initial_order.pk).update(status=Order.Status.ACCEPTED)
        return real_create(preview_user, preview_conversation, initial_order)

    with patch(
        "conversations.views.create_order_cancellation_pending_action",
        side_effect=advance_before_locked_preview,
    ):
        response = client.post(cancellation_preview_url(conversation, order), {}, format="json")

    assert response.status_code == 201
    pending_action = PendingAction.objects.get(pk=response.data["pending_action_id"])
    assert pending_action.target_order.status == Order.Status.ACCEPTED
    assert response.data["order"]["status"] == Order.Status.ACCEPTED


@pytest.mark.django_db
def test_cancellation_preview_rejects_authentication_ownership_and_invalid_status():
    owner = make_user("cancel-preview-owner")
    other = make_user("cancel-preview-other")
    conversation = Conversation.objects.create(user=owner, title="Private")
    foreign_conversation = Conversation.objects.create(user=other, title="Other")
    order = make_api_order(owner)
    client, _token = authenticated_client(owner)
    other_client, _other_token = authenticated_client(other)
    anonymous = APIClient()

    assert anonymous.post(cancellation_preview_url(conversation, order), {}, format="json").status_code == 401
    assert other_client.post(cancellation_preview_url(conversation, order), {}, format="json").status_code == 404
    assert client.post(cancellation_preview_url(foreign_conversation, order), {}, format="json").status_code == 404
    assert client.post(
        cancellation_preview_url(conversation, order), {"user_id": owner.pk}, format="json"
    ).status_code == 400

    Order.objects.filter(pk=order.pk).update(status=Order.Status.PREPARING)
    response = client.post(cancellation_preview_url(conversation, order), {}, format="json")
    assert response.status_code == 409
    assert not PendingAction.objects.exists()


@pytest.mark.django_db
def test_cancellation_confirmation_returns_safe_success_without_agent_or_mcp():
    user = make_user("cancel-confirm-api")
    conversation = Conversation.objects.create(user=user, title="Cancellation")
    order = make_api_order(user)
    action = create_order_cancellation_pending_action(user, conversation, order)
    client, _token = authenticated_client(user)

    with (
        patch("conversations.views.run_agent", new=AsyncMock()) as agent,
        patch("genie.mcp_client.MCPClient.call_tool", new=AsyncMock()) as mcp_call,
    ):
        response = client.post(cancellation_confirmation_url(conversation, action), {}, format="json")

    assert response.status_code == 200
    assert response.data["status"] == PendingAction.Status.COMPLETED
    assert response.data["order"]["status"] == Order.Status.CANCELLED
    assert set(response.data) == {"pending_action_id", "status", "completed_at", "order"}
    assert "confirmation_id" not in response.content.decode()
    assert "authorized_actions" not in response.content.decode()
    action.refresh_from_db()
    assert action.target_order_id == order.pk
    assert action.result_order_id is None
    agent.assert_not_awaited()
    mcp_call.assert_not_awaited()


@pytest.mark.django_db
def test_cancellation_confirmation_rejects_unauthenticated_foreign_and_replayed_requests():
    owner = make_user("cancel-confirm-owner")
    other = make_user("cancel-confirm-other")
    conversation = Conversation.objects.create(user=owner, title="Owner")
    other_conversation = Conversation.objects.create(user=owner, title="Other")
    order = make_api_order(owner)
    action = create_order_cancellation_pending_action(owner, conversation, order)
    owner_client, _token = authenticated_client(owner)
    other_client, _other_token = authenticated_client(other)
    anonymous = APIClient()

    assert anonymous.post(cancellation_confirmation_url(conversation, action), {}, format="json").status_code == 401
    assert other_client.post(cancellation_confirmation_url(conversation, action), {}, format="json").status_code == 404
    assert owner_client.post(cancellation_confirmation_url(other_conversation, action), {}, format="json").status_code == 404
    assert owner_client.post(
        cancellation_confirmation_url(conversation, action), {"approved": True}, format="json"
    ).status_code == 400
    assert owner_client.post(cancellation_confirmation_url(conversation, action), {}, format="json").status_code == 200
    assert owner_client.post(cancellation_confirmation_url(conversation, action), {}, format="json").status_code == 409


@pytest.mark.django_db
def test_cancellation_confirmation_rejects_expired_stale_and_wrong_type_actions():
    user = make_user("cancel-confirm-invalid")
    conversation = Conversation.objects.create(user=user, title="Cancellation")
    client, _token = authenticated_client(user)

    expired_order = make_api_order(user)
    expired = create_order_cancellation_pending_action(user, conversation, expired_order)
    PendingAction.objects.filter(pk=expired.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    response = client.post(cancellation_confirmation_url(conversation, expired), {}, format="json")
    expired.refresh_from_db()
    assert response.status_code == 409
    assert expired.status == PendingAction.Status.EXPIRED
    expired_order.refresh_from_db()
    assert expired_order.status == Order.Status.PLACED

    stale_order = make_api_order(user)
    stale = create_order_cancellation_pending_action(user, conversation, stale_order)
    Order.objects.filter(pk=stale_order.pk).update(status=Order.Status.PREPARING)
    response = client.post(cancellation_confirmation_url(conversation, stale), {}, format="json")
    stale.refresh_from_db()
    assert response.status_code == 409
    assert stale.status == PendingAction.Status.INVALIDATED

    add_cart_item(user)
    placement = create_order_placement_pending_action(user, conversation)
    response = client.post(cancellation_confirmation_url(conversation, placement), {}, format="json")
    assert response.status_code == 409


def execution_url(conversation, action):
    return (
        f"/api/mcp/conversations/{conversation.pk}/pending-actions/"
        f"{action.pk}/execute/"
    )


def post_execution(client, conversation, action, credential, payload):
    return client.post(
        execution_url(conversation, action),
        payload,
        format="json",
        HTTP_X_TWIGGY_EXECUTION_GRANT=credential,
    )


@pytest.mark.django_db
def test_mcp_execution_api_places_low_value_order_and_hides_credentials():
    user = make_user("mcp-exec-low")
    conversation = Conversation.objects.create(user=user, title="Execution")
    add_cart_item(user)
    action = create_order_placement_pending_action(user, conversation)
    grant = issue_api_execution_grant(user, conversation, action)
    client, mcp_token = mcp_authenticated_client(user)

    response = post_execution(
        client, conversation, action, grant.credential, {"operation": "place_order"}
    )

    assert response.status_code == 201
    action.refresh_from_db()
    confirmation = OrderConfirmation.objects.get(user=user)
    assert action.status == PendingAction.Status.COMPLETED
    assert action.execution_grant_consumed_at is not None
    assert action.result_order_id == response.data["order"]["id"]
    assert confirmation.consumed_at is not None
    assert not CartItem.objects.filter(cart__user=user).exists()
    response_text = str(response.data)
    assert grant.credential not in response_text
    assert mcp_token not in response_text
    assert confirmation.confirmation_token_hash not in response_text
    assert action.execution_grant_hash not in response_text


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("40.00"))
def test_mcp_execution_api_requires_and_preserves_high_value_approval():
    user = make_user("mcp-exec-high")
    conversation = Conversation.objects.create(user=user, title="Execution")
    add_cart_item(user)
    action = create_order_placement_pending_action(user, conversation)
    assert action.status == PendingAction.Status.AWAITING_HIGH_VALUE_APPROVAL
    action = record_high_value_approval(user, conversation, action)
    grant = issue_api_execution_grant(user, conversation, action)
    client, _token = mcp_authenticated_client(user)

    response = post_execution(
        client, conversation, action, grant.credential, {"operation": "place_order"}
    )

    assert response.status_code == 201
    action.refresh_from_db()
    assert action.status == PendingAction.Status.COMPLETED
    assert action.high_value_approved_at is not None
    assert Order.objects.count() == 1


@pytest.mark.django_db
def test_mcp_execution_api_cancels_only_authorized_order():
    user = make_user("mcp-exec-cancel")
    conversation = Conversation.objects.create(user=user, title="Execution")
    order = make_api_order(user, Order.Status.ACCEPTED)
    action = create_order_cancellation_pending_action(user, conversation, order)
    grant = issue_api_execution_grant(user, conversation, action)
    client, _token = mcp_authenticated_client(user)

    response = post_execution(
        client,
        conversation,
        action,
        grant.credential,
        {"operation": "cancel_order", "target_order_id": order.pk},
    )

    assert response.status_code == 200
    action.refresh_from_db()
    order.refresh_from_db()
    assert action.status == PendingAction.Status.COMPLETED
    assert action.execution_grant_consumed_at is not None
    assert action.result_order_id is None
    assert order.status == Order.Status.CANCELLED


@pytest.mark.django_db
def test_mcp_execution_api_requires_mcp_purpose_and_keeps_legacy_routes_denied():
    user = make_user("mcp-exec-purpose")
    conversation = Conversation.objects.create(user=user, title="Execution")
    add_cart_item(user)
    action = create_order_placement_pending_action(user, conversation)
    grant = issue_api_execution_grant(user, conversation, action)
    app_client, _app_token = authenticated_client(user)
    mcp_client, _mcp_token = mcp_authenticated_client(user)

    app_response = post_execution(
        app_client, conversation, action, grant.credential, {"operation": "place_order"}
    )
    anonymous_response = APIClient().post(
        execution_url(conversation, action),
        {"operation": "place_order"},
        format="json",
        HTTP_X_TWIGGY_EXECUTION_GRANT=grant.credential,
    )
    legacy_preview = mcp_client.post("/api/orders/preview/", {}, format="json")
    legacy_place = mcp_client.post("/api/orders/place/", {}, format="json")

    assert app_response.status_code == 403
    assert anonymous_response.status_code == 401
    assert legacy_preview.status_code == 403
    assert legacy_place.status_code == 403
    action.refresh_from_db()
    assert action.status == PendingAction.Status.EXECUTION_AUTHORIZED
    assert Order.objects.count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize(
    "header_value,case",
    (
        (None, "missing"),
        ("", "empty"),
        ("short", "short"),
        ("a" * 43 + "!", "invalid-character"),
        ("a" * 43 + "," + "b" * 43, "ambiguous"),
    ),
)
def test_mcp_execution_api_rejects_missing_or_malformed_header(header_value, case):
    user = make_user(f"mcp-exec-header-{case}")
    conversation = Conversation.objects.create(user=user, title="Execution")
    add_cart_item(user)
    action = create_order_placement_pending_action(user, conversation)
    grant = issue_api_execution_grant(user, conversation, action)
    client, _token = mcp_authenticated_client(user)
    header = {} if header_value is None else {"HTTP_X_TWIGGY_EXECUTION_GRANT": header_value}

    response = client.post(
        execution_url(conversation, action),
        {"operation": "place_order"},
        format="json",
        **header,
    )

    assert response.status_code == 400
    assert grant.credential not in str(response.data)
    action.refresh_from_db()
    assert action.status == PendingAction.Status.EXECUTION_AUTHORIZED
    assert Order.objects.count() == 0


@pytest.mark.django_db
def test_mcp_execution_api_rejects_wrong_grant_operation_and_body_grants():
    user = make_user("mcp-exec-wrong-op")
    conversation = Conversation.objects.create(user=user, title="Execution")
    add_cart_item(user)
    action = create_order_placement_pending_action(user, conversation)
    grant = issue_api_execution_grant(user, conversation, action)
    client, _token = mcp_authenticated_client(user)

    wrong_grant = post_execution(
        client, conversation, action, "z" * 43, {"operation": "place_order"}
    )
    wrong_operation = post_execution(
        client,
        conversation,
        action,
        grant.credential,
        {"operation": "cancel_order", "target_order_id": 999},
    )
    body_grant = post_execution(
        client,
        conversation,
        action,
        grant.credential,
        {"operation": "place_order", "execution_grant": grant.credential},
    )
    query_grant = client.post(
        f"{execution_url(conversation, action)}?execution_grant={grant.credential}",
        {"operation": "place_order"},
        format="json",
    )

    assert wrong_grant.status_code == 409
    assert wrong_operation.status_code == 409
    assert body_grant.status_code == 400
    assert query_grant.status_code == 400
    action.refresh_from_db()
    assert action.status == PendingAction.Status.EXECUTION_AUTHORIZED
    assert action.execution_grant_consumed_at is None
    assert Order.objects.count() == 0


@pytest.mark.django_db
def test_mcp_execution_api_hides_cross_user_and_cross_conversation_actions():
    owner = make_user("mcp-exec-owner")
    other = make_user("mcp-exec-other")
    owner_conversation = Conversation.objects.create(user=owner, title="Owner")
    other_conversation = Conversation.objects.create(user=other, title="Other")
    add_cart_item(owner)
    owner_action = create_order_placement_pending_action(owner, owner_conversation)
    owner_grant = issue_api_execution_grant(owner, owner_conversation, owner_action)
    add_cart_item(other)
    other_action = create_order_placement_pending_action(other, other_conversation)
    other_grant = issue_api_execution_grant(other, other_conversation, other_action)
    client, _token = mcp_authenticated_client(owner)

    foreign_conversation = client.post(
        execution_url(other_conversation, other_action),
        {"operation": "place_order"},
        format="json",
        HTTP_X_TWIGGY_EXECUTION_GRANT=other_grant.credential,
    )
    foreign_action = client.post(
        f"/api/mcp/conversations/{owner_conversation.pk}/pending-actions/"
        f"{other_action.pk}/execute/",
        {"operation": "place_order"},
        format="json",
        HTTP_X_TWIGGY_EXECUTION_GRANT=other_grant.credential,
    )

    assert foreign_conversation.status_code == 404
    assert foreign_action.status_code == 404
    owner_action.refresh_from_db()
    other_action.refresh_from_db()
    assert owner_action.status == PendingAction.Status.EXECUTION_AUTHORIZED
    assert other_action.status == PendingAction.Status.EXECUTION_AUTHORIZED
    assert owner_grant.credential not in str(foreign_conversation.data)


@pytest.mark.django_db
def test_mcp_execution_api_rejects_expired_credentials_expired_grants_and_revocation():
    user = make_user("mcp-exec-expiry-revoke")
    conversation = Conversation.objects.create(user=user, title="Execution")
    add_cart_item(user)
    action = create_order_placement_pending_action(user, conversation)
    grant = issue_api_execution_grant(user, conversation, action)
    expired_client, _expired_token = mcp_authenticated_client(user, expired=True)
    expired_credential = post_execution(
        expired_client, conversation, action, grant.credential, {"operation": "place_order"}
    )
    assert expired_credential.status_code == 401
    assert Order.objects.count() == 0

    PendingAction.objects.filter(pk=action.pk).update(
        execution_grant_expires_at=timezone.now() - timedelta(seconds=1)
    )
    client, _token = mcp_authenticated_client(user)
    expired_grant = post_execution(
        client, conversation, action, grant.credential, {"operation": "place_order"}
    )
    assert expired_grant.status_code == 409
    action.refresh_from_db()
    assert action.status == PendingAction.Status.EXPIRED

    action = create_order_placement_pending_action(user, conversation)
    revoked_grant = issue_api_execution_grant(user, conversation, action)
    revoke_execution_grant(user, conversation, action)
    revoked = post_execution(
        client, conversation, action, revoked_grant.credential, {"operation": "place_order"}
    )
    assert revoked.status_code == 409
    assert revoked_grant.credential not in str(revoked.data)
    assert Order.objects.count() == 0


@pytest.mark.django_db
def test_mcp_execution_api_checks_cancel_target_and_changed_cart():
    user = make_user("mcp-exec-changed")
    conversation = Conversation.objects.create(user=user, title="Execution")
    order = make_api_order(user, Order.Status.PLACED)
    action = create_order_cancellation_pending_action(user, conversation, order)
    grant = issue_api_execution_grant(user, conversation, action)
    other_order = make_api_order(user, Order.Status.PLACED)
    client, _token = mcp_authenticated_client(user)

    wrong_target = post_execution(
        client,
        conversation,
        action,
        grant.credential,
        {"operation": "cancel_order", "target_order_id": other_order.pk},
    )
    assert wrong_target.status_code == 409
    order.refresh_from_db()
    action.refresh_from_db()
    assert order.status == Order.Status.PLACED
    assert action.status == PendingAction.Status.EXECUTION_AUTHORIZED

    add_cart_item(user)
    placement = create_order_placement_pending_action(user, conversation)
    placement_grant = issue_api_execution_grant(user, conversation, placement)
    CartItem.objects.filter(cart__user=user).update(quantity=3)
    changed_cart = post_execution(
        client,
        conversation,
        placement,
        placement_grant.credential,
        {"operation": "place_order"},
    )
    assert changed_cart.status_code == 409
    placement.refresh_from_db()
    assert placement.status == PendingAction.Status.INVALIDATED
    assert Order.objects.count() == 2


@pytest.mark.django_db
def test_mcp_execution_api_allows_only_post_and_rejects_duplicate_execution():
    user = make_user("mcp-exec-replay")
    conversation = Conversation.objects.create(user=user, title="Execution")
    add_cart_item(user)
    action = create_order_placement_pending_action(user, conversation)
    grant = issue_api_execution_grant(user, conversation, action)
    client, _token = mcp_authenticated_client(user)

    get_response = client.get(execution_url(conversation, action))
    first = post_execution(
        client, conversation, action, grant.credential, {"operation": "place_order"}
    )
    replay = post_execution(
        client, conversation, action, grant.credential, {"operation": "place_order"}
    )

    assert get_response.status_code == 403
    assert first.status_code == 201
    assert replay.status_code == 409
    assert Order.objects.count() == 1
    assert OrderConfirmation.objects.count() == 1


def via_mcp_url(conversation, action):
    return (
        f"/api/conversations/{conversation.pk}/pending-actions/{action.pk}/"
        "confirm-via-mcp/"
    )


def _mcp_application_dispatcher(user, conversation, action, *, lose_response=False):
    mcp_access = AccessToken.for_user(user)
    mcp_access["credential_purpose"] = "mcp"
    mcp_access[MCP_SCOPES_CLAIM] = sorted(MCP_DELEGATED_SCOPES)
    mcp_token = str(mcp_access)
    mcp_api, _token = mcp_authenticated_client(user)
    mcp = AsyncMock()
    mcp.get_delegated_token = AsyncMock(return_value=mcp_token)

    async def dispatch(**kwargs):
        context = kwargs["execution_context"]
        response = await sync_to_async(post_execution, thread_sensitive=True)(
            mcp_api,
            conversation,
            action,
            context.execution_grant,
            {
                "operation": context.operation,
                **(
                    {"target_order_id": context.target_order_id}
                    if context.target_order_id is not None
                    else {}
                ),
            },
        )
        assert response.status_code in {200, 201}
        if lose_response:
            raise TimeoutError("synthetic lost MCP response")
        return response.data

    mcp.call_tool = AsyncMock(side_effect=dispatch)
    return mcp, mcp_token


@pytest.mark.django_db
def test_confirm_via_mcp_places_only_after_application_confirmation():
    user = make_user("confirm-via-mcp-place")
    conversation = Conversation.objects.create(user=user, title="Place")
    add_cart_item(user)
    action = create_order_placement_pending_action(user, conversation)
    client, application_token = authenticated_client(user)
    mcp, mcp_token = _mcp_application_dispatcher(
        user,
        conversation,
        action,
        lose_response=True,
    )

    with (
        patch("conversations.views.MCPClient", return_value=mcp) as constructor,
        patch("conversations.views.run_agent") as agent,
    ):
        response = client.post(via_mcp_url(conversation, action), {}, format="json")
        replay = client.post(via_mcp_url(conversation, action), {}, format="json")

    assert response.status_code == 201
    assert replay.status_code == 200
    action.refresh_from_db()
    assert action.status == PendingAction.Status.COMPLETED
    assert action.execution_grant_consumed_at is not None
    assert Order.objects.count() == 1
    assert OrderConfirmation.objects.get(user=user).consumed_at is not None
    order = Order.objects.get(pk=response.data["order"]["id"])
    assistant_message = Message.objects.get(
        conversation=conversation,
        role=Message.Role.ASSISTANT,
        metadata__order_confirmation_action_id=action.pk,
    )
    assert response.data["assistant_message"]["id"] == assistant_message.pk
    assert replay.data["assistant_message"]["id"] == assistant_message.pk
    assert assistant_message.content == (
        f"Order #{order.pk} was placed at {order.restaurant.name}. "
        f"Total: INR {order.total}. Status: {order.get_status_display()}."
    )
    assert Message.objects.filter(
        conversation=conversation,
        role=Message.Role.ASSISTANT,
        metadata__order_confirmation_action_id=action.pk,
    ).count() == 1
    history = client.get(f"/api/conversations/{conversation.pk}/messages/")
    assert history.status_code == 200
    assert history.data[-1]["id"] == assistant_message.pk
    assert history.data[-1]["content"] == assistant_message.content
    constructor.assert_called_once_with()
    agent.assert_not_called()
    mcp.get_delegated_token.assert_awaited_once_with(application_token=application_token)
    mcp.call_tool.assert_awaited_once()
    call = mcp.call_tool.await_args.kwargs
    assert call["tool_name"] == "place_order"
    assert call["arguments"] == {
        "confirmation_id": f"pending-action:{conversation.pk}:{action.pk}"
    }
    assert call["user_token"] == mcp_token
    assert application_token not in str(call["arguments"])
    assert "execution_grant" not in str(response.data)
    assert mcp_token not in str(response.data)


@pytest.mark.django_db
def test_completed_order_retry_recovers_confirmation_message_without_replacing_order():
    user = make_user("confirm-via-mcp-message-recovery")
    conversation = Conversation.objects.create(user=user, title="Message recovery")
    add_cart_item(user)
    action = create_order_placement_pending_action(user, conversation)
    client, _application_token = authenticated_client(user)
    mcp, _mcp_token = _mcp_application_dispatcher(user, conversation, action)

    with (
        patch("conversations.views.MCPClient", return_value=mcp),
        patch(
            "conversations.views._persist_order_confirmation_message",
            side_effect=RuntimeError("synthetic message persistence failure"),
        ),
    ):
        failed_response = client.post(
            via_mcp_url(conversation, action), {}, format="json"
        )

    assert failed_response.status_code == 503
    action.refresh_from_db()
    assert action.status == PendingAction.Status.COMPLETED
    assert Order.objects.count() == 1
    assert not Message.objects.filter(
        conversation=conversation,
        role=Message.Role.ASSISTANT,
        metadata__order_confirmation_action_id=action.pk,
    ).exists()

    with patch("conversations.views.MCPClient", return_value=mcp):
        recovered_response = client.post(
            via_mcp_url(conversation, action), {}, format="json"
        )

    assert recovered_response.status_code == 200
    assert recovered_response.data["order"]["id"] == action.result_order_id
    assert recovered_response.data["assistant_message"]["content"]
    assert Order.objects.count() == 1
    assert Message.objects.filter(
        conversation=conversation,
        role=Message.Role.ASSISTANT,
        metadata__order_confirmation_action_id=action.pk,
    ).count() == 1
    mcp.call_tool.assert_awaited_once()


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("40.00"))
def test_confirm_via_mcp_requires_separate_high_value_approval():
    user = make_user("confirm-via-mcp-high")
    conversation = Conversation.objects.create(user=user, title="High")
    add_cart_item(user, price=Decimal("50.00"))
    action = create_order_placement_pending_action(user, conversation)
    client, _application_token = authenticated_client(user)
    mcp, _mcp_token = _mcp_application_dispatcher(user, conversation, action)

    with patch("conversations.views.MCPClient", return_value=mcp):
        rejected = client.post(via_mcp_url(conversation, action), {}, format="json")
        assert not Message.objects.filter(
            conversation=conversation,
            role=Message.Role.ASSISTANT,
            metadata__order_confirmation_action_id=action.pk,
        ).exists()
        approved = client.post(
            f"/api/conversations/{conversation.pk}/pending-actions/{action.pk}/approve-high-value/",
            {},
            format="json",
        )
        placed = client.post(via_mcp_url(conversation, action), {}, format="json")

    assert rejected.status_code == 409
    assert approved.status_code == 200
    assert placed.status_code == 201
    action.refresh_from_db()
    assert action.high_value_approved_at is not None
    assert action.status == PendingAction.Status.COMPLETED
    assert Order.objects.count() == 1
    confirmation_message = Message.objects.get(
        conversation=conversation,
        role=Message.Role.ASSISTANT,
        metadata__order_confirmation_action_id=action.pk,
    )
    assert f"Order #{action.result_order_id}" in confirmation_message.content
    assert mcp.call_tool.await_count == 1


@pytest.mark.django_db
def test_confirm_via_mcp_cancels_only_selected_order_and_recovers_lost_response():
    user = make_user("confirm-via-mcp-cancel")
    conversation = Conversation.objects.create(user=user, title="Cancel")
    order = make_api_order(user, Order.Status.ACCEPTED)
    action = create_order_cancellation_pending_action(user, conversation, order)
    client, _application_token = authenticated_client(user)
    mcp, _mcp_token = _mcp_application_dispatcher(
        user, conversation, action, lose_response=True
    )

    with patch("conversations.views.MCPClient", return_value=mcp):
        response = client.post(via_mcp_url(conversation, action), {}, format="json")

    assert response.status_code == 200
    action.refresh_from_db()
    order.refresh_from_db()
    assert action.status == PendingAction.Status.COMPLETED
    assert action.result_order_id is None
    assert order.status == Order.Status.CANCELLED
    mcp.call_tool.assert_awaited_once()


@pytest.mark.django_db
def test_confirm_via_mcp_revokes_unused_grant_after_dispatch_failure():
    user = make_user("confirm-via-mcp-failure")
    conversation = Conversation.objects.create(user=user, title="Failure")
    add_cart_item(user)
    action = create_order_placement_pending_action(user, conversation)
    client, _application_token = authenticated_client(user)
    mcp, _mcp_token = _mcp_application_dispatcher(user, conversation, action)
    mcp.call_tool = AsyncMock(side_effect=TimeoutError("synthetic transport failure"))

    with patch("conversations.views.MCPClient", return_value=mcp):
        response = client.post(via_mcp_url(conversation, action), {}, format="json")

    assert response.status_code == 409
    action.refresh_from_db()
    assert action.status == PendingAction.Status.INVALIDATED
    assert action.execution_grant_hash is not None
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0
    assert not Message.objects.filter(
        conversation=conversation,
        role=Message.Role.ASSISTANT,
        metadata__order_confirmation_action_id=action.pk,
    ).exists()


@pytest.mark.django_db
def test_confirm_via_mcp_logs_only_sanitized_structured_tool_failure(caplog):
    user = make_user("confirm-via-mcp-sanitized-error")
    conversation = Conversation.objects.create(user=user, title="Structured tool error")
    add_cart_item(user)
    action = create_order_placement_pending_action(user, conversation)
    client, _application_token = authenticated_client(user)
    mcp, _mcp_token = _mcp_application_dispatcher(user, conversation, action)
    mcp.call_tool = AsyncMock(
        return_value={
            "ok": False,
            "error": {
                "code": "application_confirmation_required",
                "message": "synthetic-sensitive-tool-message",
            },
        }
    )

    with patch("conversations.views.MCPClient", return_value=mcp):
        response = client.post(via_mcp_url(conversation, action), {}, format="json")

    assert response.status_code == 409
    assert "category=mcp_tool_result_error" in caplog.text
    assert "tool=place_order" in caplog.text
    assert "callback_available=False" in caplog.text
    assert "execution_endpoint_reached=False" in caplog.text
    assert "tool_error_code=application_confirmation_required" in caplog.text
    assert "synthetic-sensitive-tool-message" not in caplog.text
    action.refresh_from_db()
    assert action.status == PendingAction.Status.INVALIDATED
    assert action.execution_grant_consumed_at is None
    assert Order.objects.count() == 0


@pytest.mark.django_db
def test_safe_mcp_preview_returns_no_confirmation_and_legacy_mutations_are_blocked():
    user = make_user("safe-mcp-preview")
    add_cart_item(user)
    client, _token = mcp_authenticated_client(user)

    preview = client.post("/api/mcp/order-preview/", {}, format="json")
    approval_attempt = client.post(
        "/api/mcp/order-preview/", {"approve_high_value": True}, format="json"
    )
    legacy_preview = client.post("/api/orders/preview/", {}, format="json")
    legacy_place = client.post(
        "/api/orders/place/", {"confirmation_id": "x" * 43}, format="json"
    )
    legacy_cancel = client.post("/api/orders/1/cancel/", {}, format="json")

    assert preview.status_code == 200
    assert preview.data["confirmation_id"] is None
    assert preview.data["expires_at"] is None
    assert preview.data["high_value_approved"] is False
    assert approval_attempt.status_code == 400
    assert legacy_preview.status_code == 403
    assert legacy_place.status_code == 403
    assert legacy_cancel.status_code == 403
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db
def test_legacy_application_order_mutations_cannot_bypass_pending_actions():
    user = make_user("legacy-route-disabled")
    order = make_api_order(user, Order.Status.PLACED)
    client, _token = authenticated_client(user)

    responses = (
        client.post("/api/orders/preview/", {}, format="json"),
        client.post("/api/orders/place/", {"confirmation_id": "x" * 43}, format="json"),
        client.post(f"/api/orders/{order.pk}/cancel/", {}, format="json"),
    )

    assert [response.status_code for response in responses] == [409, 409, 409]
    order.refresh_from_db()
    assert order.status == Order.Status.PLACED
    assert Order.objects.count() == 1
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db
def test_confirm_via_mcp_requires_application_purpose_empty_body_and_owned_action():
    user = make_user("confirm-via-mcp-scope")
    other = make_user("confirm-via-mcp-foreign")
    conversation = Conversation.objects.create(user=user, title="Owned")
    foreign_conversation = Conversation.objects.create(user=other, title="Foreign")
    add_cart_item(user)
    owned_action = create_order_placement_pending_action(user, conversation)
    add_cart_item(other)
    foreign_action = create_order_placement_pending_action(other, foreign_conversation)
    app_client, _app_token = authenticated_client(user)
    mcp_client, _mcp_token = mcp_authenticated_client(user)

    mcp_response = mcp_client.post(via_mcp_url(conversation, owned_action), {}, format="json")
    unexpected_field = app_client.post(
        via_mcp_url(conversation, owned_action),
        {"authorized_actions": ["place_order"]},
        format="json",
    )
    cross_user = app_client.post(via_mcp_url(foreign_conversation, foreign_action), {}, format="json")
    cross_conversation = app_client.post(via_mcp_url(conversation, foreign_action), {}, format="json")

    assert mcp_response.status_code == 403
    assert unexpected_field.status_code == 400
    assert cross_user.status_code == 404
    assert cross_conversation.status_code == 404
    owned_action.refresh_from_db()
    foreign_action.refresh_from_db()
    assert owned_action.status == PendingAction.Status.AWAITING_CONFIRMATION
    assert foreign_action.status == PendingAction.Status.AWAITING_CONFIRMATION
    assert Order.objects.count() == 0
    assert OrderConfirmation.objects.count() == 0


@pytest.mark.django_db(transaction=True)
@override_settings(
    DJANGO_ENV="production",
    ALLOWED_HOSTS=["testserver", "django", "localhost", "127.0.0.1"],
)
def test_application_confirmation_runs_through_real_mcp_asgi_to_django_execution_api(
    monkeypatch,
):
    import httpx
    import httpx2

    monkeypatch.setenv("MCP_PUBLIC_URL", "https://mcp.example.test/mcp")
    monkeypatch.setenv("MCP_INTERNAL_HOST", "mcp:8001")
    mcp_root = Path(__file__).resolve().parents[2] / "mcp-server"
    monkeypatch.syspath_prepend(str(mcp_root))
    spec = importlib.util.spec_from_file_location(
        "twiggy_mcp_server_e2e", mcp_root / "server.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    from config.asgi import application as django_application
    from genie.mcp_client import MCPClient

    user = make_user("real-mcp-e2e")
    conversation = Conversation.objects.create(user=user, title="Real transport")
    add_cart_item(user, price=Decimal("75.00"))
    action = create_order_placement_pending_action(user, conversation)
    application_client, application_token = authenticated_client(user)
    parent_expiry = AccessToken(application_token)["exp"]
    delegated = AccessToken.for_user(user)
    delegated["credential_purpose"] = "mcp"
    delegated[MCP_SCOPES_CLAIM] = sorted(MCP_DELEGATED_SCOPES)
    delegated["exp"] = parent_expiry - 30
    delegated_token = str(delegated)

    mcp_app = module.create_app(
        django_api_base_url="http://django:8000",
        verifier_client=httpx.AsyncClient(
            transport=httpx.ASGITransport(app=django_application),
            base_url="http://django:8000",
        ),
        commerce_client=httpx.AsyncClient(
            transport=httpx.ASGITransport(app=django_application),
            base_url="http://django:8000",
        ),
    )

    original_async_client = httpx2.AsyncClient

    monkeypatch.setenv("MCP_SERVER_URL", "http://mcp:8001/mcp")

    def mcp_asgi_client(*args, **kwargs):
        kwargs["transport"] = httpx2.ASGITransport(app=mcp_app)
        kwargs["base_url"] = "http://mcp:8001"
        return original_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx2, "AsyncClient", mcp_asgi_client)
    monkeypatch.setattr(MCPClient, "get_delegated_token", AsyncMock(return_value=delegated_token))
    errors = []
    original_call_tool = MCPClient.call_tool

    async def capture_call_error(self, **kwargs):
        try:
            async with mcp_app.router.lifespan_context(mcp_app):
                return await original_call_tool(self, **kwargs)
        except Exception as exc:
            errors.append((type(exc).__name__, str(exc)))
            raise

    monkeypatch.setattr(MCPClient, "call_tool", capture_call_error)

    response = application_client.post(via_mcp_url(conversation, action), {}, format="json")

    assert response.status_code == 201, (response.data, errors)
    action.refresh_from_db()
    assert action.status == PendingAction.Status.COMPLETED
    assert action.result_order_id == response.data["order"]["id"]
    assert Order.objects.count() == 1
    assert OrderConfirmation.objects.get(user=user).consumed_at is not None
    assert CartItem.objects.filter(cart__user=user).count() == 0
    assert application_token not in str(response.data)
    assert delegated_token not in str(response.data)


@pytest.mark.django_db(transaction=True)
@override_settings(
    DJANGO_ENV="production",
    ALLOWED_HOSTS=["testserver", "django", "localhost", "127.0.0.1"],
)
def test_application_cancellation_runs_through_real_mcp_asgi_to_django_execution_api(
    monkeypatch,
):
    import httpx
    import httpx2

    monkeypatch.setenv("MCP_PUBLIC_URL", "https://mcp.example.test/mcp")
    monkeypatch.setenv("MCP_INTERNAL_HOST", "mcp:8001")
    mcp_root = Path(__file__).resolve().parents[2] / "mcp-server"
    monkeypatch.syspath_prepend(str(mcp_root))
    spec = importlib.util.spec_from_file_location(
        "twiggy_mcp_server_cancel_e2e", mcp_root / "server.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    from config.asgi import application as django_application
    from genie.mcp_client import MCPClient

    user = make_user("real-mcp-cancel-e2e")
    conversation = Conversation.objects.create(user=user, title="Real cancellation transport")
    restaurant = Restaurant.objects.create(name="Chaat Hub 1", city="Bengaluru", is_open=True)
    order = Order.objects.create(
        pk=3,
        user=user,
        restaurant=restaurant,
        status=Order.Status.ACCEPTED,
        subtotal=Decimal("75.00"),
        delivery_fee=Decimal("10.00"),
        total=Decimal("85.00"),
        delivery_address=user.address,
    )
    application_client, application_token = authenticated_client(user)
    parent_expiry = AccessToken(application_token)["exp"]
    delegated = AccessToken.for_user(user)
    delegated["credential_purpose"] = "mcp"
    delegated[MCP_SCOPES_CLAIM] = sorted(MCP_DELEGATED_SCOPES)
    delegated["exp"] = parent_expiry - 30
    delegated_token = str(delegated)

    mcp_app = module.create_app(
        django_api_base_url="http://django:8000",
        verifier_client=httpx.AsyncClient(
            transport=httpx.ASGITransport(app=django_application),
            base_url="http://django:8000",
        ),
        commerce_client=httpx.AsyncClient(
            transport=httpx.ASGITransport(app=django_application),
            base_url="http://django:8000",
        ),
    )

    original_async_client = httpx2.AsyncClient

    monkeypatch.setenv("MCP_SERVER_URL", "http://mcp:8001/mcp")

    def mcp_asgi_client(*args, **kwargs):
        kwargs["transport"] = httpx2.ASGITransport(app=mcp_app)
        kwargs["base_url"] = "http://mcp:8001"
        return original_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx2, "AsyncClient", mcp_asgi_client)
    monkeypatch.setattr(MCPClient, "get_delegated_token", AsyncMock(return_value=delegated_token))
    errors = []
    original_call_tool = MCPClient.call_tool

    async def capture_call_error(self, **kwargs):
        try:
            async with mcp_app.router.lifespan_context(mcp_app):
                return await original_call_tool(self, **kwargs)
        except Exception as exc:
            errors.append((type(exc).__name__, str(exc)))
            raise

    monkeypatch.setattr(MCPClient, "call_tool", capture_call_error)

    preview_response = application_client.post(
        f"/api/conversations/{conversation.pk}/messages/",
        {"content": "Generate a cancellation preview for order #3 from Chaat Hub 1."},
        format="json",
    )
    assert preview_response.status_code == 201
    preview = preview_response.data["cancellation_preview"]
    assert preview["order"]["id"] == order.pk
    assert preview["order"]["status"] == Order.Status.ACCEPTED
    action = PendingAction.objects.get(pk=preview["pending_action_id"])
    assert action.status == PendingAction.Status.AWAITING_CONFIRMATION
    assert Order.objects.get(pk=order.pk).status == Order.Status.ACCEPTED

    response = application_client.post(via_mcp_url(conversation, action), {}, format="json")

    assert response.status_code == 200, (response.data, errors)
    action.refresh_from_db()
    order.refresh_from_db()
    assert action.status == PendingAction.Status.COMPLETED
    assert action.execution_grant_consumed_at is not None
    assert order.status == Order.Status.CANCELLED
    assert Order.objects.filter(user=user).count() == 1
    assert application_token not in str(response.data)
    assert delegated_token not in str(response.data)


@pytest.mark.django_db(transaction=True)
def test_external_evaluation_token_completes_contract_through_real_mcp_client(monkeypatch):
    import asyncio
    import json
    import httpx
    import httpx2
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    mcp_root = Path(__file__).resolve().parents[2] / "mcp-server"
    monkeypatch.syspath_prepend(str(mcp_root))
    spec = importlib.util.spec_from_file_location(
        "twiggy_external_mcp_e2e", mcp_root / "server.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    from config.asgi import application as django_application

    token_response = APIClient().post(
        "/api/eval/token/",
        {
            "diet": "jain",
            "allergens": ["peanuts"],
            "city": "Bengaluru",
            "budget": "500.00",
        },
        format="json",
    )
    assert token_response.status_code == 200
    token = token_response.data["token"]
    token_claims = AccessToken(token)
    user = User.objects.get(pk=token_claims["user_id"])
    assert user.address == ""

    restaurant = Restaurant.objects.create(
        name="Synthetic MCP Contract Kitchen",
        city="Bengaluru",
        is_open=True,
    )
    dish = Dish.objects.create(
        restaurant=restaurant,
        name="Synthetic Jain Bowl",
        is_veg=True,
        contains_egg=False,
        is_jain_friendly=True,
        allergens=[],
        allergens_known=True,
        price=Decimal("35.00"),
        prep_time_minutes=12,
        is_available=True,
    )

    mcp_app = module.create_app(
        django_api_base_url="http://127.0.0.1:8000",
        verifier_client=httpx.AsyncClient(
            transport=httpx.ASGITransport(app=django_application),
            base_url="http://127.0.0.1:8000",
        ),
        commerce_client=httpx.AsyncClient(
            transport=httpx.ASGITransport(app=django_application),
            base_url="http://127.0.0.1:8000",
        ),
    )
    original_async_client = httpx2.AsyncClient

    def mcp_asgi_client(*args, **kwargs):
        kwargs["transport"] = httpx2.ASGITransport(app=mcp_app)
        kwargs["base_url"] = "http://127.0.0.1:8001"
        return original_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx2, "AsyncClient", mcp_asgi_client)

    def decoded(result):
        values = []
        for block in result.content:
            if getattr(block, "text", None):
                try:
                    parsed = json.loads(block.text)
                    if isinstance(parsed, str):
                        try:
                            parsed = json.loads(parsed)
                        except ValueError:
                            pass
                    values.append(parsed)
                except ValueError:
                    values.append(block.text)
        if len(values) == 1:
            return values[0]
        return values

    async def workflow():
        async with mcp_app.router.lifespan_context(mcp_app):
            async with original_async_client(
                transport=httpx2.ASGITransport(app=mcp_app),
                base_url="http://127.0.0.1:8001",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json, text/event-stream",
                },
            ) as transport_client:
                async with streamable_http_client(
                    "http://127.0.0.1:8001/mcp",
                    http_client=transport_client,
                ) as (read_stream, write_stream):
                    async with ClientSession(read_stream, write_stream) as session:
                        await session.initialize()
                        tools = await session.list_tools()
                        schemas = {tool.name: tool.input_schema for tool in tools.tools}
                        expected = {
                            "search_restaurants", "get_menu", "add_to_cart", "view_cart",
                            "preview_order", "place_order", "track_order", "cancel_order",
                        }
                        assert set(schemas) == expected
                        assert schemas["place_order"]["properties"]["confirmation_id"]["type"] == "string"
                        assert schemas["cancel_order"]["properties"]["order_id"]["type"] == "integer"
                        assert schemas["preview_order"]["properties"]["approve_high_value"]["type"] == "boolean"

                        searched = decoded(await session.call_tool(
                            "search_restaurants", {"city": "Bengaluru", "is_veg": True}
                        ))
                        searched_rows = searched if isinstance(searched, list) else [searched]
                        assert any(row["id"] == restaurant.pk for row in searched_rows)
                        menu = decoded(await session.call_tool(
                            "get_menu",
                            {
                                "restaurant_id": restaurant.pk,
                                "is_veg": True,
                                "is_jain_friendly": True,
                                "max_price": "500",
                            },
                        ))
                        menu_rows = menu if isinstance(menu, list) else [menu]
                        assert any(row["id"] == dish.pk for row in menu_rows)
                        added = decoded(await session.call_tool(
                            "add_to_cart", {"dish_id": dish.pk, "quantity": 1}
                        ))
                        assert added["quantity"] == 1
                        cart = decoded(await session.call_tool("view_cart", {}))
                        assert cart["items"][0]["dish"]["id"] == dish.pk
                        preview = decoded(await session.call_tool("preview_order", {}))
                        confirmation_id = preview["confirmation_id"]
                        assert isinstance(confirmation_id, str) and len(confirmation_id) >= 40
                        assert preview["expires_at"]
                        assert preview["user_confirmation_required"] is True

                        # The synthetic evaluator is acting as the external client
                        # after obtaining user confirmation outside the MCP protocol.
                        placed = decoded(await session.call_tool(
                            "place_order", {"confirmation_id": confirmation_id}
                        ))
                        assert placed["status"] == Order.Status.PLACED
                        order_id = placed["id"]
                        replay = decoded(await session.call_tool(
                            "place_order", {"confirmation_id": confirmation_id}
                        ))
                        assert replay["error"]["status_code"] == 409
                        tracked = decoded(await session.call_tool(
                            "track_order", {"order_id": order_id}
                        ))
                        assert tracked["id"] == order_id
                        cancelled = decoded(await session.call_tool(
                            "cancel_order", {"order_id": order_id}
                        ))
                        assert cancelled["status"] == Order.Status.CANCELLED
                        cancel_replay = decoded(await session.call_tool(
                            "cancel_order", {"order_id": order_id}
                        ))
                        assert cancel_replay["error"]["status_code"] == 409

    asyncio.run(workflow())
    assert not Order.objects.filter(user=user, status=Order.Status.PLACED).exists()
