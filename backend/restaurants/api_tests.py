from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from menu.models import Dish
from restaurants.models import Restaurant
from restaurants.services import estimate_delivery


User = get_user_model()


def authenticated_client() -> APIClient:
    user = User.objects.create_user(
        username="catalogue-user",
        email="catalogue-user@example.com",
        password="StrongPassword!42",
    )
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def make_restaurant(**overrides: object) -> Restaurant:
    values: dict[str, object] = {
        "name": "Green Table",
        "city": "Bengaluru",
        "cuisine": "South Indian",
        "rating": Decimal("4.50"),
        "is_open": True,
        "latitude": Decimal("12.971600"),
        "longitude": Decimal("77.594600"),
    }
    values.update(overrides)
    return Restaurant.objects.create(**values)


def make_dish(restaurant: Restaurant, **overrides: object) -> Dish:
    values: dict[str, object] = {
        "name": "Lentil Bowl",
        "cuisine": "South Indian",
        "is_veg": True,
        "is_jain_friendly": True,
        "allergens": [],
        "allergens_known": True,
        "spice_level": "Mild",
        "price": Decimal("125.00"),
        "prep_time_minutes": 12,
        "is_available": True,
    }
    values.update(overrides)
    return Dish.objects.create(restaurant=restaurant, **values)


@pytest.mark.django_db
def test_restaurant_listing_returns_open_orderable_restaurants() -> None:
    restaurant = make_restaurant()
    make_dish(restaurant)
    make_restaurant(name="Closed Kitchen", is_open=False)
    make_restaurant(name="No Menu Kitchen")
    response = authenticated_client().get("/api/restaurants/")

    assert response.status_code == 200
    assert [item["id"] for item in response.data] == [restaurant.id]
    assert response.data[0]["available_dish_count"] == 1


@pytest.mark.django_db
def test_discovery_uses_profile_city_diet_budget_and_delivery_coordinates():
    user = User.objects.create_user(
        username="profile-discovery", email="profile-discovery@example.com",
        city="Bengaluru", diet="veg", budget=Decimal("100.00"),
        delivery_latitude="12.971600", delivery_longitude="77.594600",
    )
    suitable = make_restaurant(name="Suitable", city="Bengaluru")
    make_dish(suitable, price=Decimal("75.00"), prep_time_minutes=8)
    expensive = make_restaurant(name="Over budget", city="Bengaluru")
    make_dish(expensive, price=Decimal("125.00"))
    other_city = make_restaurant(name="Other city", city="Mysuru")
    make_dish(other_city, price=Decimal("50.00"))
    client = APIClient()
    client.force_authenticate(user=user)

    response = client.get("/api/restaurants/?max_eta_minutes=30")
    request_specific = client.get("/api/restaurants/?city=Mysuru&max_price=50")
    below_budget = client.get("/api/restaurants/?max_price=50")
    menu = client.get(f"/api/restaurants/{suitable.pk}/menu/")

    assert response.status_code == 200
    assert [row["id"] for row in response.data] == [suitable.pk]
    assert response.data[0]["estimated_delivery_minutes"] is not None
    assert [row["id"] for row in request_specific.data] == [other_city.pk]
    assert below_budget.data == []
    assert menu.status_code == 200 and len(menu.data) == 1
    assert menu.data[0]["price"] == "75.00"


@pytest.mark.django_db
def test_explicit_max_price_and_saved_budget_are_combined_per_dish():
    user = User.objects.create_user(
        username="budget-filter-user",
        email="budget-filter-user@example.com",
        password="StrongPassword!42",
        city="Bengaluru",
        budget=Decimal("100.00"),
    )
    restaurant = make_restaurant(name="Budget Filter Kitchen")
    under_explicit_limit = make_dish(
        restaurant, name="Eighty Bowl", price=Decimal("80.00")
    )
    at_saved_limit = make_dish(
        restaurant, name="Hundred Bowl", price=Decimal("100.00")
    )
    above_saved_limit = make_dish(
        restaurant, name="Hundred One Bowl", price=Decimal("100.01")
    )
    client = APIClient()
    client.force_authenticate(user=user)

    default_menu = client.get(f"/api/restaurants/{restaurant.pk}/menu/")
    explicit_menu = client.get(
        f"/api/restaurants/{restaurant.pk}/menu/?max_price=90.00"
    )
    explicit_search = client.get("/api/restaurants/?max_price=90.00")

    assert {row["id"] for row in default_menu.data} == {
        under_explicit_limit.pk,
        at_saved_limit.pk,
    }
    assert {row["id"] for row in explicit_menu.data} == {
        under_explicit_limit.pk,
    }
    assert [row["id"] for row in explicit_search.data] == [restaurant.pk]
    assert explicit_search.data[0]["min_available_price"] == "80.00"
    user.refresh_from_db()
    assert user.budget == Decimal("100.00")
    assert above_saved_limit.pk not in {row["id"] for row in default_menu.data}
    assert above_saved_limit.pk not in {row["id"] for row in explicit_menu.data}


@pytest.mark.django_db
def test_restaurant_city_and_cuisine_filters_are_case_insensitive() -> None:
    matching = make_restaurant()
    make_dish(matching)
    other = make_restaurant(
        name="Other Cuisine",
        city="Mysuru",
        cuisine="Italian",
    )
    make_dish(other)

    response = authenticated_client().get(
        "/api/restaurants/?city=BENG&cuisine=sOuTh"
    )

    assert response.status_code == 200
    assert [item["id"] for item in response.data] == [matching.id]


@pytest.mark.django_db
def test_restaurant_vegetarian_price_and_rating_filters_use_available_dishes() -> None:
    matching = make_restaurant(name="Match", rating=Decimal("4.80"))
    make_dish(matching, price=Decimal("90.00"), is_veg=True)
    make_dish(
        matching,
        name="Unavailable Cheap Vegetarian",
        price=Decimal("1.00"),
        is_veg=True,
        is_available=False,
    )
    non_vegetarian = make_restaurant(name="Meat", rating=Decimal("4.90"))
    make_dish(non_vegetarian, is_veg=False, price=Decimal("50.00"))
    low_rated = make_restaurant(name="Low Rated", rating=Decimal("3.00"))
    make_dish(low_rated)

    response = authenticated_client().get(
        "/api/restaurants/?is_veg=true&max_price=100.00&min_rating=4.00"
    )

    assert response.status_code == 200
    assert [item["id"] for item in response.data] == [matching.id]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("diet_filter", "expected_names"),
    [
        ("all", {"Plain veg", "Jain veg", "Egg dish", "Meat dish"}),
        ("veg", {"Plain veg", "Jain veg"}),
        ("nonveg", {"Egg dish", "Meat dish"}),
        ("eggetarian", {"Plain veg", "Jain veg", "Egg dish"}),
        ("jain", {"Jain veg"}),
    ],
)
def test_dietary_browse_filter_applies_to_restaurant_and_menu_results(
    diet_filter: str, expected_names: set[str]
) -> None:
    client = authenticated_client()
    user = User.objects.get(username="catalogue-user")
    user.diet = "nonveg"
    user.save(update_fields=("diet",))
    client.force_authenticate(user=user)
    restaurant = make_restaurant(name="Dietary options")
    make_dish(restaurant, name="Plain veg", is_jain_friendly=False)
    make_dish(restaurant, name="Jain veg", is_jain_friendly=True)
    make_dish(restaurant, name="Egg dish", is_veg=False, contains_egg=True)
    make_dish(restaurant, name="Meat dish", is_veg=False, contains_egg=False)

    restaurants = client.get(f"/api/restaurants/?diet_filter={diet_filter}")
    menu = client.get(
        f"/api/restaurants/{restaurant.id}/menu/?diet_filter={diet_filter}"
    )

    assert restaurants.status_code == 200
    assert menu.status_code == 200
    assert {item["name"] for item in menu.data} == expected_names
    assert [item["id"] for item in restaurants.data] == [restaurant.id]
    assert restaurants.data[0]["available_dish_count"] == len(expected_names)


@pytest.mark.django_db
def test_dietary_browse_filter_cannot_bypass_saved_diet_profile() -> None:
    client = authenticated_client()
    restaurant = make_restaurant(name="Profile protected")
    make_dish(restaurant, name="Meat dish", is_veg=False)

    restaurants = client.get("/api/restaurants/?diet_filter=nonveg")
    menu = client.get(f"/api/restaurants/{restaurant.id}/menu/?diet_filter=nonveg")

    assert restaurants.status_code == 200 and restaurants.data == []
    assert menu.status_code == 200 and menu.data == []


@pytest.mark.django_db
def test_dietary_browse_filter_rejects_unknown_values() -> None:
    client = authenticated_client()
    restaurant = make_restaurant()

    restaurants = client.get("/api/restaurants/?diet_filter=vegan")
    menu = client.get(f"/api/restaurants/{restaurant.id}/menu/?diet_filter=vegan")

    assert restaurants.status_code == 400
    assert menu.status_code == 400


@pytest.mark.django_db
def test_delivery_estimate_uses_haversine_and_rounds_travel_up() -> None:
    estimate = estimate_delivery(
        user_latitude=Decimal("0"),
        user_longitude=Decimal("0"),
        restaurant_latitude=Decimal("0"),
        restaurant_longitude=Decimal("0.01"),
        preparation_minutes=8,
        speed_kmh=30,
    )

    assert estimate.distance_km == 1.11
    assert estimate.estimated_delivery_minutes == 11


def test_delivery_estimate_includes_prep_and_does_not_invent_missing_coordinates() -> None:
    from restaurants.services import estimate_delivery

    exact_location = estimate_delivery(
        user_latitude=Decimal("12.0"), user_longitude=Decimal("77.0"),
        restaurant_latitude=Decimal("12.0"), restaurant_longitude=Decimal("77.0"),
        preparation_minutes=17, speed_kmh=30,
    )
    missing_location = estimate_delivery(
        user_latitude=Decimal("12.0"), user_longitude=Decimal("77.0"),
        restaurant_latitude=None, restaurant_longitude=None,
        preparation_minutes=17, speed_kmh=30,
    )
    assert exact_location.distance_km == 0
    assert exact_location.estimated_delivery_minutes == 17
    assert missing_location.distance_km is None
    assert missing_location.estimated_delivery_minutes is None


@pytest.mark.django_db
def test_restaurant_detail_and_menu_accept_external_ids_and_keep_numeric_ids() -> None:
    restaurant = make_restaurant(name="Official ID Kitchen")
    restaurant.external_id = "R001"
    restaurant.save(update_fields=("external_id",))
    dish = make_dish(restaurant)
    dish.external_id = "D0001"
    dish.save(update_fields=("external_id",))
    client = authenticated_client()

    by_external = client.get("/api/restaurants/R001/")
    menu_by_external = client.get("/api/restaurants/R001/menu/")
    by_numeric = client.get(f"/api/restaurants/{restaurant.pk}/")
    menu_by_numeric = client.get(f"/api/restaurants/{restaurant.pk}/menu/")

    assert by_external.status_code == menu_by_external.status_code == 200
    assert by_external.data["external_id"] == "R001"
    assert menu_by_external.data[0]["external_id"] == "D0001"
    assert menu_by_external.data[0]["restaurant"] == "R001"
    assert dish.restaurant_id == restaurant.pk
    assert by_numeric.status_code == menu_by_numeric.status_code == 200


@pytest.mark.django_db
def test_eta_filter_uses_minimum_prep_time_from_available_dishes() -> None:
    restaurant = make_restaurant(latitude=Decimal("0"), longitude=Decimal("0"))
    make_dish(restaurant, prep_time_minutes=8)
    make_dish(
        restaurant,
        name="Unavailable Fast Dish",
        prep_time_minutes=1,
        is_available=False,
    )
    too_slow = make_restaurant(name="Far Away", latitude=Decimal("1"), longitude=Decimal("1"))
    make_dish(too_slow, prep_time_minutes=8)

    response = authenticated_client().get(
        "/api/restaurants/?latitude=0&longitude=0&max_eta_minutes=10"
    )

    assert response.status_code == 200
    assert [item["id"] for item in response.data] == [restaurant.id]
    assert response.data[0]["estimated_delivery_minutes"] == 8
    assert response.data[0]["distance_km"] == 0


@pytest.mark.django_db
def test_missing_restaurant_coordinates_return_null_estimate_and_do_not_match_eta() -> None:
    restaurant = make_restaurant(latitude=None, longitude=None)
    make_dish(restaurant)
    client = authenticated_client()

    unfiltered = client.get("/api/restaurants/?latitude=12&longitude=77")
    filtered = client.get(
        "/api/restaurants/?latitude=12&longitude=77&max_eta_minutes=60"
    )

    assert unfiltered.status_code == 200
    assert unfiltered.data[0]["distance_km"] is None
    assert unfiltered.data[0]["estimated_delivery_minutes"] is None
    assert filtered.status_code == 200
    assert filtered.data == []


@pytest.mark.django_db
@pytest.mark.parametrize(
    "query",
    [
        "latitude=91&longitude=0",
        "latitude=0&longitude=181",
        "latitude=12",
        "max_eta_minutes=30",
        "is_veg=perhaps",
        "unknown=value",
    ],
)
def test_invalid_search_parameters_return_useful_errors(query: str) -> None:
    response = authenticated_client().get(f"/api/restaurants/?{query}")

    assert response.status_code == 400
    assert response.data


@pytest.mark.django_db
def test_restaurant_detail_returns_catalogue_metadata() -> None:
    restaurant = make_restaurant()
    make_dish(restaurant, price=Decimal("50.00"))
    make_dish(restaurant, name="Second Bowl", price=Decimal("80.00"))

    response = authenticated_client().get(f"/api/restaurants/{restaurant.id}/")

    assert response.status_code == 200
    assert response.data["name"] == restaurant.name
    assert response.data["available_dish_count"] == 2
    assert response.data["min_available_price"] == "50.00"
    assert response.data["max_available_price"] == "80.00"


@pytest.mark.django_db
def test_nonexistent_restaurant_detail_and_menu_return_404() -> None:
    client = authenticated_client()

    assert client.get("/api/restaurants/999999/").status_code == 404
    assert client.get("/api/restaurants/999999/menu/").status_code == 404


@pytest.mark.django_db
def test_menu_returns_only_available_dishes_for_requested_restaurant() -> None:
    restaurant = make_restaurant()
    available = make_dish(restaurant)
    make_dish(restaurant, name="Sold Out", is_available=False)
    other = make_restaurant(name="Other Restaurant")
    make_dish(other, name="Other Restaurant Dish")

    response = authenticated_client().get(f"/api/restaurants/{restaurant.id}/menu/")

    assert response.status_code == 200
    assert [item["id"] for item in response.data] == [available.id]
    assert response.data[0]["restaurant"] == restaurant.pk


@pytest.mark.django_db
def test_menu_filters_apply_to_available_dishes() -> None:
    restaurant = make_restaurant()
    matching = make_dish(restaurant)
    make_dish(
        restaurant,
        name="Not Jain",
        is_jain_friendly=False,
        price=Decimal("100.00"),
    )
    make_dish(
        restaurant,
        name="Unavailable Exact Match",
        is_available=False,
    )

    response = authenticated_client().get(
        f"/api/restaurants/{restaurant.id}/menu/"
        "?is_veg=true&is_jain_friendly=true&cuisine=south"
        "&max_price=130&spice_level=mild"
    )

    assert response.status_code == 200
    assert [item["id"] for item in response.data] == [matching.id]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "url",
    ["/api/restaurants/", "/api/restaurants/1/", "/api/restaurants/1/menu/"],
)
def test_catalogue_apis_require_authentication(url: str) -> None:
    response = APIClient().get(url)

    assert response.status_code == 401


@pytest.mark.django_db
def test_menu_rejects_invalid_and_unknown_filters() -> None:
    restaurant = make_restaurant()
    client = authenticated_client()

    invalid_boolean = client.get(f"/api/restaurants/{restaurant.id}/menu/?is_veg=maybe")
    unknown = client.get(f"/api/restaurants/{restaurant.id}/menu/?other=yes")

    assert invalid_boolean.status_code == 400
    assert unknown.status_code == 400
