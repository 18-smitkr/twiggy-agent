from django.urls import path

from restaurants.views import RestaurantDetailView, RestaurantListView, RestaurantMenuView


urlpatterns = [
    path("restaurants/", RestaurantListView.as_view(), name="restaurant-list"),
    path(
        "restaurants/<str:restaurant_id>/",
        RestaurantDetailView.as_view(),
        name="restaurant-detail",
    ),
    path(
        "restaurants/<str:restaurant_id>/menu/",
        RestaurantMenuView.as_view(),
        name="restaurant-menu",
    ),
]
