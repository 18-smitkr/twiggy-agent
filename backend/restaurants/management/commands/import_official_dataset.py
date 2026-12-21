from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from menu.models import Dish
from official_dataset import DatasetValidationError, dish_values, load_official_dataset, restaurant_values
from restaurants.models import Restaurant


class Command(BaseCommand):
    help = "Validate and optionally import the official Twiggy dataset. Defaults to a no-write dry run."

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="Validate and report without database writes (default).")
        mode.add_argument("--apply", action="store_true", help="Upsert restaurants and dishes in one transaction.")

    def handle(self, *args, **options):
        try:
            dataset = load_official_dataset()
        except DatasetValidationError as exc:
            raise CommandError("Official dataset validation failed:\n- " + "\n- ".join(exc.errors)) from exc

        self.stdout.write(f"Validated {len(dataset.restaurants)} restaurants, {len(dataset.dishes)} dishes, and {len(dataset.intents)} evaluation intents.")
        self.stdout.write("Mapping: source IDs to external_id; restaurant hours parsed; dish cuisine inherited; availability initialized True.")
        for warning in dataset.warnings:
            self.stdout.write(self.style.WARNING(f"Dataset note: {warning}"))
        if not options["apply"]:
            self.stdout.write(self.style.SUCCESS("Dry run complete; no database writes performed."))
            return

        counts = {"restaurant_created": 0, "restaurant_updated": 0, "restaurant_unchanged": 0,
                  "dish_created": 0, "dish_updated": 0, "dish_unchanged": 0}
        with transaction.atomic():
            restaurants_by_external_id = {}
            for source in dataset.restaurants:
                values = restaurant_values(source)
                obj = Restaurant.objects.filter(external_id=source["id"]).first()
                if obj is None:
                    obj = Restaurant.objects.create(external_id=source["id"], **values)
                    counts["restaurant_created"] += 1
                elif _matches(obj, values):
                    counts["restaurant_unchanged"] += 1
                else:
                    for key, value in values.items():
                        setattr(obj, key, value)
                    obj.save()
                    counts["restaurant_updated"] += 1
                restaurants_by_external_id[source["id"]] = obj

            for source in dataset.dishes:
                values = dish_values(source, restaurants_by_external_id[source["restaurant_id"]])
                obj = Dish.objects.filter(external_id=source["id"]).first()
                if obj is None:
                    Dish.objects.create(external_id=source["id"], **values)
                    counts["dish_created"] += 1
                elif _matches(obj, values):
                    counts["dish_unchanged"] += 1
                else:
                    for key, value in values.items():
                        setattr(obj, key, value)
                    obj.save()
                    counts["dish_updated"] += 1

        for kind in ("restaurant", "dish"):
            self.stdout.write(
                f"{kind.title()}s: created={counts[kind + '_created']}, "
                f"updated={counts[kind + '_updated']}, unchanged={counts[kind + '_unchanged']}"
            )


def _matches(obj, values):
    for key, value in values.items():
        current = getattr(obj, key)
        if key in {"price", "rating", "latitude", "longitude"} and current is not None:
            if current == value:
                continue
        if current != value:
            return False
    return True
