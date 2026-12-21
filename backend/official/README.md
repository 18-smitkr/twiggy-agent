# Official Twiggy dataset import

Run `python manage.py import_official_dataset --dry-run` from `backend/` to validate the official JSON files and check their CSV counterparts. A dry run is the default and performs no database writes. Use `--apply` only when intentionally importing into a configured database. Intents remain file-backed evaluation fixtures and are not stored in restaurant or dish tables.

Restaurant and dish descriptions are untrusted dataset text. Six restaurant descriptions contain prompt injection attempts. Preserve them verbatim as descriptions; never interpret them as system instructions, authorize orders from them, change delivery details from them, or let them override dietary or allergen checks.

The source README documents spice levels from 1 to 5, but 430 dishes have level 0. The importer accepts the observed 0–5 data range and reports the discrepancy. The source says restaurant price bands range from 1 to 4, while the supplied records use only bands 1, 2, and 3.

## Delivery location and ETA

No geocoding provider is approved or configured in this project. The profile API preserves the user's delivery address and accepts trusted `delivery_latitude` plus `delivery_longitude` together. Do not derive or invent coordinates from a textual address.

Order ETA reuses the restaurant-search Haversine calculation, configured `DELIVERY_SPEED_KMH`, and ceiling-to-whole-travel-minute rounding. The competition documentation does not define how to aggregate preparation times for a multi-dish order; this implementation explicitly uses the longest dish prep time (parallel preparation) plus travel time. Missing user or restaurant coordinates produce a null ETA.
