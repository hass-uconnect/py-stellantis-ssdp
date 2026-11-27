# Stellantis SSDP API notes

These notes come from the Jeep® 2.0 Android app
(`com.stellantis.mobile.app.space.jeep.emea` 02.11.26100600, 2026-11-23) and from
the scripts attached to [hass-uconnect#150](https://github.com/hass-uconnect/hass-uconnect/issues/150),
which were tested against a Jeep Compass PHEV MY2026.

## The app

The app is the Kotlin "SPACE" codebase. The new Peugeot, Citroën and Opel apps use
the same code (`com.stellantis.mobile.app.space.{peugeot,citroen,opel}`). It
bundles three backends under `com.inetpsa.pims.features`:

| Package | Backend | Used by |
| --- | --- | --- |
| `xf` | ex-FCA Uconnect (Gigya + Cognito, `channels.sdpr-01.fcagcv.com`) | older Jeeps, see [py-uconnect](https://github.com/hass-uconnect/py-uconnect) |
| `xp` | ex-PSA `api.groupe-psa.com/connectedcar/v4` + MQTT `mwa.mpsa.com:8885` | Peugeot, Citroën, DS, Opel |
| `st` | **SSDP** (`apic-token-eu.ssdp.stellantis.com`) | STLA platform cars, e.g. Compass MY2026; this library |

The client IDs and secrets are plain text in
`assets/raw-fr-rFR/prod_je_parameters.json`: `clpClientId`, `cvsClientId`/`cvsSecret`,
`ssdpClientId`/`ssdpClientSecret` and `inweboAccessId`. Most of the other values in
that file are left over from Opel and point to preprod.

## Brands

All the SPACE ("2.0") apps share the login client
(`0fb84b09-0201-445c-a2f3-25b03cf02aa5`). AM accepts its redirect URI
`sp4<code>://oauth2redirect/` for the brand codes je, ap, ac, ds, op, vx, la, ft, ar,
ma, rm and dg, and answers HTTP 400 for others. Every
`<brand>.identity.stellantis.com` login page exists. The token endpoint authenticates
that client with the CVS secret, so the secret is shared too. The app's
`SdkConfigDataSourceImp` takes the CVS, SSDP and inWebo credentials from built-in
values (encrypted with XTN SEAP) common to all the apps, unless the build is
`XP_MIGRATION` and the parameters file has them (the Jeep app's file does).

The library has the brands with a published SPACE app:

| Brand | Code | Login page | App |
| --- | --- | --- | --- |
| `JEEP_EU` | JE | jeep.identity.stellantis.com | `com.stellantis.mobile.app.space.jeep.emea` |
| `PEUGEOT_EU` | AP | peugeot.identity.stellantis.com | `com.stellantis.mobile.app.space.peugeot` |
| `CITROEN_EU` | AC | citroen.identity.stellantis.com | `com.stellantis.mobile.app.space.citroen` |
| `OPEL_EU` | OP | opel.identity.stellantis.com | `com.stellantis.mobile.app.space.opel` |
| `VAUXHALL_EU` | VX | vauxhall.identity.stellantis.com | `com.stellantis.mobile.app.space.vauxhall` |
| `LANCIA_EU` | LA | lancia.identity.stellantis.com | `com.stellantis.mobile.app.space.lancia` |

`applicationName` is `myJeep` in the Jeep app. The value for the other brands is a
guess (`my<Brand>`); the login page only uses it for display. A login with a made-up
account reached `accounts.login` for every brand. Only Jeep has been used with a real
account.

It is not known whether `/accounts/vehicles` lists all the vehicles of the account
(the login is one Stellantis account across the brands) or only those of the brand
used to log in.

## Login

There is no password grant: the app runs an OAuth2 authorization code + PKCE flow
in a browser. A client can either replay what the browser does with the email and
password (`stellantis_ssdp.password_login`, below) or let the user log in with a
real browser and paste the final redirect URL (`login_request` + `exchange_code`).

```
GET https://idpcvs.stellantis.com/am/oauth2/authorize
    ?client_id=0fb84b09-0201-445c-a2f3-25b03cf02aa5
    &response_type=code&redirect_uri=sp4je://oauth2redirect/
    &scope=openid profile email implied_consent
    &code_challenge=…&code_challenge_method=S256
    &brand=JE&locale=nl-NL&child_api_key=4_RW75yLP747IEThatXNdPhg
    &applicationName=myJeep&state=…&prompt=login
```

The flow ends on `sp4je://oauth2redirect/?code=…&state=…`. The code is exchanged at
`POST /am/oauth2/access_token`, using HTTP Basic `clpClientId:cvsSecret` and form
`grant_type=authorization_code, code, code_verifier, redirect_uri`. The response has
`access_token` (3599 s), `refresh_token` and `id_token`. The refresh uses
`grant_type=refresh_token`. The lifetime of the refresh token is unknown.

AM rejects unknown client IDs and redirect URIs with HTTP 400 straight away.

### Login with email and password

The reporter of hass-uconnect#150 (lonkhuijzen) worked out this sequence and tested
it end to end. The library follows every redirect itself and only to Stellantis
hosts. It keeps the cookies per login, parsing each `Set-Cookie` header on its own,
because AM sets the same cookie name more than once and aiohttp 3.11 kept only one.

1. `GET /am/oauth2/authorize?…` (above) redirects to
   `/am/UI/Login?realm=…&goto=<authorize URL>` and then to the XUI. Keep `goto`.
2. `POST /am/json/authenticate?realm=/clientsB2CStellantis&goto=…` with body `{}` and
   headers `Accept-API-Version: resource=2.0, protocol=1.0`,
   `X-Requested-With: XMLHttpRequest`. The auth tree "OAuth2" returns an `authId`
   and a `RedirectCallback` to the **Central Login Page**:
   `https://identity.stellantis.com/oidc/op/v1.0/4_RW75…/authorize?client_id=PkT05MF6p2I_eeAnQJzOvF46&redirect_uri=https://idpcvs.stellantis.com/am/oauth2c/OAuthProxy.jsp&…`.
3. `GET` that page. It is a single-page app (`/html-configs.js`,
   `/authorize-script.js`) that only forwards to Gigya.
4. `GET https://loginglobal.stellantis.com/oidc/op/v1.0/4_RW75…/authorize` with
   `prompt=login` and the `client_id`, `scope`, `redirect_uri`, `response_type`
   and `state` of the CLP URL. It redirects to
   `https://identity.stellantis.com/proxy-page?context=…&client_id=…&mode=forceLogin`.
   `loginglobal.stellantis.com` is the Gigya **global site** (parent API key
   `4_RW75yLP747IEThatXNdPhg`). The CLP brand map covers every Stellantis brand
   (je, ft, ar, la, ab, ma, rm, dg, ap, ac, ds, op, vx).
5. `GET …/contextData?oidc_context&client_id&sdk=js_&sdkBuild=0&mode=login` must
   return `errorCode 0`. Its `mappedApiKey`, if any, replaces the API key from here
   on.
6. `GET https://loginglobal.stellantis.com/socialize.getIDs?APIKey&includeTicket=true&pageURL=https://jeep.identity.stellantis.com/&sdk=js_latest&format=json`,
   with `Origin` and `Referer` set to the brand's login page. It returns `gmid`,
   `ucid` and `gmidTicket`. No account is needed for this call.
7. `POST …/accounts.login` with form fields
   `APIKey, loginID, password, targetEnv=jssdk, gmid, ucid, format=json` (same
   `Origin`/`Referer`). It returns `sessionInfo.login_token`. Wrong credentials give
   `errorCode 403042`.
8. `GET …/oidc/op/v1.0/4_RW75…/authorize/continue?context&login_token&client_id&gmidTicket`
   returns a 302 to AM's `/am/oauth2c/OAuthProxy.jsp?code=…&state=…`.
9. Following that: `OAuthProxy.jsp` 302 → `/am` 302 → `/am/?<callback parameters>`
   200 (the XUI). Request `/am/UI/Login?<the same parameters>` too, which redirects
   to `/am/XUI/` 200.
10. `POST /am/json/authenticate?<callback parameters>` with body `{"authId": …}`
    resumes the auth tree and returns `tokenId`.
11. `GET /am/json/serverinfo/*` returns `cookieName` (`CVSCookie`; no session
    needed). Set it to the `tokenId` for the AM host.
12. `GET` the `goto` URL from step 1. AM now redirects to
    `sp4je://oauth2redirect/?code=…&state=…`.

Steps 1–7 were checked live with a made-up account: `accounts.login` answers
`403042`. The whole sequence was tested by the reporter with a real account.

## SSDP gateway

Base URL: `https://apic-token-eu.ssdp.stellantis.com/iov-prod/extra/apim-customer/apim-b2c/v1`

Headers sent with every request:

```
Authorization: Bearer <access token>
user-id: <sub of the id_token>
token-type: CVSToken            (RCZToken for remote commands)
token-subtype: SSDP
x-introspect-realm: clientsB2CStellantis
X-IBM-Client-Id: <ssdpClientId>
X-IBM-Client-Secret: <ssdpClientSecret>
```

| Method | Path | Token | Notes |
| --- | --- | --- | --- |
| GET | `/accounts/vehicles` | CVS | `_embedded.vehicles[]` with `vin`, `brandCode`, `familyCode`, `fuelType` |
| GET | `/accounts/vehicles/{vin}/telemetries/latest` | CVS | see below |
| GET | `/accounts/vehicles/{vin}/trips` | CVS | HAL paging: `_embedded.trips[]`, `_links.next.href`, `currentPage`, `totalPage` |
| GET | `/accounts/vehicles/{vin}/charging/sessions` | CVS | |
| GET | `/accounts/channels` | CVS | `_embedded.channels[]`; the remote channel has `subscribe.label = pims_channel_SSDP_<VIN>`, `"Remote"` in `subscribe.type`, `status = Running` |
| POST | `/accounts/vehicles/{vin}/channels/{channel}/remotes` | RCZ | remote command → 202 `{remoteActionId, statusTimeout, type}` |
| GET | `/accounts/vehicles/{vin}/channels/{channel}/remotes/{remoteActionId}` | RCZ | `Accept: application/hal+json` → `{remoteActionId, type, status, failureCause, remote}` |

The app also creates `/monitors` and `/callbacks/` for push notifications. The
library does not use them.

### Telemetry

Response DTOs are in `com.inetpsa.pims.features.st.remotes.network.responses.status`.
Top level: `createdAt`, `updatedAt`, `vehicle`, `privacy.state`,
`environment.{luminosity.day, air}`. `vehicle` includes:

- `ignition.type`: `Stop`, `StartUp`, …
- `location`: GeoJSON Point `[lon, lat]`, plus `properties.fixStatus`
- `energies[]`, with `type` = `Fuel` or `Electric`, `level` (%) and `autonomy` (km).
  Electric energies add `extension.electric.{battery.{health, load, temperature},
  charging.{plugged, status, remainingTime, chargingMode, settings.{chargeLimit,
  chargePreferenceRate, chargingMode}}}`.
- `doorsState.lockedState[]` (`Unlocked`, `Locked`, `SuperLocked`, plus extra flags
  such as `RearDoorsLocked`) and `doorsState.opening[{identifier, state}]`.
  Identifiers: `Driver`, `Passenger`, `RearLeft`, `RearRight`, `Trunk`,
  `RearWindow`, `RoofWindow`, `HoodDoor`. States: `Open`, `Closed`.
- `preconditioning.airConditioning.{status, programs[], startingCause, failureCause}`.
  `status` is one of `Enabled`, `Disabled`, `Finished`, `Failure`.
- `battery`, the 12 V battery: `{voltage, residual}`. The example has
  `voltage: 93.0, residual: 13.83`, so `voltage` looks like a percentage, but this
  is not confirmed.
- `odometer.mileage`, `kinetic.{speed, moving}`,
  `maintenance.{daysBeforeMaintenance, mileageBeforeMaintenance}`,
  `tyreState.states[{id, status}]`, `alarm.status.activation`, `powerTrain`,
  `wipingBlades`, `adas`, …

Charging `status` is one of `Disconnected`, `InProgress`, `Failure`, `Stopped`,
`Finished`.

## Remote commands

### Authorization (RCZ token)

Remote commands need a second token. The ex-PSA API
(`https://api.groupe-psa.com`) issues it. Requests there use the query
`client_id=<cvsClientId>&locale=…` and the headers `Authorization: Bearer <CVS
access token>` and `x-introspect-realm`.

1. `POST /applications/cvs/v4/mobile/smsCode` sends an SMS with an activation code
   to the account's trusted phone.

   Alternative: `POST /applications/cvs/v4/mobile/trustedPhoneNumber/check` with the
   header `otp: <sms code>` and body `{mobile_phone, sms_code}` returns an
   `activation_code`.
2. The inWebo soft token is activated with that code and the user's PIN (see below).
3. `POST /connectedcar/v4/virtualkey/remoteaccess/token` with
   `{"grant_type": "password", "password": <OTP>}` returns the RCZ token (899 s) and
   a refresh token.
4. Later renewals send `{"grant_type": "refresh_token", "refresh_token": …}` to the
   same endpoint. The refresh token's lifetime is unknown. Other projects assume
   about 3 days for the ex-PSA MQTT token. OTP generation is reportedly limited to
   about 6 per day.

### Request bodies

`{"label": "remote_<action>_<channel>_<vin>", "action": {…}}`. Payloads come from
`features.st.remotes.network.requests.body` and `actions.remote.*Action`:

| Command | action (label) | payload |
| --- | --- | --- |
| lock / unlock doors | `locking` | `{"locking": {"state": "lock"\|"unlock", "component": "Door"}}` |
| lock / unlock trunk | `locking` | `{"locking": {"state": …, "component": "Trunk"}}` |
| horn | `horn` | `{"horn": {"state": "Activated"}}` |
| lights | `lights` | `{"lights": {"state": "Activated"}}` |
| engine on/off | `ignition` | `{"ignition": {"state": "Activated"\|"Unactivated"}}` |
| wake up (deep refresh) | `wakeUp` | `{"wakeup": {"action": "Wakeup"}}` |
| locate | `vehicleFinder` | `{"vehicleFinder": {"action": "GetPresentLocation"}}` |
| preconditioning on/off | `preconditioning` | `{"preconditioning": {"airConditioning": {"immediate": true\|false}}}` |
| climate schedule | `scheduling` | `{"preconditioning": {"airConditioning": {"programs": [{slot, enabled, start: "PT7H15M", occurrence: {day: ["Mon", …]}}]}}}` |
| charge now | `charging` | `{"charging": {"charge": {"deferred": {"start": {"immediate": true}}}}}` |
| deferred charge | `deferred` | `{"charging": {"charge": {"deferred": {"start": {"startTime": …}}}}}` |
| charge settings | `charging` | `{"charging": {"charge": {"settings": {"chargePreferenceRate": …, "chargeLimit": "80"}}}}` |
| charge schedule | `scheduling` | `{"charging": {"charge": {"programs": [{slot, enabled, start, end, chargeType, occurrence, …}]}}}` |
| send to navigation | `navigation` | `{"navigation": {"positions": [{"geometry": {"coordinates": [lon, lat], "type": "Point"}}]}}` |

Tested on a car by the issue reporter: horn (with this library), preconditioning
on/off, lock, unlock and lights (with their own scripts). The others are untested.

### Result

Poll `GET …/remotes/{remoteActionId}` until `status` is `Success` or `Failed`.
`Failed` with `failureCause = AlreadyDone` counts as success. For climate and
charging commands, the app also treats `Failed` without a cause
(`NoFailureCauseReturned`, `UnknownFailureCauseReturned`) as success.
Intermediate statuses include `Accepted`, `SentToVehicle`, `WakingUpVehicle` and
`CheckingVehicle`. The app's own timeout per polling step is 15 s.

Failure causes include `VehicleConnectionTimeout`, `DoorsOpen`, `VehicleInUse`,
`TooManyRequestSent`, `TooManyWakeUpsOverMonth`,
`NotPossibleDueToVehicleBatteryLevel`, `NotPossibleDueToVehiclePrivacyLevel`,
`SameActionInProgress`, `MissingRights`, `CidInside` and `VehicleIsNotLocked`.

## inWebo soft token

The app embeds `com.inwebo.iwlib` 0.2.16 in "MAC" mode. Web service:
`https://otp.mpsa.com/iwws/MAC?action=<ActionSetup|ActionFinalize>&mode=…`. The XML
responses carry `err=OK` or `NOK:*`. The `macid` value is `inweboAccessId`. The
version string is `Generator-1.0/0.2.16` and the language is `fr`. Query values are
encoded with alphanumerics kept, spaces as `+` and everything else as `%xx`.

Notation:
- `serial = <device id>/_/<alea>`, where alea is 128 random bits
- `Kma = sha256("<pin>;<serial>")[:32 hex]`
- RSA uses e = 17 with OAEP (SHA-256, MGF1-SHA-256)
- AES is AES-128-ECB, and decrypted values are cut to 16 bytes

**Activation**

1. `ActionSetup` (mode `activate`): params `id, macid, lastsync, version, code`. The
   response has `challenge`, `Kfact` (an RSA modulus) and `Kiw`, which is the server
   modulus OAEP-encoded with Kfact's private key. Decode it with Kfact.
2. `ActionFinalize` (mode `activate`): params `id, macid, lastsync, version, lang`,
   then `R0 = sha256(C;K0;serial)`, `R1 = sha256(C;K0;K1)`, `R2 = sha256(C;K0;"")`
   (K0 and K1 are still empty), `ack`, `serial`, `code`, `Kma = OAEP_Kiw(Kma)`,
   `pin = OAEP_Kiw(pin)` and `name`.

   The response holds `id`, `K0` and `K1` (both AES(Kma)), `Tsync`, `s_n`,
   `s_id[]`, an optional `server` URL override and optional `dK1`. With `dK1`,
   `K1 = sha256("K1;dK1")[:32]`. If `ms_n > 0`, it also has `ms_id[]`, `ms_key[]`
   (OAEP-encoded with Kfact) and a new `challenge`.
3. `ActionFinalize` (mode `ms`): params `id, macid, lastsync`, then
   `R0/R1/R2 = sha256(C;K0;serial|K1|pin)`, `ms_n`, `ms_id<i>` and
   `ms_val<i> = OAEP_ms_key(secret_i)`. Each `secret_i` is 128 random bits; the
   client keeps it as `AES(Kma)`.

**OTP**

1. `ActionSetup` (mode `otp`) with param `sid` returns a `challenge`.
2. `ActionFinalize` (mode `otp`) sends `R0/R1/R2 = sha256(C;K0;serial|K1|pin)`,
   `sid` and `keytype=0`. The response gives sync data (`dK1`), `defi` and `format`.
3. Compute the OTP:
   - `secret = AES⁻¹(Kma, stored)` if `defi > 0`, otherwise the stored value.
   - `v = sha256int38("K1:defi:secret")`, where
     `sha256int38 = ((bytes0-3 & 0xFFFFFFF) << 10) + (bytes4-7 & 0x3FF)`.
   - Format `8LC` is 8 base-36 characters (`a–z0–9`), least significant first.
     Format `8C` is `v & 0x7FFFFF` as 8 decimal digits.

Two differences from the issue's script, which follows older community code:
- That script stops encoding at the most significant non-zero digit instead of
  always emitting 8 characters.
- That script sends `R2 = sha256(C;K0;"")` for OTPs, while the app sends the PIN.

The library does what the app does.

## Open questions

- The refresh-token lifetimes of the CVS and RCZ tokens.
- Whether Gigya ever asks for a captcha or a second factor during the email and
  password login (not seen so far).
- Whether the other brands work with real accounts (same login client and
  credentials, untested), and whether `/accounts/vehicles` is filtered by brand.
- The exact format of the charge settings and schedule values.
- How the untested remote commands (engine, charging, schedules, navigation…)
  behave on a real car.
