import csv
import json
from datetime import time
from decimal import Decimal

import pytest
from django.core.management import call_command

from evaluations.official_intents import get_official_intents
from menu.models import Dish
from official_dataset import (
    DatasetValidationError,
    dish_values,
    load_official_dataset,
    parse_open_hours,
    restaurant_values,
)
from restaurants.models import Restaurant


def test_official_dataset_is_valid_and_csv_matches_json():
    data = load_official_dataset()
    assert (len(data.restaurants), len(data.dishes), len(data.intents)) == (120, 3000, 40)
    assert len({row["id"] for row in data.restaurants}) == 120
    assert len({row["id"] for row in data.dishes}) == 3000
    assert len(data.warnings) == 1
    assert "spice_level 0" in data.warnings[0]


def test_open_hours_parsing_handles_overnight_hours():
    assert parse_open_hours("10:00-23:00") == (time(10), time(23))
    assert parse_open_hours("18:00-02:00") == (time(18), time(2))
    with pytest.raises(ValueError):
        parse_open_hours("25:00-02:00")


def test_mapping_preserves_ids_values_relationship_and_defaults():
    data = load_official_dataset()
    restaurant_source = data.restaurants[0]
    mapped_restaurant = restaurant_values(restaurant_source)
    assert mapped_restaurant["price_band"] == restaurant_source["price_band"]
    assert mapped_restaurant["open_hours"] == restaurant_source["open_hours"]
    assert mapped_restaurant["address"] == ""
    restaurant = Restaurant(external_id=restaurant_source["id"], **mapped_restaurant)

    egg_source = next(row for row in data.dishes if row["veg_type"] == "egg")
    dish = dish_values(egg_source, restaurant)
    assert dish["restaurant"] is restaurant
    assert dish["is_veg"] is False and dish["contains_egg"] is True
    assert dish["allergens_known"] is True
    assert dish["cuisine"] == restaurant.cuisine
    assert dish["spice_level"] == str(egg_source["spice_level"])
    assert dish["allergens"] == egg_source["allergens"]
    assert dish["description"] == "" and dish["is_available"] is True
    assert dish["price"] == Decimal(egg_source["price"])


def test_official_intents_remain_file_backed_fixtures():
    assert len(get_official_intents()) == 40


def _write_small_dataset(root, restaurants, dishes):
    root.mkdir()
    (root / "restaurants.json").write_text(json.dumps(restaurants), encoding="utf-8")
    (root / "dishes.json").write_text(json.dumps(dishes), encoding="utf-8")
    (root / "intents.json").write_text("[]", encoding="utf-8")
    for stem, rows in (("restaurants", restaurants), ("dishes", dishes)):
        with (root / f"{stem}.csv").open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            for row in rows:
                writer.writerow({key: ";".join(value) if isinstance(value, list) else value for key, value in row.items()})


def test_validation_reports_duplicate_ids_and_invalid_restaurant_references(tmp_path):
    restaurant = {"id":"R1", "name":"N", "city":"C", "cuisine":"X", "description":"text", "lat":1.0, "lng":2.0, "rating":4.0, "open_hours":"10:00-23:00", "is_open":True, "price_band":2}
    dish = {"id":"D1", "restaurant_id":"missing", "name":"D", "veg_type":"veg", "jain_friendly":False, "spice_level":2, "allergens":[], "price":10, "prep_minutes":10, "rating":4.0}
    root = tmp_path / "bad"
    _write_small_dataset(root, [restaurant, dict(restaurant)], [dish])
    with pytest.raises(DatasetValidationError) as error:
        load_official_dataset(root)
    report = str(error.value)
    assert "duplicate IDs" in report
    assert "unknown restaurant" in report


def test_validation_reports_missing_values_and_csv_mismatch(tmp_path):
    restaurant = {"id":"R1", "name":"N", "city":"C", "cuisine":"X", "description":"text", "lat":1.0, "lng":2.0, "rating":4.0, "open_hours":"10:00-23:00", "is_open":True, "price_band":2}
    dish = {"id":"D1", "restaurant_id":"R1", "name":"D", "veg_type":"veg", "jain_friendly":False, "spice_level":2, "allergens":[], "price":10, "prep_minutes":10, "rating":4.0}
    dish.pop("rating")
    root = tmp_path / "missing"
    _write_small_dataset(root, [restaurant], [dish])
    with pytest.raises(DatasetValidationError) as error:
        load_official_dataset(root)
    assert "dishes[1]: missing field rating" in str(error.value)

    dish["rating"] = 4.0
    root2 = tmp_path / "csv-mismatch"
    _write_small_dataset(root2, [restaurant], [dish])
    csv_path = root2 / "restaurants.csv"
    csv_path.write_text(csv_path.read_text(encoding="utf-8").replace(",N,", ",Changed,") , encoding="utf-8")
    with pytest.raises(DatasetValidationError) as mismatch:
        load_official_dataset(root2)
    assert "differs from canonical JSON" in str(mismatch.value)


@pytest.mark.django_db(transaction=True)
def test_import_dry_run_writes_nothing(monkeypatch, capsys):
    from restaurants.management.commands import import_official_dataset as importer
    from official_dataset import OfficialDataset

    restaurant_source = {"id":"Rdry", "name":"Dry", "city":"C", "cuisine":"X", "description":"untrusted", "lat":1.0, "lng":2.0, "rating":4.0, "open_hours":"18:00-02:00", "is_open":True, "price_band":2}
    dish_source = {"id":"Ddry", "restaurant_id":"Rdry", "name":"Dish", "veg_type":"egg", "jain_friendly":False, "spice_level":0, "allergens":["peanut"], "price":20, "prep_minutes":10, "rating":4.0}
    monkeypatch.setattr(importer, "load_official_dataset", lambda: OfficialDataset([restaurant_source], [dish_source], [], ["spice warning"]))
    call_command("import_official_dataset", "--dry-run")
    assert Restaurant.objects.filter(external_id="Rdry").count() == 0
    assert Dish.objects.filter(external_id="Ddry").count() == 0
    assert "no database writes" in capsys.readouterr().out


@pytest.mark.django_db(transaction=True)
def test_import_apply_is_idempotent_and_preserves_unrelated_records(monkeypatch):
    from restaurants.management.commands import import_official_dataset as importer
    from official_dataset import OfficialDataset

    existing = Restaurant.objects.create(name="Unrelated", city="X")
    restaurant_source = {"id":"Rapply", "name":"Apply", "city":"C", "cuisine":"X", "description":"text", "lat":1.0, "lng":2.0, "rating":4.0, "open_hours":"18:00-02:00", "is_open":True, "price_band":3}
    dish_source = {"id":"Dapply", "restaurant_id":"Rapply", "name":"Egg", "veg_type":"egg", "jain_friendly":False, "spice_level":0, "allergens":["peanut"], "price":20, "prep_minutes":10, "rating":4.0}
    monkeypatch.setattr(importer, "load_official_dataset", lambda: OfficialDataset([restaurant_source], [dish_source], [], []))
    call_command("import_official_dataset", "--apply")
    call_command("import_official_dataset", "--apply")
    imported = Restaurant.objects.get(external_id="Rapply")
    dish = Dish.objects.get(external_id="Dapply")
    assert imported.opening_time == time(18) and imported.closing_time == time(2)
    assert dish.restaurant_id == imported.id and dish.contains_egg and not dish.is_veg
    assert Restaurant.objects.filter(external_id="Rapply").count() == 1
    assert Restaurant.objects.filter(pk=existing.pk, name="Unrelated").exists()


@pytest.mark.django_db(transaction=True)
def test_import_apply_rolls_back_all_records_on_failure(monkeypatch):
    from restaurants.management.commands import import_official_dataset as importer
    from official_dataset import OfficialDataset

    restaurant_source = {"id":"Rrollback", "name":"Rollback", "city":"C", "cuisine":"X", "description":"text", "lat":1.0, "lng":2.0, "rating":4.0, "open_hours":"10:00-23:00", "is_open":True, "price_band":2}
    dish_source = {"id":"Drollback", "restaurant_id":"Rrollback", "name":"Dish", "veg_type":"veg", "jain_friendly":True, "spice_level":1, "allergens":[], "price":20, "prep_minutes":10, "rating":4.0}
    monkeypatch.setattr(importer, "load_official_dataset", lambda: OfficialDataset([restaurant_source], [dish_source], [], []))
    monkeypatch.setattr(importer, "dish_values", lambda *_: (_ for _ in ()).throw(RuntimeError("forced test failure")))
    with pytest.raises(RuntimeError, match="forced test failure"):
        call_command("import_official_dataset", "--apply")
    assert not Restaurant.objects.filter(external_id="Rrollback").exists()
    assert not Dish.objects.filter(external_id="Drollback").exists()
