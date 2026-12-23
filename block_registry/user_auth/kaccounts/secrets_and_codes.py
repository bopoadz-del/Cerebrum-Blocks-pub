"""Password hashes, signed access tokens, one-time codes and the lock on what the codes are made from. Nothing is saved here."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
import secrets
import struct
import unicodedata
from typing import Any

import bcrypt
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .errors import BAD_INPUT, Refused

ROUNDS = 12
SHORTEST_PASSWORD = 8
LONGEST_PASSWORD = 72  # bytes: bcrypt looks at no more, and some versions cut the rest off without a word
SHORTEST_SECRET = 32  # bytes: as many as the signature itself, by RFC 7518
STEP_S = 30
_HEADER = {"alg": "HS256", "typ": "JWT"}


def same_form(password: str) -> bytes:
    """One password typed on two keyboards is the same text (NFKC)."""
    return unicodedata.normalize("NFKC", password).encode("utf-8", "surrogatepass")


def usable_password(password: Any, email: str = "") -> bytes:
    if not isinstance(password, str) or not password.strip():
        raise Refused(BAD_INPUT, "a password is required")
    form = same_form(password)
    if len(password) < SHORTEST_PASSWORD:
        raise Refused(BAD_INPUT, f"the password needs {SHORTEST_PASSWORD} characters or more")
    if len(form) > LONGEST_PASSWORD:
        raise Refused(BAD_INPUT, f"the password is too long: {LONGEST_PASSWORD} bytes at most, which is {LONGEST_PASSWORD} plain letters")
    if any(unicodedata.category(c) in ("Cc", "Cs") for c in password):
        raise Refused(BAD_INPUT, "the password holds a character that cannot be typed again")
    if password.strip().lower() == email:
        raise Refused(BAD_INPUT, "the password must not be the email")
    return form


def make_hash(form: bytes) -> str:
    return bcrypt.hashpw(form, bcrypt.gensalt(rounds=ROUNDS)).decode("ascii")


#: Checked when there is no such person, so an unknown email takes as long as a wrong password.
_NOBODY: dict[int, str] = {}


def right_password(password: str, kept: str | None) -> bool:
    if kept is None and ROUNDS not in _NOBODY:
        _NOBODY[ROUNDS] = make_hash(secrets.token_bytes(16).hex().encode("ascii"))
    form = same_form(password)
    fits = len(form) <= LONGEST_PASSWORD and b"\x00" not in form
    right = bcrypt.checkpw(form if fits else b"-", (kept or _NOBODY[ROUNDS]).encode("ascii"))
    return right and fits and kept is not None


def digest(token: str) -> str:
    """What is saved of a token: enough to know it again, not to use it."""
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _signature(signed: str, secret: str) -> str:
    return _b64(hmac.new(secret.encode("utf-8"), signed.encode("ascii"), hashlib.sha256).digest())


def sign_access(claims: dict[str, Any], secret: str, ttl_s: int, now: int) -> str:
    """A standard signed token (JWT, HS256): readable by anyone, made only by who holds the secret."""
    parts = [_b64(json.dumps(p, separators=(",", ":"), sort_keys=True).encode("utf-8")) for p in (_HEADER, {**claims, "iat": now, "exp": now + ttl_s})]
    signed = ".".join(parts)
    return f"{signed}.{_signature(signed, secret)}"


def decode_access(token: Any, secret: str, now: int) -> dict[str, Any] | None:
    """The token's claims, or None when it is not ours, was changed or has ended."""
    if not isinstance(token, str) or not token.isascii() or token.count(".") != 2:
        return None
    signed, _, given = token.rpartition(".")
    if not hmac.compare_digest(_signature(signed, secret), given):
        return None
    try:
        header, claims = (json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4))) for p in signed.split("."))
    except (ValueError, binascii.Error):
        return None
    if not isinstance(claims, dict) or header != _HEADER or not isinstance(claims.get("exp"), int) or claims["exp"] <= now:
        return None
    return claims


def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii")


def key_for_codes(secret: str) -> AESGCM:
    """The key that locks up the authenticator secrets, made from the signing secret for this use alone (HKDF, RFC 5869)."""
    return AESGCM(HKDF(algorithm=SHA256(), length=32, salt=None, info=b"user_auth: authenticator secrets").derive(secret.encode("utf-8")))


def locked_up(totp_secret: str, key: AESGCM, person: str) -> str:
    """The authenticator secret as it is saved: AES-256-GCM, 64 characters, and of use in this person's row only."""
    nonce = secrets.token_bytes(12)
    return base64.urlsafe_b64encode(nonce + key.encrypt(nonce, base64.b32decode(totp_secret), person.encode("utf-8"))).decode("ascii")


def unlocked(saved: str, key: AESGCM, person: str) -> str | None:
    """The authenticator secret again, or None when another signing secret locked it up or somebody changed it."""
    try:
        raw = base64.urlsafe_b64decode(saved)
        return base64.b32encode(key.decrypt(raw[:12], raw[12:], person.encode("utf-8"))).decode("ascii")
    except (InvalidTag, ValueError):
        return None


def totp_at(secret_b32: str, when: int, step: int = STEP_S) -> str:
    """The six digits an authenticator app shows at that second (RFC 6238, SHA-1)."""
    mac = hmac.new(base64.b32decode(secret_b32, casefold=True), struct.pack(">Q", int(when // step)), hashlib.sha1).digest()
    at = mac[-1] & 0x0F
    return str((struct.unpack(">I", mac[at:at + 4])[0] & 0x7FFFFFFF) % 1_000_000).zfill(6)


def totp_step(secret_b32: str, code: Any, now: int) -> int | None:
    """Which half minute the code belongs to: this one, or the one before or after for a clock that is off."""
    if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code.strip()):
        return None
    for shift in (-1, 0, 1):
        if hmac.compare_digest(totp_at(secret_b32, now + shift * STEP_S), code.strip()):
            return now // STEP_S + shift
    return None
