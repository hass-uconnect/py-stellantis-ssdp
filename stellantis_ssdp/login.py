"""Login with email and password, without a browser.

This replays what the browser does on the Central Login Page (see the
"Login" section of docs/API.md). The flow was worked out and first tested by
the reporter of hass-uconnect#150 (lonkhuijzen):

1. ForgeRock AM: ``/am/oauth2/authorize`` (PKCE) redirects to its login UI
   with a ``goto`` URL; ``/am/json/authenticate`` starts the "OAuth2" auth
   tree and returns an ``authId`` and the Central Login Page URL.
2. Gigya (global site ``loginglobal.stellantis.com``): the OIDC ``authorize``
   call gives a login context, ``contextData`` validates it,
   ``socialize.getIDs`` registers a device (gmid, ucid, gmidTicket) and
   ``accounts.login`` checks the email and password. ``authorize/continue``
   then redirects back to AM.
3. ForgeRock AM: ``OAuthProxy.jsp`` hands the result to the login UI, the auth
   tree is resumed with the ``authId`` and returns a session token, which is
   set as the AM session cookie. The original authorize URL then redirects to
   the app's URL scheme with the authorization code.

Cookies are kept per login in :class:`_Cookies` instead of a session cookie
jar: a shared session must not collect them, and some responses set the same
cookie name more than once (which older aiohttp versions mishandle).
"""

from __future__ import annotations

import email.utils
import json
import logging
from datetime import UTC, datetime
from http.cookies import CookieError, SimpleCookie
from typing import Any
from urllib.parse import urlencode, urljoin

import aiohttp
from multidict import CIMultiDictProxy
from yarl import URL

from . import auth
from ._http import parse_json, send_full
from .auth import Token
from .brands import Brand
from .exceptions import APIError, AuthenticationError

_LOGGER = logging.getLogger(__name__)

# Most redirects followed in a row
MAX_HOPS = 10

# The AM session cookie, if the server info is not available
DEFAULT_COOKIE_NAME = "CVSCookie"

# Domain of the Central Login Page
CLP_DOMAIN = "identity.stellantis.com"

AM_HEADERS = {
    "Accept-API-Version": "resource=2.0, protocol=1.0",
    "X-Requested-With": "XMLHttpRequest",
}

# Gigya reports the limit on its API with this code: no word on the account
GIGYA_RATE_LIMIT = 403048

# Gigya error codes with a clearer message
GIGYA_ERRORS = {
    403042: "invalid email or password",
    403120: "account temporarily locked after too many failed logins",
    206002: "account not verified yet, check your e-mail",
}


# --- Cookies ------------------------------------------------------------------


def _default_path(path: str) -> str:
    if not path.startswith("/"):
        return "/"

    i = path.rfind("/")
    return path[:i] if i > 0 else "/"


def _path_match(path: str, cookie_path: str) -> bool:
    if path == cookie_path:
        return True

    return path.startswith(cookie_path) and (
        cookie_path.endswith("/") or path[len(cookie_path)] == "/"
    )


def _domain_match(host: str, domain: str) -> bool:
    """``domain`` is a host name, or ``.example.com`` for a domain cookie"""

    if domain.startswith("."):
        return host == domain[1:] or host.endswith(domain)

    return host == domain


def _expired(max_age: str, expires: str) -> bool:
    if max_age:
        try:
            return int(max_age) <= 0
        except ValueError:
            pass

    if expires:
        try:
            when = email.utils.parsedate_to_datetime(expires)
        except (TypeError, ValueError):
            return False
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        return when <= datetime.now(UTC)

    return False


class _Cookies:
    """A minimal cookie store for one login"""

    def __init__(self) -> None:
        # (domain, path, name) -> value
        self._items: dict[tuple[str, str, str], str] = {}

    def update(self, url: URL, headers: CIMultiDictProxy[str]) -> None:
        """Stores the cookies set by a response. Each header is parsed on its
        own, so cookies with the same name and another path are all kept."""

        host = (url.host or "").lower()

        for header in headers.getall("Set-Cookie", ()):
            parsed: SimpleCookie = SimpleCookie()
            try:
                parsed.load(header)
            except CookieError:
                _LOGGER.debug("Ignoring an invalid cookie from %s", host)
                continue

            for name, morsel in parsed.items():
                domain = morsel["domain"].lower().strip()
                if domain:
                    domain = "." + domain.lstrip(".")
                    if not _domain_match(host, domain):
                        continue
                else:
                    domain = host

                key = (domain, morsel["path"] or _default_path(url.path), name)
                if _expired(morsel["max-age"], morsel["expires"]):
                    self._items.pop(key, None)
                else:
                    self._items[key] = morsel.coded_value

    def set(self, host: str, name: str, value: str, path: str = "/") -> None:
        self._items[(host.lower(), path, name)] = value

    def header(self, url: URL) -> str | None:
        """The ``Cookie`` header for a request, most specific path first"""

        host = (url.host or "").lower()
        path = url.path or "/"
        found = sorted(
            (
                (p, n, v)
                for (d, p, n), v in self._items.items()
                if _domain_match(host, d) and _path_match(path, p)
            ),
            key=lambda x: -len(x[0]),
        )
        return "; ".join(f"{n}={v}" for _, n, v in found) or None


# --- Flow ---------------------------------------------------------------------


class _Login:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        brand: Brand,
        timeout: aiohttp.ClientTimeout,
    ):
        self.session = session
        self.brand = brand
        self.timeout = timeout
        self.cookies = _Cookies()

        self.idp_host = URL(brand.idp_url).host
        self.gigya_host = URL(brand.login_url).host
        self.oidc = f"{brand.login_url}/oidc/op/v1.0/{brand.login_api_key}"
        self.scheme = URL(brand.oauth_redirect_uri).scheme
        page = brand.login_page_url
        self.gigya_headers = {"Origin": page.rstrip("/"), "Referer": page}

    def _allowed(self, url: URL, hosts: tuple[str | None, ...]) -> bool:
        host = url.host or ""
        if url.scheme != "https":
            return False

        return host in hosts or (
            "clp" in hosts and (host == CLP_DOMAIN or host.endswith("." + CLP_DOMAIN))
        )

    async def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        body: Any = None,
        form: dict[str, str] | None = None,
    ) -> tuple[int, str, CIMultiDictProxy[str]]:
        # Fragments (AM redirects to /am/XUI/#login/) are not sent
        u = URL(url).with_fragment(None)
        if params:
            u = u.update_query(params)

        # No User-Agent is set: the flow was tested with aiohttp's default
        h = dict(headers or {})
        if cookie := self.cookies.header(u):
            h["Cookie"] = cookie

        kwargs: dict[str, Any] = {}
        if body is not None:
            kwargs["json"] = body
        if form is not None:
            kwargs["data"] = urlencode(form).encode()
            h["Content-Type"] = "application/x-www-form-urlencoded"

        status, text, resp_headers = await send_full(
            self.session,
            method,
            u,
            self.timeout,
            headers=h,
            allow_redirects=False,
            **kwargs,
        )
        _LOGGER.debug("Login: %s %s%s: HTTP %s", method, u.host, u.path, status)
        self.cookies.update(u, resp_headers)

        if status >= 500:
            raise APIError(f"login: {method} {u.host}{u.path}: HTTP {status}")

        return status, text, resp_headers

    async def follow(
        self, url: str, hosts: tuple[str | None, ...]
    ) -> tuple[str, int, list[URL]]:
        """GETs the URL and follows its redirects. Returns the last URL (a
        redirect to the app's scheme is not requested), its status and the
        URLs requested."""

        visited: list[URL] = []
        for _ in range(MAX_HOPS):
            u = URL(url)
            if u.scheme == self.scheme:
                return url, 0, visited

            if not self._allowed(u, hosts):
                raise APIError(f"login: unexpected redirect to {u.host}")

            status, _, headers = await self.request("GET", url)
            visited.append(u)

            location = headers.get("Location")
            if 300 <= status < 400 and location:
                url = urljoin(url, location)
                continue

            if status >= 400:
                raise APIError(f"login: {u.host}{u.path}: HTTP {status}")

            return url, status, visited

        raise APIError("login: too many redirects")

    def _json(self, text: str, step: str) -> dict[str, Any]:
        r = parse_json(text)
        if not isinstance(r, dict):
            raise APIError(f"login: {step}: unexpected response")
        return r

    def _gigya(self, text: str, step: str) -> dict[str, Any]:
        r = self._json(text, step)
        code = r.get("errorCode")
        if code != 0:
            reason = GIGYA_ERRORS.get(code) if isinstance(code, int) else None
            if reason is None:
                reason = str(r.get("errorMessage") or "failed")
                if r.get("errorDetails"):
                    reason += f": {r['errorDetails']}"
            message = f"login: {step}: {reason} ({code})"
            # Only what Gigya answers to the email and password is about the
            # account. Its server errors (5xxxxx), its rate limit and the
            # errors of the other steps would not go away with another password
            if (
                step == "accounts.login"
                and isinstance(code, int)
                and code != GIGYA_RATE_LIMIT
                and not 500000 <= code < 600000
            ):
                raise AuthenticationError(message)
            raise APIError(message)
        return r

    async def run(self, email: str, password: str, locale: str | None) -> Token:
        request = auth.login_request(self.brand, locale)
        idp = (self.idp_host,)

        # 1. Authorize: AM redirects to its login UI with the goto URL
        _, _, visited = await self.follow(request.url, idp)
        goto = next(
            (u.query.get("goto") for u in visited if u.path == "/am/UI/Login"), None
        )
        if not goto:
            raise APIError("login: no redirect to the ForgeRock login")

        # 2. Start the AM auth tree
        status, text, _ = await self.request(
            "POST",
            f"{self.brand.idp_url}/am/json/authenticate",
            params={"realm": f"/{self.brand.realm}", "goto": goto},
            headers=AM_HEADERS,
            body={},
        )
        r = self._json(text, "authenticate")
        auth_id = r.get("authId")
        redirect = next(
            (
                o.get("value")
                for cb in r.get("callbacks") or []
                if isinstance(cb, dict)
                for o in cb.get("output") or []
                if isinstance(o, dict) and o.get("name") == "redirectUrl"
            ),
            None,
        )
        if (
            status != 200
            or not isinstance(auth_id, str)
            or not isinstance(redirect, str)
        ):
            raise APIError(f"login: authenticate: unexpected response ({status})")

        # 3. The Central Login Page
        await self.follow(redirect, ("clp",))

        # 4. Gigya OIDC context
        q = URL(redirect).query
        params = {"prompt": "login"} | {
            k: q[k]
            for k in ("client_id", "scope", "redirect_uri", "response_type", "state")
            if k in q
        }
        _, _, visited = await self.follow(
            str(URL(f"{self.oidc}/authorize").update_query(params)),
            (self.gigya_host, "clp"),
        )
        context = next(
            (u.query["context"] for u in visited if "context" in u.query), None
        )
        client_id = next(
            (u.query["client_id"] for u in visited if "context" in u.query), None
        )
        if not context or not client_id:
            raise APIError("login: no Gigya login context")

        # 5. Validate the context
        _, text, _ = await self.request(
            "GET",
            f"{self.oidc}/contextData",
            params={
                "oidc_context": context,
                "client_id": client_id,
                "sdk": "js_",
                "sdkBuild": "0",
                "mode": "login",
            },
        )
        r = self._gigya(text, "contextData")
        api_key = r.get("mappedApiKey") or self.brand.login_api_key

        # 6. Device identifiers
        _, text, _ = await self.request(
            "GET",
            f"{self.brand.login_url}/socialize.getIDs",
            params={
                "APIKey": api_key,
                "includeTicket": "true",
                "pageURL": self.brand.login_page_url,
                "sdk": "js_latest",
                "format": "json",
            },
            headers=self.gigya_headers,
        )
        ids = self._gigya(text, "getIDs")
        if not all(isinstance(ids.get(k), str) for k in ("gmid", "ucid", "gmidTicket")):
            raise APIError("login: getIDs: no device identifiers")

        # 7. Email and password
        _, text, _ = await self.request(
            "POST",
            f"{self.brand.login_url}/accounts.login",
            form={
                "APIKey": api_key,
                "loginID": email,
                "password": password,
                "targetEnv": "jssdk",
                "gmid": ids["gmid"],
                "ucid": ids["ucid"],
                "format": "json",
            },
            headers=self.gigya_headers,
        )
        r = self._gigya(text, "accounts.login")
        login_token = (r.get("sessionInfo") or {}).get("login_token")
        if not isinstance(login_token, str):
            raise APIError("login: accounts.login: no login token")

        # 8. Back to AM
        status, _, headers = await self.request(
            "GET",
            f"{self.oidc}/authorize/continue",
            params={
                "context": context,
                "login_token": login_token,
                "client_id": client_id,
                "gmidTicket": ids["gmidTicket"],
            },
        )
        location = headers.get("Location")
        if status != 302 or not location:
            raise APIError(f"login: authorize/continue: HTTP {status}")

        # 9. AM's OAuth2 module ends on its login UI with the callback parameters
        final, _, _ = await self.follow(location, idp)
        if URL(final).scheme != self.scheme:
            final = await self._resume(URL(final), auth_id, goto)

        # 13. Exchange the code. The password was accepted, another one would
        # not change what fails now
        try:
            return await auth.exchange_code(
                self.session, self.brand, final, request, self.timeout
            )
        except AuthenticationError as err:
            raise APIError(f"login: {err}") from err

    async def _resume(self, page: URL, auth_id: str, goto: str) -> str:
        if page.path.rstrip("/") != "/am" or not page.query:
            raise APIError(f"login: unexpected page after the Gigya login: {page.path}")

        callback = dict(page.query)
        await self.follow(
            f"{self.brand.idp_url}/am/UI/Login?{page.raw_query_string}",
            (self.idp_host,),
        )

        # 10. Resume the AM auth tree
        status, text, _ = await self.request(
            "POST",
            f"{self.brand.idp_url}/am/json/authenticate",
            params=callback,
            headers=AM_HEADERS,
            body={"authId": auth_id},
        )
        r = parse_json(text)
        token_id = r.get("tokenId") if isinstance(r, dict) else None
        if status != 200 or not isinstance(token_id, str):
            message = r.get("message") if isinstance(r, dict) else None
            raise APIError(
                f"login: ForgeRock rejected the login ({status}"
                + (f": {message}" if message else "")
                + ")"
            )

        # 11. Set the AM session cookie
        cookie_name = DEFAULT_COOKIE_NAME
        try:
            _, text, _ = await self.request(
                "GET", f"{self.brand.idp_url}/am/json/serverinfo/*"
            )
            info = json.loads(text)
            if isinstance(info, dict) and isinstance(info.get("cookieName"), str):
                cookie_name = info["cookieName"]
        except (APIError, ValueError):
            _LOGGER.debug("No AM server info, using cookie %s", cookie_name)

        self.cookies.set(self.idp_host or "", cookie_name, token_id)

        # 12. The original authorization now redirects with the code
        final, status, _ = await self.follow(goto, (self.idp_host,))
        if URL(final).scheme != self.scheme:
            raise APIError(
                f"login: no authorization code (stopped at {URL(final).path}, {status})"
            )

        return final


async def password_login(
    brand: Brand,
    email: str,
    password: str,
    *,
    session: aiohttp.ClientSession | None = None,
    timeout: aiohttp.ClientTimeout | None = None,
    locale: str | None = None,
) -> Token:
    """Logs in with the account email and password, returns the account token.

    Without ``session`` a temporary one without a cookie jar is used, which is
    recommended. A session passed in should not have a cookie jar either (use
    ``aiohttp.DummyCookieJar``): the login manages its own cookies.

    Raises :class:`AuthenticationError` if the login site refuses the email
    and password (wrong credentials, locked account...), and :class:`APIError`
    if the login does not go as expected for another reason: a server error, a
    rate limit, a page that changed. Another password does not help then.
    """

    if not email or not password:
        raise AuthenticationError("email and password are required")

    timeout = timeout or aiohttp.ClientTimeout(total=30)

    if session is not None:
        return await _Login(session, brand, timeout).run(email, password, locale)

    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as own:
        return await _Login(own, brand, timeout).run(email, password, locale)
