from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from restaurants.models import Restaurant


@pytest.mark.django_db
def test_restaurant_creation() -> None:
    restaurant = Restaurant.objects.create(name="Sample Kitchen", city="Bengaluru")

    assert restaurant.pk is not None
    assert restaurant.name == "Sample Kitchen"
    assert restaurant.city == "Bengaluru"
    assert restaurant.is_open is False


@pytest.mark.django_db
def test_restaurant_rating_validation() -> None:
    restaurant = Restaurant(name="Sample Kitchen", city="Bengaluru", rating=Decimal("5.1"))

    with pytest.raises(ValidationError):
        restaurant.full_clean()


@pytest.mark.django_db
def test_restaurant_external_id_is_optional() -> None:
    Restaurant.objects.create(name="First Kitchen", city="Bengaluru")
    Restaurant.objects.create(name="Second Kitchen", city="Bengaluru")
    identified = Restaurant.objects.create(
        external_id="source-restaurant-1",
        name="Identified Kitchen",
        city="Bengaluru",
    )

    assert Restaurant.objects.filter(external_id__isnull=True).count() == 2
    assert identified.external_id == "source-restaurant-1"
