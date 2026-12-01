"""Account login: OAuth2 authorization code flow with PKCE.

The apps log in through a browser: ForgeRock AM (``idpcvs.stellantis.com``)
sends the user to the Central Login Page and redirects back to the app's
custom URL scheme with an authorization code. There is no password grant, so
the user has to open :attr:`LoginRequest.url` in a browser, log in, and pass
the final redirect URL (``sp4je://oauth2redirect/?code=...``, shown in the
browser's developer tools) to :func:`exchange_code`. The resulting tokens are
then renewed with :func:`refresh` without user interaction.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import math
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import aiohttp

from ._http import USER_AGENT, parse_json, send
from .brands import Brand
from .exceptions import APIError, AuthenticationError

_LOGGER = logging.getLogger(__name__)

# Longer token lifetimes are cut to this, which keeps the expiry date in
# range. A token refused before then is renewed on the HTTP 401
MAX_TOKEN_LIFETIME = 366 * 24 * 3600

# Tokens are renewed this long before they expire
REFRESH_MARGIN = timedelta(minutes=2)

SCOPE = "openid profile email implied_consent"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def jwt_claims(token: str) -> dict[str, Any]:
    """Decodes the claims of a JWT without verifying it"""

    try:
        part = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (IndexError, ValueError, binascii.Error) as err:
        raise AuthenticationError(f"invalid JWT: {err!r}") from err

    if not isinstance(claims, dict):
        raise AuthenticationError("invalid JWT: claims are not an object")

    return claims


@dataclass(frozen=True)
class Token:
    """An OAuth2 access token with its refresh token.

    Used both for the account (CVS) token and the remote-command (RCZ) token.
    Use :meth:`to_dict` / :meth:`from_dict` to persist it.
    """

    access_token: str
    expires_at: datetime
    refresh_token: str | None = None
    # OpenID ID token, only for the account token
    id_token: str | None = None

    @property
    def user_id(self) -> str | None:
        """Account ID (``sub`` of the ID token), sent with SSDP requests"""

        if not self.id_token:
            return None

        sub = jwt_claims(self.id_token).get("sub")
        return sub if isinstance(sub, str) else None

    def expires_soon(
        self, margin: timedelta = REFRESH_MARGIN, now: datetime | None = None
    ) -> bool:
        """Whether the access token expires within the given margin"""

        return (now or datetime.now(UTC)) >= self.expires_at - margin

    @classmethod
    def from_response(
        cls,
        r: Any,
        previous: Token | None = None,
        now: datetime | None = None,
    ) -> Token:
        """Creates a token from a token endpoint response. The refresh and ID
        tokens of ``previous`` are kept if the response has none."""

        access = r.get("access_token") if isinstance(r, dict) else None
        if not isinstance(access, str) or not access:
            raise AuthenticationError("token response without an access token")

        try:
            expires_in = float(r.get("expires_in", 0))
        except (TypeError, ValueError, OverflowError):
            expires_in = 0
        # NaN, the infinities and huge values made the expiry date raise
        if not math.isfinite(expires_in) or expires_in < 0:
            expires_in = 0
        expires_in = min(expires_in, MAX_TOKEN_LIFETIME)

        refresh = r.get("refresh_token")
        id_token = r.get("id_token")

        return cls(
            access_token=access,
            expires_at=(now or datetime.now(UTC)) + timedelta(seconds=expires_in),
            refresh_token=refresh
            if isinstance(refresh, str)
            else (previous.refresh_token if previous else None),
            id_token=id_token
            if isinstance(id_token, str)
            else (previous.id_token if previous else None),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "access_token": self.access_token,
            "expires_at": self.expires_at.isoformat(),
            "refresh_token": self.refresh_token,
            "id_token": self.id_token,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Token:
        try:
            expires_at = datetime.fromisoformat(d["expires_at"])
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=UTC)

            return cls(
                access_token=d["access_token"],
                expires_at=expires_at,
                refresh_token=d.get("refresh_token"),
                id_token=d.get("id_token"),
            )
        except (KeyError, TypeError, ValueError) as err:
            raise ValueError(f"invalid token data: {err!r}") from err

    def __repr__(self) -> str:
        # Never print the token values
        return f"Token(expires_at={self.expires_at.isoformat()})"


@dataclass(frozen=True)
class LoginRequest:
    """A pending browser login: open :attr:`url`, then pass the redirect URL
    together with this object to :func:`exchange_code`. Keep it private, the
    verifier proves that the code was requested by this client."""

    url: str
    code_verifier: str
    state: str

    def to_dict(self) -> dict[str, str]:
        return {
            "url": self.url,
            "code_verifier": self.code_verifier,
            "state": self.state,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> LoginRequest:
        return cls(url=d["url"], code_verifier=d["code_verifier"], state=d["state"])

    def __repr__(self) -> str:
        return f"LoginRequest(url={self.url!r})"


def login_request(brand: Brand, locale: str | None = None) -> LoginRequest:
    """Creates the authorization URL of a new browser login"""

    verifier = secrets.token_urlsafe(64)
    state = secrets.token_hex(16)
    challenge = _b64url(hashlib.sha256(verifier.encode()).digest())

    params = {
        "client_id": brand.oauth_client_id,
        "response_type": "code",
        "redirect_uri": brand.oauth_redirect_uri,
        "scope": SCOPE,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "brand": brand.code,
        "locale": locale or brand.locale,
        "child_api_key": brand.login_api_key,
        "applicationName": brand.application_name,
        "state": state,
        "prompt": "login",
    }

    url = f"{brand.idp_url}/am/oauth2/authorize?{urlencode(params)}"
    return LoginRequest(url=url, code_verifier=verifier, state=state)


def parse_redirect(redirect: str, request: LoginRequest | None = None) -> str:
    """Extracts the authorization code from the final redirect URL.

    The state is checked against ``request`` if it is given. A bare code
    (without ``code=``) is returned as-is.
    """

    redirect = redirect.strip()
    if "code=" not in redirect and "error=" not in redirect:
        if not redirect or any(c.isspace() for c in redirect):
            raise AuthenticationError("no authorization code in the redirect URL")
        return redirect

    query = urlsplit(redirect).query or redirect.split("?", 1)[-1]
    params = parse_qs(query)

    if "error" in params:
        desc = params.get("error_description", [""])[0]
        raise AuthenticationError(
            f"login failed: {params['error'][0]}" + (f": {desc}" if desc else "")
        )

    codes = params.get("code")
    if not codes or not codes[0]:
        raise AuthenticationError("no authorization code in the redirect URL")

    if request is not None:
        state = params.get("state", [None])[0]
        if state != request.state:
            raise AuthenticationError(
                "the redirect URL does not belong to this login (state mismatch)"
            )

    return codes[0]


async def _token_request(
    session: aiohttp.ClientSession,
    brand: Brand,
    data: dict[str, str],
    timeout: aiohttp.ClientTimeout,
    previous: Token | None = None,
) -> Token:
    url = f"{brand.idp_url}/am/oauth2/access_token"
    basic = base64.b64encode(
        f"{brand.oauth_client_id}:{brand.cvs_client_secret}".encode()
    ).decode()

    status, text = await send(
        session,
        "POST",
        url,
        timeout,
        data=urlencode(data).encode(),
        headers={
            "Authorization": f"Basic {basic}",
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    r = parse_json(text)
    _LOGGER.debug("%s %s: HTTP %s", data["grant_type"], url, status)

    # The answers to a grant that is not valid (anymore). Others, like a
    # rate limit, say nothing about it
    if status in (400, 401):
        error = r.get("error") if isinstance(r, dict) else None
        desc = r.get("error_description") if isinstance(r, dict) else None
        raise AuthenticationError(
            f"{data['grant_type']} rejected: HTTP {status}"
            + (f": {error}" if error else "")
            + (f" ({desc})" if desc else "")
        )

    if status != 200:
        raise APIError(f"{data['grant_type']}: HTTP {status}", status=status, url=url)

    # The grant was accepted, an answer without a token is no refusal
    try:
        return Token.from_response(r, previous)
    except AuthenticationError as err:
        raise APIError(f"{data['grant_type']}: {err}", status=status, url=url) from err


async def exchange_code(
    session: aiohttp.ClientSession,
    brand: Brand,
    redirect: str,
    request: LoginRequest,
    timeout: aiohttp.ClientTimeout,
) -> Token:
    """Exchanges the authorization code in the redirect URL for tokens"""

    code = parse_redirect(redirect, request)
    token = await _token_request(
        session,
        brand,
        {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": request.code_verifier,
            "redirect_uri": brand.oauth_redirect_uri,
        },
        timeout,
    )

    if token.user_id is None:
        raise AuthenticationError("token response without a usable ID token")

    return token


async def refresh(
    session: aiohttp.ClientSession,
    brand: Brand,
    token: Token,
    timeout: aiohttp.ClientTimeout,
) -> Token:
    """Renews the account token with its refresh token"""

    if not token.refresh_token:
        raise AuthenticationError("no refresh token, log in again")

    return await _token_request(
        session,
        brand,
        {"grant_type": "refresh_token", "refresh_token": token.refresh_token},
        timeout,
        previous=token,
    )


__all__ = [
    "LoginRequest",
    "Token",
    "exchange_code",
    "jwt_claims",
    "login_request",
    "parse_redirect",
    "refresh",
]
