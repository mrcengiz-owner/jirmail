"""E-postadan RFC 5545 (.ics) takvim daveti çıkarımı ve yanıtlanmayan mail takip hatırlatıcısı."""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone as dt_tz
from typing import Any

from django.utils import timezone


_ISO_DT_RE = re.compile(r'\b(20\d{2})-(\d{2})-(\d{2})(?:[ T](\d{1,2}):(\d{2}))?\b')
_TR_DT_RE = re.compile(r'\b(\d{1,2})[./](\d{1,2})[./](20\d{2})(?:\s*(?:saat\s*)?(\d{1,2})[:.](\d{2}))?\b', re.I)
_TIME_ONLY_RE = re.compile(r'\bsaat\s+(\d{1,2})[:.](\d{2})\b', re.I)
_MEETING_LINK_RE = re.compile(r'(https?://(?:meet\.google\.com|zoom\.us|teams\.microsoft\.com)/\S+)', re.I)


def extract_event_datetime(text: str, *, reference: datetime | None = None) -> datetime:
    """Metinden olası toplantı tarih/saatini çıkar; bulunamazsa yarın 10:00 döner."""
    ref = reference or timezone.now()
    if timezone.is_naive(ref):
        ref = timezone.make_aware(ref, dt_tz.utc)

    src = text or ''
    m = _ISO_DT_RE.search(src)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hh = int(m.group(4)) if m.group(4) else 10
        mm = int(m.group(5)) if m.group(5) else 0
        try:
            return datetime(y, mo, d, min(23, hh), min(59, mm), tzinfo=dt_tz.utc)
        except ValueError:
            pass

    m2 = _TR_DT_RE.search(src)
    if m2:
        d, mo, y = int(m2.group(1)), int(m2.group(2)), int(m2.group(3))
        hh = int(m2.group(4)) if m2.group(4) else 10
        mm = int(m2.group(5)) if m2.group(5) else 0
        try:
            return datetime(y, mo, d, min(23, hh), min(59, mm), tzinfo=dt_tz.utc)
        except ValueError:
            pass

    base = (ref + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
    tm = _TIME_ONLY_RE.search(src)
    if tm:
        base = base.replace(hour=min(23, int(tm.group(1))), minute=min(59, int(tm.group(2))))
    return base.astimezone(dt_tz.utc)


def _ics_escape(val: str) -> str:
    return (
        (val or '')
        .replace('\\', '\\\\')
        .replace('\r\n', '\\n')
        .replace('\n', '\\n')
        .replace(',', '\\,')
        .replace(';', '\\;')
    )


def build_ics_from_email(
    *,
    subject: str,
    body_text: str,
    organizer_email: str = '',
    duration_minutes: int = 60,
) -> str:
    """E-posta başlık/gövdesinden geçerli RFC 5545 VCALENDAR (.ics) metni üret."""
    combined = f'{subject or ""}\n{body_text or ""}'
    start = extract_event_datetime(combined)
    end = start + timedelta(minutes=max(15, duration_minutes))
    stamp = datetime.now(dt_tz.utc).strftime('%Y%m%dT%H%M%SZ')
    dtstart = start.strftime('%Y%m%dT%H%M%SZ')
    dtend = end.strftime('%Y%m%dT%H%M%SZ')

    loc_match = _MEETING_LINK_RE.search(combined)
    location = loc_match.group(1) if loc_match else ''

    lines = [
        'BEGIN:VCALENDAR',
        'VERSION:2.0',
        'PRODID:-//Jir-Mail//Webmail Calendar//TR',
        'CALSCALE:GREGORIAN',
        'METHOD:PUBLISH',
        'BEGIN:VEVENT',
        f'UID:{uuid.uuid4()}@jirmail',
        f'DTSTAMP:{stamp}',
        f'DTSTART:{dtstart}',
        f'DTEND:{dtend}',
        f'SUMMARY:{_ics_escape((subject or "Toplantı")[:200])}',
        f'DESCRIPTION:{_ics_escape((body_text or "")[:1200])}',
    ]
    if location:
        lines.append(f'LOCATION:{_ics_escape(location)}')
    if organizer_email:
        lines.append(f'ORGANIZER:mailto:{organizer_email}')
    lines.extend(['END:VEVENT', 'END:VCALENDAR', ''])
    return '\r\n'.join(lines)


def list_followup_candidates(account, *, min_hours: int = 48, max_days: int = 14) -> list[dict[str, Any]]:
    """Son 14 günde gönderilip >=48 saattir alıcıdan yanıt alınmamış mailleri listele."""
    from webmail.models import MailFolder, MailMessageCache, MailOutboundLog

    now = timezone.now()
    older_than = now - timedelta(hours=min_hours)
    newer_than = now - timedelta(days=max_days)

    sent_rows = MailOutboundLog.objects.filter(
        account=account,
        status=MailOutboundLog.STATUS_SENT,
        created_at__lte=older_than,
        created_at__gte=newer_than,
    ).order_by('-created_at')[:40]

    inbox = MailFolder.objects.filter(account=account, name__iexact='INBOX').first()
    inbox_senders: dict[str, datetime] = {}
    if inbox:
        for from_addr, dt in MailMessageCache.objects.filter(
            folder=inbox, is_deleted=False, date__gte=newer_than
        ).values_list('from_addr', 'date')[:300]:
            addr = (from_addr or '').strip().lower()
            if addr and dt and (addr not in inbox_senders or dt > inbox_senders[addr]):
                inbox_senders[addr] = dt

    items: list[dict[str, Any]] = []
    for row in sent_rows:
        recipients = [r.strip().lower() for r in (row.to_addr or '').split(',') if '@' in r]
        if not recipients:
            continue
        replied = any(
            (r in inbox_senders and inbox_senders[r] >= row.created_at)
            for r in recipients
        )
        if replied:
            continue
        hours_waiting = int((now - row.created_at).total_seconds() // 3600)
        items.append({
            'id': row.id,
            'to': row.to_addr,
            'subject': row.subject or '(konu yok)',
            'sent_at': row.created_at.isoformat(),
            'hours_waiting': hours_waiting,
        })
    return items[:15]
