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


class RestaurantListView(APIView):
    def get(self, request: Request) -> Response:
        params = RestaurantSearchQuerySerializer(data=request.query_params)
        params.is_valid(raise_exception=True)
        filters = params.validated_data

        queryset = _restaurant_catalogue_queryset().filter(
            is_open=True,
            available_dish_count__gt=0,
        )
        if "city" in filters:
            queryset = queryset.filter(city__icontains=filters["city"])
        if "cuisine" in filters:
            queryset = queryset.filter(cuisine__icontains=filters["cuisine"])
        if "min_rating" in filters:
            queryset = queryset.filter(rating__gte=filters["min_rating"])

        dish_filters: dict[str, object] = {"is_available": True}
        if "is_veg" in filters:
            dish_filters["is_veg"] = filters["is_veg"]
        if "max_price" in filters:
            dish_filters["price__lte"] = filters["max_price"]
        if len(dish_filters) > 1:
            matching_dishes = Dish.objects.filter(
                restaurant_id=OuterRef("pk"),
                **dish_filters,
            )
            queryset = queryset.annotate(
                has_matching_available_dish=Exists(matching_dishes)
            ).filter(has_matching_available_dish=True)

        queryset = queryset.annotate(
            min_available_prep=Min(
                "dishes__prep_time_minutes",
                filter=Q(dishes__is_available=True),
            )
        )
        if "max_eta_minutes" in filters:
            queryset = queryset.filter(min_available_prep__lte=filters["max_eta_minutes"])

        restaurants = list(queryset)
        if "latitude" in filters:
            restaurants = attach_delivery_estimates(
                restaurants,
                user_latitude=filters["latitude"],
                user_longitude=filters["longitude"],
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

        return Response(DishSerializer(queryset, many=True).data)
