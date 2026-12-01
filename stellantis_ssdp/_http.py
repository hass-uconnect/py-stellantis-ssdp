"""HTTP helpers shared by the modules"""

from __future__ import annotations

import json
from typing import Any

import aiohttp
from multidict import CIMultiDictProxy
from yarl import URL

from .exceptions import APIError, SSDPConnectionError

# The official apps use OkHttp
USER_AGENT = "okhttp/4.12.0"

JSON = dict[str, Any]


def parse_json(text: str) -> Any:
    """Decodes a JSON response body, returns None if it is not valid JSON"""

    try:
        return json.loads(text)
    except ValueError:
        return None


async def send_full(
    session: aiohttp.ClientSession,
    method: str,
    url: str | URL,
    timeout: aiohttp.ClientTimeout,
    **kwargs: Any,
) -> tuple[int, str, CIMultiDictProxy[str]]:
    """Sends a request and returns the status, the body text and the headers.

    Connection errors and timeouts are raised as :class:`SSDPConnectionError`.
    """

    try:
        async with session.request(method, url, timeout=timeout, **kwargs) as resp:
            return resp.status, await resp.text(), resp.headers
    except (aiohttp.ClientError, TimeoutError) as err:
        # Only the address, the class and the system error: the text of
        # aiohttp's errors can hold the query (one-time codes, login tokens)
        # and the request headers (access tokens), and this text is logged
        reason = type(err).__name__
        # The text of a failed connection is the one of the system, the
        # resolver or TLS. Others can be aiohttp's, with the URL
        if isinstance(err, aiohttp.ClientConnectorError) and err.strerror:
            reason += f": {err.strerror}"

    # Raised out of the except clause, so the original error is neither its
    # cause nor its context. The address is cut without parsing, as it may
    # not be valid, and a query can follow a fragment
    where = str(url).partition("#")[0].partition("?")[0]
    raise SSDPConnectionError(f"{method} {where}: {reason}")


async def send(
    session: aiohttp.ClientSession,
    method: str,
    url: str | URL,
    timeout: aiohttp.ClientTimeout,
    **kwargs: Any,
) -> tuple[int, str]:
    """Sends a request and returns the status and the body text.

    Connection errors and timeouts are raised as :class:`SSDPConnectionError`.
    """

    status, text, _ = await send_full(session, method, url, timeout, **kwargs)
    return status, text


def decode_json_response(method: str, url: str, status: int, text: str) -> Any:
    """Decodes a JSON API response, raising :class:`APIError` on HTTP errors
    and invalid bodies. An empty body is returned as None."""

    r = parse_json(text) if text else None

    if status >= 400:
        raise APIError(
            f"{method} {url}: HTTP {status}",
            status=status,
            url=url,
            body=r if r is not None else text,
        )

    if text and r is None:
        raise APIError(
            f"{method} {url}: invalid JSON response", status=status, url=url, body=text
        )

    return r
