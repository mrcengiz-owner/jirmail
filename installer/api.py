"""Installer için django-ninja router.

Endpoint'ler:
    GET  /api/installer/bootstrap           Ortam yetenekleri + install_modes + önerilen profil
    POST /api/installer/test-db           PostgreSQL bağlantı testi (kurulum öncesi)
    GET  /api/installer/mail-stack-status Mail SMTP/IMAP + Docker durumu (sihirbaz)
    POST /api/installer/mail-auto-setup        Postfix+Dovecot + panel ağı (otomatik)
    POST /api/installer/mail-stack-provision   (mail-auto-setup ile aynı)
    POST /api/installer/start             Kurulum çalışmasını başlatır (run_id döner)
    ...

install_profile: canonical compose_stack | docker_stack | platform_env | platform_manual
veya alias (ör. coolify, dokploy, cpanel → aynı canonical yollara normalize edilir).
"""
import os
import secrets
import threading
from typing import Any, Dict, Optional

from django.http import HttpRequest, JsonResponse
from ninja import Router, Schema
from pydantic import Field

from .models import InstallationRun, InstallationStep
from .orchestrator import _resolve_profile_and_client, run_installation
from .mail_connectivity import auto_setup_mail_services
from .bootstrap_jobs import bootstrap_state_snapshot, start_bootstrap_async
from .single_server import bootstrap_single_server, discover_stack_paths
from .mail_stack import collect_installer_mail_stack_status, provision_mail_stack_docker
from .port_check import scan_mail_stack_ports
from .profiles import (
    PROFILE_DOCKER_STACK,
    PROFILE_PLATFORM_MANUAL,
    install_modes_for_ui,
    normalize_install_profile,
    probe_capabilities,
    suggested_profile_from_capabilities,
    validate_manual_db_connection,
)
from .sse import sse_response
from jir_core.dashboard_auth import require_installer_access


router = Router()


def _guard_install(request, *, allow_panel_when_installed: bool = False):
    """Kurulum sonrası mutasyonları kapat / panel ile sınırla."""
    return require_installer_access(
        request, allow_panel_when_installed=allow_panel_when_installed
    )



class DbManualSchema(Schema):
    host: str = ''
    port: int = 5432
    name: str = ''
    user: str = ''
    password: str = ''


class StartInstallSchema(Schema):
    domain: str
    admin_email: str
    admin_password: str
    instance_id: str
    jir_local_key: str
    postgres_password: str = ''
    postgres_db: str = 'jir_mail_prod'
    postgres_user: str = 'postgres'
    mail_hostname: str = ''
    dns_provider: str = 'manual'
    dns_credentials: Dict[str, Any] = Field(default_factory=dict)
    install_profile: str = Field(
        default='docker_stack',
        description=(
            'Canonical: docker_stack | platform_env | platform_manual. '
            'Alias örnekleri: coolify, dokploy, railway → platform_env; '
            'cpanel, plesk, external_postgres → platform_manual; compose, docker → docker_stack.'
        ),
    )
    db_manual: Optional[DbManualSchema] = None
    # docker_stack: servisleri sırayla kur; smart = uyumsuz/hasta ise konteyneri sil-yenile, force = her zaman sil-yenile
    stack_service_policy: str = Field(
        default='smart',
        description='docker_stack için: smart | force_recreate',
    )
    stack_skip_busy_host_ports: bool = Field(
        default=True,
        description='docker_stack: 25/587/993/143 hostta doluysa publish etme (kurulum devam eder)',
    )


class TestDbSchema(Schema):
    host: str
    port: int = 5432
    name: str
    user: str
    password: str = ''


@router.get('/bootstrap', summary='Kurulum sihirbazı ortam bilgisi')
def installer_bootstrap(request: HttpRequest):
    """Docker / DATABASE_URL yetenekleri, önerilen profil ve UI mod listesi."""
    denied = _guard_install(request, allow_panel_when_installed=True)
    if denied:
        return denied

    cap = probe_capabilities()
    url = os.getenv('DATABASE_URL', '').strip()
    out: Dict[str, Any] = {
        'has_database_url': cap['has_database_url'],
        'docker_available': cap['docker_available'],
        'managed_install_forced': cap.get('managed_install_forced', False),
        'suggested_profile': suggested_profile_from_capabilities(cap),
        'install_modes': install_modes_for_ui(cap),
    }
    if url:
        try:
            from urllib.parse import urlparse

            p = urlparse(url)
            dbname = (p.path or '').lstrip('/') or ''
            out['database_host_hint'] = p.hostname or ''
            out['database_name_hint'] = (dbname[:24] + '...') if len(dbname) > 24 else dbname
        except Exception:
            out['database_host_hint'] = ''
            out['database_name_hint'] = ''
    else:
        out['database_host_hint'] = ''
        out['database_name_hint'] = ''
    if cap.get('docker_available'):
        out['host_mail_ports'] = scan_mail_stack_ports()
    else:
        out['host_mail_ports'] = None
    try:
        from management.deploy_readiness import collect_deploy_readiness

        dr = collect_deploy_readiness()
        out['deploy_readiness'] = {
            'status': dr.get('status'),
            'deployment': dr.get('deployment'),
            'summary_lines': dr.get('summary_lines', []),
            'checks': [
                {k: c[k] for k in ('id', 'title', 'status', 'message', 'hint')}
                for c in (dr.get('checks') or [])
                if c.get('status') != 'ok'
            ],
        }
    except Exception as exc:
        out['deploy_readiness'] = {'status': 'warning', 'message': str(exc)}
    out['stack_paths'] = discover_stack_paths()
    out['compose_stack'] = bool(cap.get('compose_stack') or out['stack_paths'].get('compose_stack'))
    out['single_server'] = True
    return out


class BootstrapStackSchema(Schema):
    domain: str = ''
    mail_hostname: str = ''
    install_profile: str = 'docker_stack'
    postgres_password: str = ''
    postgres_db: str = 'jir_mail_prod'
    postgres_user: str = 'postgres'
    stack_service_policy: str = 'smart'
    stack_skip_busy_host_ports: bool = True


@router.post('/bootstrap-stack', summary='Tek sunucu — stack + mail TLS (sihirbaz başlangıcı)')
def bootstrap_stack(request: HttpRequest, data: BootstrapStackSchema):
    """Sayfa açılışında: dizinleri bul, Docker konteynerlerini oluştur, TLS doğrula."""
    denied = _guard_install(request, allow_panel_when_installed=False)
    if denied:
        return denied

    dom = (data.domain or '').strip()
    cfg = {
        'domain': dom,
        'mail_hostname': (data.mail_hostname or '').strip() or (f'mail.{dom}' if dom else ''),
        'install_profile': data.install_profile,
        'postgres_password': data.postgres_password,
        'postgres_db': data.postgres_db,
        'postgres_user': data.postgres_user,
        'stack_service_policy': data.stack_service_policy,
        'stack_skip_busy_host_ports': bool(data.stack_skip_busy_host_ports),
    }
    return start_bootstrap_async(cfg)


@router.get('/bootstrap-stack/status', summary='Bootstrap iş durumu')
def bootstrap_stack_status(request: HttpRequest):
    denied = _guard_install(request, allow_panel_when_installed=True)
    if denied:
        return denied
    snap = bootstrap_state_snapshot()
    if snap.get('status') == 'done' and snap.get('result'):
        return snap['result']
    return snap


@router.post('/test-db', summary='PostgreSQL bağlantı testi')
def test_db_connection(request: HttpRequest, data: TestDbSchema):
    denied = _guard_install(request, allow_panel_when_installed=False)
    if denied:
        return denied
    try:
        import psycopg2

        conn = psycopg2.connect(
            host=data.host,
            port=data.port or 5432,
            dbname=data.name,
            user=data.user,
            password=data.password or '',
            connect_timeout=10,
        )
        cur = conn.cursor()
        cur.execute('SELECT 1')
        cur.close()
        conn.close()
        return {'success': True, 'message': 'Bağlantı başarılı.'}
    except Exception as exc:
        return {'success': False, 'message': str(exc)}


@router.get('/mail-stack-status', summary='Mail servisleri durumu (sihirbaz)')
def mail_stack_status(request: HttpRequest, domain: str = '', install_profile: str = ''):
    """SMTP/IMAP kontrolü, Docker konteyner durumu ve otomatik kurulum uygunluğu."""
    denied = _guard_install(request, allow_panel_when_installed=True)
    if denied:
        return denied

    from installer.compose_mode import is_compose_stack

    default_profile = 'compose_stack' if is_compose_stack() else 'docker_stack'
    try:
        canonical = normalize_install_profile(install_profile or default_profile)
    except ValueError:
        canonical = default_profile
    return collect_installer_mail_stack_status(
        wizard_domain=domain.strip(),
        install_profile=canonical,
    )


def _compose_mail_stack_heal(*, domain: str = '', mail_hostname: str = '') -> dict[str, Any]:
    """Compose modunda Postfix/Dovecot zaten stack'te — TLS + Postfix onarım."""
    import os

    from django.core.management import call_command

    from installer.compose_mode import is_compose_stack
    from management.mail_stack_health import ensure_postfix_running, verify_mail_stack

    if not is_compose_stack():
        return {'success': False, 'status': 'error', 'error': 'Yalnızca compose stack modunda kullanılır.'}

    dom = (domain or os.getenv('MAIL_DOMAIN') or 'mail.local').strip()
    mh = (mail_hostname or os.getenv('MAIL_HOSTNAME') or f'mail.{dom}').strip()
    messages: list[str] = []

    try:
        call_command('init_mail_tls', domain=dom, hostname=mh, verbosity=0)
        messages.append('Dahili mail TLS (jir_mail_tls) kontrol edildi.')
    except Exception as exc:
        messages.append(f'TLS uyarı: {exc}')

    pf = ensure_postfix_running()
    if pf.get('ok'):
        messages.append(f"Postfix ({pf.get('container', 'jir_postfix')}) çalışıyor.")
    else:
        messages.append(f"Postfix onarımı tamamlanamadı: {pf.get('error', 'postfix start başarısız')}")

    routing_fix: dict[str, Any] = {}
    try:
        from management.postfix_maps import force_fix_postfix_routing

        routing_fix = force_fix_postfix_routing()
        if routing_fix.get('fixed_domains'):
            messages.append(
                f"Pasifleştirilen sağlayıcı domainleri: {', '.join(routing_fix['fixed_domains'])}"
            )
        if routing_fix.get('ok'):
            messages.append('Gmail routing düzeltildi (pgsql map doğrudan yazıldı).')
        elif routing_fix.get('routing', {}).get('message'):
            messages.append(routing_fix['routing']['message'])
    except Exception as exc:
        messages.append(f'Routing onarım uyarısı: {exc}')

    report = verify_mail_stack(fix=True, healthcheck=True)
    smtp_ok = any(c.get('id') == 'smtp' and c.get('ok') for c in report.get('checks', []))
    imap_ok = any(c.get('id') == 'imap' and c.get('ok') for c in report.get('checks', []))

    routing_ok = bool(routing_fix.get('ok')) if routing_fix else True

    return {
        'success': bool(smtp_ok and imap_ok and routing_ok),
        'status': 'done',
        'messages': messages,
        'postfix': pf,
        'smtp_ok': smtp_ok,
        'imap_ok': imap_ok,
        'mail_ready': bool(smtp_ok and imap_ok),
        'routing_ok': routing_ok,
        'routing_fix': routing_fix,
        'report': {
            'ok': report.get('ok'),
            'checks': [
                {k: c[k] for k in ('id', 'ok', 'message') if k in c}
                for c in (report.get('checks') or [])
            ],
            'healed': report.get('healed') or [],
        },
        'error': None if (smtp_ok and imap_ok) else 'SMTP veya IMAP hâlâ erişilemiyor.',
    }


class MailAutoSetupSchema(Schema):
    domain: str = ''
    mail_hostname: str = ''
    install_profile: str = 'docker_stack'
    skip_busy_ports: bool = True
    postgres_password: str = ''
    postgres_db: str = 'jir_mail_prod'
    postgres_user: str = 'postgres'
    stack_service_policy: str = 'smart'


@router.post('/fix-postfix-routing', summary='Gmail routing onarımı (pgsql map doğrudan yaz)')
def fix_postfix_routing_api(request: HttpRequest):
    """Dış alıcılar Dovecot'a düşüyorsa pgsql map dosyalarını doğrudan yazar."""
    denied = _guard_install(request, allow_panel_when_installed=True)
    if denied:
        return denied

    from management.repair_auth import require_repair_caller

    denied = require_repair_caller(request)
    if denied:
        return denied
    from management.postfix_maps import force_fix_postfix_routing

    return force_fix_postfix_routing()


@router.post('/heal-mail-stack', summary='Compose stack — Postfix onarım (sihirbaz)')
def heal_mail_stack_api(request: HttpRequest, data: MailAutoSetupSchema):
    """Postfix çalışmıyorsa init script + start/restart dener."""
    denied = _guard_install(request, allow_panel_when_installed=True)
    if denied:
        return denied

    from management.repair_auth import require_repair_caller

    denied = require_repair_caller(request)
    if denied:
        return denied
    dom = (data.domain or '').strip()
    mh = (data.mail_hostname or '').strip() or (f'mail.{dom}' if dom else '')
    return _compose_mail_stack_heal(domain=dom, mail_hostname=mh)


class MailStackProvisionSchema(Schema):
    domain: str = ''
    mail_hostname: str = ''
    docker_network: str = ''
    skip_busy_ports: bool = True
    postgres_password: str = ''
    postgres_db: str = 'jir_mail_prod'
    postgres_user: str = 'postgres'


@router.post('/mail-stack-provision', summary='Postfix+Dovecot kur (Docker)')
def mail_stack_provision(request: HttpRequest, data: MailStackProvisionSchema):
    denied = _guard_install(request, allow_panel_when_installed=True)
    if denied:
        return denied
    dom = (data.domain or '').strip()
    mh = (data.mail_hostname or '').strip() or (f'mail.{dom}' if dom else '')
    cfg = {
        'domain': dom,
        'mail_hostname': mh,
        'stack_skip_busy_host_ports': bool(data.skip_busy_ports),
        'postgres_password': data.postgres_password,
        'postgres_db': data.postgres_db,
        'postgres_user': data.postgres_user,
    }
    if (data.docker_network or '').strip():
        cfg['docker_network'] = data.docker_network.strip()
    return bootstrap_single_server(cfg)


@router.post('/mail-auto-setup', summary='Mail stack + panel ağı (sihirbaz, otomatik)')
def mail_auto_setup(request: HttpRequest, data: MailAutoSetupSchema):
    """Postfix/Dovecot kur, paneli jir_network'e bağla, TCP doğrula."""
    denied = _guard_install(request, allow_panel_when_installed=True)
    if denied:
        return denied

    from installer.compose_mode import is_compose_stack

    dom = (data.domain or '').strip()
    mh = (data.mail_hostname or '').strip() or (f'mail.{dom}' if dom else '')
    prof = (data.install_profile or '').strip().lower()

    if is_compose_stack() or prof in ('compose_stack', 'compose'):
        return _compose_mail_stack_heal(domain=dom, mail_hostname=mh)

    cfg = {
        'domain': dom,
        'mail_hostname': mh,
        'install_profile': data.install_profile,
        'stack_skip_busy_host_ports': bool(data.skip_busy_ports),
        'postgres_password': data.postgres_password,
        'postgres_db': data.postgres_db,
        'postgres_user': data.postgres_user,
        'stack_service_policy': data.stack_service_policy,
    }
    return start_bootstrap_async(cfg)


@router.post('/start', summary='Kurulumu başlat')
def start_install(request: HttpRequest, data: StartInstallSchema):
    """Yeni bir InstallationRun yaratıp orchestrator'u arkaplan thread'inde çalıştırır."""
    denied = _guard_install(request, allow_panel_when_installed=False)
    if denied:
        return denied

    if InstallationRun.objects.filter(status__in=['running', 'pending']).exists():
        active = InstallationRun.objects.filter(status__in=['running', 'pending']).first()
        return {
            'status': 'error',
            'message': 'Aktif bir kurulum çalışması zaten var.',
            'run_id': str(active.run_id),
        }

    db_manual_dict: Dict[str, Any] = {}
    if data.db_manual is not None:
        if hasattr(data.db_manual, 'model_dump'):
            db_manual_dict = data.db_manual.model_dump(exclude_none=True)
        else:
            db_manual_dict = data.db_manual.dict(exclude_none=True)

    try:
        canonical_profile = normalize_install_profile(data.install_profile or 'docker_stack')
    except ValueError as exc:
        return {'status': 'error', 'message': str(exc)}

    stack_policy = (data.stack_service_policy or 'smart').strip().lower()
    if stack_policy not in ('smart', 'force_recreate'):
        return {'status': 'error', 'message': 'stack_service_policy: smart veya force_recreate olmalı.'}

    if canonical_profile == PROFILE_PLATFORM_MANUAL:
        ok, msg = validate_manual_db_connection(db_manual_dict)
        if not ok:
            return {'status': 'error', 'message': f'PostgreSQL bağlantısı doğrulanamadı: {msg}'}

    pre_cfg = {
        'install_profile': canonical_profile,
        'db_manual': db_manual_dict,
    }
    try:
        _resolve_profile_and_client(pre_cfg)
    except RuntimeError as exc:
        return {'status': 'error', 'message': str(exc)}

    pg_password = data.postgres_password or secrets.token_urlsafe(24)
    mail_hostname = data.mail_hostname or f'mail.{data.domain}'

    config = {
        'domain': data.domain,
        'admin_email': data.admin_email,
        'admin_password': data.admin_password,
        'instance_id': data.instance_id,
        'jir_local_key': data.jir_local_key,
        'postgres_password': pg_password,
        'postgres_db': data.postgres_db,
        'postgres_user': data.postgres_user,
        'mail_hostname': mail_hostname,
        'dns_provider': data.dns_provider,
        'dns_credentials': data.dns_credentials,
        'install_profile': canonical_profile,
        'db_manual': db_manual_dict,
        'stack_service_policy': stack_policy if canonical_profile == PROFILE_DOCKER_STACK else 'smart',
        'stack_skip_busy_host_ports': bool(data.stack_skip_busy_host_ports)
        if canonical_profile == PROFILE_DOCKER_STACK
        else True,
    }

    run = InstallationRun.objects.create(config_snapshot=config, status='pending')

    thread = threading.Thread(
        target=run_installation,
        args=(str(run.run_id),),
        daemon=True,
        name=f'installer-{run.run_id}',
    )
    thread.start()

    return {
        'status': 'success',
        'run_id': str(run.run_id),
        'message': 'Kurulum başlatıldı.',
    }


@router.get('/status', summary='Aktif kurulumun durumu')
def install_status(request: HttpRequest, run_id: Optional[str] = None):
    """SSE bağlantısı kuramayan istemciler için polling fallback."""
    denied = _guard_install(request, allow_panel_when_installed=True)
    if denied:
        return denied

    if run_id:
        run = InstallationRun.objects.filter(run_id=run_id).first()
    else:
        run = InstallationRun.objects.order_by('-started_at').first()

    if not run:
        return {'status': 'idle', 'run': None, 'steps': []}

    steps = [
        {
            'id': s.id,
            'order': s.order,
            'name': s.name,
            'description': s.description,
            'status': s.status,
            'progress_percent': s.progress_percent,
            'log_tail': s.log[-1000:] if s.log else '',
            'duration_seconds': s.duration_seconds,
        }
        for s in run.steps.all()
    ]

    return {
        'status': run.status,
        'run': {
            'run_id': str(run.run_id),
            'status': run.status,
            'started_at': run.started_at.isoformat() if run.started_at else None,
            'finished_at': run.finished_at.isoformat() if run.finished_at else None,
            'error_message': run.error_message,
        },
        'steps': steps,
    }


def install_stream(request: HttpRequest, run_id: str):
    """SSE endpoint — text/event-stream akışı.

    django-ninja yerine doğrudan Django view: streaming için en sade yol.
    """
    denied = _guard_install(request, allow_panel_when_installed=True)
    if denied:
        return JsonResponse(denied, status=403)
    if not InstallationRun.objects.filter(run_id=run_id).exists():
        return JsonResponse({'status': 'error', 'message': 'Kurulum çalışması bulunamadı.'}, status=404)
    return sse_response(run_id)


class DNSRecordsQuery(Schema):
    domain: str
    server_ip: str = ''


def _recommended_records(domain: str, server_ip: str) -> list[dict]:
    """Mail için önerilen DNS kayıtlarını üretir."""
    from dns_providers.records import build_mail_dns_records, records_as_dicts

    records = build_mail_dns_records(domain, server_ip=server_ip or '')
    return records_as_dicts(records)


@router.get('/dns-records', summary='Önerilen DNS kayıtları')
def dns_records(request: HttpRequest, domain: str, server_ip: str = ''):
    denied = _guard_install(request, allow_panel_when_installed=True)
    if denied:
        return denied
    from dns_providers.records import detect_public_ip

    ip = server_ip or detect_public_ip() or ''
    return {'domain': domain, 'server_ip': ip, 'records': _recommended_records(domain, ip)}


class DNSApplySchema(Schema):
    domain: str
    provider: str = 'manual'
    credentials: Dict[str, Any] = Field(default_factory=dict)
    server_ip: str = ''
    mail_hostname: str = ''


@router.post('/dns-apply', summary='DNS kayıtlarını otomatik uygula')
def dns_apply(request: HttpRequest, data: DNSApplySchema):
    denied = _guard_install(request, allow_panel_when_installed=True)
    if denied:
        return denied
    from dns_providers.records import apply_mail_dns, detect_public_ip

    ip = data.server_ip or detect_public_ip() or ''
    try:
        return apply_mail_dns(
            data.domain,
            provider_name=data.provider,
            credentials=data.credentials,
            server_ip=ip,
            mail_hostname=data.mail_hostname or '',
        )
    except Exception as exc:
        return {'success': False, 'message': str(exc)}


class TLSRequestSchema(Schema):
    domain: str
    email: str
    staging: bool = False


@router.post('/tls-request', summary='Let\'s Encrypt sertifikası iste')
def tls_request(request: HttpRequest, data: TLSRequestSchema):
    denied = _guard_install(request, allow_panel_when_installed=True)
    if denied:
        return denied
    try:
        from tls.certbot_manager import request_certificate
        from core.models import MailDomain
        from django.utils import timezone

        result = request_certificate(data.domain, data.email, staging=data.staging)

        if result.get('success'):
            md = MailDomain.objects.filter(name=data.domain).first()
            if md:
                md.tls_cert_path = f'/etc/letsencrypt/live/mail.{data.domain}/fullchain.pem'
                md.tls_key_path = f'/etc/letsencrypt/live/mail.{data.domain}/privkey.pem'
                md.tls_issued_at = timezone.now()
                md.save(update_fields=['tls_cert_path', 'tls_key_path', 'tls_issued_at'])

        return result
    except Exception as exc:
        return {'success': False, 'message': str(exc)}
