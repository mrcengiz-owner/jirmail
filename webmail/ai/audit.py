"""AI Audit Log, API Maliyet Takibi ve Kural Önerileri (Faz 5)."""
from __future__ import annotations

from collections import Counter
from datetime import timedelta
from typing import Any

from django.db.models import Sum
from django.utils import timezone

# 1M token başına yaklaşık maliyet tablosu (USD — bilinmeyen modeller için varsayılan küçük değer)
_MODEL_PRICE_PER_1M: dict[str, tuple[float, float]] = {
    'openai/gpt-4o-mini': (0.15, 0.60),
    'gpt-4o-mini': (0.15, 0.60),
    'openai/gpt-4o': (2.50, 10.00),
    'gpt-4o': (2.50, 10.00),
    'anthropic/claude-3.5-haiku': (0.80, 4.00),
    'anthropic/claude-3.5-sonnet': (3.00, 15.00),
    'google/gemini-2.0-flash-001': (0.10, 0.40),
}


def estimate_cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    m = (model or '').strip().lower()
    in_price, out_price = _MODEL_PRICE_PER_1M.get(m, (0.25, 1.00))
    return round((prompt_tokens * in_price + completion_tokens * out_price) / 1_000_000.0, 6)


def record_ai_audit(
    account,
    *,
    action_type: str,
    source: str = 'ai',
    uid: int = 0,
    folder: str = 'INBOX',
    target: str = '',
    subject: str = '',
    from_addr: str = '',
    status: str = 'ok',
    detail: str = '',
) -> None:
    try:
        from webmail.models import MailAiAuditLog

        MailAiAuditLog.objects.create(
            account=account,
            action_type=(action_type or 'unknown')[:32],
            source=(source or 'ai')[:24],
            uid=max(0, int(uid or 0)),
            folder=(folder or 'INBOX')[:255],
            target=(target or '')[:255],
            subject=(subject or '')[:998],
            from_addr=(from_addr or '')[:500],
            status=(status or 'ok')[:16],
            detail=(detail or '')[:2000],
        )
    except Exception:
        pass


def list_ai_audit(account, *, limit: int = 50) -> dict[str, Any]:
    from webmail.models import MailAiAuditLog

    rows = MailAiAuditLog.objects.filter(account=account).order_by('-created_at')[:min(limit, 100)]
    return {
        'success': True,
        'items': [
            {
                'id': r.id,
                'action_type': r.action_type,
                'source': r.source,
                'uid': r.uid,
                'folder': r.folder,
                'target': r.target,
                'subject': r.subject,
                'from_addr': r.from_addr,
                'status': r.status,
                'detail': r.detail,
                'created_at': r.created_at.isoformat(),
            }
            for r in rows
        ],
    }


def record_ai_usage(
    account,
    *,
    provider: str,
    model: str,
    operation: str,
    usage: dict[str, Any] | None,
) -> None:
    if not account or not isinstance(usage, dict):
        return
    try:
        from webmail.models import MailAiUsageLog

        p_tok = int(usage.get('prompt_tokens') or 0)
        c_tok = int(usage.get('completion_tokens') or 0)
        t_tok = int(usage.get('total_tokens') or (p_tok + c_tok))
        if t_tok <= 0:
            return
        cost = usage.get('cost')
        if cost is None:
            cost = estimate_cost_usd(model, p_tok, c_tok)
        MailAiUsageLog.objects.create(
            account=account,
            provider=(provider or 'openrouter')[:32],
            model=(model or '')[:128],
            operation=(operation or 'chat')[:32],
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            total_tokens=t_tok,
            estimated_cost_usd=float(cost or 0.0),
        )
    except Exception:
        pass


def usage_summary(account, *, days: int = 30) -> dict[str, Any]:
    from webmail.models import MailAiUsageLog

    since = timezone.now() - timedelta(days=days)
    qs = MailAiUsageLog.objects.filter(account=account, created_at__gte=since)
    agg = qs.aggregate(
        prompt_tokens=Sum('prompt_tokens'),
        completion_tokens=Sum('completion_tokens'),
        total_tokens=Sum('total_tokens'),
        cost=Sum('estimated_cost_usd'),
    )
    by_op = list(
        qs.values('operation')
        .annotate(tokens=Sum('total_tokens'), cost=Sum('estimated_cost_usd'))
        .order_by('-tokens')[:10]
    )
    return {
        'success': True,
        'days': days,
        'calls': qs.count(),
        'prompt_tokens': int(agg.get('prompt_tokens') or 0),
        'completion_tokens': int(agg.get('completion_tokens') or 0),
        'total_tokens': int(agg.get('total_tokens') or 0),
        'estimated_cost_usd': round(float(agg.get('cost') or 0.0), 5),
        'by_operation': by_op,
    }


def is_budget_exceeded(account) -> tuple[bool, float, float]:
    """Hesabın aylık AI bütçe limiti aşıldıysa (True, harcanan, limit) döner."""
    if not account:
        return False, 0.0, 0.0
    try:
        from webmail.models import MailAgentProfile

        profile = MailAgentProfile.objects.filter(account=account).only('monthly_budget_usd').first()
        limit = float(getattr(profile, 'monthly_budget_usd', 0.0) or 0.0)
        if limit <= 0.0:
            return False, 0.0, 0.0
        spent = float(usage_summary(account, days=30).get('estimated_cost_usd') or 0.0)
        return spent >= limit, spent, limit
    except Exception:
        return False, 0.0, 0.0


def suggest_rules_for_account(account, *, min_repeats: int = 3) -> dict[str, Any]:
    """Tekrarlanan aksiyon geçmişinden (ör. aynı göndereni 3+ kez arşivledin) kural önerisi üret."""
    from webmail.models import MailAiAuditLog, MailAiRule

    since = timezone.now() - timedelta(days=60)
    rows = MailAiAuditLog.objects.filter(
        account=account,
        status='ok',
        action_type__in=['archive', 'spam', 'move_folder', 'mark_read'],
        created_at__gte=since,
    ).values_list('from_addr', 'action_type', 'target')[:500]

    counter: Counter[tuple[str, str, str]] = Counter()
    for from_addr, action_type, target in rows:
        addr = (from_addr or '').strip().lower()
        if '@' not in addr:
            continue
        domain = '@' + addr.rsplit('@', 1)[-1].rstrip('>')
        counter[(domain, action_type, target or '')] += 1

    existing_patterns = {
        (r.match_from.strip().lower(), r.action_type)
        for r in MailAiRule.objects.filter(account=account, enabled=True)
        if r.match_from
    }

    suggestions = []
    for (domain, action_type, target), count in counter.most_common(10):
        if count < min_repeats:
            continue
        if (domain, action_type) in existing_patterns:
            continue
        action_label = {
            'archive': 'arşivledin',
            'spam': 'spam işaretledin',
            'move_folder': f'"{target}" klasörüne taşıdın' if target else 'taşıdın',
            'mark_read': 'okundu işaretledin',
        }.get(action_type, action_type)
        suggestions.append({
            'name': f'{domain} → {action_type}',
            'match_from': domain,
            'action_type': action_type,
            'action_target': target,
            'count': count,
            'reason': f'{domain} göndereninden gelen mailleri {count} kez {action_label}.',
        })

    return {'success': True, 'suggestions': suggestions}
