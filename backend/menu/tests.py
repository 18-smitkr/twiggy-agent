from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from menu.models import Dish
from restaurants.models import Restaurant


@pytest.fixture
def restaurant(db: None) -> Restaurant:
    return Restaurant.objects.create(name="Sample Kitchen", city="Bengaluru")


@pytest.mark.django_db
def test_dish_creation_and_restaurant_relationship(restaurant: Restaurant) -> None:
    dish = Dish.objects.create(
        restaurant=restaurant,
        name="Sample Bowl",
        cuisine="Regional",
        is_veg=True,
        price=Decimal("125.50"),
        prep_time_minutes=15,
    )

    assert dish.pk is not None
    assert dish.restaurant == restaurant
    assert restaurant.dishes.get() == dish
    assert isinstance(dish.price, Decimal)


@pytest.mark.django_db
def test_dish_rejects_negative_price(restaurant: Restaurant) -> None:
    dish = Dish(
        restaurant=restaurant,
        name="Invalid Price Dish",
        price=Decimal("-1.00"),
        prep_time_minutes=10,
    )

    with pytest.raises(ValidationError):
        dish.full_clean()


@pytest.mark.django_db
def test_dish_rejects_invalid_rating(restaurant: Restaurant) -> None:
    dish = Dish(
        restaurant=restaurant,
        name="Invalid Rating Dish",
        price=Decimal("10.00"),
        prep_time_minutes=10,
        rating=Decimal("5.1"),
    )

    with pytest.raises(ValidationError):
        dish.full_clean()


@pytest.mark.django_db
@pytest.mark.parametrize("prep_time", [0, -1])
def test_dish_rejects_nonpositive_prep_time(
    restaurant: Restaurant,
    prep_time: int,
) -> None:
    dish = Dish(
        restaurant=restaurant,
        name="Invalid Prep Dish",
        price=Decimal("10.00"),
        prep_time_minutes=prep_time,
    )

    with pytest.raises(ValidationError):
        dish.full_clean()


@pytest.mark.django_db
def test_dish_stores_allergens_as_structured_data(restaurant: Restaurant) -> None:
    allergens = ["peanuts", {"name": "milk", "trace": True}]
    dish = Dish.objects.create(
        restaurant=restaurant,
        name="Allergen Dish",
        price=Decimal("10.00"),
        prep_time_minutes=10,
        allergens=allergens,
    )

    dish.refresh_from_db()
    assert dish.allergens == allergens


@pytest.mark.django_db
def test_dish_external_id_is_optional(restaurant: Restaurant) -> None:
    Dish.objects.create(
        restaurant=restaurant,
        name="First Dish",
        price=Decimal("10.00"),
        prep_time_minutes=10,
    )
    Dish.objects.create(
        restaurant=restaurant,
        name="Second Dish",
        price=Decimal("10.00"),
        prep_time_minutes=10,
    )
    identified = Dish.objects.create(
        restaurant=restaurant,
        external_id="source-dish-1",
        name="Identified Dish",
        price=Decimal("10.00"),
        prep_time_minutes=10,
    )

    assert Dish.objects.filter(external_id__isnull=True).count() == 2
    assert identified.external_id == "source-dish-1"
