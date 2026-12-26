"""Giden e-postaların spama düşmesini önlemek için teslim edilebilirlik (deliverability) motoru.

SPF, DKIM (canlı DNS eşleşmesi), DMARC, PTR/rDNS, FCrDNS, MX, TLS-RPT ve DNSBL
kontrollerini birleştirerek 0–100 arası skor ve Türkçe aksiyon listesi üretir.
"""
from __future__ import annotations

import html as _html
import re
import socket
from typing import Any


_TAG_RE = re.compile(r'<[^>]+>')
_BLOCK_RE = re.compile(r'</?(?:p|div|br|li|tr|h[1-6]|blockquote)\b[^>]*>', re.I)
_STYLE_SCRIPT_RE = re.compile(r'<(?:style|script)\b[^>]*>[\s\S]*?</(?:style|script)>', re.I)


def html_to_plain_text(raw_html: str) -> str:
    """HTML e-posta gövdesinden temiz düz metin üret (MIME_HTML_ONLY spam cezasını önler)."""
    if not raw_html:
        return ''
    text = _STYLE_SCRIPT_RE.sub('', raw_html)
    text = _BLOCK_RE.sub('\n', text)
    text = _TAG_RE.sub('', text)
    text = _html.unescape(text)
    lines = [re.sub(r'[ \t]+', ' ', ln).strip() for ln in text.splitlines()]
    out_lines: list[str] = []
    blank = False
    for ln in lines:
        if not ln:
            if not blank and out_lines:
                out_lines.append('')
            blank = True
        else:
            out_lines.append(ln)
            blank = False
    return '\n'.join(out_lines).strip()


def wrap_clean_html(body_html: str) -> str:
    """Fragment HTML'i standart RFC uyumlu HTML belge sarmalayıcısına alır."""
    h = (body_html or '').strip()
    if not h:
        return ''
    if re.search(r'<html\b', h, re.I):
        return h
    return (
        '<!DOCTYPE html>'
        '<html lang="tr">'
        '<head><meta charset="utf-8"></head>'
        '<body style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Arial,sans-serif;'
        'font-size:14px;line-height:1.55;color:#1f2937;">'
        f'{h}'
        '</body></html>'
    )


def _dns_txt(name: str, timeout: float = 4.0) -> list[str]:
    try:
        import dns.resolver

        res = dns.resolver.Resolver()
        res.timeout = timeout
        res.lifetime = timeout * 1.5
        answers = res.resolve(name, 'TXT')
        out = []
        for r in answers:
            # Birden fazla 255-char parçalı TXT kaydını birleştir
            parts = getattr(r, 'strings', None)
            if parts:
                out.append(''.join(p.decode('utf-8', errors='replace') for p in parts))
            else:
                out.append(str(r).strip('"'))
        return out
    except Exception:
        return []


def _dns_mx(domain: str, timeout: float = 4.0) -> list[str]:
    try:
        import dns.resolver

        res = dns.resolver.Resolver()
        res.timeout = timeout
        res.lifetime = timeout * 1.5
        return [str(r.exchange).rstrip('.').lower() for r in res.resolve(domain, 'MX')]
    except Exception:
        return []


def _dns_ptr_and_fcrdns(ip: str, expected_host: str) -> dict[str, Any]:
    if not ip:
        return {'ok': False, 'ptr': '', 'fcrdns_ok': False, 'matches_hostname': False}
    ptr = ''
    try:
        ptr = (socket.gethostbyaddr(ip)[0] or '').rstrip('.').lower()
    except Exception:
        try:
            import dns.resolver
            import dns.reversename

            rev = dns.reversename.from_address(ip)
            res = dns.resolver.Resolver()
            res.timeout = 4.0
            res.lifetime = 6.0
            ans = res.resolve(rev, 'PTR')
            ptr = str(ans[0]).rstrip('.').lower()
        except Exception:
            ptr = ''

    fcrdns_ok = False
    if ptr:
        try:
            ips = {info[4][0] for info in socket.getaddrinfo(ptr, None, socket.AF_INET)}
            fcrdns_ok = ip in ips
        except Exception:
            fcrdns_ok = False

    exp = (expected_host or '').strip().rstrip('.').lower()
    matches_host = bool(ptr and exp and ptr == exp)
    return {
        'ok': bool(ptr and fcrdns_ok),
        'ptr': ptr,
        'fcrdns_ok': fcrdns_ok,
        'matches_hostname': matches_host,
    }


def assess_domain_deliverability(
    domain_name: str,
    *,
    mail_hostname: str = '',
    server_ip: str = '',
) -> dict[str, Any]:
    """Domain için 0–100 arası teslim edilebilirlik (anti-spam) analizi."""
    from core.models import MailDomain
    from dns_providers.records import detect_public_ip, parse_dkim_record_parts
    from monitoring.dnsbl_checker import check_ip

    dom = (domain_name or '').strip().lower()
    domain_obj = MailDomain.objects.filter(name=dom).first()
    mail_host = (mail_hostname or '').strip().lower() or f'mail.{dom}'
    ip = (server_ip or '').strip() or (detect_public_ip() or '')

    checks: list[dict[str, Any]] = []
    actions: list[str] = []
    score = 0

    # 1. MX (10 puan)
    mx_hosts = _dns_mx(dom)
    mx_ok = bool(mx_hosts)
    if mx_ok:
        score += 10
    else:
        actions.append(f'{dom} için MX kaydı ekleyin (öncelik 10 → {mail_host}).')
    checks.append({'id': 'mx', 'label': 'MX Kaydı', 'ok': mx_ok, 'detail': ', '.join(mx_hosts) or 'Bulunamadı'})

    # 2. SPF (20 puan)
    txt_root = _dns_txt(dom)
    spf_records = [t for t in txt_root if t.lower().startswith('v=spf1')]
    spf_ok = len(spf_records) == 1
    spf_detail = spf_records[0] if spf_records else 'Bulunamadı'
    if len(spf_records) > 1:
        spf_ok = False
        spf_detail = f'{len(spf_records)} adet SPF kaydı var (yalnızca 1 olmalı!)'
        actions.append('Çift SPF kaydı RFC 7208 ihlalidir — yalnızca tek bir v=spf1 kaydı bırakın.')
    elif not spf_records:
        actions.append(f'SPF TXT kaydı ekleyin: v=spf1 mx a:{mail_host}' + (f' ip4:{ip}' if ip else '') + ' -all')
    else:
        score += 15
        if '-all' in spf_records[0] or '~all' in spf_records[0]:
            score += 5
        else:
            actions.append('SPF kaydınızın sonunu ~all veya -all ile kapatın.')
    checks.append({'id': 'spf', 'label': 'SPF', 'ok': spf_ok, 'detail': spf_detail})

    # 3. DKIM (25 puan)
    dkim_ok = False
    dkim_detail = 'DB kaydı yok'
    if domain_obj and domain_obj.dkim_record:
        parsed = parse_dkim_record_parts(domain_obj)
        if parsed:
            sel_label, expected_val = parsed
            fqdn = f'{sel_label}.{dom}'
            live_dkim = [t for t in _dns_txt(fqdn) if 'v=DKIM1' in t]
            if live_dkim:
                exp_p = re.search(r'p=([A-Za-z0-9+/=]+)', expected_val)
                got_p = re.search(r'p=([A-Za-z0-9+/=]+)', live_dkim[0].replace(' ', ''))
                if exp_p and got_p and exp_p.group(1) == got_p.group(1):
                    dkim_ok = True
                    score += 25
                    dkim_detail = f'{fqdn} doğrulandı (anahtar eşleşiyor)'
                else:
                    score += 10
                    dkim_detail = f'{fqdn} yayınlı ama public key DB ile uyuşmuyor'
                    actions.append(f'{fqdn} DKIM TXT kaydını paneldeki güncel anahtarla senkronlayın.')
            else:
                dkim_detail = f'{fqdn} DNS kaydı bulunamadı'
                actions.append(f'DKIM TXT kaydını ({fqdn}) DNS sağlayıcınıza ekleyin.')
    else:
        actions.append('Panel → Domainler üzerinden 2048-bit DKIM anahtarı üretin.')
    checks.append({'id': 'dkim', 'label': 'DKIM (2048-bit)', 'ok': dkim_ok, 'detail': dkim_detail})

    # 4. DMARC (15 puan)
    dmarc_txts = [t for t in _dns_txt(f'_dmarc.{dom}') if t.lower().startswith('v=dmarc1')]
    dmarc_ok = bool(dmarc_txts)
    if dmarc_ok:
        rec = dmarc_txts[0]
        if 'p=reject' in rec.lower() or 'p=quarantine' in rec.lower():
            score += 15
        else:
            score += 10
            actions.append('DMARC politikanız p=none; SPF ve DKIM doğrulandıktan sonra p=quarantine yapın.')
        dmarc_detail = rec
    else:
        dmarc_detail = 'Bulunamadı'
        actions.append(f'_dmarc.{dom} TXT kaydı ekleyin: v=DMARC1; p=quarantine; rua=mailto:dmarc@{dom}; adkim=r; aspf=r')
    checks.append({'id': 'dmarc', 'label': 'DMARC', 'ok': dmarc_ok, 'detail': dmarc_detail})

    # 5. PTR / rDNS & FCrDNS (15 puan)
    ptr_info = _dns_ptr_and_fcrdns(ip, mail_host)
    if ptr_info['ok'] and ptr_info['matches_hostname']:
        score += 15
    elif ptr_info['ok']:
        score += 10
        actions.append(
            f'VPS/Sunucu sağlayıcınızdan {ip} IP’sinin PTR (Reverse DNS) kaydını '
            f'"{mail_host}" olarak ayarlayın (şu an: {ptr_info["ptr"]}).'
        )
    else:
        actions.append(
            f'Sunucu IP’si ({ip or "?"}) için PTR / Reverse DNS ({mail_host}) tanımlı değil. '
            'Gmail ve Outlook, PTR kaydı olmayan sunucuları doğrudan spama atar veya reddeder.'
        )
    checks.append({
        'id': 'ptr',
        'label': 'PTR / rDNS & FCrDNS',
        'ok': bool(ptr_info['ok']),
        'detail': f"{ptr_info['ptr'] or 'Yok'} (FCrDNS: {'OK' if ptr_info['fcrdns_ok'] else 'Hata'})",
    })

    # 6. DNSBL Temizlik (10 puan)
    dnsbl_ok = True
    dnsbl_detail = 'IP tespit edilemedi'
    if ip:
        bl = check_ip(ip, timeout=3.0)
        dnsbl_ok = bool(bl.get('clean', True))
        listed = int(bl.get('listed_count') or 0)
        if dnsbl_ok:
            score += 10
            dnsbl_detail = f'{ip} tüm kara listelerde temiz'
        else:
            dnsbl_detail = f'{ip} {listed} kara listede görünüyor!'
            actions.append(f'IP adresiniz ({ip}) {listed} DNSBL kara listesinde — delist başvurusu yapın veya temiz SMTP relay kullanın.')
    checks.append({'id': 'dnsbl', 'label': 'IP İtibar (DNSBL)', 'ok': dnsbl_ok, 'detail': dnsbl_detail})

    # 7. TLS-RPT (bonus 5 puan)
    tlsrpt = [t for t in _dns_txt(f'_smtp._tls.{dom}') if 'v=tlsrptv1' in t.lower()]
    tlsrpt_ok = bool(tlsrpt)
    if tlsrpt_ok:
        score = min(100, score + 5)
    else:
        actions.append(f'İsteğe bağlı ama önerilen TLS-RPT kaydı ekleyin: _smtp._tls.{dom} → v=TLSRPTv1; rua=mailto:postmaster@{dom}')
    checks.append({'id': 'tlsrpt', 'label': 'SMTP TLS-RPT', 'ok': tlsrpt_ok, 'detail': tlsrpt[0] if tlsrpt else 'Tanımlı değil'})

    grade = 'A' if score >= 90 else ('B' if score >= 75 else ('C' if score >= 55 else 'D'))
    return {
        'success': True,
        'domain': dom,
        'mail_hostname': mail_host,
        'server_ip': ip,
        'score': min(100, score),
        'grade': grade,
        'inbox_ready': score >= 80,
        'checks': checks,
        'action_items': actions,
    }
