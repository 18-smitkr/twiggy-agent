from datetime import datetime, timedelta, timezone
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command, CommandError
from django.db import connection
from django.core.cache import cache
from django.test import override_settings
from rest_framework.test import APIClient
from rest_framework.exceptions import AuthenticationFailed, ValidationError
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from accounts.authentication import (
    MCP_DELEGATED_SCOPES,
    MCP_EXTERNAL_SCOPES,
    MCP_SCOPE_ORDER_PLACE,
    MCP_SCOPES_CLAIM,
)

from accounts.evaluation_provisioning import provision_local_application_evaluation
from accounts.views import _issue_mcp_access_token


User = get_user_model()


@pytest.fixture(autouse=True)
def clear_throttle_cache():
    cache.clear()


def registration_data(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "username": "twiggy-user",
        "email": "twiggy@example.com",
        "password": "StrongPassword!42",
        "first_name": "Twiggy",
        "last_name": "Tester",
    }
    data.update(overrides)
    return data


def evaluation_data(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "diet": "veg",
        "allergens": ["peanuts"],
        "city": "Bengaluru",
        "budget": 500,
    }
    data.update(overrides)
    return data


def local_evaluation_data(**overrides: object) -> dict[str, object]:
    data = evaluation_data(
        first_name="Eval",
        last_name="Runner",
        phone_number="555-0100",
        address="10 Test Street, Bengaluru",
        delivery_latitude="12.971600",
        delivery_longitude="77.594600",
    )
    data.update(overrides)
    return data


@pytest.mark.django_db
def test_registration_creates_user_with_hashed_password() -> None:
    response = APIClient().post(
        "/api/auth/register/", registration_data(), format="json"
    )

    assert response.status_code == 201
    user = User.objects.get(username="twiggy-user")
    assert user.email == "twiggy@example.com"
    assert user.password != "StrongPassword!42"
    assert user.check_password("StrongPassword!42")
    assert "password" not in response.data


@pytest.mark.django_db
def test_login_returns_access_and_refresh_tokens() -> None:
    User.objects.create_user(
        username="login-user",
        email="login@example.com",
        password="StrongPassword!42",
    )

    response = APIClient().post(
        "/api/auth/login/",
        {"username": "login-user", "password": "StrongPassword!42"},
        format="json",
    )

    assert response.status_code == 200
    assert set(response.data) == {"access", "refresh"}
    assert AccessToken(response.data["access"])["credential_purpose"] == "application"
    assert RefreshToken(response.data["refresh"])["credential_purpose"] == "application"


@pytest.mark.django_db
def test_login_cannot_be_asked_to_issue_a_different_purpose() -> None:
    User.objects.create_user(
        username="purpose-login", email="purpose-login@example.com", password="StrongPassword!42"
    )
    response = APIClient().post(
        "/api/auth/login/",
        {
            "username": "purpose-login",
            "password": "StrongPassword!42",
            "credential_purpose": "mcp",
        },
        format="json",
    )
    assert response.status_code == 200
    assert AccessToken(response.data["access"])["credential_purpose"] == "application"


@pytest.mark.django_db
def test_application_refresh_preserves_purpose_and_rejects_mcp_refresh() -> None:
    user = User.objects.create_user(
        username="refresh-user", email="refresh@example.com", password="StrongPassword!42"
    )
    app_refresh = RefreshToken.for_user(user)
    app_refresh["credential_purpose"] = "application"
    response = APIClient().post(
        "/api/auth/refresh/", {"refresh": str(app_refresh)}, format="json"
    )
    assert response.status_code == 200
    assert AccessToken(response.data["access"])["credential_purpose"] == "application"
    assert RefreshToken(response.data["refresh"])["credential_purpose"] == "application"

    rotated = APIClient().post(
        "/api/auth/refresh/", {"refresh": response.data["refresh"]}, format="json"
    )
    assert rotated.status_code == 200
    assert AccessToken(rotated.data["access"])["credential_purpose"] == "application"
    assert RefreshToken(rotated.data["refresh"])["credential_purpose"] == "application"

    mcp_refresh = RefreshToken.for_user(user)
    mcp_refresh["credential_purpose"] = "mcp"
    denied = APIClient().post(
        "/api/auth/refresh/", {"refresh": str(mcp_refresh)}, format="json"
    )
    assert denied.status_code == 401

    mcp_access = AccessToken.for_user(user)
    mcp_access["credential_purpose"] = "mcp"
    bearer_client = APIClient()
    bearer_client.credentials(HTTP_AUTHORIZATION=f"Bearer {mcp_access}")
    assert bearer_client.post(
        "/api/auth/refresh/", {"refresh": str(app_refresh)}, format="json"
    ).status_code == 403


@pytest.mark.django_db
def test_unknown_and_legacy_unscoped_access_tokens_fail_closed() -> None:
    user = User.objects.create_user(
        username="purpose-user", email="purpose@example.com", password="StrongPassword!42"
    )
    missing_purpose = AccessToken.for_user(user)
    unsupported_purpose = AccessToken.for_user(user)
    unsupported_purpose["credential_purpose"] = "admin"
    for token in (missing_purpose, unsupported_purpose):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        assert client.get("/api/profile/").status_code == 401


@pytest.mark.django_db
def test_expired_mcp_and_non_access_jwt_credentials_fail_authentication() -> None:
    user = User.objects.create_user(
        username="expired-mcp", email="expired-mcp@example.com"
    )
    expired = AccessToken.for_user(user)
    expired["credential_purpose"] = "mcp"
    expired["exp"] = int(datetime.now(timezone.utc).timestamp()) - 1
    refresh = RefreshToken.for_user(user)
    refresh["credential_purpose"] = "mcp"

    for credential in (str(expired), str(refresh), "not-a-jwt"):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {credential}")
        assert client.get("/api/profile/").status_code == 401


@pytest.mark.django_db
def test_evaluation_token_supports_owned_external_order_workflow() -> None:
    from cart.models import CartItem
    from menu.models import Dish
    from orders.models import Order
    from restaurants.models import Restaurant

    response = APIClient().post("/api/eval/token/", evaluation_data(), format="json")
    assert response.status_code == 200
    token = AccessToken(response.data["token"])
    assert token["credential_purpose"] == "mcp"
    assert set(token[MCP_SCOPES_CLAIM]) == set(MCP_EXTERNAL_SCOPES)
    purpose_override = APIClient().post(
        "/api/eval/token/",
        evaluation_data(credential_purpose="application"),
        format="json",
    )
    assert purpose_override.status_code == 400

    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['token']}")
    user = User.objects.get(pk=token["user_id"])
    restaurant = Restaurant.objects.create(
        name="MCP Allowlist Kitchen", city="Bengaluru", is_open=True
    )
    dish = Dish.objects.create(
        restaurant=restaurant,
        name="MCP Eligible Bowl",
        is_veg=True,
        contains_egg=False,
        is_jain_friendly=True,
        allergens=[],
        allergens_known=True,
        price=Decimal("35.00"),
        prep_time_minutes=12,
        is_available=True,
    )
    owned_order = Order.objects.create(
        user=user,
        restaurant=restaurant,
        status=Order.Status.PLACED,
        subtotal=Decimal("35.00"),
        delivery_fee=Decimal("0.00"),
        total=Decimal("35.00"),
    )
    other_user = User.objects.create_user(
        username="mcp-foreign-owner", email="mcp-foreign@example.com"
    )
    foreign_order = Order.objects.create(
        user=other_user,
        restaurant=restaurant,
        status=Order.Status.PLACED,
        subtotal=Decimal("35.00"),
        delivery_fee=Decimal("0.00"),
        total=Decimal("35.00"),
    )

    profile = client.get("/api/profile/")
    restaurants = client.get("/api/restaurants/?city=Bengaluru")
    menu = client.get(f"/api/restaurants/{restaurant.pk}/menu/")
    empty_cart = client.get("/api/cart/")
    added = client.post(
        "/api/cart/items/", {"dish_id": dish.pk, "quantity": 2}, format="json"
    )
    cart = client.get("/api/cart/")
    assert CartItem.objects.filter(cart__user=user, dish=dish, quantity=2).exists()
    preview = client.post("/api/mcp/order-preview/", {}, format="json")
    confirmation_id = preview.data["confirmation_id"]
    placed = client.post(
        "/api/mcp/orders/place/",
        {"confirmation_id": confirmation_id},
        format="json",
    )
    tracked = client.get(f"/api/orders/{owned_order.pk}/track/")
    foreign_track = client.get(f"/api/orders/{foreign_order.pk}/track/")

    assert profile.status_code == 200 and profile.data["username"] == user.username
    assert restaurants.status_code == 200
    assert [row["id"] for row in restaurants.data] == [restaurant.pk]
    assert menu.status_code == 200 and menu.data[0]["id"] == dish.pk
    assert empty_cart.status_code == 200 and empty_cart.data["items"] == []
    assert added.status_code == 201 and added.data["quantity"] == 2
    assert cart.status_code == 200
    assert cart.data["items"][0]["dish"]["id"] == dish.pk
    assert preview.status_code == 200
    assert preview.data["confirmation_id"]
    assert preview.data["expires_at"]
    assert preview.data["user_confirmation_required"] is True
    assert placed.status_code == 201
    assert placed.data["status"] == Order.Status.PLACED
    replay = client.post(
        "/api/mcp/orders/place/",
        {"confirmation_id": confirmation_id},
        format="json",
    )
    assert replay.status_code == 409
    assert tracked.status_code == 200
    assert tracked.data["id"] == owned_order.pk
    assert tracked.data["status"] == Order.Status.PLACED
    assert foreign_track.status_code == 404
    cancelled = client.post(
        f"/api/mcp/orders/{placed.data['id']}/cancel/", {}, format="json"
    )
    foreign_cancel = client.post(
        f"/api/mcp/orders/{foreign_order.pk}/cancel/", {}, format="json"
    )
    assert cancelled.status_code == 200
    assert cancelled.data["status"] == Order.Status.CANCELLED
    assert foreign_cancel.status_code == 409


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("20.00"))
def test_external_mcp_high_value_preview_fails_closed_without_confirmation() -> None:
    from menu.models import Dish
    from orders.models import OrderConfirmation
    from restaurants.models import Restaurant

    response = APIClient().post("/api/eval/token/", evaluation_data(), format="json")
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['token']}")
    user = User.objects.get(pk=AccessToken(response.data["token"])["user_id"])
    restaurant = Restaurant.objects.create(
        name="High Value Scope Kitchen", city="Bengaluru", is_open=True
    )
    dish = Dish.objects.create(
        restaurant=restaurant,
        name="Synthetic High Value Dish",
        is_veg=True,
        is_jain_friendly=True,
        allergens=[],
        allergens_known=True,
        price=Decimal("35.00"),
        prep_time_minutes=10,
        is_available=True,
    )
    client.post("/api/cart/items/", {"dish_id": dish.pk, "quantity": 1}, format="json")

    preview = client.post("/api/mcp/order-preview/", {}, format="json")
    attempted_place = client.post(
        "/api/mcp/orders/place/",
        {"confirmation_id": "synthetic-unapproved-confirmation"},
        format="json",
    )

    assert preview.status_code == 200
    assert preview.data["approval_required"] is True
    assert preview.data["external_confirmation_unavailable"] is True
    assert "trusted application" in preview.data["limitation"]
    assert preview.data["confirmation_id"] is None
    assert preview.data["expires_at"] is None
    assert attempted_place.status_code == 409
    assert OrderConfirmation.objects.filter(user=user).count() == 0


@pytest.mark.django_db
def test_mcp_permission_matrix_denies_unallowlisted_routes_and_methods_without_writes() -> None:
    from cart.models import CartItem
    from conversations.models import Conversation
    from conversations.services import (
        create_order_cancellation_pending_action,
        create_order_placement_pending_action,
    )
    from menu.models import Dish
    from orders.models import Order, OrderConfirmation
    from orders.services import build_order_preview, create_order_confirmation
    from restaurants.models import Restaurant

    user = User.objects.create_user(
        username="mcp-matrix",
        email="mcp-matrix@example.com",
        city="Bengaluru",
        password="StrongPassword!42",
        address="10 Test Road, Bengaluru",
    )
    other = User.objects.create_user(
        username="mcp-matrix-other", email="mcp-matrix-other@example.com"
    )
    restaurant = Restaurant.objects.create(
        name="MCP Matrix Kitchen", city="Bengaluru", is_open=True
    )
    dish = Dish.objects.create(
        restaurant=restaurant,
        name="MCP Matrix Bowl",
        is_veg=True,
        contains_egg=False,
        is_jain_friendly=True,
        allergens=[],
        allergens_known=True,
        price=Decimal("25.00"),
        prep_time_minutes=10,
        is_available=True,
    )
    owned_order = Order.objects.create(
        user=user,
        restaurant=restaurant,
        status=Order.Status.PLACED,
        subtotal=Decimal("25.00"),
        delivery_fee=Decimal("0.00"),
        total=Decimal("25.00"),
    )
    foreign_order = Order.objects.create(
        user=other,
        restaurant=restaurant,
        status=Order.Status.PLACED,
        subtotal=Decimal("25.00"),
        delivery_fee=Decimal("0.00"),
        total=Decimal("25.00"),
    )
    conversation = Conversation.objects.create(user=user, title="MCP matrix")
    client = APIClient()
    token = AccessToken.for_user(user)
    token["credential_purpose"] = "mcp"
    token[MCP_SCOPES_CLAIM] = sorted(MCP_DELEGATED_SCOPES)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    application_refresh = RefreshToken.for_user(user)
    application_refresh["credential_purpose"] = "application"
    cart_add = client.post(
        "/api/cart/items/", {"dish_id": dish.pk, "quantity": 1}, format="json"
    )
    cart_item_id = cart_add.data["id"]
    cancel_action = create_order_cancellation_pending_action(user, conversation, owned_order)
    with override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("0.00")):
        placement_action = create_order_placement_pending_action(user, conversation)
    confirmation_id, confirmation = create_order_confirmation(
        user,
        build_order_preview(user),
        high_value_approved=False,
    )

    denied_requests = [
        ("patch", "/api/profile/", {"city": "Changed"}),
        ("put", "/api/profile/", {"city": "Changed"}),
        ("delete", "/api/profile/", None),
        ("post", "/api/cart/", {}),
        ("patch", f"/api/cart/items/{cart_item_id}/", {"quantity": 4}),
        ("put", f"/api/cart/items/{cart_item_id}/", {"quantity": 4}),
        ("delete", f"/api/cart/items/{cart_item_id}/", None),
        ("post", "/api/cart/clear/", {}),
        ("delete", "/api/cart/clear/", None),
        ("post", "/api/orders/preview/", {}),
        ("post", "/api/orders/place/", {"confirmation_id": confirmation_id}),
        ("post", f"/api/orders/{owned_order.pk}/cancel/", {}),
        ("post", "/api/mcp/orders/place/", {"confirmation_id": confirmation_id}),
        ("post", f"/api/mcp/orders/{owned_order.pk}/cancel/", {}),
        ("post", "/api/conversations/", {"title": "MCP must not create"}),
        ("get", "/api/conversations/", None),
        ("get", f"/api/conversations/{conversation.pk}/", None),
        ("get", f"/api/conversations/{conversation.pk}/messages/", None),
        ("post", f"/api/conversations/{conversation.pk}/messages/", {"content": "hello"}),
        ("post", f"/api/conversations/{conversation.pk}/order-previews/", {}),
        (
            "post",
            f"/api/conversations/{conversation.pk}/pending-actions/{placement_action.pk}/approve-high-value/",
            {},
        ),
        (
            "post",
            f"/api/conversations/{conversation.pk}/pending-actions/{placement_action.pk}/confirm/",
            {},
        ),
        (
            "post",
            f"/api/conversations/{conversation.pk}/orders/{owned_order.pk}/cancellation-previews/",
            {},
        ),
        (
            "post",
            f"/api/conversations/{conversation.pk}/pending-actions/{cancel_action.pk}/confirm-cancellation/",
            {},
        ),
        ("post", "/api/auth/mcp-token/", {}),
        ("post", "/api/auth/refresh/", {"refresh": str(application_refresh)}),
        (
            "post",
            "/api/auth/login/",
            {"username": "mcp-matrix", "password": "StrongPassword!42"},
        ),
        ("post", "/api/auth/register/", registration_data(username="matrix-new")),
        ("post", "/api/eval/token/", evaluation_data()),
        ("patch", f"/api/orders/{owned_order.pk}/track/", {}),
        ("post", f"/api/orders/{owned_order.pk}/track/", {}),
        ("get", f"/api/orders/{owned_order.pk}/", None),
    ]
    users_before = User.objects.count()
    orders_before = Order.objects.count()
    carts_before = CartItem.objects.count()
    pending_before = conversation.pending_actions.count()
    confirmations_before = OrderConfirmation.objects.count()

    for method, path, body in denied_requests:
        if body is None:
            response = getattr(client, method)(path)
        else:
            response = getattr(client, method)(path, body, format="json")
        assert response.status_code == 403, (method, path, response.status_code)

    user.refresh_from_db()
    assert user.city == "Bengaluru"
    assert User.objects.count() == users_before
    assert Order.objects.count() == orders_before
    assert CartItem.objects.count() == carts_before
    assert conversation.pending_actions.count() == pending_before
    confirmation.refresh_from_db()
    assert confirmation.consumed_at is None
    assert OrderConfirmation.objects.count() == confirmations_before
    assert owned_order.status == Order.Status.PLACED
    assert not Conversation.objects.filter(title="MCP must not create").exists()
    assert client.get(f"/api/orders/{owned_order.pk}/track//").status_code == 404
    assert client.post(
        "/api/auth/login/",
        {"username": "made-up", "password": "not-a-password"},
        format="json",
    ).status_code == 403
    assert client.post(
        "/api/auth/register/",
        {
            "username": "mcp-created",
            "email": "mcp-created@example.com",
            "password": "StrongPassword!42",
        },
        format="json",
    ).status_code == 403


@pytest.mark.django_db
def test_application_can_delegate_short_lived_user_bound_mcp_access() -> None:
    first = User.objects.create_user(
        username="delegate-one", email="delegate-one@example.com", password="StrongPassword!42"
    )
    second = User.objects.create_user(
        username="delegate-two", email="delegate-two@example.com", password="StrongPassword!42"
    )
    app_token = AccessToken.for_user(first)
    app_token["credential_purpose"] = "application"
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {app_token}")
    response = client.post("/api/auth/mcp-token/", {}, format="json")
    client_controlled = client.post(
        "/api/auth/mcp-token/",
        {"credential_purpose": "application", "lifetime": 999999},
        format="json",
    )

    assert response.status_code == 200
    assert client_controlled.status_code == 400
    assert set(response.data) == {"access"}
    delegated = AccessToken(response.data["access"])
    assert delegated["credential_purpose"] == "mcp"
    assert set(delegated[MCP_SCOPES_CLAIM]) == set(MCP_DELEGATED_SCOPES)
    assert MCP_SCOPE_ORDER_PLACE not in delegated[MCP_SCOPES_CLAIM]
    assert int(delegated["user_id"]) == first.pk
    assert delegated["user_id"] != second.pk
    assert delegated["exp"] - delegated["iat"] <= 180
    assert delegated["exp"] <= app_token["exp"]

    mcp_client = APIClient()
    mcp_client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")
    assert mcp_client.post("/api/auth/mcp-token/", {}, format="json").status_code == 403
    assert mcp_client.patch("/api/profile/", {"city": "Escalated"}, format="json").status_code == 403
    assert mcp_client.post(
        "/api/mcp/orders/place/", {"confirmation_id": "synthetic-token"}, format="json"
    ).status_code == 403
    assert mcp_client.post("/api/mcp/orders/1/cancel/", {}, format="json").status_code == 403


@pytest.mark.django_db
def test_delegated_expiry_is_minimum_of_configured_lifetime_and_parent_expiry() -> None:
    user = User.objects.create_user(
        username="expiry-policy", email="expiry-policy@example.com", password="StrongPassword!42"
    )
    now = datetime(2030, 1, 2, 3, 4, 5, 250_000, tzinfo=timezone.utc)
    now_epoch = now.timestamp()

    with override_settings(MCP_ACCESS_TOKEN_LIFETIME_SECONDS=120):
        longer_parent = _issue_mcp_access_token(
            user,
            parent_expiry=int(now_epoch) + 600,
            now_fn=lambda: now,
        )
        shorter_parent = _issue_mcp_access_token(
            user,
            parent_expiry=int(now_epoch) + 45,
            now_fn=lambda: now,
        )
        equal_parent = _issue_mcp_access_token(
            user,
            parent_expiry=int((now + timedelta(seconds=120)).timestamp()),
            now_fn=lambda: now,
        )

    with override_settings(MCP_ACCESS_TOKEN_LIFETIME_SECONDS=900):
        capped_lifetime = _issue_mcp_access_token(
            user,
            parent_expiry=int((now + timedelta(seconds=600)).timestamp()),
            now_fn=lambda: now,
        )

    assert longer_parent["exp"] == int((now + timedelta(seconds=120)).timestamp())
    assert shorter_parent["exp"] == int(now_epoch) + 45
    assert equal_parent["exp"] == int((now + timedelta(seconds=120)).timestamp())
    assert shorter_parent["exp"] <= int(now_epoch) + 45
    assert capped_lifetime["exp"] == int((now + timedelta(seconds=300)).timestamp())


@pytest.mark.django_db
def test_delegated_expiry_rejects_expired_and_expiring_during_issuance_parent() -> None:
    user = User.objects.create_user(
        username="expired-parent", email="expired-parent@example.com", password="StrongPassword!42"
    )
    now = datetime(2030, 1, 2, 3, 4, 5, 900_000, tzinfo=timezone.utc)
    with override_settings(MCP_ACCESS_TOKEN_LIFETIME_SECONDS=120):
        with pytest.raises(AuthenticationFailed):
            _issue_mcp_access_token(
                user,
                parent_expiry=int(now.timestamp()),
                now_fn=lambda: now,
            )

        clock = [now]
        real_for_user = AccessToken.for_user

        def token_creation_advances_clock(issued_user):
            token = real_for_user(issued_user)
            clock[0] = now + timedelta(seconds=2)
            return token

        with patch("accounts.views.AccessToken.for_user", side_effect=token_creation_advances_clock):
            with pytest.raises(AuthenticationFailed):
                _issue_mcp_access_token(
                    user,
                    parent_expiry=int(now.timestamp()) + 1,
                    now_fn=lambda: clock[0],
                )


@pytest.mark.django_db
def test_delegated_expiry_respects_jwt_second_precision_at_boundary() -> None:
    user = User.objects.create_user(
        username="fractional-parent", email="fractional-parent@example.com", password="StrongPassword!42"
    )
    now = datetime(2030, 1, 2, 3, 4, 5, 900_000, tzinfo=timezone.utc)
    now_epoch = now.timestamp()
    parent_expiry = int(now_epoch) + 1

    with override_settings(MCP_ACCESS_TOKEN_LIFETIME_SECONDS=120):
        token = _issue_mcp_access_token(
            user,
            parent_expiry=parent_expiry,
            now_fn=lambda: now,
        )
        with pytest.raises(AuthenticationFailed):
            _issue_mcp_access_token(
                user,
                parent_expiry=now_epoch + 0.08,
                now_fn=lambda: now,
            )

    assert token["exp"] == parent_expiry
    assert token["exp"] <= parent_expiry
    assert token["exp"] > now_epoch


@pytest.mark.django_db
def test_standalone_evaluation_mcp_token_keeps_independent_configured_expiry() -> None:
    user = User.objects.create_user(
        username="standalone-eval", email="standalone-eval@example.com", password="StrongPassword!42"
    )
    now = datetime(2030, 1, 2, 3, 4, 5, 250_000, tzinfo=timezone.utc)
    with override_settings(MCP_ACCESS_TOKEN_LIFETIME_SECONDS=90):
        token = _issue_mcp_access_token(user, now_fn=lambda: now)

    assert token["credential_purpose"] == "mcp"
    assert token["exp"] == int((now + timedelta(seconds=90)).timestamp())


@pytest.mark.django_db
def test_profile_requires_authentication_and_returns_current_user() -> None:
    user = User.objects.create_user(
        username="profile-user",
        email="profile@example.com",
        password="StrongPassword!42",
    )
    client = APIClient()

    assert client.get("/api/profile/").status_code == 401
    client.force_authenticate(user=user)
    response = client.get("/api/profile/")

    assert response.status_code == 200
    assert response.data["username"] == user.username
    assert "password" not in response.data


@pytest.mark.django_db
@pytest.mark.parametrize("allergens", ["peanuts", None, [""], [1], {"peanut": True}])
def test_profile_api_rejects_malformed_allergen_lists(allergens):
    user = User.objects.create_user(username="profile-allergen", email="profile-allergen@example.com")
    client = APIClient()
    client.force_authenticate(user=user)
    response = client.patch("/api/profile/", {"allergens": allergens}, format="json")
    assert response.status_code == 400
    user.refresh_from_db()
    assert user.allergens == []


@pytest.mark.django_db
def test_profile_updates_are_isolated_to_authenticated_user() -> None:
    first_user = User.objects.create_user(
        username="first-user",
        email="first@example.com",
        password="StrongPassword!42",
        city="First city",
    )
    second_user = User.objects.create_user(
        username="second-user",
        email="second@example.com",
        password="StrongPassword!42",
        city="Second city",
    )
    client = APIClient()
    client.force_authenticate(user=second_user)

    response = client.patch(
        "/api/profile/",
        {"city": "Updated city", "username": first_user.username},
        format="json",
    )
    first_user.refresh_from_db()
    second_user.refresh_from_db()

    assert response.status_code == 200
    assert first_user.city == "First city"
    assert first_user.username == "first-user"
    assert second_user.city == "Updated city"


@pytest.mark.django_db
def test_profile_exposes_and_updates_delivery_address_coordinates() -> None:
    user = User.objects.create_user(
        username="delivery-profile", email="delivery-profile@example.com",
        password="StrongPassword!42",
    )
    client = APIClient()
    client.force_authenticate(user=user)

    before = client.get("/api/profile/")
    updated = client.patch(
        "/api/profile/",
        {
            "address": "10 Market Road, Bengaluru",
            "delivery_latitude": "12.971600",
            "delivery_longitude": "77.594600",
        },
        format="json",
    )

    assert before.status_code == 200
    assert before.data["delivery_latitude"] is None
    assert before.data["delivery_longitude"] is None
    assert updated.status_code == 200
    assert updated.data["address"] == "10 Market Road, Bengaluru"
    assert updated.data["delivery_latitude"] == "12.971600"
    assert updated.data["delivery_longitude"] == "77.594600"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "payload",
    [
        {"delivery_latitude": "90.000001", "delivery_longitude": "0"},
        {"delivery_latitude": "-90.000001", "delivery_longitude": "0"},
        {"delivery_latitude": "0", "delivery_longitude": "180.000001"},
        {"delivery_latitude": "0", "delivery_longitude": "-180.000001"},
        {"delivery_latitude": "12"},
        {"delivery_longitude": "77"},
    ],
)
def test_profile_rejects_invalid_or_unpaired_delivery_coordinates(payload: dict[str, str]) -> None:
    user = User.objects.create_user(
        username="invalid-delivery-profile", email="invalid-delivery-profile@example.com",
        password="StrongPassword!42",
    )
    client = APIClient()
    client.force_authenticate(user=user)

    response = client.patch("/api/profile/", payload, format="json")

    assert response.status_code == 400
    user.refresh_from_db()
    assert user.delivery_latitude is None and user.delivery_longitude is None


@pytest.mark.django_db
def test_evaluation_token_creates_user_and_authenticates_profile() -> None:
    response = APIClient().post(
        "/api/eval/token/", evaluation_data(), format="json"
    )

    assert response.status_code == 200
    assert set(response.data) == {"token"}
    user = User.objects.get()
    assert user.diet == "veg"
    assert user.allergens == ["peanuts"]
    assert user.city == "Bengaluru"
    assert str(user.budget) == "500.00"
    assert not user.has_usable_password()

    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['token']}")
    profile_response = client.get("/api/profile/")
    assert profile_response.status_code == 200
    assert profile_response.data["username"] == user.username


@pytest.mark.django_db
@pytest.mark.parametrize("url", ["/api/eval/token", "/api/eval/token/"])
def test_evaluation_token_url_formats_are_public_and_authenticate_profile(url: str) -> None:
    client = APIClient()

    first_response = client.post(url, evaluation_data(), format="json")
    second_response = client.post(url, evaluation_data(), format="json")

    assert first_response.status_code == 200
    assert set(first_response.data) == {"token"}
    assert second_response.status_code == 200
    assert set(second_response.data) == {"token"}
    assert first_response.data["token"] != second_response.data["token"]
    assert User.objects.count() == 2

    client.credentials(HTTP_AUTHORIZATION=f"Bearer {first_response.data['token']}")
    profile_response = client.get("/api/profile/")
    assert profile_response.status_code == 200
    assert profile_response.data["username"].startswith("eval_")


@pytest.mark.django_db
def test_each_evaluation_request_creates_a_different_user() -> None:
    client = APIClient()
    first_response = client.post(
        "/api/eval/token/", evaluation_data(), format="json"
    )
    second_response = client.post(
        "/api/eval/token/", evaluation_data(), format="json"
    )

    assert first_response.status_code == 200
    assert second_response.status_code == 200
    assert User.objects.count() == 2
    assert User.objects.values_list("username", flat=True).distinct().count() == 2


@pytest.mark.django_db
@pytest.mark.parametrize("diet", ["veg", "jain", "eggetarian", "nonveg"])
def test_evaluation_token_accepts_supported_diets(diet: str) -> None:
    response = APIClient().post(
        "/api/eval/token/", evaluation_data(diet=diet), format="json"
    )

    assert response.status_code == 200
    assert User.objects.get().diet == diet


@pytest.mark.django_db
def test_evaluation_token_rejects_invalid_diet() -> None:
    response = APIClient().post(
        "/api/eval/token/", evaluation_data(diet="vegan"), format="json"
    )

    assert response.status_code == 400
    assert User.objects.count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize("budget", [-1, "not-a-number", "100000000"])
def test_evaluation_token_rejects_invalid_budget(budget: object) -> None:
    response = APIClient().post(
        "/api/eval/token/", evaluation_data(budget=budget), format="json"
    )

    assert response.status_code == 400
    assert User.objects.count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize("allergens", ["peanuts", None, [""], [1], {"peanut": True}])
def test_evaluation_token_rejects_malformed_allergens(allergens: object) -> None:
    response = APIClient().post(
        "/api/eval/token/",
        evaluation_data(allergens=allergens),
        format="json",
    )

    assert response.status_code == 400
    assert User.objects.count() == 0


@pytest.mark.django_db
def test_evaluation_token_rejects_user_id_input() -> None:
    response = APIClient().post(
        "/api/eval/token/",
        evaluation_data(user_id=123),
        format="json",
    )

    assert response.status_code == 400
    assert User.objects.count() == 0


@pytest.mark.django_db
@override_settings(EVALUATION_TOKEN_THROTTLE_RATE="2/min")
def test_public_evaluation_endpoint_has_configurable_endpoint_specific_throttle():
    cache.clear()
    client = APIClient()
    assert client.post("/api/eval/token/", evaluation_data(), format="json").status_code == 200
    assert client.post("/api/eval/token/", evaluation_data(), format="json").status_code == 200
    limited = client.post("/api/eval/token/", evaluation_data(), format="json")
    assert limited.status_code == 429
    assert User.objects.count() == 2


@pytest.mark.django_db
def test_public_evaluation_endpoint_keeps_its_existing_profile_contract() -> None:
    response = APIClient().post(
        "/api/eval/token/",
        evaluation_data(address="Local-only profile field"),
        format="json",
    )
    assert response.status_code == 400
    assert User.objects.count() == 0


@pytest.mark.django_db
def test_local_application_provisioning_creates_fresh_users_and_preserves_profile() -> None:
    first_user, first_credential = provision_local_application_evaluation(
        local_evaluation_data()
    )
    second_user, second_credential = provision_local_application_evaluation(
        local_evaluation_data(city="Mysuru")
    )

    assert first_user.pk != second_user.pk
    assert first_user.username.startswith("eval_")
    assert not first_user.has_usable_password()
    assert first_user.diet == "veg"
    assert first_user.allergens == ["peanuts"]
    assert first_user.city == "Bengaluru"
    assert str(first_user.budget) == "500.00"
    assert first_user.first_name == "Eval"
    assert first_user.last_name == "Runner"
    assert first_user.phone_number == "555-0100"
    assert first_user.address == "10 Test Street, Bengaluru"
    assert str(first_user.delivery_latitude) == "12.971600"
    assert str(first_user.delivery_longitude) == "77.594600"
    assert first_credential != second_credential
    assert AccessToken(first_credential)["credential_purpose"] == "application"
    assert AccessToken(second_credential)["credential_purpose"] == "application"


@pytest.mark.django_db
def test_local_application_provisioning_invalid_profile_leaves_no_user() -> None:
    with pytest.raises(ValidationError):
        provision_local_application_evaluation(
            local_evaluation_data(delivery_latitude="12.0", delivery_longitude=None)
        )
    assert User.objects.count() == 0


@pytest.mark.django_db
def test_local_application_management_command_is_disabled_by_default() -> None:
    with pytest.raises(CommandError, match="disabled"):
        call_command(
            "provision_local_evaluation_app",
            profile_json='{"diet":"veg","allergens":[],"city":"Bengaluru","budget":"500"}',
            stdout=StringIO(),
        )
    assert User.objects.count() == 0


@pytest.mark.django_db
def test_local_application_command_requires_debug_and_named_database() -> None:
    db_name = str(connection.settings_dict["NAME"])
    args = {
        "profile_json": '{"diet":"veg","allergens":[],"city":"Bengaluru","budget":"500"}',
        "stdout": StringIO(),
    }
    with override_settings(
        LOCAL_EVALUATION_APP_CREDENTIALS_ENABLED=True,
        LOCAL_EVALUATION_DATABASE_NAME=db_name,
        DEBUG=False,
    ):
        with pytest.raises(CommandError, match="DEBUG"):
            call_command("provision_local_evaluation_app", **args)
    with override_settings(
        LOCAL_EVALUATION_APP_CREDENTIALS_ENABLED=True,
        LOCAL_EVALUATION_DATABASE_NAME="another-database",
        DEBUG=True,
    ):
        with pytest.raises(CommandError, match="active database"):
            call_command("provision_local_evaluation_app", **args)
    assert User.objects.count() == 0


@pytest.mark.django_db
def test_local_application_command_emits_access_credential_only_to_stdout(caplog) -> None:
    output = StringIO()
    db_name = str(connection.settings_dict["NAME"])
    profile_json = (
        '{"diet":"jain","allergens":["sesame"],"city":"Bengaluru",'
        '"budget":"700.00","address":"Evaluation address"}'
    )
    with override_settings(
        LOCAL_EVALUATION_APP_CREDENTIALS_ENABLED=True,
        LOCAL_EVALUATION_DATABASE_NAME=db_name,
        DEBUG=True,
    ):
        call_command(
            "provision_local_evaluation_app",
            profile_json=profile_json,
            stdout=output,
        )

    credential = output.getvalue().strip()
    claims = AccessToken(credential)
    user = User.objects.get()
    assert claims["credential_purpose"] == "application"
    assert claims["token_type"] == "access"
    assert str(claims["user_id"]) == str(user.pk)
    assert user.diet == "jain" and user.allergens == ["sesame"]
    assert credential not in repr(user)
    assert set(user.__dict__).isdisjoint({"access_token", "credential"})
    assert credential not in caplog.text


@pytest.mark.django_db
@override_settings(ORDER_HIGH_VALUE_THRESHOLD=Decimal("10.00"))
def test_local_application_credential_completes_explicit_high_value_order_workflow() -> None:
    from cart.models import Cart, CartItem
    from conversations.models import Conversation, PendingAction
    from menu.models import Dish
    from orders.models import Order
    from restaurants.models import Restaurant

    user, credential = provision_local_application_evaluation(local_evaluation_data())
    restaurant = Restaurant.objects.create(
        name="Local Evaluation Kitchen", city="Bengaluru", is_open=True
    )
    dish = Dish.objects.create(
        restaurant=restaurant,
        name="Evaluation Meal",
        is_veg=True,
        contains_egg=False,
        is_jain_friendly=True,
        allergens=[],
        allergens_known=True,
        price="25.00",
        prep_time_minutes=10,
        is_available=True,
    )
    cart = Cart.objects.create(user=user, restaurant=restaurant)
    CartItem.objects.create(cart=cart, dish=dish, quantity=2)
    conversation = Conversation.objects.create(user=user, title="Synthetic order")
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {credential}")

    preview = client.post(
        f"/api/conversations/{conversation.pk}/order-previews/", {}, format="json"
    )
    action_id = preview.data["pending_action_id"]
    confirm_path = f"/api/conversations/{conversation.pk}/pending-actions/{action_id}/confirm/"
    unapproved = client.post(confirm_path, {}, format="json")
    approval = client.post(
        f"/api/conversations/{conversation.pk}/pending-actions/{action_id}/approve-high-value/",
        {},
        format="json",
    )
    completed = client.post(confirm_path, {}, format="json")

    assert preview.status_code == 201
    assert preview.data["status"] == PendingAction.Status.AWAITING_HIGH_VALUE_APPROVAL
    assert unapproved.status_code == 409
    assert approval.status_code == 200
    assert completed.status_code == 201
    assert completed.data["status"] == PendingAction.Status.COMPLETED
    assert Order.objects.filter(user=user).count() == 1
    assert not CartItem.objects.filter(cart=cart).exists()
