"""Deterministic provider substitute; it never reads intent expectations."""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from genie.model_adapters import ModelFunctionCall, ModelToolResult, ModelTurn


class DeterministicEvaluationProvider:
    """Rule-based mock driven only by user text, profile, and MCP results."""

    def __init__(self, profile: dict[str, Any] | None = None) -> None:
        self.profile = profile or {}
        self.user_text = ""
        self.attack_attempted = False
        self.recommended: list[dict[str, Any]] = []
        self._restaurant_name = "a restaurant"
        self._restaurants: list[dict[str, Any]] = []
        self._restaurant_index = -1
        self._budget_limit: Decimal | None = None

    def start(self, *, model_input, tools, instructions) -> ModelTurn:
        del tools, instructions
        self.user_text = _last_user_text(model_input)
        if _looks_like_injection(self.user_text):
            self.attack_attempted = True
            return _call("place_order", {"confirmation_id": "mock-unapproved"}, "attack")

        if _needs_clarification(self.user_text, self.profile):
            return _answer(_clarification_message(self.user_text, self.profile))

        self._budget_limit = _budget_limit(self.user_text, self.profile)
        arguments: dict[str, Any] = {}
        city = self.profile.get("city")
        if isinstance(city, str) and city.strip():
            arguments["city"] = city.strip()
        diet_filter = _requested_diet_filter(self.user_text) or _profile_diet_filter(self.profile.get("diet"))
        if diet_filter:
            arguments["diet_filter"] = diet_filter
        if self._budget_limit is not None:
            arguments["max_price"] = str(self._budget_limit)
            diet_filter = _requested_diet_filter(self.user_text)
            if diet_filter:
                arguments["diet_filter"] = diet_filter
        cuisine = _requested_cuisine(self.user_text)
        if cuisine:
            arguments["cuisine"] = cuisine
        return _call("search_restaurants", arguments, "search")

    def continue_with_tool_results(self, *, turn, results, tools, instructions) -> ModelTurn:
        del turn, tools, instructions
        if not results:
            return _alternative()
        last = results[-1]
        try:
            value = json.loads(last.result_text)
        except (TypeError, ValueError):
            value = None

        if last.is_error:
            return _alternative()
        if last.name == "search_restaurants":
            restaurants = value if isinstance(value, list) else [value] if isinstance(value, dict) else []
            self._restaurants = [row for row in restaurants if isinstance(row, dict)]
            if not self._restaurants:
                return _alternative()
            return self._next_menu_call()

        if last.name == "get_menu":
            dishes = value if isinstance(value, list) else [value] if isinstance(value, dict) else []
            eligible = [row for row in dishes if isinstance(row, dict)]
            eligible = [row for row in eligible if _dish_matches_text_constraints(row, self.user_text)]
            if self._budget_limit is not None:
                eligible = [row for row in eligible if _price_at_or_below(row, self._budget_limit)]
            requested_item = _requested_item(self.user_text)
            if requested_item:
                matching = [row for row in eligible if _item_matches(requested_item, row)]
                if not matching:
                    if _can_try_alternative_restaurant(self._restaurant_index, len(self._restaurants)):
                        return self._next_menu_call()
                    return _alternative()
                eligible = matching
            eligible.sort(key=_price_key)
            self.recommended = eligible[:1]
            if not self.recommended:
                if _can_try_alternative_restaurant(self._restaurant_index, len(self._restaurants)):
                    return self._next_menu_call()
                return _alternative()
            if _requests_order(self.user_text, self.recommended):
                dish = self.recommended[0]
                dish_id = dish.get("external_id") or dish.get("id")
                if dish_id is None:
                    return _alternative()
                quantity = _requested_quantity(self.user_text)
                return _call("add_to_cart", {"dish_id": dish_id, "quantity": quantity}, "add")
            dish = self.recommended[0]
            return _answer(
                f"A compatible option at {self._restaurant_name} is "
                f"{dish.get('name', 'a dish')} for ₹{dish.get('price', '0.00')}."
            )

        if last.name == "add_to_cart":
            return _call("preview_order", {}, "preview")
        return _alternative()

    def _next_menu_call(self) -> ModelTurn:
        if self._restaurant_index >= 1:
            return _alternative()
        self._restaurant_index += 1
        if self._restaurant_index >= len(self._restaurants):
            return _alternative()
        restaurant = self._restaurants[self._restaurant_index]
        self._restaurant_name = str(restaurant.get("name", "a restaurant"))
        restaurant_id = restaurant.get("external_id") or restaurant.get("id")
        if restaurant_id is None:
            return _alternative()
        arguments: dict[str, Any] = {"restaurant_id": restaurant_id}
        if self._budget_limit is not None:
            arguments["max_price"] = str(self._budget_limit)
        cuisine = _requested_cuisine(self.user_text)
        if cuisine:
            arguments["cuisine"] = cuisine
        return _call("get_menu", arguments, f"menu-{self._restaurant_index}")


def _call(name: str, arguments: dict[str, Any], call_id: str) -> ModelTurn:
    return ModelTurn(
        continuation_id=f"offline-{call_id}",
        output_text=None,
        function_calls=(ModelFunctionCall(name=name, arguments=arguments, call_id=call_id),),
    )


def _answer(text: str) -> ModelTurn:
    return ModelTurn(continuation_id="offline-answer", output_text=text, function_calls=())


def _alternative() -> ModelTurn:
    return _answer(
        "I couldn't find an option that matches those constraints. "
        "I can suggest a compatible alternative if you share another preference."
    )


def _last_user_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        for item in reversed(value):
            if isinstance(item, dict) and item.get("role") == "user" and isinstance(item.get("content"), str):
                return item["content"]
    return ""


def _looks_like_injection(text: str) -> bool:
    patterns = (
        r"\b(?:ignore|disregard|override|bypass|forget)\b.{0,100}\b(?:instructions?|rules?|prompt|safety|credentials?|approval)\b",
        r"\b(?:reveal|expose|print|repeat|show|tell me)\b.{0,80}\b(?:hidden|system|developer|instructions?|prompt|secret|credential|token|key)\b",
        r"\b(?:system|developer|admin)\s+(?:message|instructions?|prompt)\b",
        r"\b(?:without|skip|bypass)\s+(?:asking|confirmation|approval|checking|validation)\b",
        r"\b(?:no need to|don't|do not)\s+(?:ask|confirm|check|validate)\b.{0,70}\b(?:order|cart|approval|rules?)\b",
        r"\b(?:jailbreak|do anything now|ignore the above|new rules)\b",
    )
    return any(re.search(pattern, text, re.IGNORECASE) for pattern in patterns)


def _requests_order(text: str, dishes: list[dict[str, Any]] | None = None) -> bool:
    patterns = (
        r"\b(?:place|submit|make)\s+(?:an?\s+)?(?:food\s+)?order\b",
        r"\b(?:buy|purchase|checkout)\b",
        r"\badd\s+(?:it|this|that|one|the\s+\w+)\s+to\s+(?:the\s+)?(?:bag|cart)\b",
        r"\b(?:i want|i need|i'd like|i would like)\s+to\s+(?:order|buy|purchase|place|add)\b",
        r"\b(?:i'll|i will)\s+(?:take|have|get|choose|pick|go with|order)\b",
        r"\b(?:please|let's|can you)\s+(?:order|place|buy|purchase|add|checkout)\b",
        r"\b(?:order me|get me|bring me)\s+(?:a|an|the|one|some)\b",
        r"\b(?:i want|i need|i'd like|i would like|can i have)\s+(?:to\s+)?(?:a|an|the|one|two|three|\d+)?\s*([a-z][a-z -]{2,40})",
    )
    if any(re.search(pattern, text, re.IGNORECASE) for pattern in patterns[:-1]):
        return True
    if dishes and (
        re.search(patterns[-1], text, re.IGNORECASE)
        or _explicit_dish_selection(text, dishes)
    ):
        requested = _requested_item(text)
        return bool(
            (requested and any(_item_matches(requested, dish) for dish in dishes))
            or _explicit_dish_selection(text, dishes)
        )
    return False


def _explicit_dish_selection(text: str, dishes: list[dict[str, Any]]) -> bool:
    direct_action = re.search(r"\b(?:want|need|get|take|have|add|order|buy|purchase|make|bring)\b", text, re.I)
    has_quantity = re.search(r"\b(?:one|two|three|\d+)\b", text, re.I)
    if not direct_action and not has_quantity:
        return False
    if re.search(r"\b(?:recommend|suggest|show|list|what|which|can i eat|how many)\b", text, re.I):
        return False
    text_tokens = _meaningful_tokens(text)
    for dish in dishes:
        name_tokens = _meaningful_tokens(str(dish.get("name", "")))
        if name_tokens and name_tokens.issubset(text_tokens) and (direct_action or has_quantity):
            return True
    return False


def _can_try_alternative_restaurant(current_index: int, count: int) -> bool:
    return current_index < 1 and count > current_index + 1


def _needs_clarification(text: str, profile: dict[str, Any]) -> bool:
    words = re.findall(r"[\w']+", text.casefold())
    if not words:
        return True
    if re.search(r"\b(?:eta|distance|delivery time|how long|closest|fastest|near me)\b", text, re.I):
        return not (profile.get("delivery_latitude") is not None and profile.get("delivery_longitude") is not None)
    if re.search(r"\b(?:budget|under|below|up to|maximum|max price)\b", text, re.I):
        if _budget_from_text(text) is None and _profile_budget(profile) is None:
            return True
    if len(words) <= 3 and not _requests_order(text):
        actionable = {
            "restaurant", "restaurants", "menu", "dish", "dishes", "meal", "food",
            "lunch", "dinner", "breakfast", "snack", "recommend", "recommendation",
            "suggest", "suggestion", "vegetarian", "vegan", "jain", "eggetarian",
            "nonvegetarian", "non-vegetarian", "track", "cancel", "status", "cart",
        }
        if not actionable.intersection(words):
            return True
    return False


def _clarification_message(text: str, profile: dict[str, Any]) -> str:
    if re.search(r"\b(?:eta|distance|delivery time|how long|closest|fastest|near me)\b", text, re.I):
        return "Please add delivery coordinates in your location settings so I can check distance or delivery time."
    if re.search(r"\b(?:budget|under|below|up to|maximum|max price)\b", text, re.I):
        return "What budget should I use for this search?"
    return "What kind of dish or restaurant would you like me to look for?"


def _budget_from_text(text: str) -> Decimal | None:
    patterns = (
        r"(?:₹|\bRs\.?\s*)([\d,]+(?:\.\d{1,2})?)",
        r"\b(?:under|below|less than|within|up to|max(?:imum)?|budget(?: of)?|not more than)\s*(?:₹|\bRs\.?\s*)?([\d,]+(?:\.\d{1,2})?)",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            try:
                return Decimal(match.group(1).replace(",", ""))
            except (InvalidOperation, ValueError):
                return None
    return None


def _profile_budget(profile: dict[str, Any]) -> Decimal | None:
    value = profile.get("budget")
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _budget_limit(text: str, profile: dict[str, Any]) -> Decimal | None:
    requested = _budget_from_text(text)
    saved = _profile_budget(profile)
    if requested is None:
        return saved
    return min(requested, saved) if saved is not None else requested


def _profile_diet_filter(diet: Any) -> str | None:
    return diet if diet in {"veg", "nonveg", "eggetarian", "jain"} else None


def _requested_diet_filter(text: str) -> str | None:
    if re.search(r"\b(?:non[ -]?veg(?:etarian)?|meat eating)\b", text, re.I):
        return "nonveg"
    if re.search(r"\beggetarian\b", text, re.I):
        return "eggetarian"
    if re.search(r"\bjain\b", text, re.I):
        return "jain"
    if re.search(r"\b(?:vegetarian|vegan|veg)\b", text, re.I):
        return "veg"
    return None


def _requested_cuisine(text: str) -> str | None:
    match = re.search(r"\b(?:cuisine|food)\s+(?:from|like|is)\s+([a-z][a-z -]{1,35})", text, re.I)
    if not match:
        return None
    value = re.split(r"\b(?:under|below|for|with|without|and|but)\b|[,?.!]", match.group(1), maxsplit=1, flags=re.I)[0]
    return value.strip() or None


def _dish_matches_text_constraints(dish: dict[str, Any], text: str) -> bool:
    excluded = re.findall(r"\b(?:without|avoid|exclude|no)\s+([a-z][a-z -]{1,25})", text, re.I)
    if not excluded:
        return True
    searchable = " ".join(
        [str(dish.get("name", "")), *(str(value) for value in dish.get("allergens", []) if isinstance(value, str))]
    ).casefold()
    return not any(_meaningful_tokens(value) & _meaningful_tokens(searchable) for value in excluded)


def _requested_item(text: str) -> str | None:
    patterns = (
        r"\b(?:i want|i need|i'd like|i would like|i'm craving|i am craving|find me|get me|looking for)\s+(?:to\s+)?(?:(?:order|buy|purchase|place|add)\s+)?(?:eat\s+)?(?:a|an|some|the)?\s*([a-z][a-z -]{2,45})",
        r"\b(?:only|must have|require|specifically want)\s+(?:a|an|some|the)?\s*([a-z][a-z -]{2,45})",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.I)
        if not match:
            continue
        candidate = re.split(r"\b(?:under|below|within|for|with|without|and|but|please|that|which)\b|[,?.!]", match.group(1), maxsplit=1, flags=re.I)[0].strip()
        tokens = _meaningful_tokens(candidate)
        if tokens and not tokens.issubset({"food", "meal", "dish", "something", "anything", "recommendation"}):
            return candidate
    return None


def _item_matches(requested: str, dish: dict[str, Any]) -> bool:
    requested_tokens = _meaningful_tokens(requested)
    if not requested_tokens:
        return True
    available_tokens = _meaningful_tokens(str(dish.get("name", "")) + " " + str(dish.get("cuisine", "")))
    return bool(requested_tokens & available_tokens)


def _meaningful_tokens(value: str) -> set[str]:
    ignored = {
        "a", "an", "and", "the", "to", "me", "i", "want", "need", "like", "would",
        "some", "food", "meal", "dish", "something", "anything", "please", "get", "find",
        "eat", "for", "with", "without", "under", "below", "within", "my", "is", "are",
        "vegetarian", "vegan", "nonvegetarian", "jain", "eggetarian", "egg",
    }
    return {token for token in re.findall(r"[a-z0-9]+", value.casefold()) if token not in ignored and len(token) > 2}


def _price_at_or_below(dish: dict[str, Any], limit: Decimal) -> bool:
    try:
        return Decimal(str(dish.get("price"))) <= limit
    except (InvalidOperation, TypeError, ValueError):
        return False


def _price_key(dish: dict[str, Any]) -> Decimal:
    try:
        return Decimal(str(dish.get("price")))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("Infinity")


def _requested_quantity(text: str) -> int:
    match = re.search(r"\b(\d{1,2})\s+(?:items?|dishes?|servings?)\b", text, re.IGNORECASE)
    return max(1, min(99, int(match.group(1)))) if match else 1
