"""High-level async client: keeps parsed vehicle data and runs remote commands"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from types import TracebackType
from typing import Self

import aiohttp

from ._http import JSON
from .api import API, REMOTES_PATH, State
from .brands import Brand
from .exceptions import APIError, CommandError, CommandTimeoutError
from .login import password_login
from .models import Vehicle, apply_list_item, apply_telemetry
from .remote import RemoteAction, RemoteCommand, remote_result

_LOGGER = logging.getLogger(__name__)

# How long to wait for the result of a remote command, and how often to poll
COMMAND_TIMEOUT = 120
COMMAND_POLL_INTERVAL = 5


class Client:
    """High-level async SSDP client.

    :meth:`refresh` loads the vehicles of the account and their telemetry
    into :attr:`vehicles`. Remote commands are sent with :meth:`command` or
    :meth:`command_verify`, which waits for the result. They need the soft
    token to be enrolled (:meth:`enroll_start`, :meth:`enroll_finish`) and
    the PIN. For endpoints without a wrapper use :attr:`api`.
    """

    def __init__(
        self,
        brand: Brand,
        state: State,
        *,
        pin: str | None = None,
        locale: str | None = None,
        session: aiohttp.ClientSession | None = None,
        timeout: float = 30,
        on_state_change: Callable[[State], None] | None = None,
        email: str | None = None,
        password: str | None = None,
        login_session: aiohttp.ClientSession | None = None,
    ):
        self.api = API(
            brand,
            state,
            pin=pin,
            locale=locale,
            session=session,
            timeout=timeout,
            on_state_change=on_state_change,
            email=email,
            password=password,
            login_session=login_session,
        )
        self.vehicles: dict[str, Vehicle] = {}
        self._channels: dict[str, str] = {}

    @classmethod
    async def from_credentials(
        cls,
        brand: Brand,
        email: str,
        password: str,
        *,
        pin: str | None = None,
        locale: str | None = None,
        session: aiohttp.ClientSession | None = None,
        timeout: float = 30,
        on_state_change: Callable[[State], None] | None = None,
        login_session: aiohttp.ClientSession | None = None,
    ) -> Self:
        """Logs in with the email and password and returns a client that logs
        in again by itself when needed. ``on_state_change`` is called with the
        new state right away. ``login_session`` is the session of the logins
        (see :func:`password_login`)."""

        token = await password_login(
            brand,
            email,
            password,
            session=login_session,
            timeout=aiohttp.ClientTimeout(total=timeout),
            locale=locale,
        )
        state = State(token=token)
        if on_state_change is not None:
            on_state_change(state)

        return cls(
            brand,
            state,
            pin=pin,
            locale=locale,
            session=session,
            timeout=timeout,
            on_state_change=on_state_change,
            email=email,
            password=password,
            login_session=login_session,
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def close(self) -> None:
        """Closes the HTTP session if it was created by the client"""

        await self.api.close()

    @property
    def state(self) -> State:
        """Tokens and soft-token state, to persist"""

        return self.api.state

    def set_pin(self, pin: str | None) -> None:
        """Sets the PIN used to authorize remote commands"""

        self.api.pin = pin

    # --- Vehicle data --------------------------------------------------------

    async def refresh(self) -> dict[str, Vehicle]:
        """Loads the vehicles of the account and their telemetry into
        :attr:`vehicles`, removing those which are no longer in the account.
        """

        items = [x for x in await self.api.list_vehicles() if x.get("vin")]
        await asyncio.gather(*(self._refresh_vehicle(x) for x in items))

        vins = {x["vin"] for x in items}
        for vin in list(self.vehicles):
            if vin not in vins:
                del self.vehicles[vin]

        return self.vehicles

    async def _refresh_vehicle(self, item: JSON) -> None:
        vin: str = item["vin"]
        vehicle = self.vehicles.get(vin) or Vehicle(vin=vin)
        apply_list_item(vehicle, item)

        try:
            apply_telemetry(vehicle, await self.api.get_telemetry(vin))
        except APIError as err:
            # Keep the vehicle with the data that is available
            _LOGGER.warning("%s: unable to get the telemetry: %s", vin, err)

        self.vehicles[vin] = vehicle

    # --- Remote commands -----------------------------------------------------

    async def _channel(self, vin: str, refresh: bool = False) -> str:
        if refresh or vin not in self._channels:
            self._channels[vin] = await self.api.get_remote_channel_id(vin)

        return self._channels[vin]

    async def command(self, vin: str, cmd: RemoteCommand) -> str:
        """Sends a remote command, returns its remote action ID"""

        channel = await self._channel(vin)
        try:
            r = await self.api.send_remote(vin, channel, cmd.body(vin, channel))
        except APIError as err:
            # Only the command refused, not a request on the way such as a
            # token renewal
            path = REMOTES_PATH.format(vin=vin, channel=channel)
            from_command = err.url == self.api.brand.ssdp_url + path
            if err.status not in (400, 404) or not from_command:
                raise
            # The channel may have been replaced
            new = await self._channel(vin, refresh=True)
            if new == channel:
                raise
            r = await self.api.send_remote(vin, new, cmd.body(vin, new))

        rid = r.get("remoteActionId")
        if not isinstance(rid, str) or not rid:
            raise CommandError(f"{cmd.action} was not accepted: {r}")

        return rid

    async def get_command_result(
        self, vin: str, remote_action_id: str, action: RemoteAction | None = None
    ) -> tuple[bool | None, JSON]:
        """Gets the status of a command: (True/False/None if still running,
        the raw response)"""

        r = await self.api.get_remote(vin, await self._channel(vin), remote_action_id)
        return remote_result(r, action), r

    async def wait_for_command(
        self,
        vin: str,
        remote_action_id: str,
        action: RemoteAction | None = None,
        timeout: float = COMMAND_TIMEOUT,
        interval: float = COMMAND_POLL_INTERVAL,
    ) -> None:
        """Waits for the result of a command. Raises :class:`CommandError` if
        it failed and :class:`CommandTimeoutError` if no result came in time.
        """

        deadline = time.monotonic() + timeout
        while True:
            result, r = await self.get_command_result(vin, remote_action_id, action)
            if result is True:
                return
            if result is False:
                cause = r.get("failureCause") or "no failure cause"
                raise CommandError(f"{action or 'command'} failed: {cause}")

            if time.monotonic() + interval > deadline:
                raise CommandTimeoutError(
                    f"{action or 'command'}: no result after {timeout}s "
                    f"(last status: {r.get('status')})"
                )

            await asyncio.sleep(interval)

    async def command_verify(
        self,
        vin: str,
        cmd: RemoteCommand,
        timeout: float = COMMAND_TIMEOUT,
        interval: float = COMMAND_POLL_INTERVAL,
    ) -> str:
        """Sends a remote command and waits for its result (see
        :meth:`wait_for_command`). Returns the remote action ID."""

        rid = await self.command(vin, cmd)
        await self.wait_for_command(vin, rid, cmd.action, timeout, interval)
        return rid

    # --- Enrollment ----------------------------------------------------------

    @property
    def enrolled(self) -> bool:
        """Whether remote commands are set up"""

        return self.state.enrolled

    async def enroll_start(self) -> None:
        """Sends an SMS with an activation code to the account's trusted phone
        number. Pass it to :meth:`enroll_finish` with the PIN."""

        await self.api.request_sms_code()

    async def enroll_finish(self, sms_code: str, pin: str) -> None:
        """Activates the soft token and gets a remote-command token"""

        await self.api.enroll(sms_code, pin)
