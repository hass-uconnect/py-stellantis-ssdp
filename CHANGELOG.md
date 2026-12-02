# Changelog

## Unreleased

- `SSDPConnectionError` only holds the request URL without its query or
  fragment and the class of the error, with the system, resolver or TLS error
  when the connection failed, and no longer chains that error. The query
  carried the activation code and the proofs of the soft token requests, and
  the login token of the login, and some aiohttp errors the URL or the
  request headers with the access token, into the logs of the applications.
- Telemetry numbers sent as `NaN`, infinite or too large for a float are read
  as missing, they made `Client.refresh()` fail with a `ValueError` or
  `OverflowError`. A timestamp without a time zone is read as UTC.
- The soft token only follows a server address sent by the server if it is
  a valid `https://` one without a query or fragment, and no redirects. Any
  address was taken, and kept in the state, and a redirect to a plain HTTP
  address was followed.
- A token lifetime (`expires_in`) of `NaN` or infinite is read as expired,
  like one that is not a number, and one over a year is cut to a year: they
  made token renewals fail with a `ValueError` or `OverflowError`. A negative
  one still counts as expired.
- The password login and token renewals no longer raise `AuthenticationError`
  for what another password would not fix: only what the login site answers to
  the email and password, and HTTP 400 or 401 of the token endpoint to a
  renewal, still do. A rate limit (also Gigya's), a server error reported by
  Gigya, an unexpected redirect or page, a failed code exchange after the
  password was accepted and a token answer without a token, or with an empty
  one, raise `APIError`, like HTTP 5xx already did: they do not go away with
  another password. Before, a token renewal answered with HTTP 429 started a
  password login, and applications took its failure for a wrong password
  (hass-uconnect stops polling and asks to re-authenticate). Likewise, a rate
  limit of the remote token endpoint, or an answer of it without a token, no
  longer raises `RemoteAuthenticationError`, which dropped the remote refresh
  token and used a one-time password. `Client.command()` only takes an HTTP
  400 or 404 of the command itself for a replaced channel, not one of a
  request on the way, such as a token renewal.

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
