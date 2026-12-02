"""Tests of the inWebo soft token against a fake server.

The fake server implements the server side of the protocol as the client
expects it: it checks the proofs and the encrypted values, and computes the
expected OTP independently. RSA keys with the protocol's exponent (17) are
generated once; the server-side OAEP blocks are built with the padding of the
``cryptography`` package, not with the code under test.
"""

from __future__ import annotations

import hashlib
import math
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from types import TracebackType
from typing import Any

import aiohttp
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from multidict import CIMultiDict, CIMultiDictProxy
from yarl import URL

from stellantis_ssdp import inwebo
from stellantis_ssdp.exceptions import RemoteAuthenticationError
from stellantis_ssdp.inwebo import SoftToken, SoftTokenState

OAEP = padding.OAEP(
    mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None
)

MAC_ID = "MACID"
CODE = "123456"
PIN = "2580"
SERVICE = "svc-1"


@dataclass(frozen=True)
class Key:
    n: int
    d: int
    private: rsa.RSAPrivateKey

    @property
    def n_hex(self) -> str:
        return f"{self.n:x}"

    @property
    def size(self) -> int:
        return (self.n.bit_length() + 7) // 8


@cache
def make_key(index: int, bits: int = 2048) -> Key:
    """An RSA key with e=17 (index only distinguishes cached keys)"""

    while True:
        nums = rsa.generate_private_key(65537, bits).private_numbers()
        p, q = nums.p, nums.q
        lam = math.lcm(p - 1, q - 1)
        if math.gcd(17, lam) != 1:
            continue

        d = pow(17, -1, lam)
        private = rsa.RSAPrivateNumbers(
            p=p,
            q=q,
            d=d,
            dmp1=rsa.rsa_crt_dmp1(d, p),
            dmq1=rsa.rsa_crt_dmq1(d, q),
            iqmp=rsa.rsa_crt_iqmp(p, q),
            public_numbers=rsa.RSAPublicNumbers(17, p * q),
        ).private_key()
        return Key(n=p * q, d=d, private=private)


def server_encode(data: bytes, key: Key) -> str:
    """What the server sends: OAEP blocks "encrypted" with the private key"""

    chunk = key.size - 2 * 32 - 2
    out = b""
    for i in range(0, len(data), chunk):
        c = key.private.public_key().encrypt(data[i : i + chunk], OAEP)
        em = pow(int.from_bytes(c, "big"), key.d, key.n)
        out += pow(em, key.d, key.n).to_bytes(key.size, "big")

    return out.hex()


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def aes_enc(data_hex: str, key_hex: str) -> str:
    return inwebo.aes_encrypt_hex(data_hex, key_hex)


# --- Primitives --------------------------------------------------------------


def test_urlencode_value() -> None:
    assert inwebo.urlencode_value("aZ09") == "aZ09"
    assert inwebo.urlencode_value("a b/c:_") == "a+b%2fc%3a%5f"
    assert inwebo.urlencode_value(12) == "12"


def test_format_otp() -> None:
    assert inwebo.format_otp(0, "8LC") == "aaaaaaaa"
    # Least significant digit first, always 8 characters
    assert inwebo.format_otp(1, "8LC") == "baaaaaaa"
    assert inwebo.format_otp(36, "8LC") == "abaaaaaa"
    assert inwebo.format_otp(35, "8LC") == "9aaaaaaa"
    assert inwebo.format_otp(12345, "8C") == "00012345"
    assert inwebo.format_otp(0x7FFFFF + 1 + 7, "8C") == "00000007"
    with pytest.raises(RemoteAuthenticationError):
        inwebo.format_otp(1, "6C")


def test_sha256int38() -> None:
    for text in ("", "abc", "k1:42:secret"):
        v = int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "big")
        expected = (((v >> 32) & 0xFFFFFFF) << 10) | (v & 0x3FF)
        assert inwebo.sha256int38(text) == expected
        assert inwebo.sha256int38(text) < 2**38


def test_aes() -> None:
    key = secrets.token_hex(16)
    data = secrets.token_hex(16)
    enc = inwebo.aes_encrypt_hex(data, key)
    assert enc != data and len(enc) == 32
    assert inwebo.aes_decrypt_hex128(enc, key) == data

    # Only the first block is returned
    two = inwebo.aes_encrypt_hex(data + secrets.token_hex(16), key)
    assert inwebo.aes_decrypt_hex128(two, key) == data

    assert inwebo.aes_encrypt_hex("abc", key) == ""
    assert inwebo.aes_decrypt_hex128("", key) == ""


def test_oaep_encrypt() -> None:
    key = make_key(0)
    data = secrets.token_bytes(16)

    enc = bytes.fromhex(inwebo.oaep_encrypt(data, key.n_hex))
    assert len(enc) == key.size
    assert key.private.decrypt(enc, OAEP) == data

    # Randomized
    assert inwebo.oaep_encrypt(data, key.n_hex) != inwebo.oaep_encrypt(data, key.n_hex)

    # Long data is split into blocks
    long = secrets.token_bytes(key.size)
    enc = bytes.fromhex(inwebo.oaep_encrypt(long, key.n_hex))
    blocks = [enc[i : i + key.size] for i in range(0, len(enc), key.size)]
    assert len(blocks) == 2
    assert b"".join(key.private.decrypt(b, OAEP) for b in blocks) == long


def test_oaep_decode_public() -> None:
    key = make_key(0)
    data = secrets.token_bytes(300)  # two blocks

    assert inwebo.oaep_decode_public(server_encode(data, key), key.n_hex) == data.hex()

    with pytest.raises(ValueError):
        inwebo.oaep_decode_public("00" * 10, key.n_hex)

    # Garbage does not decode
    with pytest.raises(ValueError):
        inwebo.oaep_decode_public("01" * key.size, key.n_hex)


def test_state() -> None:
    st = SoftTokenState(device_id="dev", alea="ab")
    assert st.serial == "dev/_/ab"
    assert st.kma("1234") == sha("1234;dev/_/ab")[:32]
    assert not st.activated

    st2 = SoftTokenState.from_dict(st.to_dict() | {"unknown": 1})
    assert st2 == st
    assert "secrets" not in repr(st)


# --- Protocol ------------------------------------------------------------------


class FakeServer:
    """The server side of the inWebo MAC web service"""

    def __init__(self) -> None:
        self.factory = make_key(0)
        self.kiw = make_key(1)
        self.service = make_key(2)

        self.challenge = ""
        self.id = ""
        self.serial = ""
        self.kma = ""
        self.pin = ""
        self.k0 = ""
        self.k1 = ""
        self.tsync = 0
        self.secret = ""
        self.expected_otp = ""
        self.calls: list[dict[str, str]] = []
        self.fail: str | None = None

    def _challenge(self) -> str:
        self.challenge = secrets.token_hex(8)
        return self.challenge

    def _check(self, q: dict[str, str], secret: str) -> None:
        prefix = f"{self.challenge};{self.k0};"
        assert q["R0"] == sha(prefix + self.serial)
        assert q["R1"] == sha(prefix + self.k1)
        if q["R2"] != sha(prefix + secret):
            raise PermissionError

    @staticmethod
    def _xml(action: str, **fields: str | int | list[str]) -> str:
        body = "".join(
            "".join(f"<{k}>{x}</{k}>" for x in v)
            if isinstance(v, list)
            else f"<{k}>{v}</{k}>"
            for k, v in fields.items()
        )
        return f'<?xml version="1.0"?><{action}>{body}</{action}>'

    def handle(self, url: URL) -> str:
        q = dict(url.query)
        self.calls.append(q)
        action, mode = q["action"], q["mode"]
        assert url.path == "/iwws/MAC"
        assert q["macid"] == MAC_ID

        if self.fail:
            return self._xml(action, err=self.fail)

        try:
            return self._handle(action, mode, q)
        except PermissionError:
            return self._xml(action, err="NOK:FORBIDDEN")

    def _handle(self, action: str, mode: str, q: dict[str, str]) -> str:
        if (action, mode) == ("ActionSetup", "activate"):
            assert q["version"] == "Generator-1.0/0.2.16"
            if q["code"] != CODE:
                return self._xml(action, err="NOK:CODE")
            kiw = server_encode(self.kiw.n.to_bytes(self.kiw.size, "big"), self.factory)
            return self._xml(
                action,
                err="OK",
                challenge=self._challenge(),
                Kfact=self.factory.n_hex,
                Kiw=kiw,
                pinmode=1,
            )

        if (action, mode) == ("ActionFinalize", "activate"):
            assert q["code"] == CODE and q["lang"] == "fr"
            self.serial = q["serial"]
            self.kma = self.kiw.private.decrypt(bytes.fromhex(q["Kma"]), OAEP).hex()
            self.pin = self.kiw.private.decrypt(bytes.fromhex(q["pin"]), OAEP).decode()
            assert self.kma == sha(f"{self.pin};{self.serial}")[:32]
            self._check(q, "")

            self.id = "DEVICE-1"
            self.k0 = secrets.token_hex(16)
            self.k1 = secrets.token_hex(16)
            self.tsync = 5
            ms_key = server_encode(
                self.service.n.to_bytes(self.service.size, "big"), self.factory
            )
            return self._xml(
                action,
                err="OK",
                id=self.id,
                K0=aes_enc(self.k0, self.kma),
                K1=aes_enc(self.k1, self.kma),
                Tsync=self.tsync,
                s_n=1,
                s_id=[SERVICE],
                s_name=["Remote"],
                ms_n=1,
                ms_id=[SERVICE],
                ms_key=[ms_key],
                challenge=self._challenge(),
            )

        if (action, mode) == ("ActionFinalize", "ms"):
            assert q["id"] == self.id and q["lastsync"] == str(self.tsync)
            assert q["ms_n"] == "1" and q["ms_id0"] == SERVICE
            self._check(q, self.pin)
            self.secret = self.service.private.decrypt(
                bytes.fromhex(q["ms_val0"]), OAEP
            ).hex()
            return self._xml(action, err="OK")

        if (action, mode) == ("ActionSetup", "otp"):
            assert q["id"] == self.id and q["sid"] == SERVICE
            return self._xml(action, err="OK", challenge=self._challenge())

        if (action, mode) == ("ActionFinalize", "otp"):
            assert q["sid"] == SERVICE and q["keytype"] == "0"
            self._check(q, self.pin)
            dk1 = secrets.token_hex(8)
            self.k1 = sha(f"{self.k1};{dk1}")[:32]
            defi = 4242
            self.expected_otp = inwebo.format_otp(
                inwebo.sha256int38(f"{self.k1}:{defi}:{self.secret}"), "8LC"
            )
            return self._xml(action, err="OK", dK1=dk1, defi=defi, format="8LC")

        raise AssertionError(f"unexpected {action}/{mode}")


class _Response:
    def __init__(self, text: str):
        self.status = 200
        self._text = text
        self.headers: CIMultiDictProxy[str] = CIMultiDictProxy(CIMultiDict())

    async def text(self) -> str:
        return self._text

    async def __aenter__(self) -> _Response:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        pass


class FakeSession:
    def __init__(self, handler: Callable[[URL], str]):
        self.handler = handler

    def request(self, method: str, url: URL, **kwargs: Any) -> _Response:
        assert method == "GET"
        assert kwargs["allow_redirects"] is False
        return _Response(self.handler(url))


@pytest.fixture(scope="module")
def keys() -> None:
    # Generate the keys once for the module
    for i in range(3):
        make_key(i)


def soft_token(server: FakeServer, state: SoftTokenState | None = None) -> SoftToken:
    return SoftToken(
        FakeSession(server.handle),  # type: ignore[arg-type]
        state,
        url="https://otp.example",
        mac_id=MAC_ID,
        timeout=aiohttp.ClientTimeout(total=5),
    )


@pytest.mark.usefixtures("keys")
async def test_activate_and_generate_otp() -> None:
    server = FakeServer()
    st = soft_token(server, SoftTokenState(device_id="android-id"))

    await st.activate(CODE, PIN)

    assert st.state.activated
    assert st.state.id == "DEVICE-1"
    assert st.state.k0 == server.k0 and st.state.k1 == server.k1
    assert st.state.serial == server.serial
    assert st.state.serial.startswith("android-id/_/")
    assert st.state.services == [SERVICE]
    # The secret is stored encrypted with Kma
    assert st.state.secrets[SERVICE] == aes_enc(server.secret, server.kma)

    # Persist and reload the state between the calls
    reloaded = soft_token(server, SoftTokenState.from_dict(st.state.to_dict()))
    otp = await reloaded.generate_otp(PIN)

    assert otp == server.expected_otp
    assert len(otp) == 8
    # K1 rotated
    assert reloaded.state.k1 == server.k1

    # And again
    assert await reloaded.generate_otp(PIN) == server.expected_otp


@pytest.mark.usefixtures("keys")
async def test_wrong_pin() -> None:
    server = FakeServer()
    st = soft_token(server)
    await st.activate(CODE, PIN)

    with pytest.raises(RemoteAuthenticationError, match="FORBIDDEN"):
        await st.generate_otp("0000")


@pytest.mark.usefixtures("keys")
async def test_wrong_code_keeps_state() -> None:
    server = FakeServer()
    st = soft_token(server)
    await st.activate(CODE, PIN)
    before = st.state.to_dict()

    with pytest.raises(RemoteAuthenticationError, match="wrong activation code"):
        await st.activate("999999", PIN)

    assert st.state.to_dict() == before


def activated_state(**kwargs: Any) -> SoftTokenState:
    return SoftTokenState(
        id="x", k1="1" * 32, services=[SERVICE], secrets={SERVICE: "2" * 32}, **kwargs
    )


async def test_server_error() -> None:
    server = FakeServer()
    server.fail = "NOK:NODEVICE"
    st = soft_token(server, activated_state())

    with pytest.raises(RemoteAuthenticationError, match="deactivated"):
        await st.generate_otp(PIN)


async def test_generate_otp_needs_activation() -> None:
    st = soft_token(FakeServer())
    with pytest.raises(RemoteAuthenticationError, match="not activated"):
        await st.generate_otp(PIN)


async def test_activate_needs_code_and_pin() -> None:
    st = soft_token(FakeServer())
    with pytest.raises(ValueError):
        await st.activate("", PIN)


async def test_server_override() -> None:
    server = FakeServer()
    server.fail = "NOK:TIMEOUT"
    seen: list[URL] = []

    def handler(url: URL) -> str:
        seen.append(url)
        return server.handle(url)

    st = SoftToken(
        FakeSession(handler),  # type: ignore[arg-type]
        activated_state(server="https://other.example"),
        url="https://otp.example",
        mac_id=MAC_ID,
        timeout=aiohttp.ClientTimeout(total=5),
    )

    with pytest.raises(RemoteAuthenticationError):
        await st.generate_otp(PIN)

    assert seen[0].host == "other.example"


@pytest.mark.parametrize(
    "address",
    [
        "http://other.example",
        "https://other.example:bad",
        "https://other.example/?x=1",
        "https://other.example/#",
        "https://other..example",
        f"https://{'a' * 64}.example",
        None,
    ],
)
async def test_unusable_server_override(address: str | None) -> None:
    server = FakeServer()
    server.fail = "NOK:TIMEOUT"
    seen: list[URL] = []

    def handler(url: URL) -> str:
        seen.append(url)
        return server.handle(url)

    st = SoftToken(
        FakeSession(handler),  # type: ignore[arg-type]
        activated_state(server=address),
        url="https://otp.example",
        mac_id=MAC_ID,
        timeout=aiohttp.ClientTimeout(total=5),
    )

    with pytest.raises(RemoteAuthenticationError):
        await st.generate_otp(PIN)

    assert (seen[0].scheme, seen[0].host) == ("https", "otp.example")


def test_server_override_from_a_response() -> None:
    state = SoftTokenState()

    inwebo._synchro(state, {"server": ["http://other.example"]}, "00" * 16)
    assert state.server == ""

    inwebo._synchro(state, {"server": ["https://other.example"]}, "00" * 16)
    assert state.server == "https://other.example"
