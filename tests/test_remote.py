from __future__ import annotations

import pytest

from stellantis_ssdp import remote
from stellantis_ssdp.remote import COMMANDS, RemoteAction, remote_result


def test_body_and_label() -> None:
    body = remote.preconditioning(True).body("VIN1", "CH1")

    assert body == {
        "label": "remote_preconditioning_CH1_VIN1",
        "action": {"preconditioning": {"airConditioning": {"immediate": True}}},
    }


@pytest.mark.parametrize(
    ("cmd", "action", "payload"),
    [
        (
            remote.lock_doors(),
            "locking",
            {"locking": {"state": "lock", "component": "Door"}},
        ),
        (
            remote.unlock_doors(),
            "locking",
            {"locking": {"state": "unlock", "component": "Door"}},
        ),
        (
            remote.unlock_trunk(),
            "locking",
            {"locking": {"state": "unlock", "component": "Trunk"}},
        ),
        (remote.horn(), "horn", {"horn": {"state": "Activated"}}),
        (remote.lights(False), "lights", {"lights": {"state": "Unactivated"}}),
        (remote.engine(True), "ignition", {"ignition": {"state": "Activated"}}),
        (remote.wakeup(), "wakeUp", {"wakeup": {"action": "Wakeup"}}),
        (
            remote.locate(),
            "vehicleFinder",
            {"vehicleFinder": {"action": "GetPresentLocation"}},
        ),
        (
            remote.charge_now(),
            "charging",
            {"charging": {"charge": {"deferred": {"start": {"immediate": True}}}}},
        ),
        (
            remote.deferred_charge("PT22H30M"),
            "deferred",
            {
                "charging": {
                    "charge": {"deferred": {"start": {"startTime": "PT22H30M"}}}
                }
            },
        ),
        (
            remote.charge_settings(80),
            "charging",
            {"charging": {"charge": {"settings": {"chargeLimit": "80"}}}},
        ),
        (
            remote.send_destination(52.1, 5.2),
            "navigation",
            {
                "navigation": {
                    "positions": [
                        {"geometry": {"coordinates": [5.2, 52.1], "type": "Point"}}
                    ]
                }
            },
        ),
    ],
)
def test_payloads(cmd: remote.RemoteCommand, action: str, payload: object) -> None:
    assert cmd.action == action
    assert cmd.payload == payload


def test_send_destination_name() -> None:
    cmd = remote.send_destination(52.1, 5.2, "Home")

    assert cmd.payload == {
        "navigation": {
            "positions": [
                {
                    "geometry": {"coordinates": [5.2, 52.1], "type": "Point"},
                    "properties": {"name": "Home"},
                }
            ]
        }
    }


def test_programs() -> None:
    programs = [{"slot": 1, "enabled": True, "start": "PT7H15M"}]

    cmd = remote.preconditioning_programs(programs)
    assert cmd.action == RemoteAction.SCHEDULING
    assert cmd.payload == {
        "preconditioning": {"airConditioning": {"programs": programs}}
    }

    cmd = remote.charging_programs(programs)
    assert cmd.payload == {"charging": {"charge": {"programs": programs}}}


def test_charge_settings_needs_a_value() -> None:
    with pytest.raises(ValueError):
        remote.charge_settings()

    assert remote.charge_settings(preference_rate="High").payload == {
        "charging": {"charge": {"settings": {"chargePreferenceRate": "High"}}}
    }


def test_commands() -> None:
    for name, factory in COMMANDS.items():
        cmd = factory()
        assert isinstance(cmd, remote.RemoteCommand), name


def test_remote_result() -> None:
    assert remote_result({"status": "Success"}) is True
    assert remote_result({"status": "Failed", "failureCause": "DoorsOpen"}) is False
    assert remote_result({"status": "Failed", "failureCause": "AlreadyDone"}) is True
    assert remote_result({"status": "Accepted"}) is None
    assert remote_result({"status": "SentToVehicle"}) is None
    assert remote_result({}) is None

    # A failure without a cause is a success for climate/charging commands
    failed = {"status": "Failed"}
    assert remote_result(failed, RemoteAction.PRECONDITIONING) is True
    assert remote_result(failed, RemoteAction.CHARGING) is True
    assert remote_result(failed, RemoteAction.LOCKING) is False
