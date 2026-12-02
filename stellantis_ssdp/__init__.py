"""Async Python client for the Stellantis SSDP connected-car cloud API"""

from .api import API, State
from .auth import LoginRequest, Token, exchange_code, login_request
from .brands import (
    BRANDS,
    CITROEN_EU,
    JEEP_EU,
    LANCIA_EU,
    OPEL_EU,
    PEUGEOT_EU,
    VAUXHALL_EU,
    Brand,
)
from .client import Client
from .exceptions import (
    APIError,
    AuthenticationError,
    CommandError,
    CommandTimeoutError,
    RemoteAuthenticationError,
    SSDPConnectionError,
    SSDPError,
)
from .inwebo import SoftTokenState
from .login import password_login
from .models import Location, Vehicle
from .remote import COMMANDS, RemoteAction, RemoteCommand

__version__ = "0.3.5"

__all__ = [
    "API",
    "BRANDS",
    "CITROEN_EU",
    "COMMANDS",
    "JEEP_EU",
    "LANCIA_EU",
    "OPEL_EU",
    "PEUGEOT_EU",
    "VAUXHALL_EU",
    "APIError",
    "AuthenticationError",
    "Brand",
    "Client",
    "CommandError",
    "CommandTimeoutError",
    "Location",
    "LoginRequest",
    "RemoteAction",
    "RemoteAuthenticationError",
    "RemoteCommand",
    "SSDPConnectionError",
    "SSDPError",
    "SoftTokenState",
    "State",
    "Token",
    "Vehicle",
    "exchange_code",
    "login_request",
    "password_login",
]
