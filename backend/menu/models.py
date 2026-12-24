from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q

from restaurants.models import Restaurant


class Dish(models.Model):
    external_id = models.CharField(max_length=255, unique=True, null=True, blank=True)
    restaurant = models.ForeignKey(
        Restaurant,
        on_delete=models.CASCADE,
        related_name="dishes",
    )
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    cuisine = models.CharField(max_length=100, blank=True, db_index=True)
    is_veg = models.BooleanField(default=False, db_index=True)
    contains_egg = models.BooleanField(default=False)
    is_jain_friendly = models.BooleanField(default=False, db_index=True)
    spice_level = models.CharField(max_length=50, blank=True)
    allergens = models.JSONField(default=list, blank=True)
    allergens_known = models.BooleanField(default=False)
    price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    prep_time_minutes = models.PositiveIntegerField(
        validators=[MinValueValidator(1)],
    )
    rating = models.DecimalField(
        max_digits=3,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0), MaxValueValidator(5)],
    )
    is_available = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("name", "id")
        indexes = [
            models.Index(fields=("restaurant", "is_available"), name="dish_rest_avail_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(price__gte=Decimal("0.00")),
                name="dish_price_nonnegative",
            ),
            models.CheckConstraint(
                condition=Q(prep_time_minutes__gt=0),
                name="dish_prep_time_positive",
            ),
            models.CheckConstraint(
                condition=~Q(is_veg=True, contains_egg=True),
                name="dish_diet_flags_consistent",
            ),
            models.CheckConstraint(
                condition=Q(rating__isnull=True)
                | (Q(rating__gte=0) & Q(rating__lte=5)),
                name="dish_rating_0_5",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.restaurant.name})"
