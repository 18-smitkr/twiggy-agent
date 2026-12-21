from decimal import Decimal

from django.contrib.auth.models import AbstractUser
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q


class User(AbstractUser):
    class Diet(models.TextChoices):
        VEG = "veg", "Vegetarian"
        JAIN = "jain", "Jain"
        EGGETARIAN = "eggetarian", "Eggetarian"
        NONVEG = "nonveg", "Non-vegetarian"

    email = models.EmailField(unique=True)
    phone_number = models.CharField(max_length=32, blank=True)
    address = models.TextField(blank=True)
    delivery_latitude = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True,
        validators=[MinValueValidator(-90), MaxValueValidator(90)],
    )
    delivery_longitude = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True,
        validators=[MinValueValidator(-180), MaxValueValidator(180)],
    )
    city = models.CharField(max_length=100, blank=True)
    diet = models.CharField(max_length=12, choices=Diet.choices, default=Diet.VEG)
    allergens = models.JSONField(default=list, blank=True)
    budget = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(Q(delivery_latitude__isnull=True, delivery_longitude__isnull=True)
                           | Q(delivery_latitude__isnull=False, delivery_longitude__isnull=False)),
                name="user_delivery_coordinates_paired",
            ),
            models.CheckConstraint(
                condition=Q(delivery_latitude__isnull=True)
                | (Q(delivery_latitude__gte=-90) & Q(delivery_latitude__lte=90)),
                name="user_delivery_latitude_range",
            ),
            models.CheckConstraint(
                condition=Q(delivery_longitude__isnull=True)
                | (Q(delivery_longitude__gte=-180) & Q(delivery_longitude__lte=180)),
                name="user_delivery_longitude_range",
            ),
        ]

    def __str__(self) -> str:
        return self.username
