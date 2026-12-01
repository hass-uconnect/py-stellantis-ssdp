from __future__ import annotations

from datetime import UTC, datetime

from stellantis_ssdp.models import Vehicle, apply_list_item, apply_telemetry

from .conftest import VIN, load_fixture


def test_list_item() -> None:
    v = Vehicle(vin=VIN)
    apply_list_item(v, load_fixture("vehicles.json")["_embedded"]["vehicles"][0])

    assert v.brand == "JE"
    assert v.family == "COMPASS"
    assert v.fuel_type == "PHEV"


def test_telemetry_phev() -> None:
    v = Vehicle(vin=VIN)
    apply_telemetry(v, load_fixture("telemetry_phev.json"))

    assert v.timestamp == datetime(2026, 11, 26, 21, 16, 59, 828000, tzinfo=UTC)
    assert v.ignition == "Stop"
    assert v.ignition_on is False
    assert v.moving is False
    assert v.speed == 0.0
    assert v.acceleration == 0.0
    assert v.powertrain_status == "NotRunning"
    assert v.wiping_blades is False
    assert v.odometer == 997.2
    assert v.days_to_service == 343
    assert v.distance_to_service == 24000
    assert v.privacy is None
    assert v.daylight is True

    assert v.fuel_level == 48.0
    assert v.range_fuel == 432
    assert v.state_of_charge == 49.0
    assert v.range_electric == 22
    assert v.plugged_in is True
    assert v.charging_status == "InProgress"
    assert v.charging is True
    assert v.charging_mode == "No"
    assert v.charging_settings_mode == "No"
    assert v.charging_speed is None
    assert v.charging_settings_speed is None
    assert v.charging_schedule_enabled is None
    assert v.charging_schedule_start is None
    assert v.battery_health == 99
    assert v.battery_resistance == 100
    assert v.battery_temperature == 14
    assert v.battery_residual_energy == 9500

    assert v.aux_battery_voltage == 93.0
    assert v.aux_battery_residual == 13.83

    assert v.lock_states == ["Locked", "RearDoorsLocked"]
    assert v.locked is True
    assert v.openings == {
        "Driver": False,
        "RearRight": False,
        "RearLeft": False,
        "Passenger": False,
        "HoodDoor": False,
        "RearWindow": False,
    }
    assert v.tyres == {
        "FrontLeft": "Normal",
        "FrontRight": "Normal",
        "RearLeft": "Normal",
        "RearRight": "Normal",
    }

    assert v.preconditioning_status == "Disabled"
    assert v.preconditioning_on is False
    assert [p["slot"] for p in v.preconditioning_programs] == [1, 2]

    assert v.location is not None
    assert v.location.latitude == 52.0907
    assert v.location.longitude == 5.1214
    assert v.location.fix_status == "3D"
    assert v.location.acquisition_type == "Acquire"


def test_telemetry_charging() -> None:
    v = Vehicle(vin=VIN)
    apply_telemetry(
        v,
        {
            "vehicle": {
                "energies": [
                    {
                        "type": "Electric",
                        "level": 80,
                        "extension": {
                            "electric": {
                                "charging": {
                                    "plugged": True,
                                    "status": "InProgress",
                                    "chargingSpeed": 25,
                                    "settings": {
                                        "chargingMode": "Slow",
                                        "chargingSpeed": "30",
                                        "chargeLimit": "Level4",
                                    },
                                    "schedule": {
                                        "unitary": {
                                            "enabled": True,
                                            "start": "PT22H30M",
                                        }
                                    },
                                }
                            }
                        },
                    }
                ]
            }
        },
    )

    assert v.charging_speed == 25
    assert v.charging_mode == "Slow"
    assert v.charging_settings_mode == "Slow"
    assert v.charging_settings_speed == 30
    assert v.charge_limit == "Level4"
    assert v.charging_schedule_enabled is True
    assert v.charging_schedule_start == "PT22H30M"


def test_telemetry_partial() -> None:
    v = Vehicle(vin=VIN)
    apply_telemetry(
        v,
        {
            "vehicle": {
                "doorsState": {
                    "lockedState": ["Unlocked"],
                    "opening": [{"identifier": "Trunk", "state": "Open"}],
                },
                "energies": [{"type": "Fuel", "level": "12.5"}],
                "preconditioning": {"airConditioning": {"status": "Enabled"}},
                "ignition": {"type": "StartUp"},
            },
            "privacy": {"state": "Geolocation"},
        },
    )

    assert v.locked is False
    assert v.openings == {"Trunk": True}
    assert v.fuel_level == 12.5
    assert v.state_of_charge is None
    assert v.charging is None
    assert v.preconditioning_on is True
    assert v.ignition_on is True
    assert v.privacy == "Geolocation"
    assert v.location is None
    assert v.timestamp is None
    assert v.acceleration is None
    assert v.powertrain_status is None
    assert v.wiping_blades is None
    assert v.battery_residual_energy is None
    assert v.battery_resistance is None
    assert v.charging_speed is None
    assert v.charging_schedule_enabled is None


def test_telemetry_garbage() -> None:
    v = Vehicle(vin=VIN)
    apply_telemetry(v, {"vehicle": "nope", "createdAt": "not a date"})

    assert v.timestamp is None
    assert v.locked is None
    assert v.openings == {}


def test_numbers_have_to_be_finite() -> None:
    v = Vehicle(vin=VIN)

    apply_telemetry(
        v,
        {
            "vehicle": {
                "energies": [
                    {"type": "Fuel", "autonomy": float("inf"), "level": "NaN"}
                ],
                "maintenance": {"daysBeforeMaintenance": "nan"},
                "odometer": {"mileage": "-Infinity"},
            }
        },
    )

    assert v.range_fuel is None
    assert v.fuel_level is None
    assert v.days_to_service is None
    assert v.odometer is None

    # Read whole from the JSON, too large for a float
    apply_telemetry(v, {"vehicle": {"odometer": {"mileage": 10**400}}})
    assert v.odometer is None


def test_timestamp_without_zone_is_utc() -> None:
    v = Vehicle(vin=VIN)

    apply_telemetry(v, {"updatedAt": "2026-11-26T21:16:59"})

    assert v.timestamp == datetime(2026, 11, 26, 21, 16, 59, tzinfo=UTC)


def test_serialization() -> None:
    v = Vehicle(vin=VIN)
    apply_telemetry(v, load_fixture("telemetry_phev.json"))

    d = v.to_dict()
    assert "raw_telemetry" not in d
    assert d["timestamp"] == "2026-11-26T21:16:59.828000+00:00"
    assert d["location"]["latitude"] == 52.0907
    assert "raw_telemetry" in v.to_dict(raw=True)
    assert v.to_json()
