"""Birleşik dolandırıcılık / kimlik avı tehdit skoru (Faz 4)."""
from __future__ import annotations

import re
from typing import Any

_URGENT_PHISH_RE = re.compile(
    r'(acil\s+doğrulama|hesabınız\s+askıya|şifrenizi\s+sıfırla|verify\s+your\s+account|'
    r'suspended\s+account|wire\s+transfer|crypto\s+wallet|immediately\s+confirm|fatura\s+ödeme\s+acil)',
    re.I,
)


def compute_threat_score(
    *,
    sender: dict[str, Any] | None = None,
    ai_meta: dict[str, Any] | None = None,
    subject: str = '',
    from_addr: str = '',
) -> dict[str, Any]:
    """SPF/DKIM/DMARC, gönderen tutarsızlıkları ve AI sınıflandırmasından 0–100 tehdit skoru üretir."""
    sender = sender or {}
    ai_meta = ai_meta or {}
    auth = sender.get('auth') if isinstance(sender.get('auth'), dict) else {}

    score = 0
    reasons: list[str] = []

    if sender.get('is_spoofed'):
        score += 45
        reasons.append('Gönderen kimliği taklit edilmiş olabilir (spoof)')
    if sender.get('is_probable_scam'):
        score += 35
        reasons.append('Dolandırıcılık / kimlik avı göstergesi')

    spf = str(auth.get('spf') or '').lower()
    dkim = str(auth.get('dkim') or '').lower()
    dmarc = str(auth.get('dmarc') or '').lower()

    if spf in ('fail', 'softfail'):
        score += 20 if spf == 'fail' else 10
        reasons.append(f'SPF {spf}')
    if dkim == 'fail':
        score += 20
        reasons.append('DKIM doğrulaması başarısız')
    if dmarc == 'fail':
        score += 25
        reasons.append('DMARC doğrulaması başarısız')

    reply_to = (sender.get('reply_to') or '').strip().lower()
    real_from = (sender.get('from_email') or from_addr or '').strip().lower()
    if reply_to and '@' in reply_to and real_from and '@' in real_from:
        if reply_to.rsplit('@', 1)[-1] != real_from.rsplit('@', 1)[-1]:
            score += 15
            reasons.append('Reply-To farklı bir alan adına yönleniyor')

    cat = str(ai_meta.get('category') or '').lower()
    if cat in ('spam', 'phishing', 'scam'):
        score += 25
        reasons.append(f'AI sınıflandırması: {cat}')

    if subject and _URGENT_PHISH_RE.search(subject):
        score += 15
        reasons.append('Acil kimlik doğrulama / ödeme baskısı ifadesi')

    score = max(0, min(100, score))
    if score >= 70:
        level = 'critical'
    elif score >= 45:
        level = 'high'
    elif score >= 20:
        level = 'medium'
    else:
        level = 'low'

    return {
        'score': score,
        'level': level,
        'reasons': reasons[:5],
    }
