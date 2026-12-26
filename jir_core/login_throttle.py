"""Giriş brute-force koruması (IP + (IP, e-posta))."""
from __future__ import annotations

import hashlib
import os

from django.core.cache import cache


MAX_FAILURES = 8
MAX_IP_FAILURES = 20
WINDOW_SECONDS = 900  # 15 dk
LOCK_SECONDS = 900


def _key(kind: str, value: str) -> str:
    digest = hashlib.sha256(value.encode('utf-8')).hexdigest()[:32]
    return f'jir_login:{kind}:{digest}'


def client_ip(request) -> str:
    """İstemci IP'si.

    Reverse proxy (Traefik/Nginx) arkasında güvenilir sağ-en-son XFF girişi
    veya doğrudan REMOTE_ADDR kullanılır; istemcinin sahteleyebileceği en soldaki
    X-Forwarded-For değerine körü körüne güvenilmez.
    """
    raw_xff = (request.META.get('HTTP_X_FORWARDED_FOR') or '').strip()
    if raw_xff:
        parts = [p.strip() for p in raw_xff.split(',') if p.strip()]
        if parts:
            trusted_hops = int(os.getenv('TRUSTED_PROXY_HOPS', '1') or '1')
            idx = max(0, len(parts) - max(1, trusted_hops))
            return parts[idx]
    return request.META.get('REMOTE_ADDR') or 'unknown'


def _incr_atomic(key: str, timeout: int) -> int:
    """Atomik sayaç artırma (Redis/LocMem uyumlu)."""
    if cache.add(key, 1, timeout):
        return 1
    try:
        return int(cache.incr(key))
    except Exception:
        count = int(cache.get(key) or 0) + 1
        cache.set(key, count, timeout)
        return count


def login_blocked(request, email: str) -> str | None:
    """Engelli ise kullanıcı mesajı döner."""
    email_n = (email or '').strip().lower()
    ip = client_ip(request)
    pair = f'{ip}|{email_n}' if email_n else ''
    for kind, value in (('ip', ip), ('pair', pair)):
        if value and cache.get(_key(f'lock:{kind}', value)):
            return 'Çok fazla başarısız deneme. Lütfen 15 dakika sonra tekrar deneyin.'
    return None


def record_login_failure(request, email: str) -> None:
    email_n = (email or '').strip().lower()
    ip = client_ip(request)
    if ip:
        ip_count = _incr_atomic(_key('fail:ip', ip), WINDOW_SECONDS)
        if ip_count >= MAX_IP_FAILURES:
            cache.set(_key('lock:ip', ip), 1, LOCK_SECONDS)
    if email_n:
        pair = f'{ip}|{email_n}'
        pair_count = _incr_atomic(_key('fail:pair', pair), WINDOW_SECONDS)
        if pair_count >= MAX_FAILURES:
            cache.set(_key('lock:pair', pair), 1, LOCK_SECONDS)


def clear_login_failures(request, email: str) -> None:
    email_n = (email or '').strip().lower()
    ip = client_ip(request)
    if email_n:
        pair = f'{ip}|{email_n}'
        cache.delete(_key('fail:pair', pair))
        cache.delete(_key('lock:pair', pair))
