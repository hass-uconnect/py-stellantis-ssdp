"""Exceptions raised by the library"""

from __future__ import annotations

from typing import Any


class SSDPError(Exception):
    """Base class for all errors raised by the library"""


class SSDPConnectionError(SSDPError):
    """The server could not be reached or the request timed out"""


class AuthenticationError(SSDPError):
    """Login or token renewal failed: the user has to log in again"""


class RemoteAuthenticationError(AuthenticationError):
    """The remote-command authorization (inWebo soft token / RCZ token) failed.

    The soft token may have to be enrolled again with an SMS code and the PIN.
    """


class APIError(SSDPError):
    """The API returned an unexpected HTTP status or an invalid response"""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        url: str | None = None,
        body: Any = None,
    ):
        super().__init__(message)
        self.status = status
        self.url = url
        self.body = body


class CommandError(SSDPError):
    """A remote command was rejected by the API or reported as failed"""


class CommandTimeoutError(CommandError):
    """The result of a remote command was not reported within the timeout"""
