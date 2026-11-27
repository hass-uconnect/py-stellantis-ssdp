# Changelog

## 0.2.0 (unreleased)

- Log in with the email and password, without a browser: `password_login()`,
  `Client.from_credentials()`. The sequence was worked out and tested by
  lonkhuijzen in hass-uconnect#150.
- `API` and `Client` take optional `email` and `password`, to log in again
  automatically when the refresh token is rejected. The soft token and the
  remote-command token are kept.
- CLI: `login` asks for the email and password; `login --browser` keeps the
  browser login. `--email`/`--password` (or `SSDP_EMAIL`/`SSDP_PASSWORD`) enable
  the automatic login for the other commands.

## 0.1.0

First version: browser login (PKCE) with token renewal, vehicle list, telemetry,
trips, charging sessions, inWebo soft-token enrollment, and remote commands (lock,
horn, lights, engine, wake up, locate, preconditioning, charging, schedules,
navigation) with result polling. Includes a command-line interface.
