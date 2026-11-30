# Changelog

## 0.3.3

- More telemetry in `Vehicle`: `acceleration`, `powertrain_status`,
  `wiping_blades`, `battery_resistance`, `battery_residual_energy`,
  `charging_speed`, `charging_settings_mode`, `charging_settings_speed`,
  `charging_schedule_enabled`, `charging_schedule_start`, and
  `Location.acquisition_type`. Reported missing by lonkhuijzen in
  hass-uconnect#150.

## 0.3.2

- `API`, `Client` and `Client.from_credentials()` take an optional `login_session`
  for the email and password logins, e.g. to apply the caller's TLS settings. A
  temporary session is still used if it is not given.

## 0.3.1

- `remote.send_destination()` takes an optional destination name.

## 0.3.0

- New brands: `PEUGEOT_EU`, `CITROEN_EU`, `OPEL_EU`, `VAUXHALL_EU` and `LANCIA_EU`
  (MyPeugeot 2.0, MyCitroën 2.0, MyOpel 2.0, MyVauxhall 2.0, MyLancia). They share
  the login client and the credentials with Jeep 2.0. Untested with real accounts.

## 0.2.0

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
