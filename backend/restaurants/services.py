"""Estimated delivery calculations using straight-line distance, not road routing."""

import math
from dataclasses import dataclass
from decimal import Decimal
from typing import Iterable

from django.conf import settings

from restaurants.models import Restaurant

EARTH_RADIUS_KM = 6371.0088


@dataclass(frozen=True)
class DeliveryEstimate:
    distance_km: float | None
    estimated_delivery_minutes: int | None


def estimate_delivery(
    *,
    user_latitude: Decimal | float,
    user_longitude: Decimal | float,
    restaurant_latitude: Decimal | float | None,
    restaurant_longitude: Decimal | float | None,
    preparation_minutes: int,
    speed_kmh: float | None = None,
) -> DeliveryEstimate:
    """Return straight-line distance and prep-plus-travel ETA, or nulls if location is missing."""
    _validate_coordinate("user_latitude", user_latitude, -90, 90)
    _validate_coordinate("user_longitude", user_longitude, -180, 180)
    if preparation_minutes <= 0:
        raise ValueError("preparation_minutes must be positive.")
    if restaurant_latitude is None or restaurant_longitude is None:
        return DeliveryEstimate(distance_km=None, estimated_delivery_minutes=None)

    _validate_coordinate("restaurant_latitude", restaurant_latitude, -90, 90)
    _validate_coordinate("restaurant_longitude", restaurant_longitude, -180, 180)
    configured_speed = settings.DELIVERY_SPEED_KMH if speed_kmh is None else speed_kmh
    if configured_speed <= 0:
        raise ValueError("Delivery speed must be positive.")

    user_lat = math.radians(float(user_latitude))
    restaurant_lat = math.radians(float(restaurant_latitude))
    delta_lat = restaurant_lat - user_lat
    delta_lon = math.radians(float(restaurant_longitude) - float(user_longitude))
    haversine = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(user_lat) * math.cos(restaurant_lat) * math.sin(delta_lon / 2) ** 2
    )
    distance = 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(min(1.0, haversine)))
    travel_minutes = math.ceil(distance / configured_speed * 60)
    return DeliveryEstimate(
        distance_km=round(distance, 2),
        estimated_delivery_minutes=preparation_minutes + travel_minutes,
    )


def attach_delivery_estimates(
    restaurants: Iterable[Restaurant],
    *,
    user_latitude: Decimal,
    user_longitude: Decimal,
    max_eta_minutes: int | None = None,
) -> list[Restaurant]:
    """Attach estimates and optionally retain only restaurants within the ETA limit."""
    estimated: list[Restaurant] = []
    for restaurant in restaurants:
        estimate = estimate_delivery(
            user_latitude=user_latitude,
            user_longitude=user_longitude,
            restaurant_latitude=restaurant.latitude,
            restaurant_longitude=restaurant.longitude,
            preparation_minutes=restaurant.min_available_prep,
        )
        restaurant.distance_km = estimate.distance_km  # type: ignore[attr-defined]
        restaurant.estimated_delivery_minutes = estimate.estimated_delivery_minutes  # type: ignore[attr-defined]
        if (
            max_eta_minutes is None
            or estimate.estimated_delivery_minutes is not None
            and estimate.estimated_delivery_minutes <= max_eta_minutes
        ):
            estimated.append(restaurant)
    return estimated


def _validate_coordinate(name: str, value: Decimal | float, minimum: int, maximum: int) -> None:
    if not minimum <= float(value) <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}.")
