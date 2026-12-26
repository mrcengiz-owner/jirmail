"""Veritabanı alanları için geriye uyumlu şifreleme (Encryption-at-Rest).

Şifreli değerler 'enc:v1:' öneki ile saklanır; eski düz metin kayıtlar bozulmadan okunur.
"""
from __future__ import annotations

from typing import Any

from jir_core.session_secrets import decrypt_secret, encrypt_secret

ENC_PREFIX = 'enc:v1:'

_SENSITIVE_SNAPSHOT_KEYS = frozenset({
    'admin_password',
    'postgres_password',
    'db_password',
    'password',
    'jir_local_key',
    'dns_credentials',
    'api_token',
    'api_key',
    'aws_secret_access_key',
    'smtp_relay_password',
})


def is_encrypted(value: str | None) -> bool:
    return isinstance(value, str) and value.startswith(ENC_PREFIX)


def encrypt_if_needed(value: str | None) -> str:
    raw = (value or '').strip()
    if not raw:
        return ''
    if raw.startswith(ENC_PREFIX):
        return raw
    return ENC_PREFIX + encrypt_secret(raw)


def decrypt_if_needed(value: str | None) -> str:
    raw = (value or '').strip()
    if not raw:
        return ''
    if not raw.startswith(ENC_PREFIX):
        return raw
    token = raw[len(ENC_PREFIX):]
    return decrypt_secret(token)


def encrypt_json_secrets(data: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {}
    out: dict[str, Any] = {}
    for k, v in data.items():
        if isinstance(v, str) and v.strip() and any(s in k.lower() for s in ('token', 'secret', 'key', 'pass')):
            out[k] = encrypt_if_needed(v)
        else:
            out[k] = v
    return out


def decrypt_json_secrets(data: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {}
    out: dict[str, Any] = {}
    for k, v in data.items():
        if isinstance(v, str) and is_encrypted(v):
            out[k] = decrypt_if_needed(v)
        else:
            out[k] = v
    return out


def scrub_snapshot_secrets(obj: Any) -> Any:
    """InstallationRun.config_snapshot içinden düz metin parolaları/token'ları temizle."""
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if kl in _SENSITIVE_SNAPSHOT_KEYS or any(tok in kl for tok in ('password', 'secret', 'token', 'api_key')):
                cleaned[k] = '***' if v else ''
            else:
                cleaned[k] = scrub_snapshot_secrets(v)
        return cleaned
    if isinstance(obj, list):
        return [scrub_snapshot_secrets(item) for item in obj]
    return obj
