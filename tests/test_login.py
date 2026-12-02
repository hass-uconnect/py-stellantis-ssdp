"""Tests of the email/password login against a scripted server.

The responses follow the chain observed by the reporter of hass-uconnect#150:
authorize -> AM login UI, AM authenticate (authId + redirect), Central Login
Page, Gigya authorize -> proxy page, contextData, socialize.getIDs,
accounts.login, authorize/continue -> OAuthProxy.jsp -> /am -> /am/, AM login
UI, AM authenticate (resume, tokenId), server info, authorize -> sp4je://.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, quote

import aiohttp
import pytest
from multidict import CIMultiDict, CIMultiDictProxy
from yarl import URL

from stellantis_ssdp import auth
from stellantis_ssdp.exceptions import APIError, AuthenticationError
from stellantis_ssdp.login import _Cookies, password_login

from .conftest import BRAND, ID_TOKEN, TOKEN_URL
from .mock_http import MockSession

IDP = BRAND.idp_url
GIGYA = BRAND.login_url
OIDC = f"{GIGYA}/oidc/op/v1.0/{BRAND.login_api_key}"
CLP = "https://identity.stellantis.com"

STATE = "our-state"
VERIFIER = "our-verifier"
AUTHORIZE = f"{IDP}/am/oauth2/authorize?client_id={BRAND.oauth_client_id}&state={STATE}"
PROXY = f"{IDP}/am/oauth2c/OAuthProxy.jsp"
CLP_REDIRECT = (
    f"{CLP}/oidc/op/v1.0/{BRAND.login_api_key}/authorize?client_id=AMCLIENT"
    "&scope=openid%20profile%20email"
    f"&redirect_uri={quote(PROXY, safe='')}&response_type=code&state=AMSTATE"
)
CALLBACK_QUERY = "realm=%2FclientsB2CStellantis&code=GCODE&state=AMSTATE"
TIMEOUT = aiohttp.ClientTimeout(total=5)


@pytest.fixture(autouse=True)
def fixed_login_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        auth,
        "login_request",
        lambda brand, locale=None: auth.LoginRequest(AUTHORIZE, VERIFIER, STATE),
    )


def redirect(location: str, *cookies: str) -> dict[str, Any]:
    return {
        "status": 302,
        "headers": [("Location", location)] + [("Set-Cookie", c) for c in cookies],
    }


def mock_flow(http: MockSession, **override: dict[str, Any]) -> None:
    """Adds the responses of a successful login in order; ``override``
    replaces the response of a step"""

    steps: list[tuple[str, str, str, dict[str, Any]]] = [
        (
            "authorize",
            "GET",
            f"{IDP}/am/oauth2/authorize",
            {
                "status": 301,
                "headers": [
                    (
                        "Location",
                        f"{IDP}/am/UI/Login?realm=%2FclientsB2CStellantis"
                        f"&goto={quote(AUTHORIZE, safe='')}",
                    ),
                    ("Set-Cookie", "amlbcookie=01; Domain=stellantis.com; Path=/"),
                ],
            },
        ),
        ("ui_login", "GET", f"{IDP}/am/UI/Login", redirect("/am/XUI/#login/")),
        ("xui", "GET", f"{IDP}/am/XUI/", {"body": "<html/>"}),
        (
            "authenticate",
            "POST",
            f"{IDP}/am/json/authenticate",
            {
                "payload": {
                    "authId": "AUTHID",
                    "callbacks": [
                        {
                            "type": "RedirectCallback",
                            "output": [
                                {"name": "redirectUrl", "value": CLP_REDIRECT},
                                {"name": "redirectMethod", "value": "GET"},
                                {"name": "trackingCookie", "value": True},
                            ],
                        }
                    ],
                },
                # The same name twice, with different paths
                "headers": [
                    ("Set-Cookie", "trk=A; Path=/am; Secure; HttpOnly"),
                    ("Set-Cookie", "trk=B; Path=/"),
                ],
            },
        ),
        (
            "clp",
            "GET",
            f"{CLP}/oidc/op/v1.0/{BRAND.login_api_key}/authorize",
            {"body": "<html/>"},
        ),
        (
            "gigya_authorize",
            "GET",
            f"{OIDC}/authorize",
            redirect(
                f"{CLP}/proxy-page?context=CTX&client_id=GCLIENT&mode=forceLogin",
                "gig_ctx=1; Path=/",
            ),
        ),
        ("proxy_page", "GET", f"{CLP}/proxy-page", {"body": "<html/>"}),
        (
            "context",
            "GET",
            f"{OIDC}/contextData",
            {"payload": {"errorCode": 0, "mappedApiKey": "4_MAPPED"}},
        ),
        (
            "ids",
            "GET",
            f"{GIGYA}/socialize.getIDs",
            {
                "payload": {
                    "errorCode": 0,
                    "gmid": "GMID",
                    "ucid": "UCID",
                    "gmidTicket": "TICKET",
                }
            },
        ),
        (
            "login",
            "POST",
            f"{GIGYA}/accounts.login",
            {"payload": {"errorCode": 0, "sessionInfo": {"login_token": "LT"}}},
        ),
        (
            "continue",
            "GET",
            f"{OIDC}/authorize/continue",
            redirect(f"{PROXY}?code=GCODE&state=AMSTATE"),
        ),
        ("proxy", "GET", PROXY, redirect(f"{IDP}/am?{CALLBACK_QUERY}")),
        ("am", "GET", f"{IDP}/am", redirect(f"/am/?{CALLBACK_QUERY}")),
        ("am_page", "GET", f"{IDP}/am/", {"body": "<html/>"}),
        ("ui_login2", "GET", f"{IDP}/am/UI/Login", redirect("/am/XUI/")),
        ("xui2", "GET", f"{IDP}/am/XUI/", {"body": "<html/>"}),
        (
            "resume",
            "POST",
            f"{IDP}/am/json/authenticate",
            {"payload": {"tokenId": "TOKENID", "successUrl": "/am/console"}},
        ),
        (
            "serverinfo",
            "GET",
            f"{IDP}/am/json/serverinfo/*",
            {"payload": {"cookieName": "CVSCookie"}},
        ),
        (
            "authorize2",
            "GET",
            f"{IDP}/am/oauth2/authorize",
            redirect(f"sp4je://oauth2redirect/?code=CODE&state={STATE}"),
        ),
        (
            "token",
            "POST",
            TOKEN_URL,
            {
                "payload": {
                    "access_token": "AT",
                    "refresh_token": "RT",
                    "id_token": ID_TOKEN,
                    "expires_in": 3599,
                }
            },
        ),
    ]

    for name, method, url, response in steps:
        http.add(method, url, **override.get(name, response))


def call(http: MockSession, method: str, url: str, index: int = 0) -> Any:
    return http.calls_to(method, url)[index]


async def login(http: MockSession, email: str = "me@example.com") -> auth.Token:
    return await password_login(
        BRAND,
        email,
        "secret",
        session=http,  # type: ignore[arg-type]
        timeout=TIMEOUT,
    )


async def test_login(http: MockSession) -> None:
    mock_flow(http)

    token = await login(http)

    assert token.access_token == "AT"
    assert token.refresh_token == "RT"
    assert token.id_token == ID_TOKEN

    # The login follows the redirects itself
    assert all(not c.allow_redirects for c in http.calls[:-1])

    # AM authenticate starts with the goto URL
    c = call(http, "POST", f"{IDP}/am/json/authenticate")
    assert c.query == {"realm": "/clientsB2CStellantis", "goto": AUTHORIZE}
    assert c.headers["Accept-API-Version"] == "resource=2.0, protocol=1.0"
    assert c.json == {}

    # Gigya authorize gets the parameters of the CLP URL
    c = call(http, "GET", f"{OIDC}/authorize")
    assert c.query == {
        "prompt": "login",
        "client_id": "AMCLIENT",
        "scope": "openid profile email",
        "redirect_uri": PROXY,
        "response_type": "code",
        "state": "AMSTATE",
    }

    c = call(http, "GET", f"{OIDC}/contextData")
    assert c.query["oidc_context"] == "CTX"
    assert c.query["client_id"] == "GCLIENT"

    # The mapped API key is used
    c = call(http, "GET", f"{GIGYA}/socialize.getIDs")
    assert c.query["APIKey"] == "4_MAPPED"
    assert c.query["pageURL"] == BRAND.login_page_url
    assert c.headers["Origin"] == "https://jeep.identity.stellantis.com"
    assert c.headers["Referer"] == "https://jeep.identity.stellantis.com/"

    c = call(http, "POST", f"{GIGYA}/accounts.login")
    assert c.body is not None
    form = {k: v[0] for k, v in parse_qs(c.body.decode()).items()}
    assert form == {
        "APIKey": "4_MAPPED",
        "loginID": "me@example.com",
        "password": "secret",
        "targetEnv": "jssdk",
        "gmid": "GMID",
        "ucid": "UCID",
        "format": "json",
    }
    assert c.headers["Content-Type"] == "application/x-www-form-urlencoded"
    assert c.headers["Origin"] == "https://jeep.identity.stellantis.com"
    # Gigya's cookies are sent back to Gigya, AM's host-only ones are not
    assert "gig_ctx=1" in c.headers["Cookie"]
    assert "trk=" not in c.headers["Cookie"]

    c = call(http, "GET", f"{OIDC}/authorize/continue")
    assert c.query == {
        "context": "CTX",
        "login_token": "LT",
        "client_id": "GCLIENT",
        "gmidTicket": "TICKET",
    }

    # The AM login UI gets the callback parameters
    c = call(http, "GET", f"{IDP}/am/UI/Login", 1)
    assert c.query == {
        "realm": "/clientsB2CStellantis",
        "code": "GCODE",
        "state": "AMSTATE",
    }

    # Resume: callback parameters, authId and both same-name cookies (most
    # specific path first)
    c = call(http, "POST", f"{IDP}/am/json/authenticate", 1)
    assert c.query == {
        "realm": "/clientsB2CStellantis",
        "code": "GCODE",
        "state": "AMSTATE",
    }
    assert c.json == {"authId": "AUTHID"}
    sent = c.headers["Cookie"].split("; ")
    assert sent.index("trk=A") < sent.index("trk=B")
    assert "amlbcookie=01" in sent

    # The original authorization with the AM session cookie
    c = call(http, "GET", f"{IDP}/am/oauth2/authorize", 1)
    assert "CVSCookie=TOKENID" in c.headers["Cookie"]

    # The code exchange
    c = call(http, "POST", TOKEN_URL)
    assert c.body is not None
    form = {k: v[0] for k, v in parse_qs(c.body.decode()).items()}
    assert form["code"] == "CODE"
    assert form["code_verifier"] == VERIFIER


async def test_invalid_credentials(http: MockSession) -> None:
    mock_flow(
        http,
        login={
            "payload": {
                "errorCode": 403042,
                "errorMessage": "Invalid LoginID",
                "statusCode": 403,
            }
        },
    )

    with pytest.raises(AuthenticationError, match="invalid email or password"):
        await login(http)

    assert http.calls_to("GET", f"{OIDC}/authorize/continue") == []


async def test_other_gigya_error(http: MockSession) -> None:
    mock_flow(
        http,
        login={
            "payload": {
                "errorCode": 401020,
                "errorMessage": "Captcha required",
                "errorDetails": "risk",
            }
        },
    )

    with pytest.raises(AuthenticationError, match=r"Captcha required: risk \(401020\)"):
        await login(http)


@pytest.mark.parametrize(
    ("code", "message"),
    [
        # The limit on the use of the API, and a server error: nothing a new
        # password would change
        (403048, "API rate limit exceeded"),
        (500001, "General Server Error"),
    ],
)
async def test_gigya_error_not_about_the_account(
    http: MockSession, code: int, message: str
) -> None:
    mock_flow(http, login={"payload": {"errorCode": code, "errorMessage": message}})

    with pytest.raises(APIError, match=message) as err:
        await login(http)

    assert not isinstance(err.value, AuthenticationError)


async def test_context_error(http: MockSession) -> None:
    mock_flow(http, context={"payload": {"errorCode": 400006, "errorMessage": "bad"}})

    with pytest.raises(APIError, match="contextData"):
        await login(http)


async def test_continue_not_redirected(http: MockSession) -> None:
    mock_flow(http, **{"continue": {"status": 200, "body": "<html/>"}})

    with pytest.raises(APIError, match="authorize/continue: HTTP 200"):
        await login(http)


async def test_foreign_redirect(http: MockSession) -> None:
    mock_flow(http, **{"continue": redirect("https://evil.example/steal")})

    with pytest.raises(APIError, match="unexpected redirect"):
        await login(http)

    assert all(c.url.host != "evil.example" for c in http.calls)


async def test_too_many_redirects(http: MockSession) -> None:
    http.add("GET", f"{IDP}/am/oauth2/authorize", repeat=True, **redirect(AUTHORIZE))

    with pytest.raises(APIError, match="too many redirects"):
        await login(http)


async def test_resume_rejected(http: MockSession) -> None:
    mock_flow(
        http,
        resume={"status": 401, "payload": {"code": 401, "message": "Login failure"}},
    )

    with pytest.raises(APIError, match="401: Login failure"):
        await login(http)


@pytest.mark.parametrize("step", ["xui", "authenticate", "continue", "resume"])
async def test_page_error_has_no_status(http: MockSession, step: str) -> None:
    # It would be taken for the answer of the request that started the login,
    # e.g. a 404 for a stale channel by Client.command()
    mock_flow(http, **{step: {"status": 404, "payload": {"code": 404}}})

    with pytest.raises(APIError, match="404") as err:
        await login(http)

    assert err.value.status is None


async def test_state_mismatch(http: MockSession) -> None:
    mock_flow(
        http, authorize2=redirect("sp4je://oauth2redirect/?code=CODE&state=OTHER")
    )

    with pytest.raises(APIError, match="state mismatch") as err:
        await login(http)

    assert not isinstance(err.value, AuthenticationError)


async def test_code_rejected(http: MockSession) -> None:
    # After the password was accepted
    mock_flow(http, token={"status": 400, "payload": {"error": "invalid_grant"}})

    with pytest.raises(APIError, match="invalid_grant") as err:
        await login(http)

    assert not isinstance(err.value, AuthenticationError)


async def test_no_code(http: MockSession) -> None:
    mock_flow(http, authorize2={"body": "<html>login</html>"})

    with pytest.raises(APIError, match="no authorization code"):
        await login(http)


async def test_serverinfo_fallback(http: MockSession) -> None:
    mock_flow(http, serverinfo={"status": 500})

    assert (await login(http)).access_token == "AT"

    c = call(http, "GET", f"{IDP}/am/oauth2/authorize", 1)
    assert "CVSCookie=TOKENID" in c.headers["Cookie"]


async def test_server_error(http: MockSession) -> None:
    mock_flow(http, ids={"status": 503})

    with pytest.raises(APIError):
        await login(http)


async def test_already_logged_in(http: MockSession) -> None:
    """If AM redirects straight to the app, the resume steps are skipped"""

    mock_flow(http, proxy=redirect(f"sp4je://oauth2redirect/?code=CODE&state={STATE}"))

    assert (await login(http)).access_token == "AT"
    assert len(http.calls_to("POST", f"{IDP}/am/json/authenticate")) == 1


async def test_credentials_required(http: MockSession) -> None:
    with pytest.raises(AuthenticationError):
        await login(http, email="")

    assert http.calls == []


# --- Cookies ------------------------------------------------------------------


def headers(*cookies: str) -> CIMultiDictProxy[str]:
    return CIMultiDictProxy(CIMultiDict([("Set-Cookie", c) for c in cookies]))


def test_cookie_domains() -> None:
    jar = _Cookies()
    jar.update(
        URL("https://idpcvs.stellantis.com/am/json/x"),
        headers(
            "host=1; Path=/",
            "dom=2; Domain=.stellantis.com; Path=/",
            "evil=3; Domain=evil.example; Path=/",
        ),
    )

    assert jar.header(URL("https://idpcvs.stellantis.com/")) == "host=1; dom=2"
    assert jar.header(URL("https://loginglobal.stellantis.com/")) == "dom=2"
    assert jar.header(URL("https://stellantis.com/")) == "dom=2"
    assert jar.header(URL("https://evil.example/")) is None
    assert jar.header(URL("https://notstellantis.com/")) is None


def test_cookie_paths() -> None:
    jar = _Cookies()
    url = URL("https://idpcvs.stellantis.com/am/json/authenticate")
    jar.update(url, headers("a=1; Path=/am", "a=2; Path=/", "d=3"))

    # The default path is the directory of the request
    assert jar.header(URL("https://idpcvs.stellantis.com/am/json/x")) == "d=3; a=1; a=2"
    assert jar.header(URL("https://idpcvs.stellantis.com/am")) == "a=1; a=2"
    assert jar.header(URL("https://idpcvs.stellantis.com/amx")) == "a=2"


def test_cookie_deletion() -> None:
    jar = _Cookies()
    url = URL("https://idpcvs.stellantis.com/")
    jar.update(url, headers("a=1; Path=/", "b=2; Path=/", "c=3; Path=/"))
    jar.update(
        url,
        headers(
            "a=; Max-Age=0; Path=/",
            "b=; Expires=Thu, 01 Jan 1970 00:00:00 GMT; Path=/",
            "c=4; Expires=Fri, 01 Jan 2100 00:00:00 GMT; Path=/",
        ),
    )

    assert jar.header(url) == "c=4"


def test_cookie_set_and_invalid() -> None:
    jar = _Cookies()
    url = URL("https://idpcvs.stellantis.com/am/")
    jar.update(url, headers("=bad=; ; Path"))
    jar.set("idpcvs.stellantis.com", "CVSCookie", "T")

    assert jar.header(url) == "CVSCookie=T"
    assert jar.header(URL("https://loginglobal.stellantis.com/")) is None
