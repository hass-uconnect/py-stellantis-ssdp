from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from stellantis_ssdp import API, Client, State, Token
from stellantis_ssdp.brands import JEEP_EU
from stellantis_ssdp.inwebo import SoftTokenState

from .mock_http import MockSession

FIXTURES = Path(__file__).parent / "fixtures"

BRAND = JEEP_EU
VIN = "VR3TEST0000000001"
USER_ID = "user-0123456789"
CHANNEL = "remote-channel-1"
PIN = "4321"


def load_fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


def make_jwt(claims: dict[str, Any]) -> str:
    def enc(d: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")

    return f"{enc({'alg': 'none'})}.{enc(claims)}.sig"


ID_TOKEN = make_jwt({"sub": USER_ID})


def make_token(
    access: str = "CVS-ACCESS",
    expires_in: float = 3600,
    refresh: str | None = "CVS-REFRESH",
    id_token: str | None = ID_TOKEN,
) -> Token:
    return Token(
        access_token=access,
        expires_at=datetime.now(UTC) + timedelta(seconds=expires_in),
        refresh_token=refresh,
        id_token=id_token,
    )


def enrolled_soft_token() -> SoftTokenState:
    return SoftTokenState(
        device_id="dev",
        alea="00" * 16,
        id="IW-ID",
        k0="0" * 32,
        k1="1" * 32,
        services=["svc"],
        secrets={"svc": "2" * 32},
    )


def ssdp_url(path: str) -> str:
    return f"{BRAND.ssdp_url}{path}"


def psa_url(path: str) -> str:
    return f"{BRAND.psa_api_url}{path}"


TOKEN_URL = f"{BRAND.idp_url}/am/oauth2/access_token"
REMOTE_TOKEN_URL = psa_url("/connectedcar/v4/virtualkey/remoteaccess/token")


@pytest.fixture
def http() -> MockSession:
    return MockSession()


@pytest.fixture
def state() -> State:
    return State(token=make_token())


@pytest.fixture
def saved() -> list[dict[str, Any]]:
    """States passed to the on_state_change callback"""

    return []


@pytest.fixture
async def api(
    http: MockSession, state: State, saved: list[dict[str, Any]]
) -> AsyncIterator[API]:
    async with API(
        BRAND,
        state,
        pin=PIN,
        session=http,  # type: ignore[arg-type]
        on_state_change=lambda s: saved.append(s.to_dict()),
    ) as api:
        yield api


@pytest.fixture
async def client(
    http: MockSession, state: State, saved: list[dict[str, Any]]
) -> AsyncIterator[Client]:
    async with Client(
        BRAND,
        state,
        pin=PIN,
        session=http,  # type: ignore[arg-type]
        on_state_change=lambda s: saved.append(s.to_dict()),
    ) as client:
        yield client
