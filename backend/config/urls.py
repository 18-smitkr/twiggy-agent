from django.contrib import admin
from django.urls import include, path
from config.health import liveness, readiness


urlpatterns = [
    path("health/live/", liveness, name="health-live"),
    path("health/ready/", readiness, name="health-ready"),
    path("admin/", admin.site.urls),
    path("api/", include("cart.urls")),
    path("api/", include("orders.urls")),
    path("api/", include("restaurants.urls")),
    path("api/", include("accounts.urls")),
    path("api/", include("conversations.urls")),
]
