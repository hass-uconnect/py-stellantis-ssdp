"""Remote commands: request bodies and result handling.

The bodies follow the app's ``com.inetpsa.pims.features.st.remotes`` request
DTOs. A command is sent as::

    POST /accounts/vehicles/{vin}/channels/{channel}/remotes
    {"label": "remote_<action>_<channel>_<vin>", "action": {<payload>}}

The API accepts it with HTTP 202 and a ``remoteActionId``; the result is
then reported by ``GET .../remotes/{remoteActionId}`` (``status``
``Success`` or ``Failed`` with a ``failureCause``) and is visible in the
vehicle telemetry.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

JSON = dict[str, Any]


class RemoteAction(StrEnum):
    """Action names, used in the command label"""

    HORN = "horn"
    LOCKING = "locking"
    LIGHTS = "lights"
    IGNITION = "ignition"
    WAKEUP = "wakeUp"
    VEHICLE_FINDER = "vehicleFinder"
    NAVIGATION = "navigation"
    PRECONDITIONING = "preconditioning"
    CHARGING = "charging"
    SCHEDULING = "scheduling"
    DEFERRED_CHARGE = "deferred"


@dataclass(frozen=True)
class RemoteCommand:
    """A remote command ready to be sent"""

    action: RemoteAction
    payload: JSON

    def body(self, vin: str, channel_id: str) -> JSON:
        """The request body, with the label the app uses"""

        return {
            "label": f"remote_{self.action}_{channel_id}_{vin}",
            "action": self.payload,
        }


def _state(on: bool) -> str:
    return "Activated" if on else "Unactivated"


def lock_doors() -> RemoteCommand:
    return RemoteCommand(
        RemoteAction.LOCKING, {"locking": {"state": "lock", "component": "Door"}}
    )


def unlock_doors() -> RemoteCommand:
    return RemoteCommand(
        RemoteAction.LOCKING, {"locking": {"state": "unlock", "component": "Door"}}
    )


def lock_trunk() -> RemoteCommand:
    return RemoteCommand(
        RemoteAction.LOCKING, {"locking": {"state": "lock", "component": "Trunk"}}
    )


def unlock_trunk() -> RemoteCommand:
    return RemoteCommand(
        RemoteAction.LOCKING, {"locking": {"state": "unlock", "component": "Trunk"}}
    )


def horn(on: bool = True) -> RemoteCommand:
    return RemoteCommand(RemoteAction.HORN, {"horn": {"state": _state(on)}})


def lights(on: bool = True) -> RemoteCommand:
    return RemoteCommand(RemoteAction.LIGHTS, {"lights": {"state": _state(on)}})


def engine(on: bool) -> RemoteCommand:
    """Remote engine start/stop"""

    return RemoteCommand(RemoteAction.IGNITION, {"ignition": {"state": _state(on)}})


def wakeup() -> RemoteCommand:
    """Wakes the vehicle up so that it sends fresh telemetry (deep refresh)"""

    return RemoteCommand(RemoteAction.WAKEUP, {"wakeup": {"action": "Wakeup"}})


def locate() -> RemoteCommand:
    """Asks the vehicle for its current position"""

    return RemoteCommand(
        RemoteAction.VEHICLE_FINDER,
        {"vehicleFinder": {"action": "GetPresentLocation"}},
    )


def preconditioning(on: bool) -> RemoteCommand:
    """Starts or stops the climate preconditioning now"""

    return RemoteCommand(
        RemoteAction.PRECONDITIONING,
        {"preconditioning": {"airConditioning": {"immediate": on}}},
    )


def preconditioning_programs(programs: list[JSON]) -> RemoteCommand:
    """Sets the preconditioning schedule. A program is
    ``{"slot": 1, "enabled": True, "start": "PT7H15M",
    "occurrence": {"day": ["Mon", "Tue"]}}``, like in the telemetry."""

    return RemoteCommand(
        RemoteAction.SCHEDULING,
        {"preconditioning": {"airConditioning": {"programs": programs}}},
    )


def charge_now(start: bool = True) -> RemoteCommand:
    """Starts (or stops) charging now, overriding a deferred start"""

    return RemoteCommand(
        RemoteAction.CHARGING,
        {"charging": {"charge": {"deferred": {"start": {"immediate": start}}}}},
    )


def deferred_charge(start_time: str) -> RemoteCommand:
    """Sets the deferred charging start time (as in the telemetry)"""

    return RemoteCommand(
        RemoteAction.DEFERRED_CHARGE,
        {"charging": {"charge": {"deferred": {"start": {"startTime": start_time}}}}},
    )


def charge_settings(
    charge_limit: str | int | None = None, preference_rate: str | None = None
) -> RemoteCommand:
    """Sets the charge limit and/or the charging power preference, in the
    format of the telemetry's ``charging.settings``"""

    settings: JSON = {}
    if preference_rate is not None:
        settings["chargePreferenceRate"] = preference_rate
    if charge_limit is not None:
        settings["chargeLimit"] = str(charge_limit)
    if not settings:
        raise ValueError("nothing to set")

    return RemoteCommand(
        RemoteAction.CHARGING, {"charging": {"charge": {"settings": settings}}}
    )


def charging_programs(programs: list[JSON]) -> RemoteCommand:
    """Sets the charging schedule"""

    return RemoteCommand(
        RemoteAction.SCHEDULING, {"charging": {"charge": {"programs": programs}}}
    )


def send_destination(latitude: float, longitude: float) -> RemoteCommand:
    """Sends a destination to the navigation system"""

    return RemoteCommand(
        RemoteAction.NAVIGATION,
        {
            "navigation": {
                "positions": [
                    {
                        "geometry": {
                            "coordinates": [longitude, latitude],
                            "type": "Point",
                        }
                    }
                ]
            }
        },
    )


# Commands without parameters, by name
COMMANDS: dict[str, Callable[[], RemoteCommand]] = {
    "lock": lock_doors,
    "unlock": unlock_doors,
    "trunk_lock": lock_trunk,
    "trunk_unlock": unlock_trunk,
    "horn": horn,
    "lights": lights,
    "engine_on": lambda: engine(True),
    "engine_off": lambda: engine(False),
    "wakeup": wakeup,
    "locate": locate,
    "preconditioning_on": lambda: preconditioning(True),
    "preconditioning_off": lambda: preconditioning(False),
    "charge_start": lambda: charge_now(True),
    "charge_stop": lambda: charge_now(False),
}


# --- Results -------------------------------------------------------------------

STATUS_SUCCESS = "Success"
STATUS_FAILED = "Failed"

# Failure causes that the app treats as success: the vehicle is already in the
# requested state
FAILURE_ALREADY_DONE = "AlreadyDone"
# For climate and charging commands the app treats a failure without a cause
# as success
SILENT_SUCCESS_ACTIONS = (
    RemoteAction.PRECONDITIONING,
    RemoteAction.SCHEDULING,
    RemoteAction.CHARGING,
    RemoteAction.DEFERRED_CHARGE,
)
SILENT_FAILURE_CAUSES = (
    None,
    "",
    "NoFailureCauseReturned",
    "UnknownFailureCauseReturned",
)


def remote_result(r: JSON, action: RemoteAction | None = None) -> bool | None:
    """Interprets a remote status response: True on success, False on
    failure, None while the command is still running"""

    status = r.get("status")
    if not isinstance(status, str):
        return None

    if status.lower() == STATUS_SUCCESS.lower():
        return True

    if status.lower() == STATUS_FAILED.lower():
        cause = r.get("failureCause")
        if cause == FAILURE_ALREADY_DONE:
            return True
        return action in SILENT_SUCCESS_ACTIONS and cause in SILENT_FAILURE_CAUSES

    return None
