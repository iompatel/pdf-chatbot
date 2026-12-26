from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import struct
import time
from urllib.parse import quote

from app.core.security import hash_password, verify_password
from app.core.security import hash_token


def generate_totp_secret() -> str:
    return base64.b32encode(os.urandom(20)).decode("ascii").rstrip("=")


def _decode_secret(secret: str) -> bytes:
    normalized = (secret or "").strip().replace(" ", "").upper()
    padding = "=" * ((8 - len(normalized) % 8) % 8)
    return base64.b32decode(normalized + padding)


def totp_code(secret: str, *, for_time: float | None = None, period: int = 30, digits: int = 6) -> str:
    counter = int((for_time if for_time is not None else time.time()) // period)
    key = _decode_secret(secret)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(code % (10**digits)).zfill(digits)


def verify_totp_step(secret: str, code: str, *, window: int = 1, for_time: float | None = None) -> int | None:
    cleaned = (code or "").strip().replace(" ", "")
    if not cleaned.isascii() or not cleaned.isdigit() or len(cleaned) != 6:
        return None
    now = for_time if for_time is not None else time.time()
    for offset in range(-window, window + 1):
        try:
            expected = totp_code(secret, for_time=now + offset * 30)
        except Exception:
            return None
        if hmac.compare_digest(expected, cleaned):
            return int(now + offset * 30) // 30
    return None


def verify_totp(secret: str, code: str, *, window: int = 1, for_time: float | None = None) -> bool:
    return verify_totp_step(secret, code, window=window, for_time=for_time) is not None


def provisioning_uri(secret: str, account_email: str, *, issuer: str = "PDFChat") -> str:
    label = quote(f"{issuer}:{account_email}")
    return (
        f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}"
        "&algorithm=SHA1&digits=6&period=30"
    )


def generate_recovery_codes(count: int = 8) -> list[str]:
    return [f"{secrets.token_hex(4)}-{secrets.token_hex(4)}" for _ in range(count)]


def hash_recovery_codes(codes: list[str]) -> list[str]:
    return [hash_password(code.strip().lower()) for code in codes]


def consume_recovery_code(hashed_codes: list[str], code: str) -> tuple[bool, list[str]]:
    """Verify and remove a recovery code. Returns (matched, remaining_hashes)."""
    normalized = (code or "").strip().lower()
    remaining = list(hashed_codes or [])
    if not normalized or len(normalized) > 64:
        return False, remaining
    target = hash_token(normalized)
    for idx, candidate in enumerate(remaining):
        if candidate.startswith("$argon2"):
            matched = verify_password(normalized, candidate)
        else:
            matched = hmac.compare_digest(candidate, target)
        if matched:
            remaining.pop(idx)
            return True, remaining
    return False, remaining
