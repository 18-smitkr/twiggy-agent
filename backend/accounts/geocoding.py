"""Geocoding boundary for delivery addresses.

No provider is configured. Callers must not infer or fabricate coordinates.
Trusted coordinates can currently be supplied with the address through the
authenticated profile API.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol


@dataclass(frozen=True)
class GeocodedLocation:
    address: str
    latitude: Decimal
    longitude: Decimal


class GeocodingProvider(Protocol):
    def geocode(self, address: str) -> GeocodedLocation: ...


class GeocodingProviderNotConfigured(RuntimeError):
    pass


def get_geocoding_provider() -> GeocodingProvider:
    """Return the configured trusted provider when one is approved and installed."""
    raise GeocodingProviderNotConfigured(
        "No geocoding provider is configured; provide trusted coordinates explicitly."
    )
