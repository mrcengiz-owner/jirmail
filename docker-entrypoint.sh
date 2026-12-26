#!/bin/bash
set -e

# Mevcut sunucu volume'ları önceki deploy'larda root:root ile oluşmuş olabilir.
# Root iken yalnızca gerekli volume/dizin izinlerini 5000:5000 (vmail) yapıp gosu ile yetki düşür.
if [ "$(id -u)" = "0" ] && command -v gosu >/dev/null 2>&1; then
    mkdir -p /app/staticfiles /app/media /app/backups /etc/jir-mail/tls /var/mail/vhosts
    chown -R 5000:5000 /app/staticfiles /app/media /app/backups /etc/jir-mail/tls 2>/dev/null || true
    chown 5000:5000 /var/mail /var/mail/vhosts 2>/dev/null || true
    find /var/mail/vhosts -maxdepth 2 -user root -exec chown 5000:5000 {} + 2>/dev/null || true
    chown 5000:5000 /tmp/.jir-installed /tmp/jir-post-deploy.log 2>/dev/null || true
    exec gosu 5000:5000 "$0" "$@"
fi

# Cache flag'leri /tmp altında — /app/config Django code klasörü, volume olamaz.
INSTALLED_FLAG="/tmp/.jir-installed"
POST_DEPLOY_LOG="${JIR_POST_DEPLOY_LOG:-/tmp/jir-post-deploy.log}"

# DB yapılandırması artık DATABASE_URL env değişkeninden geliyor — eski db_config.json
# fallback'i kaldırıldı (Django config klasörünü override eden volume'la birlikte).

if [ "${JIR_COMPOSE_STACK}" = "1" ]; then
    echo "=== Compose stack: mail TLS (Postfix/Dovecot aynı ağda) ==="
    python manage.py init_mail_tls \
        --domain "${MAIL_DOMAIN:-mail.local}" \
        --hostname "${MAIL_HOSTNAME:-mail.${MAIL_DOMAIN:-mail.local}}" \
        2>/dev/null || true
fi

echo "=== Running migrations ==="
# Prod'da makemigrations çalıştırma — migration çakışması / 502 riski
python manage.py migrate --noinput

echo "=== Ensuring mail repair schema ==="
python manage.py shell << 'EOF' || true
from django.core.management import call_command
from django.db import connection

def table_ok():
    try:
        with connection.cursor() as c:
            c.execute("SELECT 1 FROM management_mailrepairrun LIMIT 1")
        return True
    except Exception:
        return False

if not table_ok():
    print("management_mailrepairrun eksik — migrate management çalıştırılıyor…")
    call_command("migrate", "management", verbosity=1, interactive=False)
    if table_ok():
        print("✓ management_mailrepairrun hazır")
    else:
        print("⚠ management_mailrepairrun hâlâ yok — panel onarım geçmişi devre dışı kalabilir")
else:
    print("✓ management_mailrepairrun mevcut")
EOF

echo "=== Collecting static files ==="
mkdir -p /app/staticfiles
python manage.py collectstatic --noinput --clear

_run_post_deploy_jobs() {
    echo "=== [bg] Deploy sonrası stack işleri başladı ===" >>"$POST_DEPLOY_LOG"
    if [ "${JIR_COMPOSE_STACK}" = "1" ]; then
        python manage.py restart_compose_stack_on_deploy --quiet >>"$POST_DEPLOY_LOG" 2>&1 || true
        python manage.py provision_mail_stack >>"$POST_DEPLOY_LOG" 2>&1 || true
        python manage.py verify_and_heal_mail_stack --fix --quiet >>"$POST_DEPLOY_LOG" 2>&1 || true
        python manage.py verify_and_heal_mail_stack --self-test-only --quiet >>"$POST_DEPLOY_LOG" 2>&1 || true
        python manage.py shell -c "from management.outbound_autoconfig import ensure_outbound_delivery; print(ensure_outbound_delivery(fix=True, full_heal=False).get('message',''))" >>"$POST_DEPLOY_LOG" 2>&1 || true
        python manage.py shell -c "from management.postfix_maps import force_fix_postfix_routing; print(force_fix_postfix_routing())" >>"$POST_DEPLOY_LOG" 2>&1 || true
    fi
    python manage.py check_deploy >>"$POST_DEPLOY_LOG" 2>&1 || true
    echo "=== [bg] Deploy sonrası stack işleri bitti ===" >>"$POST_DEPLOY_LOG"
}

if [ "${JIR_COMPOSE_STACK}" = "1" ] && [ "${JIR_SKIP_POST_DEPLOY_JOBS:-0}" != "1" ]; then
    echo "=== Post-deploy işleri arka planda (502 önleme) — log: $POST_DEPLOY_LOG ==="
    _run_post_deploy_jobs &
else
    echo "=== Post-deploy işleri atlandı (JIR_SKIP_POST_DEPLOY_JOBS=1) ==="
    python manage.py check_deploy || true
fi

for rel in css/webmail-app.css css/webmail-mailflow.css css/webmail-settings.css js/webmail/core.js js/webmail/mail-app.js; do
    if [ -f "/app/staticfiles/$rel" ] || [ -f "/app/static/$rel" ]; then
        echo "  [ok] static $rel"
    else
        echo "  [WARN] Eksik: $rel — webmail /webmail/assets/ kaynaktan sunulur"
    fi
done

# Kurulum durumunu kontrol et (cache /tmp/.jir-installed dosyasında)
if [ -f "$INSTALLED_FLAG" ]; then
    echo "✓ System already installed (cached flag found)"
else
    echo "=== Checking database installation status ==="
    python manage.py shell << 'EOF' || true
from saas.models import SystemConfig
config = SystemConfig.objects.first()
if config and config.is_installed:
    print(f"✓ System already installed (Instance: {config.instance_id})")
    with open('/tmp/.jir-installed', 'w') as f:
        f.write(str(config.instance_id))
else:
    print("⚠ System not yet installed - Setup wizard will appear")
EOF
fi

echo "=== Starting application ==="
exec "$@"
