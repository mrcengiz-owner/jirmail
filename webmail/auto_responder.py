"""RFC 3834 uyumlu otomatik yanıtlayıcı (Auto-Responder — sonsuz döngü korumalı)."""
from __future__ import annotations

import hashlib
import logging
from typing import Iterable

from django.core.cache import cache

logger = logging.getLogger(__name__)

_SKIP_SENDER_TOKENS = (
    'mailer-daemon',
    'postmaster',
    'noreply',
    'no-reply',
    'donotreply',
    'do-not-reply',
    'bounce',
    'notifications@',
    'newsletter',
    'auto-reply',
)


def _should_skip_sender(account_email: str, sender_email: str) -> bool:
    s = (sender_email or '').strip().lower()
    if not s or '@' not in s:
        return True
    if s == (account_email or '').strip().lower():
        return True
    return any(tok in s for tok in _SKIP_SENDER_TOKENS)


def _already_replied_recently(account_id: int, sender_email: str) -> bool:
    digest = hashlib.sha256(f'{account_id}:{sender_email.lower()}'.encode('utf-8')).hexdigest()[:32]
    key = f'jir_auto_reply:{digest}'
    return bool(cache.get(key))


def _mark_replied(account_id: int, sender_email: str, ttl: int = 86400) -> None:
    digest = hashlib.sha256(f'{account_id}:{sender_email.lower()}'.encode('utf-8')).hexdigest()[:32]
    cache.set(f'jir_auto_reply:{digest}', 1, ttl)


def process_auto_responder_for_messages(account, password: str, messages: Iterable) -> int:
    """Yeni gelen okunmamış iletiler için otomatik yanıt gönder (günde gönderen başına en fazla 1 kez)."""
    if not getattr(account, 'auto_responder_enabled', False):
        return 0
    body = (getattr(account, 'auto_responder_body', '') or '').strip()
    if not body or not password:
        return 0
    subject_tpl = (getattr(account, 'auto_responder_subject', '') or '').strip() or 'Otomatik Yanıt'

    from webmail.smtp_client import send_mail

    sent_count = 0
    for msg in messages:
        if getattr(msg, 'is_seen', False):
            continue
        sender = (getattr(msg, 'from_addr', '') or '').strip().lower()
        if _should_skip_sender(account.email, sender):
            continue
        if _already_replied_recently(account.id, sender):
            continue
        orig_subj = (getattr(msg, 'subject', '') or '').strip()
        subj = f'Re: {orig_subj}' if orig_subj and subject_tpl == 'Otomatik Yanıt' else subject_tpl
        try:
            res = send_mail(
                account,
                password,
                to=[sender],
                subject=subj,
                body_text=body,
                extra_headers={
                    'Auto-Submitted': 'auto-replied',
                    'Precedence': 'bulk',
                },
            )
            if res.get('success'):
                _mark_replied(account.id, sender)
                sent_count += 1
        except Exception as exc:
            logger.debug('auto_responder %s -> %s: %s', account.email, sender, exc)
    return sent_count
