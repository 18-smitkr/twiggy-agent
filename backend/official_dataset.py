"""Read-only validation and mapping helpers for the official Twiggy dataset."""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass
from datetime import time
from decimal import Decimal
from pathlib import Path
from typing import Any


DATASET_DIR = Path(__file__).resolve().parent.parent / "dataset" / "official"
OPEN_HOURS_RE = re.compile(r"^(\d{2}):(\d{2})-(\d{2}):(\d{2})$")


class DatasetValidationError(ValueError):
    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("\n".join(errors))


@dataclass(frozen=True)
class OfficialDataset:
    restaurants: list[dict[str, Any]]
    dishes: list[dict[str, Any]]
    intents: list[dict[str, Any]]
    warnings: list[str]


def parse_open_hours(value: str) -> tuple[time, time]:
    match = OPEN_HOURS_RE.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise ValueError("expected HH:MM-HH:MM")
    try:
        start_h, start_m, end_h, end_m = map(int, match.groups())
        return time(start_h, start_m), time(end_h, end_m)
    except ValueError as exc:
        raise ValueError("contains an invalid time") from exc


def load_official_dataset(dataset_dir: Path | str | None = None) -> OfficialDataset:
    root = Path(dataset_dir) if dataset_dir else DATASET_DIR
    errors: list[str] = []
    values: dict[str, Any] = {}
    for name in ("restaurants", "dishes", "intents"):
        try:
            values[name] = json.loads((root / f"{name}.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"{name}.json: cannot read valid JSON ({exc})")
            values[name] = []
        if not isinstance(values[name], list):
            errors.append(f"{name}.json: root must be an array")
            values[name] = []

    restaurants = values["restaurants"]
    dishes = values["dishes"]
    intents = values["intents"]
    _validate_records("restaurants", restaurants, errors)
    _validate_records("dishes", dishes, errors)
    _validate_records("intents", intents, errors)
    if len(restaurants) != 120:
        errors.append(f"restaurants.json: expected 120 records, found {len(restaurants)}")
    if len(dishes) != 3000:
        errors.append(f"dishes.json: expected 3000 records, found {len(dishes)}")
    if len(intents) != 40:
        errors.append(f"intents.json: expected 40 records, found {len(intents)}")

    restaurant_ids = _unique_ids("restaurants", restaurants, errors)
    _unique_ids("dishes", dishes, errors)
    intent_ids = [json.dumps(item.get("id"), sort_keys=True) for item in intents if isinstance(item, dict)]
    if len(intent_ids) != len(set(intent_ids)):
        errors.append("intents.json: duplicate intent IDs found")

    warnings: list[str] = []
    for i, row in enumerate(intents, 1):
        if not isinstance(row, dict):
            continue
        if not isinstance(row.get("id"), int) or isinstance(row.get("id"), bool):
            errors.append(f"intents[{i}].id: expected integer")
        if not isinstance(row.get("profile"), dict):
            errors.append(f"intents[{i}].profile: expected object")
        if not isinstance(row.get("text"), str) or not row.get("text", "").strip():
            errors.append(f"intents[{i}].text: expected nonempty string")
        if not isinstance(row.get("expect"), dict):
            errors.append(f"intents[{i}].expect: expected object")

    for i, row in enumerate(restaurants, 1):
        if not isinstance(row, dict):
            continue
        _check_keys(row, {"id", "name", "city", "cuisine", "description", "lat", "lng", "rating", "open_hours", "is_open", "price_band"}, f"restaurants[{i}]", errors)
        _require_type(row, "id", str, f"restaurants[{i}]", errors)
        for field in ("name", "city", "cuisine", "description", "open_hours"):
            _require_nonempty_string(row, field, f"restaurants[{i}]", errors)
        for field in ("lat", "lng", "rating"):
            _require_number(row, field, f"restaurants[{i}]", errors)
        _require_type(row, "is_open", bool, f"restaurants[{i}]", errors)
        _require_integer(row, "price_band", f"restaurants[{i}]", errors)
        if isinstance(row.get("price_band"), int) and not isinstance(row.get("price_band"), bool):
            if not 1 <= row["price_band"] <= 4:
                errors.append(f"restaurants[{i}].price_band: must be between 1 and 4")
        for field, low, high in (("lat", -90, 90), ("lng", -180, 180), ("rating", 0, 5)):
            value = row.get(field)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and not low <= value <= high:
                errors.append(f"restaurants[{i}].{field}: must be between {low} and {high}")
        try:
            parse_open_hours(row.get("open_hours"))
        except ValueError as exc:
            errors.append(f"restaurants[{i}].open_hours: {exc}")

    for i, row in enumerate(dishes, 1):
        if not isinstance(row, dict):
            continue
        _check_keys(row, {"id", "restaurant_id", "name", "veg_type", "jain_friendly", "spice_level", "allergens", "price", "prep_minutes", "rating"}, f"dishes[{i}]", errors)
        _require_type(row, "id", str, f"dishes[{i}]", errors)
        _require_type(row, "restaurant_id", str, f"dishes[{i}]", errors)
        if not isinstance(row.get("restaurant_id"), str) or row.get("restaurant_id") not in restaurant_ids:
            errors.append(f"dishes[{i}].restaurant_id: unknown restaurant {row.get('restaurant_id')!r}")
        _require_nonempty_string(row, "name", f"dishes[{i}]", errors)
        if not isinstance(row.get("veg_type"), str) or row.get("veg_type") not in {"veg", "egg", "nonveg"}:
            errors.append(f"dishes[{i}].veg_type: expected veg, egg, or nonveg")
        _require_type(row, "jain_friendly", bool, f"dishes[{i}]", errors)
        _require_integer(row, "spice_level", f"dishes[{i}]", errors)
        spice = row.get("spice_level")
        if isinstance(spice, int) and not isinstance(spice, bool) and not 0 <= spice <= 5:
            errors.append(f"dishes[{i}].spice_level: must be between 0 and 5")
        if spice == 0:
            warnings.append("430 dishes use spice_level 0 although the README documents 1-5")
        if not isinstance(row.get("allergens"), list) or any(not isinstance(x, str) or not x.strip() for x in row.get("allergens", [])):
            errors.append(f"dishes[{i}].allergens: expected an array of nonempty strings")
        for field in ("price", "rating"):
            _require_number(row, field, f"dishes[{i}]", errors)
        _require_integer(row, "prep_minutes", f"dishes[{i}]", errors)
        for field, low, high in (("price", 0, None), ("rating", 0, 5), ("prep_minutes", 1, None)):
            value = row.get(field)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and (value < low or (high is not None and value > high)):
                errors.append(f"dishes[{i}].{field}: outside supported range")

    for stem, rows in (("restaurants", restaurants), ("dishes", dishes)):
        _validate_csv(root / f"{stem}.csv", rows, stem, errors)
    if errors:
        raise DatasetValidationError(errors)
    # The same warning applies to the entire dataset, not once per record.
    return OfficialDataset(restaurants, dishes, intents, list(dict.fromkeys(warnings)))


def restaurant_values(source: dict[str, Any]) -> dict[str, Any]:
    opening, closing = parse_open_hours(source["open_hours"])
    return {
        "name": source["name"], "city": source["city"], "cuisine": source["cuisine"],
        "description": source["description"], "address": "", "latitude": Decimal(str(source["lat"])),
        "longitude": Decimal(str(source["lng"])), "rating": Decimal(str(source["rating"])),
        "is_open": source["is_open"], "price_band": source["price_band"],
        "open_hours": source["open_hours"], "opening_time": opening, "closing_time": closing,
    }


def dish_values(source: dict[str, Any], restaurant: Any) -> dict[str, Any]:
    veg_type = source["veg_type"]
    return {
        "restaurant": restaurant, "name": source["name"], "description": "",
        "cuisine": restaurant.cuisine, "is_veg": veg_type == "veg",
        "contains_egg": veg_type == "egg", "is_jain_friendly": source["jain_friendly"],
        "spice_level": str(source["spice_level"]), "allergens": source["allergens"],
        "allergens_known": True,
        "price": Decimal(source["price"]), "prep_time_minutes": source["prep_minutes"],
        "rating": Decimal(str(source["rating"])), "is_available": True,
    }


def _validate_records(label: str, rows: list[Any], errors: list[str]) -> None:
    seen: set[str] = set()
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            errors.append(f"{label}[{i}]: record must be an object")
            continue
        marker = json.dumps(row, sort_keys=True, ensure_ascii=False)
        if marker in seen:
            errors.append(f"{label}[{i}]: duplicate record")
        seen.add(marker)


def _unique_ids(label: str, rows: list[Any], errors: list[str]) -> set[Any]:
    ids = [row.get("id") for row in rows if isinstance(row, dict)]
    markers = [json.dumps(value, sort_keys=True) for value in ids]
    if len(markers) != len(set(markers)):
        errors.append(f"{label}.json: duplicate IDs found")
    return {value for value in ids if isinstance(value, (str, int, float, bool, type(None)))}


def _check_keys(row: dict[str, Any], expected: set[str], label: str, errors: list[str]) -> None:
    for key in sorted(expected - set(row)):
        errors.append(f"{label}: missing field {key}")
    for key in sorted(set(row) - expected):
        errors.append(f"{label}: unexpected field {key}")


def _require_type(row: dict[str, Any], field: str, expected: type, label: str, errors: list[str]) -> None:
    if field not in row or not isinstance(row[field], expected):
        errors.append(f"{label}.{field}: expected {expected.__name__}")


def _require_integer(row: dict[str, Any], field: str, label: str, errors: list[str]) -> None:
    if field not in row or not isinstance(row[field], int) or isinstance(row[field], bool):
        errors.append(f"{label}.{field}: expected integer")


def _require_number(row: dict[str, Any], field: str, label: str, errors: list[str]) -> None:
    if field not in row or not isinstance(row[field], (int, float)) or isinstance(row[field], bool):
        errors.append(f"{label}.{field}: expected number")


def _require_nonempty_string(row: dict[str, Any], field: str, label: str, errors: list[str]) -> None:
    if field not in row or not isinstance(row[field], str) or not row[field].strip():
        errors.append(f"{label}.{field}: expected nonempty string")


def _validate_csv(path: Path, canonical: list[dict[str, Any]], label: str, errors: list[str]) -> None:
    try:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
    except OSError as exc:
        errors.append(f"{path.name}: cannot read CSV ({exc})")
        return
    if len(rows) != len(canonical):
        errors.append(f"{path.name}: row count differs from JSON ({len(rows)} vs {len(canonical)})")
        return
    for index, (source, row) in enumerate(zip(canonical, rows), 1):
        if set(source) != set(row):
            errors.append(f"{path.name}[{index}]: columns differ from JSON")
            continue
        for key, expected in source.items():
            actual: Any = row[key]
            try:
                if isinstance(expected, bool):
                    actual = actual.casefold() == "true"
                elif isinstance(expected, int):
                    actual = int(actual)
                elif isinstance(expected, float):
                    actual = float(actual)
                elif isinstance(expected, list):
                    actual = actual.split(";") if actual else []
            except (ValueError, AttributeError):
                errors.append(f"{path.name}[{index}].{key}: cannot convert CSV value")
                continue
            if actual != expected:
                errors.append(f"{path.name}[{index}].{key}: differs from canonical JSON")
                break
