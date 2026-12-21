"""Load official evaluation intents without inserting them into application tables."""

from typing import Any

from official_dataset import load_official_dataset


def get_official_intents() -> list[dict[str, Any]]:
    """Return the source intent records for an evaluation runner."""
    return load_official_dataset().intents
