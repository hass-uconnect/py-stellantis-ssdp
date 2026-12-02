from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import aiohttp
import pytest

from stellantis_ssdp import auth
from stellantis_ssdp.auth import Token
from stellantis_ssdp.exceptions import APIError, AuthenticationError

from .conftest import BRAND, ID_TOKEN, TOKEN_URL, USER_ID, make_jwt, make_token
from .mock_http import MockSession

TIMEOUT = aiohttp.ClientTimeout(total=5)


def test_login_request() -> None:
    req = auth.login_request(BRAND, "nl-NL")

    url = urlsplit(req.url)
    assert f"{url.scheme}://{url.netloc}{url.path}" == (
        "https://idpcvs.stellantis.com/am/oauth2/authorize"
    )
    q = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert q["client_id"] == BRAND.oauth_client_id
    assert q["redirect_uri"] == "sp4je://oauth2redirect/"
    assert q["brand"] == "JE"
    assert q["locale"] == "nl-NL"
    assert q["child_api_key"] == BRAND.login_api_key
    assert q["applicationName"] == "myJeep"
    assert q["scope"] == "openid profile email implied_consent"
    assert q["state"] == req.state
    assert q["code_challenge_method"] == "S256"
    expected = (
        base64.urlsafe_b64encode(hashlib.sha256(req.code_verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )
    assert q["code_challenge"] == expected

    # Every login is new
    assert auth.login_request(BRAND).state != req.state
    assert "code_verifier" not in repr(req) and req.code_verifier not in repr(req)
    assert auth.LoginRequest.from_dict(req.to_dict()) == req


def test_parse_redirect() -> None:
    req = auth.login_request(BRAND)
    url = f"sp4je://oauth2redirect/?code=CODE&state={req.state}"

    assert auth.parse_redirect(url, req) == "CODE"
    assert auth.parse_redirect(f"  {url}\n", req) == "CODE"
    # Without a request the state is not checked
    assert auth.parse_redirect("sp4je://oauth2redirect/?code=CODE&state=x") == "CODE"
    # A bare code
    assert auth.parse_redirect("CODE") == "CODE"

    with pytest.raises(AuthenticationError, match="state mismatch"):
        auth.parse_redirect("sp4je://oauth2redirect/?code=CODE&state=other", req)

    with pytest.raises(AuthenticationError, match="access_denied: nope"):
        auth.parse_redirect(
            "sp4je://oauth2redirect/?error=access_denied&error_description=nope", req
        )

    with pytest.raises(AuthenticationError):
        auth.parse_redirect("", req)


async def test_exchange_code(http: MockSession) -> None:
    req = auth.login_request(BRAND)
    http.post(
        TOKEN_URL,
        payload={
            "access_token": "AT",
            "refresh_token": "RT",
            "id_token": ID_TOKEN,
            "expires_in": 3599,
            "token_type": "Bearer",
        },
    )

    before = datetime.now(UTC)
    token = await auth.exchange_code(
        http,  # type: ignore[arg-type]
        BRAND,
        f"sp4je://oauth2redirect/?code=THECODE&state={req.state}",
        req,
        TIMEOUT,
    )

    assert token.access_token == "AT"
    assert token.refresh_token == "RT"
    assert token.user_id == USER_ID
    assert before + timedelta(seconds=3598) <= token.expires_at

    call = http.calls[0]
    basic = base64.b64encode(
        f"{BRAND.oauth_client_id}:{BRAND.cvs_client_secret}".encode()
    ).decode()
    assert call.headers["Authorization"] == f"Basic {basic}"
    assert call.body is not None
    form = {k: v[0] for k, v in parse_qs(call.body.decode()).items()}
    assert form == {
        "grant_type": "authorization_code",
        "code": "THECODE",
        "code_verifier": req.code_verifier,
        "redirect_uri": "sp4je://oauth2redirect/",
    }


async def test_exchange_code_rejected(http: MockSession) -> None:
    req = auth.login_request(BRAND)
    http.post(
        TOKEN_URL,
        status=400,
        payload={"error": "invalid_grant", "error_description": "bad code"},
    )

    with pytest.raises(AuthenticationError, match="invalid_grant"):
        await auth.exchange_code(
            http,  # type: ignore[arg-type]
            BRAND,
            f"sp4je://oauth2redirect/?code=X&state={req.state}",
            req,
            TIMEOUT,
        )


async def test_exchange_code_needs_id_token(http: MockSession) -> None:
    req = auth.login_request(BRAND)
    http.post(TOKEN_URL, payload={"access_token": "AT", "expires_in": 60})

    with pytest.raises(AuthenticationError, match="ID token"):
        await auth.exchange_code(
            http,  # type: ignore[arg-type]
            BRAND,
            f"sp4je://oauth2redirect/?code=X&state={req.state}",
            req,
            TIMEOUT,
        )


async def test_refresh_keeps_missing_tokens(http: MockSession) -> None:
    http.post(TOKEN_URL, payload={"access_token": "NEW", "expires_in": 3599})

    old = make_token()
    new = await auth.refresh(http, BRAND, old, TIMEOUT)  # type: ignore[arg-type]

    assert new.access_token == "NEW"
    assert new.refresh_token == old.refresh_token
    assert new.id_token == old.id_token
    form = parse_qs(http.calls[0].body.decode())  # type: ignore[union-attr]
    assert form == {"grant_type": ["refresh_token"], "refresh_token": ["CVS-REFRESH"]}


@pytest.mark.parametrize("status", [403, 408, 429])
async def test_refresh_refused_for_another_reason(
    http: MockSession, status: int
) -> None:
    # Not what the server answers to a refresh token it no longer accepts
    http.post(TOKEN_URL, status=status, body="slow down")

    with pytest.raises(APIError) as err:
        await auth.refresh(http, BRAND, make_token(), TIMEOUT)  # type: ignore[arg-type]

    assert not isinstance(err.value, AuthenticationError)
    assert err.value.status == status


@pytest.mark.parametrize(
    "payload", [{"expires_in": 3599}, {"access_token": "", "expires_in": 3599}]
)
async def test_refresh_answer_without_token(
    http: MockSession, payload: dict[str, Any]
) -> None:
    http.post(TOKEN_URL, payload=payload)

    with pytest.raises(APIError, match="without an access token") as err:
        await auth.refresh(http, BRAND, make_token(), TIMEOUT)  # type: ignore[arg-type]

    assert not isinstance(err.value, AuthenticationError)


async def test_refresh_server_error(http: MockSession) -> None:
    http.post(TOKEN_URL, status=503, body="unavailable")

    with pytest.raises(APIError):
        await auth.refresh(http, BRAND, make_token(), TIMEOUT)  # type: ignore[arg-type]


async def test_refresh_without_refresh_token(http: MockSession) -> None:
    with pytest.raises(AuthenticationError):
        await auth.refresh(
            http,  # type: ignore[arg-type]
            BRAND,
            make_token(refresh=None),
            TIMEOUT,
        )


def test_token_serialization() -> None:
    token = make_token()
    assert Token.from_dict(token.to_dict()) == token
    assert token.access_token not in repr(token)

    # Naive timestamps are UTC
    d = token.to_dict() | {"expires_at": "2030-01-01T00:00:00"}
    assert Token.from_dict(d).expires_at.tzinfo is UTC

    with pytest.raises(ValueError):
        Token.from_dict({"access_token": "x"})


def test_token_expiry() -> None:
    assert make_token(expires_in=60).expires_soon()
    assert not make_token(expires_in=3600).expires_soon()


@pytest.mark.parametrize(
    "expires_in", ["NaN", "Infinity", -60, pytest.param(10**400, id="long")]
)
def test_token_lifetime_not_a_lifetime(expires_in: object) -> None:
    # Taken as expired, like a lifetime that is not a number
    token = Token.from_response({"access_token": "AT", "expires_in": expires_in})

    assert token.expires_soon()


def test_token_lifetime_too_long() -> None:
    now = datetime.now(UTC)
    token = Token.from_response({"access_token": "AT", "expires_in": 1e12}, now=now)

    assert token.expires_at == now + timedelta(seconds=auth.MAX_TOKEN_LIFETIME)


def test_user_id() -> None:
    assert make_token(id_token=make_jwt({"sub": "abc"})).user_id == "abc"
    assert make_token(id_token=None).user_id is None
    with pytest.raises(AuthenticationError):
        _ = make_token(id_token="garbage").user_id
