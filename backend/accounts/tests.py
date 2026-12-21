import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient


User = get_user_model()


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
