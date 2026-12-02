"""Low-level async client for the SSDP vehicle API.

Every method maps to a single endpoint and returns the decoded JSON response.
Paths and headers follow the official Jeep 2.0 Android app (02.11.26100600),
see docs/API.md. See :class:`stellantis_ssdp.Client` for a higher-level
interface.

Two tokens are used:

- the account (CVS) token from the login, for reading data. It is renewed
  automatically with its refresh token.
- the remote-command (RCZ) token, for remote commands. It is obtained with a
  one-time password from the inWebo soft token (which needs the PIN) and then
  renewed with its refresh token.

All the tokens and the soft-token state are kept in :class:`State`. It
changes as tokens are renewed, so persist it from the ``on_state_change``
callback, otherwise the user has to log in (or enroll) again.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, replace
from types import TracebackType
from typing import Any, Literal, Self

import aiohttp

from . import auth
from ._http import JSON, USER_AGENT, decode_json_response, send
from .auth import Token
from .brands import Brand
from .exceptions import (
    APIError,
    AuthenticationError,
    RemoteAuthenticationError,
)
from .inwebo import SoftToken, SoftTokenState
from .login import password_login

_LOGGER = logging.getLogger(__name__)

TokenType = Literal["cvs", "rcz"]

REMOTE_TOKEN_PATH = "/connectedcar/v4/virtualkey/remoteaccess/token"
SMS_CODE_PATH = "/applications/cvs/v4/mobile/smsCode"
TRUSTED_PHONE_CHECK_PATH = "/applications/cvs/v4/mobile/trustedPhoneNumber/check"

# Label of the remote channel of a vehicle
REMOTE_CHANNEL_LABEL = "pims_channel_SSDP_{vin}"
# Remote commands sent on a channel
REMOTES_PATH = "/accounts/vehicles/{vin}/channels/{channel}/remotes"


@dataclass
class State:
    """Everything that has to be persisted between sessions"""

    token: Token
    remote_token: Token | None = None
    soft_token: SoftTokenState | None = None

    @property
    def enrolled(self) -> bool:
        """Whether remote commands are set up (soft token activated)"""

        return self.soft_token is not None and self.soft_token.activated

    def to_dict(self) -> dict[str, Any]:
        return {
            "token": self.token.to_dict(),
            "remote_token": self.remote_token.to_dict() if self.remote_token else None,
            "soft_token": self.soft_token.to_dict() if self.soft_token else None,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> State:
        try:
            return cls(
                token=Token.from_dict(d["token"]),
                remote_token=Token.from_dict(d["remote_token"])
                if d.get("remote_token")
                else None,
                soft_token=SoftTokenState.from_dict(d["soft_token"])
                if d.get("soft_token")
                else None,
            )
        except (KeyError, TypeError) as err:
            raise ValueError(f"invalid state data: {err!r}") from err

    def __repr__(self) -> str:
        return (
            f"State(token={self.token!r}, remote_token={self.remote_token!r}, "
            f"enrolled={self.enrolled})"
        )


def _embedded(r: Any, key: str) -> list[JSON]:
    items = r.get("_embedded", {}).get(key) if isinstance(r, dict) else None
    return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []


class API:
    """Low-level async SSDP API client.

    If no ``session`` is given, one is created on first use and closed by
    :meth:`close` (or when used as an async context manager). A session passed
    in is never closed by the client.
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
        self.brand = brand
        self.state = state
        self.pin = pin
        self.locale = locale or brand.locale
        # Account credentials, to log in again when the refresh token stops
        # working
        self.email = email
        self.password = password
        # Session of that login, without a cookie jar (see password_login).
        # A temporary one is used if not given.
        self._login_session = login_session

        self._session = session
        self._owns_session = session is None
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._on_state_change = on_state_change

        self._token_lock = asyncio.Lock()
        self._remote_lock = asyncio.Lock()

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

        if self._owns_session and self._session is not None:
            await self._session.close()
            self._session = None

    def _http(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession()
            self._owns_session = True

        return self._session

    def _changed(self) -> None:
        if self._on_state_change is not None:
            self._on_state_change(self.state)

    @property
    def user_id(self) -> str:
        """Account ID, from the ID token"""

        uid = self.state.token.user_id
        if uid is None:
            raise AuthenticationError("no ID token, log in again")

        return uid

    # --- Account token -------------------------------------------------------

    async def refresh_token(self) -> None:
        """Renews the account token now"""

        async with self._token_lock:
            await self._refresh_token()

    async def _refresh_token(self) -> None:
        try:
            token = await auth.refresh(
                self._http(), self.brand, self.state.token, self._timeout
            )
        except AuthenticationError as err:
            if not self.email or not self.password:
                raise

            _LOGGER.info("Logging in again: %s", err)
            token = await password_login(
                self.brand,
                self.email,
                self.password,
                session=self._login_session,
                timeout=self._timeout,
                locale=self.locale,
            )

        self.state.token = token
        self._changed()

    async def _ensure_token(self, expired: Token | None = None) -> Token:
        """Returns a valid account token, renewing it if it expires soon or
        if it is ``expired`` (rejected by the API)"""

        token = self.state.token
        if not token.expires_soon() and token is not expired:
            return token

        async with self._token_lock:
            token = self.state.token
            if token.expires_soon() or token is expired:
                _LOGGER.debug("Renewing the account token")
                await self._refresh_token()

        return self.state.token

    # --- Requests ------------------------------------------------------------

    def _ssdp_headers(self, token: Token, token_type: TokenType) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {token.access_token}",
            "user-id": self.user_id,
            "token-type": "RCZToken" if token_type == "rcz" else "CVSToken",
            "token-subtype": "SSDP",
            "x-introspect-realm": self.brand.realm,
            "X-IBM-Client-Id": self.brand.ssdp_client_id,
            "X-IBM-Client-Secret": self.brand.ssdp_client_secret,
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }

    async def request(
        self,
        method: str,
        path: str,
        *,
        token_type: TokenType = "cvs",
        params: dict[str, Any] | None = None,
        body: Any = None,
        headers: dict[str, str] | None = None,
        _retry: bool = True,
    ) -> Any:
        """Sends a request to the SSDP gateway, returns the decoded JSON.

        ``path`` is relative to the gateway base URL (e.g.
        ``/accounts/vehicles``); a full URL on the gateway is accepted too.
        This is public to allow calling endpoints that do not have a method.
        """

        url = path if path.startswith("https://") else f"{self.brand.ssdp_url}{path}"
        if not url.startswith(self.brand.ssdp_url + "/"):
            raise ValueError(f"not an SSDP gateway URL: {url}")

        if token_type == "rcz":
            token = await self._ensure_remote_token()
        else:
            token = await self._ensure_token()

        h = self._ssdp_headers(token, token_type)
        if body is not None:
            h["Content-Type"] = "application/json"
        h |= headers or {}

        status, text = await send(
            self._http(),
            method,
            url,
            self._timeout,
            params={k: str(v) for k, v in params.items()} if params else None,
            json=body,
            headers=h,
        )
        _LOGGER.debug("%s %s: HTTP %s: %s", method, url, status, text)

        if status == 401 and _retry:
            if token_type == "rcz":
                await self._invalidate_remote_token(token)
            else:
                await self._ensure_token(expired=token)

            return await self.request(
                method,
                path,
                token_type=token_type,
                params=params,
                body=body,
                headers=headers,
                _retry=False,
            )

        return decode_json_response(method, url, status, text)

    async def _request_json(self, method: str, path: str, **kwargs: Any) -> JSON:
        r = await self.request(method, path, **kwargs)

        if r is None:
            return {}

        if not isinstance(r, dict):
            raise APIError(f"{method} {path}: expected a JSON object", body=r)

        return r

    async def psa_request(
        self,
        method: str,
        path: str,
        *,
        body: Any = None,
        headers: dict[str, str] | None = None,
        _retry: bool = True,
    ) -> Any:
        """Sends a request to the ex-PSA API (enrollment, remote token)"""

        token = await self._ensure_token()
        url = f"{self.brand.psa_api_url}{path}"

        h = {
            "Authorization": f"Bearer {token.access_token}",
            "client_secret": self.brand.cvs_client_secret,
            "x-introspect-realm": self.brand.realm,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        } | (headers or {})

        status, text = await send(
            self._http(),
            method,
            url,
            self._timeout,
            params={"client_id": self.brand.cvs_client_id, "locale": self.locale},
            json=body if body is not None else None,
            data=b"" if body is None and method == "POST" else None,
            headers=h,
        )
        _LOGGER.debug("%s %s: HTTP %s", method, url, status)

        if status == 401 and _retry:
            await self._ensure_token(expired=token)
            return await self.psa_request(
                method, path, body=body, headers=headers, _retry=False
            )

        return decode_json_response(method, url, status, text)

    # --- Vehicle data --------------------------------------------------------

    async def list_vehicles(self) -> list[JSON]:
        """Lists the vehicles of the account"""

        return _embedded(await self.request("GET", "/accounts/vehicles"), "vehicles")

    async def get_telemetry(self, vin: str) -> JSON:
        """Latest status of a vehicle (energy, doors, location, climate...)"""

        return await self._request_json(
            "GET", f"/accounts/vehicles/{vin}/telemetries/latest"
        )

    async def get_trips_page(self, vin: str, url: str | None = None) -> JSON:
        """A page of the trip history. ``url`` is the ``_links.next.href`` of
        the previous page."""

        return await self._request_json("GET", url or f"/accounts/vehicles/{vin}/trips")

    async def iter_trips(
        self, vin: str, max_pages: int | None = None
    ) -> AsyncIterator[JSON]:
        """Iterates over the trip history, newest first"""

        url: str | None = None
        pages = 0
        while max_pages is None or pages < max_pages:
            r = await self.get_trips_page(vin, url)
            pages += 1

            for trip in _embedded(r, "trips"):
                yield trip

            nxt = r.get("_links", {}).get("next", {})
            href = nxt.get("href") if isinstance(nxt, dict) else None
            if not isinstance(href, str) or not href:
                return

            url = self._gateway_link(href)

    def _gateway_link(self, href: str) -> str:
        """Validates a HAL link returned by the gateway. Some links have the
        slashes of the base path URL-encoded, which is undone here."""

        base = self.brand.ssdp_url + "/"
        if not href.startswith(base):
            path, sep, query = href.partition("?")
            fixed = path.replace("%2F", "/").replace("%2f", "/") + sep + query
            if not fixed.startswith(base):
                raise APIError(f"unexpected link outside the gateway: {href}")
            href = fixed

        return href

    async def get_charging_sessions(self, vin: str) -> JSON:
        """Charging session history of an electrified vehicle"""

        return await self._request_json(
            "GET", f"/accounts/vehicles/{vin}/charging/sessions"
        )

    async def list_channels(self) -> list[JSON]:
        """Lists the notification/remote channels of the account"""

        return _embedded(await self.request("GET", "/accounts/channels"), "channels")

    async def get_remote_channel_id(self, vin: str) -> str:
        """ID of the running remote channel of a vehicle"""

        label = REMOTE_CHANNEL_LABEL.format(vin=vin)
        channels = [
            c
            for c in await self.list_channels()
            if isinstance(c.get("subscribe"), dict)
            and c["subscribe"].get("label") == label
            and "Remote" in (c["subscribe"].get("type") or [])
            and isinstance(c.get("id"), str)
        ]

        running = [c for c in channels if c.get("status") == "Running"]
        found = running or channels
        if not found:
            raise APIError(f"{vin}: no remote channel ({label}) in the account")

        return str(found[0]["id"])

    # --- Remote commands -----------------------------------------------------

    async def send_remote(self, vin: str, channel_id: str, body: JSON) -> JSON:
        """Sends a remote command, returns the response with the
        ``remoteActionId`` (the command runs asynchronously)"""

        return await self._request_json(
            "POST",
            REMOTES_PATH.format(vin=vin, channel=channel_id),
            token_type="rcz",
            body=body,
        )

    async def get_remote(
        self, vin: str, channel_id: str, remote_action_id: str
    ) -> JSON:
        """Status of a remote command: ``status`` (``Success``, ``Failed``,
        others while in progress) and ``failureCause``"""

        return await self._request_json(
            "GET",
            f"{REMOTES_PATH.format(vin=vin, channel=channel_id)}/{remote_action_id}",
            token_type="rcz",
            headers={"Accept": "application/hal+json"},
        )

    # --- Remote-command authorization ----------------------------------------

    async def request_sms_code(self) -> None:
        """Sends the SMS with the activation code of a new soft token to the
        account's trusted phone number"""

        await self.psa_request("POST", SMS_CODE_PATH)

    async def check_trusted_phone(self, phone: str, sms_code: str) -> str:
        """Verifies the trusted phone number with an SMS code, returns the
        soft-token activation code (alternative enrollment path)"""

        r = await self.psa_request(
            "POST",
            TRUSTED_PHONE_CHECK_PATH,
            body={"mobile_phone": phone, "sms_code": sms_code},
            headers={"otp": sms_code},
        )

        code = r.get("activation_code") if isinstance(r, dict) else None
        if not isinstance(code, str) or not code:
            raise RemoteAuthenticationError("no activation code in the response")

        return code

    def _soft_token(self, state: SoftTokenState | None = None) -> SoftToken:
        return SoftToken(
            self._http(),
            state,
            url=self.brand.inwebo_url,
            mac_id=self.brand.inwebo_mac_id,
            timeout=self._timeout,
        )

    async def enroll(self, activation_code: str, pin: str) -> None:
        """Activates a new soft token with the SMS code and the PIN, then gets
        a remote-command token. Replaces any previous soft token."""

        async with self._remote_lock:
            device_id = (
                self.state.soft_token.device_id if self.state.soft_token else None
            )
            st = self._soft_token(
                SoftTokenState(device_id=device_id) if device_id else None
            )
            await st.activate(activation_code, pin)

            self.state.soft_token = st.state
            self.state.remote_token = None
            self.pin = pin
            self._changed()

            await self._remote_token_with_otp(pin)

    async def _remote_token_request(self, body: JSON) -> Token:
        url = f"{self.brand.psa_api_url}{REMOTE_TOKEN_PATH}"
        try:
            r = await self.psa_request("POST", REMOTE_TOKEN_PATH, body=body)
        except APIError as err:
            # Only what the remote token endpoint answers to the grant. Its
            # rate limit, or a failed renewal of the account token, say
            # nothing about the soft token. Its other 4xx stay refusals,
            # unlike at the account token endpoint: what it answers to a
            # dead refresh token or a wrong one-time password is not known
            if (
                err.url == url
                and err.status is not None
                and 400 <= err.status < 500
                and err.status != 429
            ):
                raise RemoteAuthenticationError(
                    f"remote token request rejected: HTTP {err.status}: {err.body}"
                ) from err
            raise

        # The grant was accepted, an answer without a token is no refusal
        try:
            return Token.from_response(r, self.state.remote_token)
        except AuthenticationError as err:
            raise APIError(f"remote token: {err}", url=url) from err

    async def _remote_token_with_otp(self, pin: str) -> Token:
        st = self._soft_token(self.state.soft_token)
        try:
            otp = await st.generate_otp(pin)
        finally:
            # The server-side counter moved even if this failed
            self.state.soft_token = st.state
            self._changed()

        token = await self._remote_token_request(
            {"grant_type": "password", "password": otp}
        )
        self.state.remote_token = token
        self._changed()
        return token

    async def refresh_remote_token(self) -> bool:
        """Renews the remote-command token with its refresh token. Returns
        False if there is no refresh token or it was rejected."""

        async with self._remote_lock:
            return await self._refresh_remote_token()

    async def _refresh_remote_token(self) -> bool:
        current = self.state.remote_token
        if current is None or not current.refresh_token:
            return False

        try:
            token = await self._remote_token_request(
                {"grant_type": "refresh_token", "refresh_token": current.refresh_token}
            )
        except RemoteAuthenticationError as err:
            _LOGGER.info("Remote token refresh rejected: %s", err)
            self.state.remote_token = None
            self._changed()
            return False

        self.state.remote_token = token
        self._changed()
        return True

    async def _invalidate_remote_token(self, token: Token) -> None:
        async with self._remote_lock:
            if self.state.remote_token is token:
                # Keep the refresh token, force a renewal
                self.state.remote_token = replace(token, access_token="")

    async def _ensure_remote_token(self) -> Token:
        token = self.state.remote_token
        if token is not None and token.access_token and not token.expires_soon():
            return token

        async with self._remote_lock:
            token = self.state.remote_token
            if token is not None and token.access_token and not token.expires_soon():
                return token

            if await self._refresh_remote_token():
                assert self.state.remote_token is not None
                return self.state.remote_token

            if not self.state.enrolled:
                raise RemoteAuthenticationError(
                    "remote commands are not set up: enroll the soft token first"
                )

            if not self.pin:
                raise RemoteAuthenticationError(
                    "the PIN is required to authorize remote commands"
                )

            _LOGGER.debug("Getting a remote-command token with a one-time password")
            return await self._remote_token_with_otp(self.pin)
