"""Command line interface, run ``python -m stellantis_ssdp --help``.

The tokens and the soft-token state are kept in a JSON file (``--state``,
created with mode 0600). It holds credentials: keep it private.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import logging
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

import aiohttp

from . import __version__, auth
from .api import State
from .auth import Token
from .brands import BRANDS
from .client import Client
from .exceptions import SSDPError
from .login import password_login
from .remote import COMMANDS

DEFAULT_STATE = "ssdp-state.json"


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="stellantis-ssdp",
        description="Query and control Stellantis vehicles of the SSDP platform "
        "(Jeep 2.0 app). Start with 'login'. The email, password and PIN can "
        "also be passed as SSDP_EMAIL, SSDP_PASSWORD and SSDP_PIN environment "
        "variables. With the email and password the tool logs in again by "
        "itself when the saved login expires; they are never saved.",
    )
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument(
        "-b",
        "--brand",
        default=os.environ.get("SSDP_BRAND", "JEEP_EU"),
        choices=sorted(BRANDS),
    )
    p.add_argument("--locale", help="language-COUNTRY, e.g. nl-NL")
    p.add_argument(
        "-s",
        "--state",
        type=Path,
        default=Path(os.environ.get("SSDP_STATE", DEFAULT_STATE)),
        help=f"state file (default: {DEFAULT_STATE})",
    )
    p.add_argument("--email", default=os.environ.get("SSDP_EMAIL"))
    p.add_argument("--password", default=os.environ.get("SSDP_PASSWORD"))
    p.add_argument("--pin", default=os.environ.get("SSDP_PIN"))
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")

    sub = p.add_subparsers(dest="action", required=True)

    s = sub.add_parser("login", help="log in with the email and password")
    s.add_argument(
        "--browser",
        action="store_true",
        help="log in with a browser instead (paste the redirect URL)",
    )

    s = sub.add_parser("vehicles", help="show the vehicles and their state")
    s.add_argument("--raw", action="store_true", help="include raw API responses")

    s = sub.add_parser("telemetry", help="show the raw telemetry of a vehicle")
    s.add_argument("vin")

    s = sub.add_parser("trips", help="show the trip history")
    s.add_argument("vin")
    s.add_argument("--pages", type=int, default=1, help="pages to fetch (0: all)")

    s = sub.add_parser("charging-sessions", help="show the charging sessions")
    s.add_argument("vin")

    sub.add_parser("channels", help="show the notification/remote channels")

    s = sub.add_parser(
        "enroll", help="set up remote commands (SMS code to the trusted phone + PIN)"
    )
    s.add_argument(
        "--code", help="activation code, if already received (skips sending the SMS)"
    )

    s = sub.add_parser("command", help="send a remote command")
    s.add_argument("vin")
    s.add_argument("command", choices=sorted(COMMANDS))
    s.add_argument("--no-wait", action="store_true", help="do not wait for the result")

    s = sub.add_parser("raw", help="send a request to an SSDP gateway path")
    s.add_argument("method", type=str.upper)
    s.add_argument("path", help="e.g. /accounts/vehicles")
    s.add_argument("--body", type=json.loads, help="JSON request body")
    s.add_argument("--remote", action="store_true", help="use the remote token")

    return p


def _print(v: Any) -> None:
    print(json.dumps(v, indent=2, ensure_ascii=False))


def _save(path: Path, state: State) -> None:
    """Writes the state file atomically, readable only by the user"""

    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent or ".")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(state.to_dict(), f, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _load(path: Path) -> State:
    try:
        return State.from_dict(json.loads(path.read_text()))
    except FileNotFoundError:
        raise SystemExit(f"error: no state file {path}, run 'login' first") from None
    except ValueError as err:
        raise SystemExit(f"error: invalid state file {path}: {err}") from None


async def _browser_login(args: argparse.Namespace) -> Token:
    brand = BRANDS[args.brand]
    request = auth.login_request(brand, args.locale)

    print("1. Open this URL in a browser and log in:\n")
    print(request.url)
    print(
        "\n2. The browser then fails to open a URL starting with "
        f"{brand.oauth_redirect_uri}\n   Copy it from the developer tools "
        "(Network tab, with 'Preserve log' enabled) and paste it here.\n"
    )
    redirect = await asyncio.to_thread(input, "Redirect URL: ")

    async with aiohttp.ClientSession() as session:
        return await auth.exchange_code(
            session, brand, redirect, request, aiohttp.ClientTimeout(total=30)
        )


async def _login(args: argparse.Namespace) -> int:
    if args.browser:
        token = await _browser_login(args)
    else:
        email = args.email or (await asyncio.to_thread(input, "Email: ")).strip()
        password = args.password or await asyncio.to_thread(
            getpass.getpass, "Password: "
        )
        token = await password_login(
            BRANDS[args.brand], email, password, locale=args.locale
        )

    state = State(token=token)
    if args.state.exists():
        # Keep the remote-command setup of the same account
        try:
            old = State.from_dict(json.loads(args.state.read_text()))
            if old.token.user_id == token.user_id:
                state.soft_token = old.soft_token
                state.remote_token = old.remote_token
        except ValueError:
            pass

    _save(args.state, state)
    print(f"Logged in, state saved to {args.state}")
    return 0


async def _run(args: argparse.Namespace) -> int:
    if args.action == "login":
        return await _login(args)

    state = _load(args.state)

    async with Client(
        BRANDS[args.brand],
        state,
        pin=args.pin,
        locale=args.locale,
        on_state_change=lambda s: _save(args.state, s),
        email=args.email,
        password=args.password,
    ) as client:
        api = client.api

        if args.action == "vehicles":
            vehicles = await client.refresh()
            _print([v.to_dict(raw=args.raw) for v in vehicles.values()])
        elif args.action == "telemetry":
            _print(await api.get_telemetry(args.vin))
        elif args.action == "trips":
            pages = args.pages or None
            _print([t async for t in api.iter_trips(args.vin, max_pages=pages)])
        elif args.action == "charging-sessions":
            _print(await api.get_charging_sessions(args.vin))
        elif args.action == "channels":
            _print(await api.list_channels())
        elif args.action == "enroll":
            code = args.code
            if not code:
                await client.enroll_start()
                print("An SMS with an activation code was sent to your phone.")
                code = (await asyncio.to_thread(input, "Activation code: ")).strip()
            pin = args.pin or await asyncio.to_thread(getpass.getpass, "PIN: ")
            await client.enroll_finish(code, pin)
            print("Remote commands are set up.")
        elif args.action == "command":
            if not state.remote_token and not client.api.pin:
                client.set_pin(await asyncio.to_thread(getpass.getpass, "PIN: "))
            cmd = COMMANDS[args.command]()
            if args.no_wait:
                print(await client.command(args.vin, cmd))
            else:
                await client.command_verify(args.vin, cmd)
                print("success")
        elif args.action == "raw":
            _print(
                await api.request(
                    args.method,
                    args.path,
                    body=args.body,
                    token_type="rcz" if args.remote else "cvs",
                )
            )

    return 0


def main() -> None:
    """Entry point of the ``stellantis-ssdp`` command"""

    args = _parser().parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING)

    try:
        sys.exit(asyncio.run(_run(args)))
    except SSDPError as err:
        print(f"error: {err}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
