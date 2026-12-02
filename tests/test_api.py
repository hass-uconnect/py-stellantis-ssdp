from __future__ import annotations

from typing import Any

import pytest

from stellantis_ssdp import API, State
from stellantis_ssdp.exceptions import (
    APIError,
    AuthenticationError,
    RemoteAuthenticationError,
)
from stellantis_ssdp.inwebo import SoftToken

from .conftest import (
    BRAND,
    CHANNEL,
    ID_TOKEN,
    PIN,
    REMOTE_TOKEN_URL,
    TOKEN_URL,
    USER_ID,
    VIN,
    enrolled_soft_token,
    load_fixture,
    make_token,
    psa_url,
    ssdp_url,
)
from .mock_http import MockSession


async def test_list_vehicles(api: API, http: MockSession) -> None:
    http.get(ssdp_url("/accounts/vehicles"), payload=load_fixture("vehicles.json"))

    vehicles = await api.list_vehicles()

    assert [v["vin"] for v in vehicles] == [VIN]
    h = http.calls[0].headers
    assert h["Authorization"] == "Bearer CVS-ACCESS"
    assert h["user-id"] == USER_ID
    assert h["token-type"] == "CVSToken"
    assert h["token-subtype"] == "SSDP"
    assert h["x-introspect-realm"] == "clientsB2CStellantis"
    assert h["X-IBM-Client-Id"] == BRAND.ssdp_client_id
    assert h["X-IBM-Client-Secret"] == BRAND.ssdp_client_secret
    assert "Content-Type" not in h


async def test_get_telemetry(api: API, http: MockSession) -> None:
    http.get(
        ssdp_url(f"/accounts/vehicles/{VIN}/telemetries/latest"),
        payload=load_fixture("telemetry_phev.json"),
    )

    t = await api.get_telemetry(VIN)
    assert t["vehicle"]["odometer"]["mileage"] == 997.2


async def test_token_renewed_before_expiry(
    http: MockSession, state: State, saved: list[dict[str, Any]]
) -> None:
    state.token = make_token(expires_in=30)
    http.post(TOKEN_URL, payload={"access_token": "NEW", "expires_in": 3599})
    http.get(ssdp_url("/accounts/vehicles"), payload={"_embedded": {"vehicles": []}})

    async with API(
        BRAND,
        state,
        session=http,  # type: ignore[arg-type]
        on_state_change=lambda s: saved.append(s.to_dict()),
    ) as api:
        assert await api.list_vehicles() == []

    assert http.calls[1].headers["Authorization"] == "Bearer NEW"
    assert state.token.access_token == "NEW"
    # The ID token is kept
    assert state.token.id_token == ID_TOKEN
    assert saved[-1]["token"]["access_token"] == "NEW"


async def test_401_renews_token_and_retries(api: API, http: MockSession) -> None:
    http.get(ssdp_url("/accounts/vehicles"), status=401, payload={"error": "expired"})
    http.post(TOKEN_URL, payload={"access_token": "NEW", "expires_in": 3599})
    http.get(ssdp_url("/accounts/vehicles"), payload={"_embedded": {"vehicles": []}})

    assert await api.list_vehicles() == []
    assert http.calls[-1].headers["Authorization"] == "Bearer NEW"


async def test_401_twice_raises(api: API, http: MockSession) -> None:
    http.get(ssdp_url("/accounts/vehicles"), status=401, repeat=True)
    http.post(TOKEN_URL, payload={"access_token": "NEW", "expires_in": 3599})

    with pytest.raises(APIError) as err:
        await api.list_vehicles()

    assert err.value.status == 401


async def test_api_error(api: API, http: MockSession) -> None:
    http.get(
        ssdp_url(f"/accounts/vehicles/{VIN}/telemetries/latest"),
        status=404,
        payload={"message": "not found"},
    )

    with pytest.raises(APIError) as err:
        await api.get_telemetry(VIN)

    assert err.value.status == 404
    assert err.value.body == {"message": "not found"}


async def test_iter_trips(api: API, http: MockSession) -> None:
    trips = ssdp_url(f"/accounts/vehicles/{VIN}/trips")
    page2 = f"{trips}?page=2"
    http.get(
        trips,
        payload={
            "_embedded": {"trips": [{"id": "1"}, {"id": "2"}]},
            "_links": {"next": {"href": page2}},
        },
    )
    http.get(trips, payload={"_embedded": {"trips": [{"id": "3"}]}, "_links": {}})

    result = [t["id"] async for t in api.iter_trips(VIN)]

    assert result == ["1", "2", "3"]
    assert http.calls[1].query == {"page": "2"}


async def test_iter_trips_max_pages(api: API, http: MockSession) -> None:
    trips = ssdp_url(f"/accounts/vehicles/{VIN}/trips")
    http.get(
        trips,
        payload={
            "_embedded": {"trips": [{"id": "1"}]},
            "_links": {"next": {"href": f"{trips}?page=2"}},
        },
    )

    assert [t["id"] async for t in api.iter_trips(VIN, max_pages=1)] == ["1"]


async def test_foreign_url_rejected(api: API, http: MockSession) -> None:
    with pytest.raises(ValueError):
        await api.get_trips_page(VIN, "https://evil.example/trips")

    assert http.calls == []


async def test_iter_trips_foreign_next_link(api: API, http: MockSession) -> None:
    http.get(
        ssdp_url(f"/accounts/vehicles/{VIN}/trips"),
        payload={
            "_embedded": {"trips": [{"id": "1"}]},
            "_links": {"next": {"href": "https://evil.example/trips?page=2"}},
        },
    )

    with pytest.raises(APIError, match="outside the gateway"):
        _ = [t async for t in api.iter_trips(VIN)]

    assert len(http.calls) == 1


async def test_iter_trips_encoded_next_link(api: API, http: MockSession) -> None:
    trips = ssdp_url(f"/accounts/vehicles/{VIN}/trips")
    # Like the self link in the telemetry
    encoded = (
        "https://apic-token-eu.ssdp.stellantis.com%2Fiov-prod%2Fextra%2F"
        "apim-customer%2Fapim-b2c/v1"
        f"/accounts/vehicles/{VIN}/trips?page=2"
    )
    http.get(
        trips,
        payload={
            "_embedded": {"trips": [{"id": "1"}]},
            "_links": {"next": {"href": encoded}},
        },
    )
    http.get(trips, payload={"_embedded": {"trips": [{"id": "2"}]}})

    assert [t["id"] async for t in api.iter_trips(VIN)] == ["1", "2"]
    assert http.calls[1].query == {"page": "2"}


async def test_remote_channel_id(api: API, http: MockSession) -> None:
    http.get(
        ssdp_url("/accounts/channels"),
        payload=load_fixture("channels.json"),
        repeat=True,
    )

    assert await api.get_remote_channel_id(VIN) == CHANNEL

    with pytest.raises(APIError, match="no remote channel"):
        await api.get_remote_channel_id("OTHERVIN")


async def test_psa_request(api: API, http: MockSession) -> None:
    http.post(psa_url("/applications/cvs/v4/mobile/smsCode"))

    await api.request_sms_code()

    call = http.calls[0]
    assert call.query == {"client_id": BRAND.cvs_client_id, "locale": "en-GB"}
    assert call.headers["Authorization"] == "Bearer CVS-ACCESS"
    assert call.headers["x-introspect-realm"] == "clientsB2CStellantis"


async def test_check_trusted_phone(api: API, http: MockSession) -> None:
    http.post(
        psa_url("/applications/cvs/v4/mobile/trustedPhoneNumber/check"),
        payload={"activation_code": "ACT"},
    )

    assert await api.check_trusted_phone("+3100", "111") == "ACT"
    call = http.calls[0]
    assert call.json == {"mobile_phone": "+3100", "sms_code": "111"}
    assert call.headers["otp"] == "111"


# --- Remote token -------------------------------------------------------------

REMOTE_URL = ssdp_url(f"/accounts/vehicles/{VIN}/channels/{CHANNEL}/remotes")
BODY = {"label": "x", "action": {"horn": {"state": "Activated"}}}


async def test_send_remote_with_valid_token(
    api: API, http: MockSession, state: State
) -> None:
    state.remote_token = make_token("RCZ", id_token=None, refresh="RCZ-REFRESH")
    http.post(REMOTE_URL, status=202, payload={"remoteActionId": "RA1"})

    r = await api.send_remote(VIN, CHANNEL, BODY)

    assert r == {"remoteActionId": "RA1"}
    call = http.calls[0]
    assert call.json == BODY
    assert call.headers["Authorization"] == "Bearer RCZ"
    assert call.headers["token-type"] == "RCZToken"
    assert call.headers["user-id"] == USER_ID
    assert call.headers["Content-Type"] == "application/json"


async def test_remote_token_refreshed(
    api: API, http: MockSession, state: State, saved: list[dict[str, Any]]
) -> None:
    state.remote_token = make_token(
        "OLD", expires_in=10, id_token=None, refresh="RCZ-REFRESH"
    )
    http.post(
        REMOTE_TOKEN_URL,
        payload={"access_token": "RCZ2", "refresh_token": "R2", "expires_in": 899},
    )
    http.post(REMOTE_URL, status=202, payload={"remoteActionId": "RA1"})

    await api.send_remote(VIN, CHANNEL, BODY)

    assert http.calls[0].json == {
        "grant_type": "refresh_token",
        "refresh_token": "RCZ-REFRESH",
    }
    assert http.calls[0].query["client_id"] == BRAND.cvs_client_id
    assert http.calls[1].headers["Authorization"] == "Bearer RCZ2"
    assert state.remote_token is not None
    assert state.remote_token.refresh_token == "R2"
    assert saved[-1]["remote_token"]["access_token"] == "RCZ2"


async def test_remote_token_from_otp(
    api: API,
    http: MockSession,
    state: State,
    saved: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state.soft_token = enrolled_soft_token()
    pins: list[str] = []

    async def generate_otp(self: SoftToken, pin: str) -> str:
        pins.append(pin)
        self.state.lastsync += 1
        return "otp12345"

    monkeypatch.setattr(SoftToken, "generate_otp", generate_otp)
    http.post(
        REMOTE_TOKEN_URL,
        payload={"access_token": "RCZ", "refresh_token": "R", "expires_in": 899},
    )
    http.post(REMOTE_URL, status=202, payload={"remoteActionId": "RA1"})

    await api.send_remote(VIN, CHANNEL, BODY)

    assert pins == [PIN]
    assert http.calls[0].json == {"grant_type": "password", "password": "otp12345"}
    # The soft-token state was saved after generating the OTP
    assert saved[0]["soft_token"]["lastsync"] == 1
    assert state.remote_token is not None
    assert state.remote_token.access_token == "RCZ"


async def test_rejected_refresh_falls_back_to_otp(
    api: API, http: MockSession, state: State, monkeypatch: pytest.MonkeyPatch
) -> None:
    state.soft_token = enrolled_soft_token()
    state.remote_token = make_token("OLD", expires_in=0, id_token=None, refresh="R")

    async def generate_otp(self: SoftToken, pin: str) -> str:
        return "otp"

    monkeypatch.setattr(SoftToken, "generate_otp", generate_otp)
    http.post(REMOTE_TOKEN_URL, status=400, payload={"error": "invalid_grant"})
    http.post(
        REMOTE_TOKEN_URL,
        payload={"access_token": "RCZ", "refresh_token": "R2", "expires_in": 899},
    )
    http.post(REMOTE_URL, status=202, payload={"remoteActionId": "RA1"})

    await api.send_remote(VIN, CHANNEL, BODY)

    assert http.calls[1].json == {"grant_type": "password", "password": "otp"}


@pytest.mark.parametrize(
    ("url", "answer"),
    [
        (TOKEN_URL, {"status": 429, "body": "slow down"}),
        (REMOTE_TOKEN_URL, {"status": 429, "body": "slow down"}),
        (REMOTE_TOKEN_URL, {"payload": {"expires_in": 3599}}),
        (REMOTE_TOKEN_URL, {"payload": {"access_token": "", "expires_in": 3599}}),
    ],
)
async def test_remote_refresh_not_refused_keeps_the_token(
    api: API,
    http: MockSession,
    state: State,
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    answer: dict[str, Any],
) -> None:
    state.soft_token = enrolled_soft_token()
    remote = make_token("OLD", expires_in=0, id_token=None, refresh="R")
    state.remote_token = remote
    if url == TOKEN_URL:
        state.token = make_token(expires_in=0)
    otps: list[str] = []

    async def generate_otp(self: SoftToken, pin: str) -> str:
        otps.append(pin)
        return "otp"

    monkeypatch.setattr(SoftToken, "generate_otp", generate_otp)
    http.post(url, **answer)

    with pytest.raises(APIError) as err:
        await api.send_remote(VIN, CHANNEL, BODY)

    assert not isinstance(err.value, AuthenticationError)
    assert state.remote_token is remote
    assert otps == []


async def test_remote_not_enrolled(api: API, http: MockSession) -> None:
    with pytest.raises(RemoteAuthenticationError, match="not set up"):
        await api.send_remote(VIN, CHANNEL, BODY)

    assert http.calls == []


async def test_remote_needs_pin(api: API, http: MockSession, state: State) -> None:
    state.soft_token = enrolled_soft_token()
    api.pin = None

    with pytest.raises(RemoteAuthenticationError, match="PIN"):
        await api.send_remote(VIN, CHANNEL, BODY)


async def test_remote_401_renews_remote_token(
    api: API, http: MockSession, state: State
) -> None:
    state.remote_token = make_token("RCZ", id_token=None, refresh="R")
    http.post(REMOTE_URL, status=401)
    http.post(
        REMOTE_TOKEN_URL,
        payload={"access_token": "RCZ2", "expires_in": 899},
    )
    http.post(REMOTE_URL, status=202, payload={"remoteActionId": "RA1"})

    assert await api.send_remote(VIN, CHANNEL, BODY) == {"remoteActionId": "RA1"}
    assert http.calls[2].headers["Authorization"] == "Bearer RCZ2"
    # The refresh token is kept when none is returned
    assert state.remote_token is not None
    assert state.remote_token.refresh_token == "R"


async def test_enroll(
    api: API,
    http: MockSession,
    state: State,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    activated: list[tuple[str, str]] = []

    async def activate(self: SoftToken, code: str, pin: str) -> None:
        activated.append((code, pin))
        self.state = enrolled_soft_token()

    async def generate_otp(self: SoftToken, pin: str) -> str:
        return "otp"

    monkeypatch.setattr(SoftToken, "activate", activate)
    monkeypatch.setattr(SoftToken, "generate_otp", generate_otp)
    http.post(
        REMOTE_TOKEN_URL,
        payload={"access_token": "RCZ", "refresh_token": "R", "expires_in": 899},
    )

    await api.enroll("123456", "9999")

    assert activated == [("123456", "9999")]
    assert state.enrolled
    assert api.pin == "9999"
    assert state.remote_token is not None


def test_state_serialization(state: State) -> None:
    state.soft_token = enrolled_soft_token()
    state.remote_token = make_token("RCZ", id_token=None)

    assert State.from_dict(state.to_dict()) == state
    assert State.from_dict({"token": state.token.to_dict()}).soft_token is None
    assert "RCZ" not in repr(state)

    with pytest.raises(ValueError):
        State.from_dict({})


# --- Login again --------------------------------------------------------------


async def test_rejected_refresh_logs_in_again(
    http: MockSession,
    state: State,
    saved: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state.token = make_token(expires_in=0)
    state.soft_token = enrolled_soft_token()
    logins: list[tuple[str, str]] = []

    async def password_login(brand: Any, email: str, password: str, **kw: Any) -> Any:
        logins.append((email, password))
        return make_token("RELOGGED")

    monkeypatch.setattr("stellantis_ssdp.api.password_login", password_login)
    http.post(TOKEN_URL, status=400, payload={"error": "invalid_grant"})
    http.get(ssdp_url("/accounts/vehicles"), payload={"_embedded": {"vehicles": []}})

    async with API(
        BRAND,
        state,
        session=http,  # type: ignore[arg-type]
        on_state_change=lambda s: saved.append(s.to_dict()),
        email="me@example.com",
        password="secret",
    ) as api:
        assert await api.list_vehicles() == []

    assert logins == [("me@example.com", "secret")]
    assert http.calls[-1].headers["Authorization"] == "Bearer RELOGGED"
    assert saved[-1]["token"]["access_token"] == "RELOGGED"
    # The remote-command setup is kept
    assert state.enrolled


async def test_rate_limited_refresh_does_not_log_in_again(
    http: MockSession, state: State, monkeypatch: pytest.MonkeyPatch
) -> None:
    state.token = make_token(expires_in=0)
    logins: list[str] = []

    async def password_login(brand: Any, email: str, password: str, **kw: Any) -> Any:
        logins.append(email)
        return make_token("RELOGGED")

    monkeypatch.setattr("stellantis_ssdp.api.password_login", password_login)
    http.post(TOKEN_URL, status=429, body="slow down")

    async with API(
        BRAND,
        state,
        session=http,  # type: ignore[arg-type]
        email="me@example.com",
        password="secret",
    ) as api:
        with pytest.raises(APIError) as err:
            await api.list_vehicles()

    assert not isinstance(err.value, AuthenticationError)
    assert logins == []


async def test_rejected_refresh_without_credentials(
    api: API, http: MockSession, state: State
) -> None:
    state.token = make_token(expires_in=0)
    http.post(TOKEN_URL, status=400, payload={"error": "invalid_grant"})

    with pytest.raises(AuthenticationError, match="invalid_grant"):
        await api.list_vehicles()


async def test_login_again_uses_login_session(
    http: MockSession, state: State, monkeypatch: pytest.MonkeyPatch
) -> None:
    state.token = make_token(expires_in=0)
    login_session = object()
    sessions: list[Any] = []

    async def password_login(brand: Any, email: str, password: str, **kw: Any) -> Any:
        sessions.append(kw.get("session"))
        return make_token("RELOGGED")

    monkeypatch.setattr("stellantis_ssdp.api.password_login", password_login)
    http.post(TOKEN_URL, status=400, payload={"error": "invalid_grant"})
    http.get(ssdp_url("/accounts/vehicles"), payload={"_embedded": {"vehicles": []}})

    async with API(
        BRAND,
        state,
        session=http,  # type: ignore[arg-type]
        email="me@example.com",
        password="secret",
        login_session=login_session,  # type: ignore[arg-type]
    ) as api:
        await api.list_vehicles()

    assert sessions == [login_session]
