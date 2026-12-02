from __future__ import annotations

import errno
import re
import socket
import ssl
import traceback
from typing import Any

import aiohttp
import pytest
from aiohttp.client_reqrep import ConnectionKey
from yarl import URL

from stellantis_ssdp import SSDPConnectionError
from stellantis_ssdp._http import send_full

from .mock_http import MockSession

BARE = "https://example.com/ws"
QUERY = "?action=ActionSetup&code=ACTIVATION-CODE"
FULL = f"{BARE}{QUERY}"
KEY = ConnectionKey("example.com", 443, True, True, None, None, None)


async def connection_error(session: Any, url: str | URL) -> SSDPConnectionError:
    with pytest.raises(SSDPConnectionError) as err:
        await send_full(session, "GET", url, aiohttp.ClientTimeout(total=1))

    text = "".join(traceback.format_exception(err.value))
    assert "ACTIVATION-CODE" not in text
    # Not even reachable from the error
    assert err.value.__cause__ is None and err.value.__context__ is None
    return err.value


@pytest.mark.parametrize("url", [FULL, URL(FULL, encoded=True)])
async def test_connection_error_has_no_query(http: MockSession, url: str | URL) -> None:
    # aiohttp repeats the URL in some errors, e.g. the one of a redirect loop,
    # and the request headers in others
    http.get(
        BARE,
        exception=aiohttp.ClientConnectionError(f"failed: {FULL} Bearer TOKEN"),
    )

    err = await connection_error(http, url)

    assert str(err) == f"GET {BARE}: ClientConnectionError"
    assert "TOKEN" not in "".join(traceback.format_exception(err))


async def test_connection_error_has_no_fragment(http: MockSession) -> None:
    # The query of an address ending with a fragment is in the fragment
    http.get(re.compile(r"https://example\.com/.*"), exception=aiohttp.ClientError())

    err = await connection_error(
        http, URL(f"https://example.com/#/ws{QUERY}", encoded=True)
    )

    assert str(err) == "GET https://example.com/: ClientError"


@pytest.mark.parametrize(
    "cause",
    [
        ConnectionRefusedError(errno.ECONNREFUSED, "Connect call failed"),
        socket.gaierror(socket.EAI_NONAME, "Name or service not known"),
        ssl.SSLError(1, "[SSL: WRONG_VERSION_NUMBER] wrong version number"),
    ],
)
async def test_connection_error_has_the_system_error(
    http: MockSession, cause: OSError
) -> None:
    http.get(BARE, exception=aiohttp.ClientConnectorError(KEY, cause))

    err = await connection_error(http, FULL)

    assert str(err) == f"GET {BARE}: ClientConnectorError: {cause.strerror}"


async def test_write_error_has_no_query(http: MockSession) -> None:
    # aiohttp's error when the request body cannot be sent
    http.get(
        BARE,
        exception=aiohttp.ClientOSError(
            errno.EPIPE, f"Can not write request body for {FULL}"
        ),
    )

    err = await connection_error(http, FULL)

    assert str(err) == f"GET {BARE}: ClientOSError"


class InvalidURLSession:
    """Fails like aiohttp with a URL it cannot parse"""

    def request(self, method: str, url: str | URL, **kwargs: Any) -> Any:
        raise aiohttp.InvalidURL(url)


async def test_invalid_url() -> None:
    err = await connection_error(
        InvalidURLSession(), f"https://example.com:bad/ws{QUERY}"
    )

    assert str(err) == "GET https://example.com:bad/ws: InvalidURL"
