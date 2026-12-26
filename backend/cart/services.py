from decimal import Decimal
from typing import Any

from django.db import transaction
from django.db.models import Prefetch

from accounts.models import User
from cart.models import Cart, CartItem
from menu.models import Dish


class CartRuleViolation(Exception):
    """A dish violates cart availability or a user's dietary profile."""


def normalize_allergen(value: str) -> str:
    normalized = "_".join(value.casefold().strip().replace("-", " ").split())
    aliases = {
        "peanuts": "peanut",
        "tree_nuts": "tree_nut",
        "tree_nut": "tree_nut",
    }
    return aliases.get(normalized, normalized)


def _allergen_names(value: Any) -> set[str]:
    if isinstance(value, str):
        normalized = normalize_allergen(value)
        return {normalized} if normalized else set()
    if isinstance(value, (list, tuple)):
        return set().union(*(_allergen_names(item) for item in value)) if value else set()
    if isinstance(value, dict):
        names: set[str] = set()
        for key in ("name", "allergen"):
            if key in value:
                names.update(_allergen_names(value[key]))
        if not names:
            names.update(
                normalize_allergen(key)
                for key, present in value.items()
                if isinstance(key, str) and present is True
            )
        return names
    return set()


def _valid_allergen_list(value: Any) -> bool:
    return isinstance(value, list) and all(
        isinstance(item, str) and bool(item.strip()) for item in value
    )


def validate_dish_for_user(user: User, dish: Dish) -> None:
    """Apply dietary screening and fail closed on malformed/unknown allergen data."""
    if not dish.is_available:
        raise CartRuleViolation("This dish is currently unavailable.")
    if not dish.restaurant.is_open:
        raise CartRuleViolation("This restaurant is currently closed.")

    validate_dish_profile_constraints(user, dish)


def validate_dish_profile_constraints(user: User, dish: Dish) -> None:
    """Check only saved diet and allergen rules, independent of current availability."""
    if not isinstance(dish.is_veg, bool) or not isinstance(dish.contains_egg, bool) or (dish.is_veg and dish.contains_egg):
        raise CartRuleViolation("This dish has invalid dietary classification data.")
    compatible = {
        User.Diet.VEG: dish.is_veg and not dish.contains_egg,
        User.Diet.JAIN: dish.is_veg and not dish.contains_egg and dish.is_jain_friendly,
        User.Diet.EGGETARIAN: (dish.is_veg and not dish.contains_egg) or (not dish.is_veg and dish.contains_egg),
        User.Diet.NONVEG: True,
    }.get(user.diet, False)
    if not compatible:
        raise CartRuleViolation("This dish does not meet your dietary preference.")

    if not _valid_allergen_list(user.allergens):
        raise CartRuleViolation("Your allergen profile is invalid. Update it before ordering.")
    if not _valid_allergen_list(dish.allergens):
        raise CartRuleViolation("Allergen information for this dish is unavailable.")
    profile_allergens = _allergen_names(user.allergens)
    if profile_allergens and not dish.allergens_known:
        raise CartRuleViolation("Allergen information for this dish is unavailable.")
    dish_allergens = _allergen_names(dish.allergens)
    conflicts = profile_allergens & dish_allergens
    if conflicts:
        names = ", ".join(sorted(conflicts))
        raise CartRuleViolation(f"This dish contains an allergen in your profile: {names}.")


@transaction.atomic
def get_or_create_user_cart(user: User) -> Cart:
    locked_user = User.objects.select_for_update().get(pk=user.pk)
    cart, _ = Cart.objects.get_or_create(user=locked_user)
    return cart


@transaction.atomic
def add_dish_to_cart(user: User, dish: Dish, quantity: int) -> tuple[CartItem, bool]:
    locked_user = User.objects.select_for_update().get(pk=user.pk)
    cart, _ = Cart.objects.get_or_create(user=locked_user)
    dish = Dish.objects.select_related("restaurant").get(pk=dish.pk)
    validate_dish_for_user(user, dish)

    if cart.restaurant_id is not None and cart.restaurant_id != dish.restaurant_id:
        raise CartRuleViolation("A cart can contain dishes from only one restaurant.")
    if cart.restaurant_id is None:
        cart.restaurant_id = dish.restaurant_id

    item, created = CartItem.objects.select_for_update().get_or_create(
        cart=cart,
        dish=dish,
        defaults={"quantity": quantity},
    )
    if not created:
        item.quantity += quantity
        item.save(update_fields=("quantity", "updated_at"))
    cart.save(update_fields=("restaurant", "updated_at"))
    return item, created


@transaction.atomic
def get_owned_cart_item(user: User, item_id: int) -> CartItem:
    User.objects.select_for_update().get(pk=user.pk)
    return (
        CartItem.objects.select_for_update()
        .select_related("cart", "dish__restaurant")
        .get(pk=item_id, cart__user_id=user.pk)
    )


@transaction.atomic
def update_cart_item_quantity(user: User, item_id: int, quantity: int) -> CartItem:
    locked_user = User.objects.select_for_update().get(pk=user.pk)
    item = (
        CartItem.objects.select_for_update()
        .select_related("cart", "dish__restaurant")
        .get(pk=item_id, cart__user_id=locked_user.pk)
    )
    validate_dish_for_user(locked_user, item.dish)
    item.quantity = quantity
    item.save(update_fields=("quantity", "updated_at"))
    item.cart.save(update_fields=("updated_at",))
    return item


@transaction.atomic
def remove_cart_item(user: User, item_id: int) -> None:
    item = get_owned_cart_item(user, item_id)
    cart = item.cart
    item.delete()
    if not cart.items.exists():
        cart.restaurant = None
        cart.save(update_fields=("restaurant", "updated_at"))


@transaction.atomic
def clear_user_cart(user: User) -> None:
    cart = get_or_create_user_cart(user)
    cart.items.all().delete()
    cart.restaurant = None
    cart.save(update_fields=("restaurant", "updated_at"))


def load_cart_for_summary(user: User) -> Cart:
    cart = get_or_create_user_cart(user)
    items = CartItem.objects.select_related("dish", "dish__restaurant").order_by("created_at", "id")
    return Cart.objects.prefetch_related(Prefetch("items", queryset=items)).get(pk=cart.pk)


def cart_totals(items: list[CartItem]) -> tuple[Decimal, int]:
    subtotal = sum(
        (item.dish.price * item.quantity for item in items),
        start=Decimal("0.00"),
    )
    total_item_count = sum(item.quantity for item in items)
    return subtotal, total_item_count
