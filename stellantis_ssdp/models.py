"""Data models and parsing of API responses into them"""

from __future__ import annotations

import dataclasses
import json
import math
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import Any

# Typed accessors for the loosely typed JSON returned by the API


def _get(d: Any, *keys: str | int) -> Any:
    for key in keys:
        if isinstance(d, dict):
            d = d.get(key)
        elif isinstance(d, list) and isinstance(key, int) and -len(d) <= key < len(d):
            d = d[key]
        else:
            return None

    return d


def get_str(d: Any, *keys: str | int) -> str | None:
    """Gets a nested value as a string"""

    v = _get(d, *keys)
    if v is None or isinstance(v, dict | list):
        return None

    return str(v)


def get_float(d: Any, *keys: str | int) -> float | None:
    """Gets a nested value as a float"""

    v = _get(d, *keys)
    if isinstance(v, bool):
        return None

    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        # An integer of hundreds of digits is valid JSON
        return None

    # NaN and the infinities are not values of a vehicle
    return f if math.isfinite(f) else None


def get_int(d: Any, *keys: str | int) -> int | None:
    """Gets a nested value as an integer (floats are rounded)"""

    v = get_float(d, *keys)
    return round(v) if v is not None else None


def get_bool(d: Any, *keys: str | int) -> bool | None:
    """Gets a nested value as a boolean"""

    v = _get(d, *keys)
    if isinstance(v, bool):
        return v

    if isinstance(v, str) and v.lower() in ("true", "false"):
        return v.lower() == "true"

    return None


def get_list(d: Any, *keys: str | int) -> list[Any]:
    """Gets a nested value as a list (empty if missing)"""

    v = _get(d, *keys)
    return v if isinstance(v, list) else []


def get_timestamp(d: Any, *keys: str | int) -> datetime | None:
    """Gets a nested ISO 8601 timestamp"""

    v = get_str(d, *keys)
    if not v:
        return None

    try:
        t = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None

    # The API gives UTC times. One without a zone is read as such: a naive
    # datetime cannot be compared with the others
    return t if t.tzinfo is not None else t.replace(tzinfo=UTC)


def _to_jsonable(v: Any) -> Any:
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, Enum):
        return v.value
    if isinstance(v, dict):
        return {k: _to_jsonable(x) for k, x in v.items()}
    if isinstance(v, list | tuple):
        return [_to_jsonable(x) for x in v]
    return v


class _Serializable:
    def to_dict(self, raw: bool = False) -> dict[str, Any]:
        """Converts to a JSON-compatible dict. ``raw_*`` fields are only
        included if ``raw`` is set."""

        assert dataclasses.is_dataclass(self)
        d = {
            f.name: getattr(self, f.name)
            for f in dataclasses.fields(self)
            if raw or not f.name.startswith("raw_")
        }
        return {
            k: (v.to_dict(raw) if isinstance(v, _Serializable) else _to_jsonable(v))
            for k, v in d.items()
        }

    def to_json(self, raw: bool = False, **kwargs: Any) -> str:
        """Serializes to JSON, keyword arguments are passed to ``json.dumps``"""

        return json.dumps(self.to_dict(raw), **kwargs)


@dataclass
class Location(_Serializable):
    """Last known location of a vehicle"""

    latitude: float | None = None
    longitude: float | None = None
    altitude: float | None = None
    # GPS fix (e.g. ``3D``)
    fix_status: str | None = None
    # How the position was obtained (e.g. ``Acquire``)
    acquisition_type: str | None = None

    def __repr__(self) -> str:
        return f"lat: {self.latitude}, lon: {self.longitude}"


@dataclass
class Vehicle(_Serializable):
    """Vehicle data from the vehicle list and the telemetry"""

    vin: str

    # Vehicle list
    brand: str | None = None
    family: str | None = None
    fuel_type: str | None = None

    # Status
    ignition: str | None = None
    ignition_on: bool | None = None
    moving: bool | None = None
    speed: float | None = None
    acceleration: float | None = None
    # Powertrain status (e.g. ``Running``, ``NotRunning``)
    powertrain_status: str | None = None
    wiping_blades: bool | None = None
    odometer: float | None = None
    days_to_service: int | None = None
    distance_to_service: float | None = None
    # Privacy mode (``None`` when not enabled)
    privacy: str | None = None
    alarm: str | None = None
    daylight: bool | None = None

    # Energy. Levels in percent, ranges in km.
    fuel_level: float | None = None
    range_fuel: int | None = None
    state_of_charge: float | None = None
    range_electric: int | None = None
    plugged_in: bool | None = None
    # Charging status (e.g. ``InProgress``, ``Disconnected``, ``Finished``)
    charging_status: str | None = None
    charging: bool | None = None
    charging_mode: str | None = None
    charging_remaining_time: str | None = None
    charge_limit: str | None = None
    charge_preference_rate: str | None = None
    # Range gained per hour of charging, in km/h
    charging_speed: int | None = None
    charging_settings_mode: str | None = None
    charging_settings_speed: int | None = None
    # Scheduled (deferred) charging, the start as an ISO 8601 duration from
    # midnight (e.g. ``PT22H30M``)
    charging_schedule_enabled: bool | None = None
    charging_schedule_start: str | None = None
    battery_health: int | None = None
    # Battery health from its internal resistance, in percent
    battery_resistance: int | None = None
    battery_temperature: float | None = None
    # Energy left in the battery, in Wh
    battery_residual_energy: float | None = None

    # 12V battery, as reported (``voltage`` looks like a level in percent and
    # ``residual`` like the voltage, but this is not confirmed)
    aux_battery_voltage: float | None = None
    aux_battery_residual: float | None = None

    # Doors: lock states (e.g. ``Locked``, ``Unlocked``, ``RearDoorsLocked``)
    lock_states: list[str] = field(default_factory=list)
    locked: bool | None = None
    # Opening name (``Driver``, ``Passenger``, ``RearLeft``, ``RearRight``,
    # ``Trunk``, ``RearWindow``, ``RoofWindow``, ``HoodDoor``) -> open
    openings: dict[str, bool] = field(default_factory=dict)
    # Tyre position -> status (``Normal``...)
    tyres: dict[str, str] = field(default_factory=dict)

    # Climate
    preconditioning_status: str | None = None
    preconditioning_on: bool | None = None
    preconditioning_programs: list[dict[str, Any]] = field(default_factory=list)

    location: Location | None = None

    timestamp: datetime | None = None

    # Raw API responses the data was parsed from
    raw_list_item: dict[str, Any] | None = field(default=None, repr=False)
    raw_telemetry: dict[str, Any] | None = field(default=None, repr=False)

    def __repr__(self) -> str:
        return f"{self.vin} ({self.brand} {self.family})"


# Values from the app's enums: preconditioning Enabled/Disabled/Finished/
# Failure, charging Disconnected/InProgress/Failure/Stopped/Finished, locks
# Unlocked/Locked/SuperLocked
PRECONDITIONING_ON = ("Enabled",)
CHARGING_ON = ("InProgress",)
IGNITION_ON = ("Start", "StartUp")


def apply_list_item(v: Vehicle, p: dict[str, Any]) -> None:
    """Updates the vehicle from its item in the vehicle list"""

    v.raw_list_item = p
    v.brand = get_str(p, "brandCode") or get_str(p, "brand")
    v.family = get_str(p, "familyCode") or get_str(p, "family")
    v.fuel_type = get_str(p, "fuelType")


def parse_location(p: Any) -> Location | None:
    coords = get_list(p, "geometry", "coordinates")
    if len(coords) < 2:
        return None

    return Location(
        longitude=get_float(coords, 0),
        latitude=get_float(coords, 1),
        altitude=get_float(coords, 2),
        fix_status=get_str(p, "properties", "fixStatus"),
        acquisition_type=get_str(p, "properties", "type"),
    )


def _energy(t: dict[str, Any], kind: str) -> dict[str, Any] | None:
    for e in get_list(t, "vehicle", "energies"):
        if isinstance(e, dict) and str(e.get("type", "")).lower() == kind:
            return e

    return None


def apply_telemetry(v: Vehicle, t: dict[str, Any]) -> None:
    """Updates the vehicle from its latest telemetry"""

    v.raw_telemetry = t
    veh = t.get("vehicle")
    if not isinstance(veh, dict):
        veh = {}

    v.timestamp = get_timestamp(t, "updatedAt") or get_timestamp(t, "createdAt")

    v.ignition = get_str(veh, "ignition", "type")
    v.ignition_on = v.ignition in IGNITION_ON if v.ignition else None
    v.moving = get_bool(veh, "kinetic", "moving")
    v.speed = get_float(veh, "kinetic", "speed")
    v.acceleration = get_float(veh, "kinetic", "acceleration")
    v.powertrain_status = get_str(veh, "powerTrain", "gmpStatus")
    v.wiping_blades = get_bool(veh, "wipingBlades", "active")
    v.odometer = get_float(veh, "odometer", "mileage")
    v.days_to_service = get_int(veh, "maintenance", "daysBeforeMaintenance")
    v.distance_to_service = get_float(veh, "maintenance", "mileageBeforeMaintenance")
    privacy = get_str(t, "privacy", "state")
    v.privacy = None if privacy in (None, "None") else privacy
    v.alarm = get_str(veh, "alarm", "status", "activation")
    v.daylight = get_bool(t, "environment", "luminosity", "day")

    fuel = _energy(t, "fuel")
    v.fuel_level = get_float(fuel, "level")
    v.range_fuel = get_int(fuel, "autonomy")

    ev = _energy(t, "electric")
    v.state_of_charge = get_float(ev, "level")
    v.range_electric = get_int(ev, "autonomy")
    charging = _get(ev, "extension", "electric", "charging")
    v.plugged_in = get_bool(charging, "plugged")
    v.charging_status = get_str(charging, "status")
    v.charging = v.charging_status in CHARGING_ON if v.charging_status else None
    v.charging_mode = get_str(charging, "chargingMode") or get_str(
        charging, "settings", "chargingMode"
    )
    v.charging_remaining_time = get_str(charging, "remainingTime")
    v.charge_limit = get_str(charging, "settings", "chargeLimit")
    v.charge_preference_rate = get_str(charging, "settings", "chargePreferenceRate")
    v.charging_speed = get_int(charging, "chargingSpeed")
    v.charging_settings_mode = get_str(charging, "settings", "chargingMode")
    v.charging_settings_speed = get_int(charging, "settings", "chargingSpeed")
    v.charging_schedule_enabled = get_bool(charging, "schedule", "unitary", "enabled")
    v.charging_schedule_start = get_str(charging, "schedule", "unitary", "start")
    battery = _get(ev, "extension", "electric", "battery")
    v.battery_health = get_int(battery, "health", "capacity")
    v.battery_resistance = get_int(battery, "health", "resistance")
    v.battery_temperature = get_float(battery, "temperature", "average")
    v.battery_residual_energy = get_float(battery, "load", "residual")

    v.aux_battery_voltage = get_float(veh, "battery", "voltage")
    v.aux_battery_residual = get_float(veh, "battery", "residual")

    v.lock_states = [
        x for x in get_list(veh, "doorsState", "lockedState") if isinstance(x, str)
    ]
    if v.lock_states:
        v.locked = any(x in ("Locked", "SuperLocked") for x in v.lock_states)
    else:
        v.locked = None
    v.openings = {
        o["identifier"]: o.get("state") == "Open"
        for o in get_list(veh, "doorsState", "opening")
        if isinstance(o, dict) and isinstance(o.get("identifier"), str)
    }
    v.tyres = {
        str(s["id"]): str(s.get("status"))
        for s in get_list(veh, "tyreState", "states")
        if isinstance(s, dict) and s.get("id") is not None
    }

    ac = _get(veh, "preconditioning", "airConditioning")
    v.preconditioning_status = get_str(ac, "status")
    v.preconditioning_on = (
        v.preconditioning_status in PRECONDITIONING_ON
        if v.preconditioning_status
        else None
    )
    v.preconditioning_programs = [
        p for p in get_list(ac, "programs") if isinstance(p, dict)
    ]

    location = veh.get("location")
    if isinstance(location, dict):
        v.location = parse_location(location)
