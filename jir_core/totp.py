"""RFC 6238 TOTP (2FA) ve kurtarma kodları — saf Python stdlib (ek paket gerektirmez)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote


def generate_totp_secret(num_bytes: int = 20) -> str:
    """Base32 kodlu TOTP gizli anahtarı üret (Google Authenticator / Authy uyumlu)."""
    return base64.b32encode(secrets.token_bytes(num_bytes)).decode('ascii').rstrip('=')


def _normalize_secret(secret: str) -> bytes:
    cleaned = ''.join((secret or '').upper().split())
    pad = (-len(cleaned)) % 8
    return base64.b32decode(cleaned + ('=' * pad), casefold=True)


def totp_at(secret: str, timestamp: float | None = None, *, interval: int = 30, digits: int = 6) -> str:
    ts = time.time() if timestamp is None else float(timestamp)
    counter = int(ts // interval)
    key = _normalize_secret(secret)
    msg = struct.pack('>Q', counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = (struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code_int).zfill(digits)


def verify_totp(secret: str, code: str, *, window: int = 1, interval: int = 30, now: float | None = None) -> bool:
    cleaned = ''.join(ch for ch in (code or '') if ch.isdigit())
    if len(cleaned) != 6 or not secret:
        return False
    ts = time.time() if now is None else float(now)
    for delta in range(-window, window + 1):
        expected = totp_at(secret, ts + delta * interval, interval=interval)
        if hmac.compare_digest(cleaned, expected):
            return True
    return False


def totp_uri(secret: str, account_email: str, *, issuer: str = 'Jir-Mail') -> str:
    label = quote(f'{issuer}:{account_email}')
    return f'otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}&algorithm=SHA1&digits=6&period=30'


def generate_backup_codes(count: int = 8) -> list[str]:
    return [f'{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}' for _ in range(count)]


def hash_backup_codes(codes: list[str]) -> list[str]:
    return [hashlib.sha256(c.strip().upper().encode('utf-8')).hexdigest() for c in codes if c]


def consume_backup_code(hashed_codes: list[str], candidate: str) -> tuple[bool, list[str]]:
    norm = (candidate or '').strip().upper()
    if not norm or not hashed_codes:
        return False, list(hashed_codes or [])
    digest = hashlib.sha256(norm.encode('utf-8')).hexdigest()
    remaining = []
    matched = False
    for h in hashed_codes:
        if not matched and hmac.compare_digest(str(h), digest):
            matched = True
            continue
        remaining.append(h)
    return matched, remaining
