from __future__ import annotations

from typing import Any

import pytest

from stellantis_ssdp import Client, State, remote
from stellantis_ssdp.exceptions import (
    APIError,
    CommandError,
    CommandTimeoutError,
    SSDPConnectionError,
)

from .conftest import (
    BRAND,
    CHANNEL,
    TOKEN_URL,
    VIN,
    load_fixture,
    make_token,
    ssdp_url,
)
from .mock_http import MockSession

TELEMETRY = ssdp_url(f"/accounts/vehicles/{VIN}/telemetries/latest")
CHANNELS = ssdp_url("/accounts/channels")
REMOTES = ssdp_url(f"/accounts/vehicles/{VIN}/channels/{CHANNEL}/remotes")


@pytest.fixture(autouse=True)
def remote_token(state: State) -> None:
    state.remote_token = make_token("RCZ", id_token=None, refresh="R")


async def test_refresh(client: Client, http: MockSession) -> None:
    http.get(ssdp_url("/accounts/vehicles"), payload=load_fixture("vehicles.json"))
    http.get(TELEMETRY, payload=load_fixture("telemetry_phev.json"))

    vehicles = await client.refresh()

    v = vehicles[VIN]
    assert v.brand == "JE"
    assert v.state_of_charge == 49.0


async def test_refresh_keeps_vehicle_on_api_error(
    client: Client, http: MockSession
) -> None:
    http.get(ssdp_url("/accounts/vehicles"), payload=load_fixture("vehicles.json"))
    http.get(TELEMETRY, status=500)

    vehicles = await client.refresh()

    assert vehicles[VIN].family == "COMPASS"
    assert vehicles[VIN].odometer is None


async def test_refresh_raises_connection_errors(
    client: Client, http: MockSession
) -> None:
    http.get(ssdp_url("/accounts/vehicles"), payload=load_fixture("vehicles.json"))
    http.get(TELEMETRY, exception=TimeoutError())

    with pytest.raises(SSDPConnectionError):
        await client.refresh()


async def test_refresh_removes_vehicles(client: Client, http: MockSession) -> None:
    http.get(ssdp_url("/accounts/vehicles"), payload=load_fixture("vehicles.json"))
    http.get(TELEMETRY, payload={})
    http.get(ssdp_url("/accounts/vehicles"), payload={"_embedded": {"vehicles": []}})

    await client.refresh()
    assert await client.refresh() == {}


async def test_command_verify(client: Client, http: MockSession) -> None:
    http.get(CHANNELS, payload=load_fixture("channels.json"))
    http.post(REMOTES, status=202, payload={"remoteActionId": "RA1", "type": "Remote"})
    http.get(f"{REMOTES}/RA1", payload={"remoteActionId": "RA1", "status": "Pending"})
    http.get(f"{REMOTES}/RA1", payload={"remoteActionId": "RA1", "status": "Success"})

    rid = await client.command_verify(VIN, remote.horn(), interval=0)

    assert rid == "RA1"
    assert http.calls[1].json == {
        "label": f"remote_horn_{CHANNEL}_{VIN}",
        "action": {"horn": {"state": "Activated"}},
    }
    assert http.calls[2].headers["Accept"] == "application/hal+json"


async def test_command_failure(client: Client, http: MockSession) -> None:
    http.get(CHANNELS, payload=load_fixture("channels.json"))
    http.post(REMOTES, status=202, payload={"remoteActionId": "RA1"})
    http.get(
        f"{REMOTES}/RA1",
        payload={"status": "Failed", "failureCause": "DoorsOpen"},
    )

    with pytest.raises(CommandError, match="DoorsOpen"):
        await client.command_verify(VIN, remote.lock_doors(), interval=0)


async def test_command_timeout(client: Client, http: MockSession) -> None:
    http.get(CHANNELS, payload=load_fixture("channels.json"))
    http.post(REMOTES, status=202, payload={"remoteActionId": "RA1"})
    http.get(f"{REMOTES}/RA1", payload={"status": "SentToVehicle"}, repeat=True)

    with pytest.raises(CommandTimeoutError, match="SentToVehicle"):
        await client.command_verify(VIN, remote.horn(), timeout=0.05, interval=0.01)


async def test_command_not_accepted(client: Client, http: MockSession) -> None:
    http.get(CHANNELS, payload=load_fixture("channels.json"))
    http.post(REMOTES, status=202, payload={})

    with pytest.raises(CommandError, match="not accepted"):
        await client.command(VIN, remote.horn())


async def test_command_refreshes_channel(client: Client, http: MockSession) -> None:
    channels = load_fixture("channels.json")
    stale = {
        "_embedded": {
            "channels": [
                {
                    "id": "stale",
                    "status": "Running",
                    "subscribe": {
                        "label": f"pims_channel_SSDP_{VIN}",
                        "type": ["Remote"],
                    },
                }
            ]
        }
    }
    http.get(CHANNELS, payload=stale)
    http.post(ssdp_url(f"/accounts/vehicles/{VIN}/channels/stale/remotes"), status=404)
    http.get(CHANNELS, payload=channels)
    http.post(REMOTES, status=202, payload={"remoteActionId": "RA1"})

    assert await client.command(VIN, remote.horn()) == "RA1"
    assert http.calls[-1].json["label"] == f"remote_horn_{CHANNEL}_{VIN}"


async def test_command_token_error_is_no_stale_channel(
    client: Client, http: MockSession, state: State
) -> None:
    # A 404 on the way to the command, of the account token renewal
    client._channels[VIN] = CHANNEL
    state.token = make_token(expires_in=0)
    state.remote_token = make_token("RCZ", expires_in=0, id_token=None, refresh="R")
    http.post(TOKEN_URL, status=404, body="not found", repeat=True)

    with pytest.raises(APIError) as err:
        await client.command(VIN, remote.horn())

    assert err.value.status == 404
    assert len(http.calls_to("POST", TOKEN_URL)) == 1
    assert http.calls_to("GET", CHANNELS) == []


async def test_command_other_errors_raise(client: Client, http: MockSession) -> None:
    http.get(CHANNELS, payload=load_fixture("channels.json"))
    http.post(REMOTES, status=500)

    with pytest.raises(APIError):
        await client.command(VIN, remote.horn())


async def test_from_credentials(
    http: MockSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def password_login(brand: Any, email: str, password: str, **kw: Any) -> Any:
        assert (email, password) == ("me@example.com", "secret")
        return make_token("LOGGED-IN")

    monkeypatch.setattr("stellantis_ssdp.client.password_login", password_login)
    saved: list[State] = []

    async with await Client.from_credentials(
        BRAND,
        "me@example.com",
        "secret",
        session=http,  # type: ignore[arg-type]
        on_state_change=saved.append,
    ) as client:
        assert client.state.token.access_token == "LOGGED-IN"
        assert client.api.email == "me@example.com"
        assert client.api.password == "secret"

    assert saved == [client.state]


async def test_from_credentials_login_session(
    http: MockSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    sessions: list[Any] = []

    async def password_login(brand: Any, email: str, password: str, **kw: Any) -> Any:
        sessions.append(kw.get("session"))
        return make_token("LOGGED-IN")

    monkeypatch.setattr("stellantis_ssdp.client.password_login", password_login)
    login_session = object()

    async with await Client.from_credentials(
        BRAND,
        "me@example.com",
        "secret",
        session=http,  # type: ignore[arg-type]
        login_session=login_session,  # type: ignore[arg-type]
    ) as client:
        assert client.api._login_session is login_session

    assert sessions == [login_session]
