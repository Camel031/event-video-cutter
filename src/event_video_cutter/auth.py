"""Password hashing and signed-session helpers for the console login.

Stdlib only: pbkdf2_hmac for password storage, an HMAC-signed token for the
session cookie. No third-party dependency.
"""
import base64
import hashlib
import hmac
import json
import os
import time
from typing import Optional

_ITERATIONS = 200_000


def hash_password(password: str, *, iterations: int = _ITERATIONS) -> dict:
    """Return a {salt, hash, iterations} record (hex) for storing a password."""
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return {"salt": salt.hex(), "hash": dk.hex(), "iterations": iterations}


def verify_password(password: str, rec: dict) -> bool:
    """Constant-time check of password against a stored {salt, hash, iterations}."""
    try:
        salt = bytes.fromhex(rec["salt"])
        expected = bytes.fromhex(rec["hash"])
        iterations = int(rec["iterations"])
    except (KeyError, ValueError, TypeError):
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(dk, expected)


def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def sign_session(secret: str, username: str, ttl: int, *, now: Optional[int] = None) -> str:
    """Make an HMAC-signed session token: b64(payload).b64(sig), payload carries
    the username and an absolute expiry."""
    if not secret:
        # An empty key yields a publicly-computable MAC; never sign with one.
        raise ValueError("empty session secret")
    now = int(time.time()) if now is None else now
    body = _b64e(
        json.dumps({"u": username, "exp": now + ttl}, separators=(",", ":")).encode("utf-8")
    )
    sig = hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b64e(sig)}"


def verify_session(secret: str, token: str, *, now: Optional[int] = None) -> Optional[str]:
    """Return the username if the token's signature is valid and unexpired, else None."""
    if not secret:
        # Defence in depth: an empty key would validate attacker-forged tokens.
        return None
    if not token or token.count(".") != 1:
        return None
    body, _, sig = token.partition(".")
    expected = hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    try:
        given = _b64d(sig)
    except Exception:
        return None
    if not hmac.compare_digest(expected, given):
        return None
    try:
        payload = json.loads(_b64d(body))
    except Exception:
        return None
    if not isinstance(payload, dict) or "u" not in payload or "exp" not in payload:
        return None
    now = int(time.time()) if now is None else now
    try:
        if int(payload["exp"]) < now:
            return None
    except (ValueError, TypeError):
        return None
    return str(payload["u"])
