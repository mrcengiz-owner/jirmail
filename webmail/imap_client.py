"""IMAPClient wrapper'ı.

Dovecot IMAP sunucusuna kullanıcı adıyla bağlanır. Sistem, kullanıcının
düz şifresini saklamadığı için (`password_hash` bcrypt) login sırasında
session'a şifreyi cache'leyip IMAP bağlantısı için kullanır.
"""
from __future__ import annotations

import email
import logging
import re
import ssl
from contextlib import contextmanager
from datetime import datetime
from email.header import decode_header, make_header
from email.utils import parseaddr, parsedate_to_datetime
from typing import Iterator

from django.conf import settings

from management.mail_service_endpoint import resolve_mail_endpoint
from management.mail_tls import imap_ssl_verify_required, imap_tls_context

logger = logging.getLogger(__name__)


def _decode_header(value: str) -> str:
    if not value:
        return ''
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def _format_addresses(value: str) -> tuple[str, str]:
    name, addr = parseaddr(value or '')
    return _decode_header(name), addr


@contextmanager
def imap_connection(account, password: str) -> Iterator:
    """Verilen MailAccount için IMAP bağlantısı açar (context manager).

    Bağlantı her zaman SSL üzerinden (port 993). Bağlantı sonunda otomatik
    kapanır.
    """
    from imapclient import IMAPClient

    host, port = resolve_mail_endpoint('dovecot', int(getattr(settings, 'IMAP_PORT', 993)))
    ssl_required = getattr(settings, 'IMAP_SSL', True)
    if not ssl_required:
        raise ValueError('IMAP düz metin devre dışı (MAIL_TLS_MODE=e2e).')

    ssl_context = imap_tls_context()
    if imap_ssl_verify_required() and ssl_context is None:
        raise ssl.SSLError('IMAP TLS doğrulaması için SSL bağlamı oluşturulamadı.')

    client = IMAPClient(
        host=host,
        port=port,
        ssl=True,
        ssl_context=ssl_context,
        use_uid=True,
        timeout=30,
    )
    try:
        client.login(account.email, password)
        yield client
    finally:
        try:
            client.logout()
        except Exception:
            pass


def _parse_envelope_to_meta(envelope, raw_size: int, flags: list) -> dict:
    """IMAP envelope'unu DB cache modeli için sözlüğe çevirir."""
    subject = ''
    if envelope.subject:
        try:
            subject = _decode_header(envelope.subject.decode('utf-8', 'replace'))
        except Exception:
            subject = str(envelope.subject)

    from_name, from_addr = '', ''
    if envelope.from_:
        addr = envelope.from_[0]
        from_addr = f'{addr.mailbox.decode()}@{addr.host.decode()}' if addr.mailbox and addr.host else ''
        if addr.name:
            try:
                from_name = _decode_header(addr.name.decode('utf-8', 'replace'))
            except Exception:
                from_name = str(addr.name)

    to_parts = []
    if envelope.to:
        for a in envelope.to:
            if a.mailbox and a.host:
                to_parts.append(f'{a.mailbox.decode()}@{a.host.decode()}')

    date_obj = None
    try:
        if envelope.date:
            date_obj = envelope.date if isinstance(envelope.date, datetime) else parsedate_to_datetime(envelope.date)
    except Exception:
        date_obj = None

    flag_set = set()
    for f in (flags or []):
        try:
            flag_set.add(f.decode() if isinstance(f, bytes) else str(f))
        except Exception:
            pass

    return {
        'subject': subject[:998],
        'from_addr': from_addr[:500],
        'from_name': from_name[:255],
        'to_addr': ', '.join(to_parts)[:2000],
        'date': date_obj,
        'flags': list(flag_set),
        'is_seen': '\\Seen' in flag_set,
        'is_flagged': '\\Flagged' in flag_set,
        'is_answered': '\\Answered' in flag_set,
        'is_draft': '\\Draft' in flag_set,
        'raw_size': raw_size or 0,
    }


# UI klasör adı → IMAP'ta olası isimler
FOLDER_ALIASES = {
    'inbox': ['INBOX'],
    'spam': ['Junk', 'Spam', 'Junk E-mail', 'INBOX.Junk', 'INBOX.Spam', '.Junk', '.Spam'],
    'junk': ['Junk', 'Spam', 'Junk E-mail', 'INBOX.Junk', 'INBOX.Spam', '.Junk', '.Spam'],
    'sent': ['Sent', 'Sent Messages', 'INBOX.Sent', '.Sent'],
    'drafts': ['Drafts', 'INBOX.Drafts', '.Drafts'],
    'trash': ['Trash', 'INBOX.Trash', '.Trash', 'Deleted Messages'],
    'archive': ['Archive', 'INBOX.Archive', '.Archive', 'Archives'],
}


def is_spam_folder_name(folder_name: str) -> bool:
    """IMAP klasör adı spam/junk mı?"""
    raw = (folder_name or '').strip().lower()
    if not raw:
        return False
    tail = raw.split('/')[-1].replace('.', '')
    return tail in ('junk', 'spam', 'junk e-mail', 'junk email') or 'junk' in tail or tail.endswith('spam')


def is_standard_folder_name(folder_name: str) -> bool:
    """INBOX, Sent, Junk vb. standart klasör mü?"""
    raw = (folder_name or '').strip()
    if not raw:
        return True
    low = raw.lower()
    if low == 'inbox':
        return True
    tail = low.split('/')[-1].replace('.', '')
    for aliases in FOLDER_ALIASES.values():
        for alias in aliases:
            al = alias.lower()
            if al == low or al.split('/')[-1].replace('.', '') == tail:
                return True
    return False


def folder_display_name(folder_name: str) -> str:
    """UI için okunabilir klasör adı."""
    name = (folder_name or '').strip()
    if name.upper() == 'INBOX':
        return 'Gelen kutusu'
    if '.' in name:
        return name.split('.')[-1]
    if '/' in name:
        return name.split('/')[-1]
    return name


def sync_folders_from_imap(account, password: str) -> list[str]:
    """Sunucudaki tüm klasörleri DB'ye yansıt; isim listesi döndür."""
    from .models import MailFolder

    names = list_imap_folder_names(account, password)
    for name in names:
        MailFolder.objects.update_or_create(
            account=account,
            name=name,
            defaults={'display_name': folder_display_name(name)},
        )
    return names


def create_imap_folder(account, password: str, folder_name: str) -> str:
    """Yeni IMAP klasörü oluştur (Dovecot: INBOX.AltKlasor)."""
    label = (folder_name or '').strip()
    if not label:
        raise ValueError('Klasör adı gerekli')
    if len(label) > 120:
        raise ValueError('Klasör adı çok uzun')
    label = re.sub(r'[^\w\s\-_.]', '', label, flags=re.UNICODE).strip()
    if not label:
        raise ValueError('Geçersiz klasör adı')

    imap_name = label
    if not is_standard_folder_name(label):
        if '.' not in label and '/' not in label:
            imap_name = f'INBOX.{label}'

    with imap_connection(account, password) as client:
        existing = [entry[2] for entry in client.list_folders()]
        if imap_name in existing:
            raise ValueError('Bu klasör zaten var')
        client.create_folder(imap_name)

    sync_folder_metadata(account, password, imap_name, limit=50)
    return imap_name


def delete_imap_folder(account, password: str, folder_name: str) -> None:
    """Özel IMAP klasörünü sil."""
    name = (folder_name or '').strip()
    if not name or is_standard_folder_name(name):
        raise ValueError('Standart klasör silinemez')
    with imap_connection(account, password) as client:
        client.delete_folder(name)
    from .models import MailFolder

    MailFolder.objects.filter(account=account, name=name).delete()


def list_imap_folder_names(account, password: str) -> list[str]:
    with imap_connection(account, password) as client:
        return [entry[2] for entry in client.list_folders()]


def _folder_tail_key(folder: str) -> str:
    """'INBOX.Junk' / 'INBOX/Junk' / '.Junk' -> 'junk'."""
    raw = (folder or '').strip().lower()
    if not raw:
        return 'inbox'
    # Son ayırıcıdan sonrasını al (/ veya .)
    tail = raw.split('/')[-1]
    if '.' in tail:
        tail = tail.split('.')[-1]
    return tail.strip() or 'inbox'


def _detect_folder_prefix_and_sep(available: list[str]) -> tuple[str, str]:
    """Dovecot namespace öneki ve ayırıcısını algıla (örn. 'INBOX.' + '.' veya '' + '/')."""
    for name in available:
        if name.startswith('INBOX.'):
            return 'INBOX.', '.'
        if name.startswith('INBOX/'):
            return 'INBOX/', '/'
    return '', '.'


def _ensure_folder_exists(client, folder_name: str) -> None:
    """Hedef IMAP klasörü yoksa oluştur ve abone ol (TRYCREATE hatasını önler)."""
    if not folder_name or folder_name.upper() == 'INBOX':
        return
    try:
        if not client.folder_exists(folder_name):
            client.create_folder(folder_name)
            try:
                client.subscribe_folder(folder_name)
            except Exception:
                pass
    except Exception:
        try:
            client.create_folder(folder_name)
        except Exception:
            pass


def resolve_imap_folder(account, password: str, folder: str, *, create_if_missing: bool = False) -> str:
    """Webmail klasör adını sunucudaki gerçek IMAP klasörüne eşle (isteğe bağlı oluştur)."""
    wanted = (folder or 'INBOX').strip()
    try:
        available = list_imap_folder_names(account, password)
    except Exception:
        return wanted

    if wanted in available:
        return wanted

    for name in available:
        if name.lower() == wanted.lower():
            return name

    key = _folder_tail_key(wanted)
    for candidate in FOLDER_ALIASES.get(key, [wanted]):
        if candidate in available:
            return candidate
        cand_low = candidate.lower()
        for name in available:
            nl = name.lower()
            if nl == cand_low or nl.endswith('/' + cand_low) or nl.endswith('.' + cand_low):
                return name

    # Klasör sunucuda henüz yoksa namespace formatına uygun ad oluştur
    prefix, _sep = _detect_folder_prefix_and_sep(available)
    canonical = FOLDER_ALIASES.get(key, [wanted])[0]
    if prefix and not canonical.upper().startswith('INBOX') and canonical.upper() != 'INBOX':
        target = prefix + canonical.lstrip('./')
    else:
        target = canonical

    if create_if_missing and target.upper() != 'INBOX':
        try:
            with imap_connection(account, password) as client:
                _ensure_folder_exists(client, target)
        except Exception:
            pass
    return target


def _bodystructure_has_attachment(bs) -> bool:
    """IMAP BODYSTRUCTURE tuple'ı içinde gerçek dosya eki olup olmadığını algıla."""
    if not bs:
        return False
    if isinstance(bs, (list, tuple)):
        for idx, item in enumerate(bs):
            if isinstance(item, (bytes, str)):
                s = item.decode('utf-8', errors='ignore') if isinstance(item, bytes) else item
                if s.lower() == 'attachment':
                    return True
                if s.lower() == 'filename' and idx + 1 < len(bs):
                    return True
            elif isinstance(item, (list, tuple)) and _bodystructure_has_attachment(item):
                return True
    return False


def sync_folder_metadata(account, password: str, folder_name: str = 'INBOX', *, limit: int = 200) -> dict:
    """Folder içindeki son N mesajın metadata'sını DB cache'e alır."""
    from django.utils import timezone as dj_tz
    from .models import MailFolder, MailMessageCache

    with imap_connection(account, password) as client:
        select_info = client.select_folder(folder_name)
        uidvalidity = select_info.get(b'UIDVALIDITY') or 0
        total = select_info.get(b'EXISTS') or 0

        folder_obj, created = MailFolder.objects.get_or_create(
            account=account,
            name=folder_name,
            defaults={
                'display_name': folder_name,
                'uidvalidity': uidvalidity,
                'total': total,
                'last_synced': dj_tz.now(),
            },
        )
        if not created:
            folder_obj.uidvalidity = uidvalidity
            folder_obj.total = total
            folder_obj.last_synced = dj_tz.now()
            folder_obj.save(update_fields=['uidvalidity', 'total', 'last_synced'])

        uids = client.search(['ALL'])
        if not uids:
            MailMessageCache.objects.filter(folder=folder_obj, is_deleted=False).update(is_deleted=True)
            folder_obj.unread = 0
            folder_obj.save(update_fields=['unread'])
            return {'folder': folder_name, 'fetched': 0, 'unread': 0, 'new_uids': []}

        existing_uids = set(
            MailMessageCache.objects.filter(folder=folder_obj, is_deleted=False).values_list('uid', flat=True)
        )
        live_uid_set = set(uids)
        removed_uids = existing_uids - live_uid_set
        if removed_uids:
            MailMessageCache.objects.filter(folder=folder_obj, uid__in=list(removed_uids)).update(is_deleted=True)

        recent_uids = uids[-limit:]
        new_uids = [u for u in recent_uids if u not in existing_uids]
        fetch_data = client.fetch(
            recent_uids,
            [
                'ENVELOPE',
                'FLAGS',
                'RFC822.SIZE',
                'BODYSTRUCTURE',
                'BODY.PEEK[HEADER.FIELDS (FROM SENDER REPLY-TO RETURN-PATH SUBJECT MESSAGE-ID CC AUTHENTICATION-RESULTS RECEIVED-SPF)]',
            ],
        )

        from .sender import (
            build_sender_info,
            sender_info_from_imap_headers,
            should_block_inbound,
        )

        is_inbound = folder_name.upper() == 'INBOX' or is_spam_folder_name(folder_name)
        account_email = account.email

        fetched = 0
        for uid, data in fetch_data.items():
            envelope = data.get(b'ENVELOPE')
            flags = data.get(b'FLAGS', [])
            size = data.get(b'RFC822.SIZE', 0)
            if not envelope:
                continue

            meta = _parse_envelope_to_meta(envelope, size, list(flags))
            meta['has_attachments'] = _bodystructure_has_attachment(data.get(b'BODYSTRUCTURE'))
            if getattr(envelope, 'message_id', None):
                mid = envelope.message_id
                meta['message_id'] = (mid.decode('utf-8', errors='replace') if isinstance(mid, bytes) else str(mid))[:512]
            if getattr(envelope, 'cc', None):
                cc_addrs = []
                for addr in (envelope.cc or []):
                    mb = (addr.mailbox or b'').decode('utf-8', errors='replace') if isinstance(addr.mailbox, bytes) else str(addr.mailbox or '')
                    hs = (addr.host or b'').decode('utf-8', errors='replace') if isinstance(addr.host, bytes) else str(addr.host or '')
                    if mb and hs:
                        cc_addrs.append(f'{mb}@{hs}')
                if cc_addrs:
                    meta['cc_addr'] = ', '.join(cc_addrs)

            header_raw = None
            for key, val in data.items():
                if isinstance(key, bytes) and b'HEADER.FIELDS' in key:
                    header_raw = val
                    break
            if header_raw:
                sender = sender_info_from_imap_headers(
                    header_raw, account_email, is_inbound=is_inbound,
                )
            else:
                sender = build_sender_info(
                    from_raw=meta.get('from_name', '') + (
                        f' <{meta["from_addr"]}>' if meta.get('from_addr') else ''
                    ),
                    account_email=account_email,
                    is_inbound=is_inbound,
                    subject=meta.get('subject', ''),
                )
            if sender.get('from_email'):
                meta['from_addr'] = sender['from_email'][:500]
                meta['from_name'] = (sender.get('from_name') or '')[:255]
            meta['sender_meta'] = sender

            if is_inbound and should_block_inbound(sender):
                MailMessageCache.objects.filter(folder=folder_obj, uid=uid).update(is_deleted=True)
                continue

            meta['is_deleted'] = False

            try:
                MailMessageCache.objects.update_or_create(
                    folder=folder_obj, uid=uid,
                    defaults=meta,
                )
            except Exception as exc:
                if 'sender_meta' in str(exc):
                    meta.pop('sender_meta', None)
                    MailMessageCache.objects.update_or_create(
                        folder=folder_obj, uid=uid,
                        defaults=meta,
                    )
                else:
                    raise
            fetched += 1

        try:
            unread_count = len(client.search(['UNSEEN']))
        except Exception:
            unread_count = MailMessageCache.objects.filter(folder=folder_obj, is_deleted=False, is_seen=False).count()

        folder_obj.unread = unread_count
        folder_obj.save(update_fields=['unread'])

    return {'folder': folder_name, 'fetched': fetched, 'unread': unread_count, 'new_uids': new_uids}


def bulk_set_flags(account, password: str, folder_name: str, uids: list[int], flag: str, *, add: bool = True) -> int:
    """Tek IMAP bağlantısında çoklu UID için bayrak güncelle."""
    clean = [int(u) for u in uids if int(u) > 0]
    if not clean:
        return 0
    with imap_connection(account, password) as client:
        client.select_folder(folder_name)
        if add:
            client.add_flags(clean, [flag])
        else:
            client.remove_flags(clean, [flag])
    return len(clean)


def bulk_move_messages(account, password: str, src_folder: str, uids: list[int], dst_folder: str) -> int:
    """Tek IMAP bağlantısında çoklu UID taşı (hedef klasör yoksa oluşturur, move fallback'li)."""
    clean = [int(u) for u in uids if int(u) > 0]
    if not clean or src_folder.lower() == dst_folder.lower():
        return 0
    with imap_connection(account, password) as client:
        _ensure_folder_exists(client, dst_folder)
        client.select_folder(src_folder)
        try:
            client.move(clean, dst_folder)
        except Exception:
            client.copy(clean, dst_folder)
            client.delete_messages(clean)
            client.expunge()
    return len(clean)


def bulk_delete_messages(account, password: str, folder_name: str, uids: list[int]) -> int:
    """Tek IMAP bağlantısında çoklu UID'yi sil.

    Trash veya Spam/Junk klasöründeyse doğrudan kalıcı siler; diğer klasörlerden
    Trash klasörüne taşır (Trash yoksa otomatik oluşturur).
    """
    clean = [int(u) for u in uids if int(u) > 0]
    if not clean:
        return 0
    if is_trash_folder_name(folder_name) or is_spam_folder_name(folder_name):
        with imap_connection(account, password) as client:
            client.select_folder(folder_name)
            client.delete_messages(clean)
            client.expunge()
        return len(clean)
    trash_folder = resolve_imap_folder(account, password, 'Trash', create_if_missing=True)
    if trash_folder.lower() == folder_name.lower():
        with imap_connection(account, password) as client:
            client.select_folder(folder_name)
            client.delete_messages(clean)
            client.expunge()
        return len(clean)
    return bulk_move_messages(account, password, folder_name, clean, trash_folder)


def sync_standard_folders(account, password: str, *, limit: int = 200) -> dict:
    """INBOX + Sent + Drafts + Trash — sunucudaki gerçek klasör adlarıyla."""
    seen = set()
    results = []
    errors = []
    for ui_key in ('inbox', 'spam', 'sent', 'drafts', 'trash', 'archive'):
        try:
            seed = FOLDER_ALIASES[ui_key][0]
            imap_name = resolve_imap_folder(account, password, seed)
            if imap_name in seen:
                continue
            seen.add(imap_name)
            results.append(sync_folder_metadata(account, password, imap_name, limit=limit))
        except Exception as exc:
            errors.append({'folder': ui_key, 'error': str(exc)})
    return {'synced': results, 'errors': errors}


def _extract_raw_rfc822(entry: dict | None) -> bytes:
    if not isinstance(entry, dict):
        return b''
    for key in (b'BODY[]', b'RFC822', 'BODY[]', 'RFC822'):
        val = entry.get(key)
        if val:
            return val if isinstance(val, (bytes, bytearray)) else str(val).encode('utf-8', errors='replace')
    for key, val in entry.items():
        if isinstance(key, bytes) and key.upper().startswith(b'BODY[') and val:
            return val if isinstance(val, (bytes, bytearray)) else str(val).encode('utf-8', errors='replace')
    return b''


def _decode_part_bytes(payload: bytes, charset: str | None) -> str:
    if not payload:
        return ''
    for enc in (charset, 'utf-8', 'windows-1254', 'iso-8859-9', 'latin-1'):
        if not enc:
            continue
        try:
            return payload.decode(enc)
        except Exception:
            continue
    return payload.decode('utf-8', errors='replace')


def fetch_message_body(account, password: str, folder_name: str, uid: int) -> dict:
    """Bir mesajın HTML ve plain body'sini IMAP'tan getirir (klasör otomatik çözülür)."""
    imap_folder = resolve_imap_folder(account, password, folder_name)
    with imap_connection(account, password) as client:
        client.select_folder(imap_folder)
        data = client.fetch([uid], ['BODY.PEEK[]'])
        entry = data.get(uid) or data.get(int(uid)) or (next(iter(data.values())) if data else None)
        raw = _extract_raw_rfc822(entry)
        if not raw:
            data2 = client.fetch([uid], ['RFC822'])
            entry2 = data2.get(uid) or data2.get(int(uid)) or (next(iter(data2.values())) if data2 else None)
            raw = _extract_raw_rfc822(entry2)
        if not raw:
            return {'html': '', 'plain': '', 'attachments': []}

        msg = email.message_from_bytes(raw)

        html_body = ''
        plain_body = ''
        attachments: list[dict] = []

        for part in msg.walk():
            ctype = (part.get_content_type() or '').lower()
            disposition = (part.get('Content-Disposition') or '').lower()

            if 'attachment' in disposition or (part.get_filename() and ctype not in ('text/plain', 'text/html')):
                filename = _decode_header(part.get_filename() or 'attachment')
                payload = part.get_payload(decode=True) or b''
                attachments.append({
                    'index': len(attachments),
                    'filename': filename,
                    'mime_type': ctype,
                    'size': len(payload),
                })
                continue

            if part.is_multipart():
                continue

            payload = part.get_payload(decode=True)
            if payload is None:
                raw_p = part.get_payload()
                content = raw_p if isinstance(raw_p, str) else ''
            else:
                content = _decode_part_bytes(payload, part.get_content_charset())

            if ctype == 'text/html' and not html_body:
                html_body = content
            elif ctype == 'text/plain' and not plain_body:
                plain_body = content

        if not html_body and not plain_body:
            # Beklenmeyen MIME yapılarında (ör. text/enriched veya düz payload) son çare metin çıkarımı
            raw_p = msg.get_payload(decode=True)
            if isinstance(raw_p, (bytes, bytearray)):
                plain_body = _decode_part_bytes(bytes(raw_p), msg.get_content_charset())

        from .sender import sender_info_from_message

        is_inbound = imap_folder.upper() == 'INBOX' or is_spam_folder_name(imap_folder)
        sender = sender_info_from_message(msg, account.email, is_inbound=is_inbound)

        return {
            'html': html_body,
            'plain': plain_body,
            'attachments': attachments,
            'sender': sender,
            'folder': imap_folder,
        }


def set_flag(account, password: str, folder_name: str, uid: int, flag: str, *, add: bool = True) -> None:
    """\Seen, \Flagged gibi flag'leri ekle/kaldır."""
    with imap_connection(account, password) as client:
        client.select_folder(folder_name)
        if add:
            client.add_flags([uid], [flag])
        else:
            client.remove_flags([uid], [flag])


def move_message(account, password: str, folder_name: str, uid: int, target_folder: str) -> None:
    with imap_connection(account, password) as client:
        _ensure_folder_exists(client, target_folder)
        client.select_folder(folder_name)
        try:
            client.move([uid], target_folder)
        except Exception:
            client.copy([uid], target_folder)
            client.delete_messages([uid])
            client.expunge()


def delete_message(account, password: str, folder_name: str, uid: int) -> None:
    with imap_connection(account, password) as client:
        client.select_folder(folder_name)
        client.delete_messages([uid])
        client.expunge()


_SENT_FOLDER_CANDIDATES = ('Sent', 'Sent Messages', 'INBOX.Sent', 'Sent Items')


def resolve_sent_folder_name(account, password: str) -> str:
    """Hesabın Sent klasör adını bul."""
    with imap_connection(account, password) as client:
        for _flags, _delimiter, name in client.list_folders():
            if name in _SENT_FOLDER_CANDIDATES:
                return name
            if isinstance(name, str) and name.lower() in ('sent', 'sent messages', 'sent items'):
                return name
    return 'Sent'


def append_message_to_sent(account, password: str, raw_message: bytes) -> str:
    """Gönderilen mesajı IMAP Sent klasörüne ekle; klasör adını döndür."""
    folder = resolve_sent_folder_name(account, password)
    with imap_connection(account, password) as client:
        client.append(folder, raw_message, [b'\\Seen'], None)
    return folder


def build_mime_draft(
    account,
    *,
    to: str = '',
    subject: str = '',
    body_text: str = '',
    body_html: str = '',
    cc: str = '',
) -> bytes:
    """Taslak için RFC822 ham mesaj."""
    from email.message import EmailMessage

    msg = EmailMessage()
    msg['From'] = account.email
    if to:
        msg['To'] = to
    if cc:
        msg['Cc'] = cc
    msg['Subject'] = subject or '(taslak)'
    if body_html:
        msg.set_content(body_text or '', subtype='plain', charset='utf-8')
        msg.add_alternative(body_html, subtype='html', charset='utf-8')
    else:
        msg.set_content(body_text or '', subtype='plain', charset='utf-8')
    return msg.as_bytes()


def fetch_attachment_by_index(
    account,
    password: str,
    folder_name: str,
    uid: int,
    index: int,
) -> dict:
    """Mesajın index'inci ek dosyasını getir."""
    with imap_connection(account, password) as client:
        client.select_folder(folder_name)
        data = client.fetch([uid], ['RFC822'])
        raw = data.get(uid, {}).get(b'RFC822')
        if not raw:
            raise ValueError('Mesaj bulunamadı')

        msg = email.message_from_bytes(raw)
        att_index = 0
        for part in msg.walk():
            disposition = (part.get('Content-Disposition') or '').lower()
            if 'attachment' not in disposition and not part.get_filename():
                continue
            if att_index == index:
                filename = _decode_header(part.get_filename() or 'attachment')
                payload = part.get_payload(decode=True) or b''
                return {
                    'filename': filename,
                    'mime_type': part.get_content_type() or 'application/octet-stream',
                    'data': payload,
                }
            att_index += 1
    raise ValueError('Ek dosya bulunamadı')


def is_trash_folder_name(name: str) -> bool:
    low = (name or '').strip().lower()
    if not low:
        return False
    tail = _folder_tail_key(low)
    for alias in FOLDER_ALIASES.get('trash', []):
        al = alias.lower()
        if low == al or low.endswith('/' + al) or low.endswith('.' + al):
            return True
    return tail in ('trash', 'deleted messages', 'deleted', 'bin')


def trash_or_delete_message(account, password: str, folder_name: str, uid: int) -> str:
    """Trash veya Spam/Junk içindeyse kalıcı sil; diğer klasörlerden Çöp kutusuna taşı."""
    if is_trash_folder_name(folder_name) or is_spam_folder_name(folder_name):
        delete_message(account, password, folder_name, uid)
        return 'deleted'
    target = resolve_imap_folder(account, password, 'Trash', create_if_missing=True)
    if target.lower() == folder_name.lower():
        delete_message(account, password, folder_name, uid)
        return 'deleted'
    move_message(account, password, folder_name, uid, target)
    return 'trashed'


def append_message_to_drafts(account, password: str, raw_message: bytes) -> tuple[str, int]:
    """Taslağı IMAP Drafts klasörüne ekle; (folder, uid) döner."""
    folder = resolve_imap_folder(account, password, 'Drafts')
    with imap_connection(account, password) as client:
        uid = client.append(folder, raw_message, [b'\\Draft'], None)
    return folder, int(uid or 0)


def remove_draft_message(account, password: str, uid: int) -> None:
    """Önceki taslak satırını sil (yeniden kayıt öncesi)."""
    folder = resolve_imap_folder(account, password, 'Drafts')
    delete_message(account, password, folder, uid)
