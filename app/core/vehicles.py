"""Vehicle wading limits for hydro-clearance routing.

The limits are exhaust/intake and high-voltage battery-pack submersion depths,
not bumper heights: water above the limit can hydro-lock an engine or breach an
EV battery enclosure.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict


class UnknownVehicleError(KeyError):
    """Raised when a commuter names a vehicle that is not in the wading table."""


@dataclass(frozen=True)
class Vehicle:
    id: str
    label: str
    wading_mm: int
    battery: bool
    class_name: str


VEHICLES: Dict[str, Vehicle] = {
    "scooter": Vehicle("scooter", "EV SCOOTER", 150, True, "two-wheeler"),
    "hatchback": Vehicle("hatchback", "HATCHBACK", 220, False, "car"),
    "sedan": Vehicle("sedan", "SEDAN", 260, False, "car"),
    "suv": Vehicle("suv", "SUV / BUS", 550, False, "high-axle"),
    "bus": Vehicle("bus", "SUV / BUS", 550, False, "high-axle"),
    "any": Vehicle("any", "UNRESTRICTED", 100_000, False, "chart"),
}

ALIASES = {
    "ev": "scooter",
    "ev scooter": "scooter",
    "two-wheeler": "scooter",
    "2w": "scooter",
    "car": "sedan",
    "suv/bus": "suv",
    "high-axle": "suv",
    "unrestricted": "any",
}


def resolve_vehicle(value: object) -> Vehicle:
    if not isinstance(value, str) or not value.strip():
        raise UnknownVehicleError("vehicle is required")
    key = " ".join(value.strip().lower().split())
    canonical = ALIASES.get(key, key)
    vehicle = VEHICLES.get(canonical)
    if vehicle is None:
        raise UnknownVehicleError(
            f"{value!r} is not in the wading table (scooter, hatchback, sedan, suv, bus)"
        )
    return vehicle


def table() -> Dict[str, dict]:
    return {
        vehicle.id: {
            "label": vehicle.label,
            "wading_mm": vehicle.wading_mm,
            "battery": vehicle.battery,
            "class": vehicle.class_name,
        }
        for vehicle in VEHICLES.values()
        if vehicle.id != "bus"
    }
