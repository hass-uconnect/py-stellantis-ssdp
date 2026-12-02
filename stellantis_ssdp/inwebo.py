"""inWebo soft token: the second factor that authorizes remote commands.

The apps embed the inWebo "iwlib" library (MAC mode, version 0.2.16). A soft
token is activated once with a code received by SMS and the user's PIN, after
which it generates one-time passwords that are exchanged for the
remote-command (RCZ) token. This module implements the protocol as observed
in the app; it was written from the protocol, not derived from other
implementations.

Activation:

1. ``ActionSetup`` (mode ``activate``) returns a challenge, the factory key
   ``Kfact`` and the server key ``Kiw`` (an RSA modulus, itself OAEP-encoded
   with ``Kfact``).
2. ``ActionFinalize`` sends the PIN and the key ``Kma`` (derived from the PIN
   and the device serial) encrypted with ``Kiw``. The response holds the
   device ID and the keys ``K0``/``K1`` (AES-encrypted with ``Kma``).
3. If the response lists services to secure (``ms_n``), a random secret per
   service is sent (mode ``ms``) and kept, AES-encrypted with ``Kma``.

OTP generation: ``ActionSetup`` + ``ActionFinalize`` (mode ``otp``) return a
challenge value ``defi`` from which the OTP is derived with ``K1`` and the
service secret.

The state (:class:`SoftTokenState`) must be persisted after every call: the
server keeps a synchronization counter and rotates ``K1``. A lost state means
enrolling again.
"""

from __future__ import annotations

import hashlib
import logging
import os
import secrets
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from typing import Any

import aiohttp
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from yarl import URL

from ._http import send
from .exceptions import APIError, RemoteAuthenticationError

_LOGGER = logging.getLogger(__name__)

LIB_VERSION = "0.2.16"
HOST_VERSION = f"Generator-1.0/{LIB_VERSION}"
WEB_SERVICE_PATH = "/iwws/MAC"
LANG = "fr"
RSA_EXPONENT = 0x11
OTP_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"

# Error codes of the web service
ERRORS = {
    "NOK:VERSION": "library version not supported",
    "NOK:CODE": "wrong activation code",
    "NOK:SN": "wrong serial",
    "NOK_BLOCKED": "soft token blocked",
    "OK:BLOCKED": "soft token blocked",
    "NOK:ACCESS": "access denied",
    "NOK:STATE": "invalid state",
    "NOK:NODEVICE": "soft token unknown or deactivated",
    "NOK:NOCA": "no CA",
    "NOK:NOSRV": "no service",
    "NOK:FORBIDDEN": "forbidden (wrong PIN?)",
    "NOK:PINREUSED": "PIN reused",
    "NOK:PINREFUSED": "PIN refused",
    "NOK:TIMEOUT": "timeout",
    "NOK:URL": "wrong URL",
    "NOK:SYNCHROFAILED": "synchronization failed",
    "NOK:MAXNBTOOLS": "too many soft tokens",
}


# --- Primitives -------------------------------------------------------------


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def urlencode_value(value: str | int) -> str:
    """Encodes a query value like the library: alphanumerics are kept, spaces
    become ``+`` and other bytes ``%xx``"""

    out = []
    for b in str(value).encode():
        c = chr(b)
        if c.isascii() and c.isalnum():
            out.append(c)
        elif c == " ":
            out.append("+")
        else:
            out.append(f"%{b:02x}")

    return "".join(out)


def aes_decrypt_hex128(data_hex: str, key_hex: str) -> str:
    """AES-128-ECB decrypts hex data and returns the first 16 bytes as hex"""

    if not data_hex:
        return ""

    d = Cipher(algorithms.AES(bytes.fromhex(key_hex)), modes.ECB()).decryptor()
    return (d.update(bytes.fromhex(data_hex)) + d.finalize()).hex()[:32]


def aes_encrypt_hex(data_hex: str, key_hex: str) -> str:
    """AES-128-ECB encrypts hex data (whole blocks), returns hex"""

    if not data_hex or len(data_hex) % 32:
        return ""

    e = Cipher(algorithms.AES(bytes.fromhex(key_hex)), modes.ECB()).encryptor()
    return (e.update(bytes.fromhex(data_hex)) + e.finalize()).hex()


def _mgf1(seed: bytes, length: int) -> bytes:
    out = b"".join(
        hashlib.sha256(seed + i.to_bytes(4, "big")).digest()
        for i in range((length + 31) // 32)
    )
    return out[:length]


def _xor(a: bytes, b: bytes) -> bytes:
    return bytes(x ^ y for x, y in zip(a, b, strict=True))


def _key_size(modulus: int) -> int:
    return (modulus.bit_length() + 7) // 8


_HLEN = 32
_LHASH = hashlib.sha256(b"").digest()


def oaep_encrypt(data: bytes, modulus_hex: str, rand: Any = os.urandom) -> str:
    """RSA-OAEP (SHA-256, MGF1-SHA-256, e=17) encrypts data with a public
    modulus. Long data is split into blocks like the library does. Returns
    hex."""

    n = int(modulus_hex, 16)
    k = _key_size(n)
    chunk = k - 2 * _HLEN - 2
    if chunk <= 0:
        raise ValueError("RSA modulus too small")

    out = b""
    for i in range(0, max(len(data), 1), chunk):
        m = data[i : i + chunk]
        db = _LHASH + b"\x00" * (k - len(m) - 2 * _HLEN - 2) + b"\x01" + m
        seed = rand(_HLEN)
        masked_db = _xor(db, _mgf1(seed, k - _HLEN - 1))
        masked_seed = _xor(seed, _mgf1(masked_db, _HLEN))
        em = b"\x00" + masked_seed + masked_db
        out += pow(int.from_bytes(em, "big"), RSA_EXPONENT, n).to_bytes(k, "big")

    return out.hex()


def oaep_decode_public(data_hex: str, modulus_hex: str) -> str:
    """Decodes data that the server RSA-OAEP encoded with its private key,
    using the public modulus. Returns hex."""

    n = int(modulus_hex, 16)
    k = _key_size(n)
    raw = bytes.fromhex(data_hex)
    if not raw or len(raw) % k:
        raise ValueError("unexpected RSA block length")

    out = b""
    for i in range(0, len(raw), k):
        c = int.from_bytes(raw[i : i + k], "big")
        if c >= n:
            raise ValueError("invalid RSA block")

        em = pow(c, RSA_EXPONENT, n).to_bytes(k, "big")
        masked_seed, masked_db = em[1 : 1 + _HLEN], em[1 + _HLEN :]
        seed = _xor(masked_seed, _mgf1(masked_db, _HLEN))
        db = _xor(masked_db, _mgf1(seed, k - _HLEN - 1))

        rest = db[_HLEN:]
        sep = rest.find(b"\x01")
        if em[0] != 0 or db[:_HLEN] != _LHASH or sep < 0 or any(rest[:sep]):
            raise ValueError("OAEP decoding failed")

        out += rest[sep + 1 :]

    return out.hex()


def sha256int38(text: str) -> int:
    """The 38-bit integer the OTP is derived from"""

    d = hashlib.sha256(text.encode()).digest()
    hi = int.from_bytes(d[0:4], "big")
    lo = int.from_bytes(d[4:8], "big")
    return ((hi & 0xFFFFFFF) << 10) + (lo & 0x3FF)


def format_otp(value: int, fmt: str) -> str:
    """Formats the OTP value: ``8LC`` is 8 base-36 characters (least
    significant first), ``8C`` 8 decimal digits"""

    if fmt == "8LC":
        out = []
        for _ in range(8):
            value, digit = divmod(value, 36)
            out.append(OTP_ALPHABET[digit])
        return "".join(out)

    if fmt == "8C":
        return str(value & 0x7FFFFF).zfill(8)

    raise RemoteAuthenticationError(f"unsupported OTP format: {fmt!r}")


def rand128() -> str:
    return secrets.token_hex(16)


# --- State ------------------------------------------------------------------


@dataclass
class SoftTokenState:
    """Persistent state of an activated soft token. Keep it private: together
    with the PIN it generates valid OTPs."""

    # Device identifier (the apps use the Android ID) and host identifier
    device_id: str = field(default_factory=lambda: secrets.token_hex(8))
    host_id: str = "_"
    # Random part of the serial, set on activation
    alea: str = ""
    # Device ID assigned by the server
    id: str = ""
    # Server URL override sent by the server
    server: str = ""
    # Synchronization counter
    lastsync: int = 0
    # Factory key, an RSA modulus that decodes the server keys
    kfact: str = ""
    k0: str = ""
    k1: str = ""
    # Service IDs
    services: list[str] = field(default_factory=list)
    # Secret of each secured service, AES-encrypted with Kma
    secrets: dict[str, str] = field(default_factory=dict)
    # Message IDs to acknowledge
    acks: list[str] = field(default_factory=list)

    @property
    def serial(self) -> str:
        return f"{self.device_id[:64]}/{self.host_id[:64]}/{self.alea}"

    @property
    def activated(self) -> bool:
        return bool(self.id and self.k1 and self.secrets)

    def kma(self, pin: str) -> str:
        """Key derived from the PIN and the serial"""

        return sha256_hex(f"{pin};{self.serial}")[:32]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SoftTokenState:
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in known})

    def __repr__(self) -> str:
        return f"SoftTokenState(id={self.id!r}, activated={self.activated})"


def _proofs(
    state: SoftTokenState, challenge: str, secret: str
) -> list[tuple[str, str]]:
    prefix = f"{challenge};{state.k0};"
    return [
        ("R0", sha256_hex(prefix + state.serial)),
        ("R1", sha256_hex(prefix + state.k1)),
        ("R2", sha256_hex(prefix + secret)),
    ]


def _parse(text: str, action: str) -> dict[str, list[str]]:
    try:
        root = ET.fromstring(text)
    except ET.ParseError as err:
        raise APIError(f"inWebo {action}: invalid XML response") from err

    if root.tag != action and (found := root.find(action)) is not None:
        root = found

    out: dict[str, list[str]] = {}
    for child in root:
        out.setdefault(child.tag, []).append(child.text or "")

    return out


def _first(r: dict[str, list[str]], key: str) -> str:
    values = r.get(key)
    return values[0] if values else ""


def _int(r: dict[str, list[str]], key: str) -> int:
    try:
        return int(_first(r, key) or 0)
    except ValueError:
        return 0


def _usable_server(url: object) -> bool:
    """Whether a server address received in a response can be used. The
    requests sent to it carry the same data as those to the configured server,
    so it has to be reached over HTTPS as well."""

    # A saved state can hold anything
    if not isinstance(url, str) or not url.startswith("https://"):
        return False
    # The paths and queries of the requests are added to it
    if "?" in url or "#" in url:
        return False
    try:
        host = URL(url).host
        # As the request encodes it: an empty or too long label raises
        # UnicodeError (a ValueError) there
        return host is not None and bool(host.encode("idna"))
    except ValueError:
        return False


def _synchro(state: SoftTokenState, r: dict[str, list[str]], kma: str) -> None:
    """Applies the synchronization data of a response to the state"""

    if v := _first(r, "id"):
        state.id = v
    if (v := _first(r, "server")) and _usable_server(v):
        state.server = v
    if v := _first(r, "K0"):
        state.k0 = aes_decrypt_hex128(v, kma)
    if v := _first(r, "K1"):
        state.k1 = aes_decrypt_hex128(v, kma)
    if v := _first(r, "dK1"):
        state.k1 = sha256_hex(f"{state.k1};{v}")[:32]
    if _first(r, "s_n"):
        state.lastsync = _int(r, "Tsync")
        state.services = r.get("s_id", [])[: _int(r, "s_n")]
    if _first(r, "m_n"):
        ids = r.get("m_id", [])
        flags = r.get("m_ack", [])
        state.acks = [i for i, a in zip(ids, flags, strict=False) if a == "2"]


# --- Client -----------------------------------------------------------------


class SoftToken:
    """An inWebo soft token bound to a persisted :class:`SoftTokenState`"""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        state: SoftTokenState | None = None,
        *,
        url: str,
        mac_id: str,
        timeout: aiohttp.ClientTimeout,
        device_name: str = "py-stellantis-ssdp",
    ):
        self.state = state or SoftTokenState()
        self._session = session
        self._url = url
        self._mac_id = mac_id
        self._timeout = timeout
        self._device_name = device_name

    async def _call(
        self, action: str, mode: str, params: list[tuple[str, str | int]]
    ) -> dict[str, list[str]]:
        # A saved state may hold an address taken before it was checked
        server = self.state.server
        base = server if _usable_server(server) else self._url
        query = "&".join(
            f"{k}={urlencode_value(v)}"
            for k, v in [("action", action), ("mode", mode), *params]
        )
        url = URL(f"{base}{WEB_SERVICE_PATH}?{query}", encoded=True)

        # A redirect could send the codes and proofs to a plain HTTP address
        status, text = await send(
            self._session, "GET", url, self._timeout, allow_redirects=False
        )
        _LOGGER.debug("inWebo %s/%s: HTTP %s", action, mode, status)

        if status != 200:
            raise APIError(f"inWebo {action}/{mode}: HTTP {status}", status=status)

        r = _parse(text, action)
        err = _first(r, "err")
        if err != "OK":
            reason = ERRORS.get(err, err or "no status")
            raise RemoteAuthenticationError(f"inWebo {action}/{mode}: {reason} ({err})")

        return r

    def _common(self) -> list[tuple[str, str | int]]:
        return [
            ("id", self.state.id),
            ("macid", self._mac_id),
            ("lastsync", self.state.lastsync),
        ]

    async def _setup(
        self, mode: str, params: list[tuple[str, str | int]]
    ) -> dict[str, list[str]]:
        r = await self._call(
            "ActionSetup",
            mode,
            [*self._common(), ("version", HOST_VERSION), *params],
        )

        if v := _first(r, "Kfact"):
            self.state.kfact = v

        return r

    async def _finalize(
        self,
        mode: str,
        challenge: str,
        secret: str,
        params: list[tuple[str, str | int]],
    ) -> dict[str, list[str]]:
        ack = "".join(f"{a}:" for a in self.state.acks)
        return await self._call(
            "ActionFinalize",
            mode,
            [
                *self._common(),
                ("version", HOST_VERSION),
                ("lang", LANG),
                *_proofs(self.state, challenge, secret),
                ("ack", ack),
                *params,
            ],
        )

    async def activate(self, code: str, pin: str) -> None:
        """Activates the soft token with the code received by SMS and the PIN.

        On failure the state is left as it was, so it can be retried.
        """

        if not code or not pin:
            raise ValueError("activation code and PIN are required")

        backup = SoftTokenState.from_dict(self.state.to_dict())
        self.state = SoftTokenState(device_id=backup.device_id, host_id=backup.host_id)

        try:
            await self._activate(code, pin)
        except BaseException:
            self.state = backup
            raise

        if not self.state.activated:
            self.state = backup
            raise RemoteAuthenticationError(
                "inWebo activation did not complete (no service secret)"
            )

    async def _activate(self, code: str, pin: str) -> None:
        st = self.state

        r = await self._setup("activate", [("code", code)])
        challenge = _first(r, "challenge")
        if not st.kfact or not _first(r, "Kiw"):
            raise RemoteAuthenticationError("inWebo activation: no server key")
        kiw = oaep_decode_public(_first(r, "Kiw"), st.kfact)

        st.alea = rand128()
        kma = st.kma(pin)

        r = await self._finalize(
            "activate",
            challenge,
            "",
            [
                ("serial", st.serial),
                ("code", code),
                ("Kma", oaep_encrypt(bytes.fromhex(kma), kiw)),
                ("pin", oaep_encrypt(pin.encode(), kiw)),
                ("name", self._device_name),
            ],
        )
        _synchro(st, r, kma)

        count = _int(r, "ms_n")
        if count <= 0:
            return

        # Secure the services with random secrets
        challenge = _first(r, "challenge")
        ids = r.get("ms_id", [])
        keys = r.get("ms_key", [])
        if len(ids) < count or len(keys) < count:
            raise RemoteAuthenticationError(
                "inWebo activation: incomplete service list"
            )

        params: list[tuple[str, str | int]] = [("ms_n", count)]
        for i in range(count):
            secret = rand128()
            service_key = oaep_decode_public(keys[i], st.kfact)
            st.secrets[ids[i]] = aes_encrypt_hex(secret, kma)
            params += [
                (f"ms_id{i}", ids[i]),
                (f"ms_val{i}", oaep_encrypt(bytes.fromhex(secret), service_key)),
            ]

        r = await self._call(
            "ActionFinalize",
            "ms",
            [*self._common(), *_proofs(st, challenge, pin), *params],
        )
        _synchro(st, r, kma)

    def _service(self) -> str:
        for sid in self.state.services:
            if sid in self.state.secrets:
                return sid

        if self.state.secrets:
            return next(iter(self.state.secrets))

        raise RemoteAuthenticationError("the soft token is not activated")

    async def generate_otp(self, pin: str) -> str:
        """Generates a one-time password. The state changes even if this fails
        after the first request, so it must be persisted in any case."""

        if not self.state.activated:
            raise RemoteAuthenticationError("the soft token is not activated")

        st = self.state
        sid = self._service()
        kma = st.kma(pin)

        r = await self._setup("otp", [("sid", sid)])
        challenge = _first(r, "challenge")

        r = await self._finalize("otp", challenge, pin, [("sid", sid), ("keytype", 0)])
        _synchro(st, r, kma)

        defi = _int(r, "defi")
        secret = st.secrets[sid]
        if defi > 0:
            secret = aes_decrypt_hex128(secret, kma)

        return format_otp(sha256int38(f"{st.k1}:{defi}:{secret}"), _first(r, "format"))
