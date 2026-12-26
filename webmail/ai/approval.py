"""AI onay kuyruğu — assist modunda aksiyonlar buraya düşer."""
from __future__ import annotations

from typing import Any

from django.utils import timezone

_RISKY = frozenset({'spam', 'delete', 'move_folder'})


def is_risky_action(action_type: str) -> bool:
    return (action_type or '').lower() in _RISKY


def create_pending_action(
    account,
    *,
    uid: int,
    folder: str,
    action_type: str,
    action_target: str = '',
    subject: str = '',
    from_addr: str = '',
    reason: str = '',
    source: str = 'ai',
) -> dict[str, Any]:
    from webmail.models import MailAiPendingAction

    existing = MailAiPendingAction.objects.filter(
        account=account,
        uid=uid,
        folder=folder,
        status=MailAiPendingAction.STATUS_PENDING,
    ).first()
    if existing:
        return {'success': True, 'id': existing.id, 'duplicate': True}

    row = MailAiPendingAction.objects.create(
        account=account,
        uid=uid,
        folder=folder,
        action_type=action_type,
        action_target=action_target,
        subject=subject[:998],
        from_addr=from_addr[:500],
        reason=reason[:2000],
        source=source,
    )
    from webmail.sse import publish_approval_update

    publish_approval_update(account.id, 'pending_created', {'id': row.id})
    return {'success': True, 'id': row.id}


def list_pending_actions(account, *, limit: int = 30) -> dict[str, Any]:
    from webmail.models import MailAiPendingAction

    qs = MailAiPendingAction.objects.filter(
        account=account,
        status=MailAiPendingAction.STATUS_PENDING,
    ).order_by('-created_at')
    total = qs.count()
    rows = list(qs[:limit])
    return {
        'success': True,
        'items': [_action_dict(r) for r in rows],
        'total': total,
    }


def _action_dict(row) -> dict:
    return {
        'id': row.id,
        'uid': row.uid,
        'folder': row.folder,
        'action_type': row.action_type,
        'action_target': row.action_target,
        'subject': row.subject,
        'from_addr': row.from_addr,
        'reason': row.reason,
        'source': row.source,
        'status': row.status,
        'created_at': row.created_at.isoformat(),
    }


def approve_action(account, password: str, action_id: int) -> dict[str, Any]:
    from webmail.ai.agent import execute_imap_action
    from webmail.models import MailAiPendingAction

    row = MailAiPendingAction.objects.filter(
        account=account,
        pk=action_id,
        status=MailAiPendingAction.STATUS_PENDING,
    ).first()
    if not row:
        return {'success': False, 'message': 'Onay kaydı bulunamadı'}

    if not password:
        return {'success': False, 'message': 'Oturum parolası yok.'}

    res = execute_imap_action(
        account,
        password,
        folder=row.folder,
        uid=row.uid,
        action_type=row.action_type,
        action_target=row.action_target,
    )
    from webmail.ai.audit import record_ai_audit

    record_ai_audit(
        account,
        action_type=row.action_type,
        source='approval',
        uid=row.uid,
        folder=row.folder,
        target=row.action_target,
        subject=row.subject,
        from_addr=row.from_addr,
        status='ok' if res.get('success') else 'failed',
        detail=res.get('message') or row.reason or '',
    )
    if not res.get('success'):
        return res

    row.status = MailAiPendingAction.STATUS_APPLIED
    row.resolved_at = timezone.now()
    row.save(update_fields=['status', 'resolved_at'])

    from webmail.sse import publish_approval_update

    publish_approval_update(account.id, 'pending_resolved', {'id': row.id, 'status': row.status})
    return {'success': True, 'message': 'Aksiyon uygulandı.', 'action': _action_dict(row)}


def reject_action(account, action_id: int) -> dict[str, Any]:
    from webmail.models import MailAiPendingAction

    row = MailAiPendingAction.objects.filter(
        account=account,
        pk=action_id,
        status=MailAiPendingAction.STATUS_PENDING,
    ).first()
    if not row:
        return {'success': False, 'message': 'Kayıt bulunamadı'}

    row.status = MailAiPendingAction.STATUS_REJECTED
    row.resolved_at = timezone.now()
    row.save(update_fields=['status', 'resolved_at'])

    from webmail.sse import publish_approval_update

    publish_approval_update(account.id, 'pending_resolved', {'id': row.id, 'status': row.status})
    return {'success': True, 'message': 'Reddedildi.'}


def agent_stats(account) -> dict[str, Any]:
    from datetime import datetime, timedelta
    from webmail.ai.audit import usage_summary
    from webmail.ai.reply import list_needs_reply
    from webmail.models import MailAiAuditLog, MailAiPendingAction, MailFolder, MailMessageCache

    now = timezone.now()
    since_24h = now - timedelta(hours=24)

    pending = MailAiPendingAction.objects.filter(
        account=account,
        status=MailAiPendingAction.STATUS_PENDING,
    ).count()
    nr = list_needs_reply(account, limit=50)
    triaged = 0
    triaged_24h = 0
    urgent_24h = 0
    categories_24h: dict[str, int] = {}

    inbox = MailFolder.objects.filter(account=account, name__iexact='INBOX').first()
    if inbox:
        for row in MailMessageCache.objects.filter(folder=inbox, is_deleted=False)[:200]:
            ai = row.ai_meta if isinstance(row.ai_meta, dict) else {}
            t_raw = ai.get('triaged_at')
            if not t_raw:
                continue
            triaged += 1
            try:
                t_dt = datetime.fromisoformat(str(t_raw).replace('Z', '+00:00'))
                if timezone.is_naive(t_dt):
                    t_dt = timezone.make_aware(t_dt, timezone.get_current_timezone())
                if t_dt >= since_24h:
                    triaged_24h += 1
                    cat = str(ai.get('category') or 'other')
                    categories_24h[cat] = categories_24h.get(cat, 0) + 1
                    if str(ai.get('priority') or '').lower() in ('urgent', 'high'):
                        urgent_24h += 1
            except Exception:
                pass

    audit_24h = 0
    try:
        audit_24h = MailAiAuditLog.objects.filter(account=account, created_at__gte=since_24h).count()
    except Exception:
        pass

    usage_30d = {'total_tokens': 0, 'estimated_cost_usd': 0.0}
    try:
        usage_30d = usage_summary(account, days=30)
    except Exception:
        pass

    return {
        'success': True,
        'pending_approvals': pending,
        'needs_reply': nr.get('total', 0),
        'triaged_in_cache': triaged,
        'triaged_24h': triaged_24h,
        'urgent_24h': urgent_24h,
        'categories_24h': categories_24h,
        'audit_24h': audit_24h,
        'tokens_30d': usage_30d.get('total_tokens', 0),
        'cost_30d_usd': usage_30d.get('estimated_cost_usd', 0.0),
    }
