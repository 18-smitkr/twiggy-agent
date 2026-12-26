from django.db.models import Count, Exists, Min, Max, OuterRef, Q, QuerySet
from django.shortcuts import get_object_or_404
from rest_framework import generics
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from menu.models import Dish
from restaurants.models import Restaurant
from restaurants.serializers import (
    DishSerializer,
    RestaurantDetailSerializer,
    RestaurantListSerializer,
    RestaurantMenuQuerySerializer,
    RestaurantSearchQuerySerializer,
)
from restaurants.services import attach_delivery_estimates
from cart.services import CartRuleViolation, validate_dish_for_user


def _restaurant_for_identifier(identifier: str) -> Restaurant:
    lookup = {"external_id": identifier} if not identifier.isdecimal() else {"pk": int(identifier)}
    return get_object_or_404(_restaurant_catalogue_queryset(), **lookup)


def _restaurant_catalogue_queryset() -> QuerySet[Restaurant]:
    return Restaurant.objects.annotate(
        available_dish_count=Count(
            "dishes",
            filter=Q(dishes__is_available=True),
            distinct=True,
        ),
        min_available_price=Min(
            "dishes__price",
            filter=Q(dishes__is_available=True),
        ),
        max_available_price=Max(
            "dishes__price",
            filter=Q(dishes__is_available=True),
        ),
    )


def _matches_diet_filter(dish: Dish, diet_filter: str) -> bool:
    if diet_filter == "all":
        return True
    if diet_filter == "veg":
        return dish.is_veg and not dish.contains_egg
    if diet_filter == "nonveg":
        return not dish.is_veg
    if diet_filter == "eggetarian":
        return (dish.is_veg and not dish.contains_egg) or (
            not dish.is_veg and dish.contains_egg
        )
    if diet_filter == "jain":
        return dish.is_veg and not dish.contains_egg and dish.is_jain_friendly
    return False


class RestaurantListView(APIView):
    def get(self, request: Request) -> Response:
        params = RestaurantSearchQuerySerializer(
            data=request.query_params,
            context={"request": request},
        )
        params.is_valid(raise_exception=True)
        filters = params.validated_data

        user = request.user
        queryset = _restaurant_catalogue_queryset().filter(is_open=True, available_dish_count__gt=0)
        city = filters.get("city") or (user.city if user.city.strip() else None)
        if city:
            queryset = queryset.filter(city__icontains=city)
        if "cuisine" in filters:
            queryset = queryset.filter(cuisine__icontains=filters["cuisine"])
        if "min_rating" in filters:
            queryset = queryset.filter(rating__gte=filters["min_rating"])
        effective_budget = filters.get("max_price")
        if user.budget > 0:
            effective_budget = min(effective_budget, user.budget) if effective_budget is not None else user.budget

        restaurants = list(queryset)
        eligible_by_restaurant = {}
        candidate_dishes = Dish.objects.filter(
            restaurant_id__in=[restaurant.pk for restaurant in restaurants], is_available=True
        ).select_related("restaurant").order_by("restaurant_id", "prep_time_minutes", "id")
        for dish in candidate_dishes:
            try:
                validate_dish_for_user(user, dish)
            except CartRuleViolation:
                continue
            if "is_veg" in filters and dish.is_veg != filters["is_veg"]:
                continue
            if "diet_filter" in filters and not _matches_diet_filter(
                dish, filters["diet_filter"]
            ):
                continue
            if effective_budget is not None and dish.price > effective_budget:
                continue
            eligible_by_restaurant.setdefault(dish.restaurant_id, []).append(dish)

        restaurants = [restaurant for restaurant in restaurants if eligible_by_restaurant.get(restaurant.pk)]
        for restaurant in restaurants:
            eligible = eligible_by_restaurant[restaurant.pk]
            restaurant.min_available_prep = min(d.prep_time_minutes for d in eligible)
            restaurant.min_available_price = min(d.price for d in eligible)
            restaurant.available_dish_count = len(eligible)
        if "max_eta_minutes" in filters:
            if (
                filters.get("latitude", user.delivery_latitude) is None
                or filters.get("longitude", user.delivery_longitude) is None
            ):
                return Response({"detail": "Delivery coordinates are required for ETA filtering."}, status=400)
            restaurants = [r for r in restaurants if r.min_available_prep <= filters["max_eta_minutes"]]
        latitude = filters.get("latitude", user.delivery_latitude)
        longitude = filters.get("longitude", user.delivery_longitude)
        if latitude is not None and longitude is not None:
            restaurants = attach_delivery_estimates(
                restaurants,
                user_latitude=latitude,
                user_longitude=longitude,
                max_eta_minutes=filters.get("max_eta_minutes"),
            )
        else:
            for restaurant in restaurants:
                restaurant.distance_km = None  # type: ignore[attr-defined]
                restaurant.estimated_delivery_minutes = None  # type: ignore[attr-defined]

        return Response(RestaurantListSerializer(restaurants, many=True).data)


class RestaurantDetailView(generics.RetrieveAPIView):
    serializer_class = RestaurantDetailSerializer
    queryset = _restaurant_catalogue_queryset()
    lookup_url_kwarg = "restaurant_id"

    def get_object(self) -> Restaurant:
        return _restaurant_for_identifier(self.kwargs[self.lookup_url_kwarg])


class RestaurantMenuView(APIView):
    def get(self, request: Request, restaurant_id: str) -> Response:
        restaurant = _restaurant_for_identifier(restaurant_id)
        params = RestaurantMenuQuerySerializer(data=request.query_params)
        params.is_valid(raise_exception=True)
        filters = params.validated_data
        user = request.user
        queryset: QuerySet[Dish] = Dish.objects.filter(
            restaurant_id=restaurant.pk,
            is_available=True,
        ).select_related("restaurant")
        if "is_veg" in filters:
            queryset = queryset.filter(is_veg=filters["is_veg"])
        if "is_jain_friendly" in filters:
            queryset = queryset.filter(is_jain_friendly=filters["is_jain_friendly"])
        if "cuisine" in filters:
            queryset = queryset.filter(cuisine__icontains=filters["cuisine"])
        if "max_price" in filters:
            queryset = queryset.filter(price__lte=filters["max_price"])
        if "spice_level" in filters:
            queryset = queryset.filter(spice_level__iexact=filters["spice_level"])
        effective_budget = filters.get("max_price")
        if user.budget > 0:
            effective_budget = min(effective_budget, user.budget) if effective_budget is not None else user.budget
        if effective_budget is not None:
            queryset = queryset.filter(price__lte=effective_budget)
        dishes = []
        for dish in queryset:
            try:
                validate_dish_for_user(user, dish)
            except CartRuleViolation:
                continue
            if "diet_filter" in filters and not _matches_diet_filter(
                dish, filters["diet_filter"]
            ):
                continue
            dishes.append(dish)
        return Response(DishSerializer(dishes, many=True).data)
