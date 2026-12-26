#!/bin/sh
# Postfix OpenDKIM milter: SMTP 587 (Outlook/mobil istemci) ve yönlendirmeler için otomatik DKIM imzalama
set -e

DB_HOST="${DB_HOST:-postgres}"
DB_PORT="${DB_PORT:-5432}"
DB_NAME="${DB_NAME:-${POSTGRES_DB:-jir_mail_prod}}"
DB_USER="${DB_USER:-postgres}"
export PGPASSWORD="${DB_PASS:-}"

if ! command -v opendkim >/dev/null 2>&1; then
  echo "[jirmail-postfix] opendkim kurulu değil — atlandı"
  exit 0
fi

mkdir -p /etc/opendkim/keys /run/opendkim
: > /etc/opendkim/KeyTable
: > /etc/opendkim/SigningTable

cat <<'EOF' > /etc/opendkim/TrustedHosts
127.0.0.1
localhost
172.16.0.0/12
10.0.0.0/8
EOF

KEY_COUNT=0
# 1) Öncelik: Django'nun şifre çözüp paylaştığı /etc/jir-mail/tls/dkim/<domain>/<selector>.private anahtarları
if [ -d /etc/jir-mail/tls/dkim ]; then
  for dom_dir in /etc/jir-mail/tls/dkim/*; do
    [ -d "$dom_dir" ] || continue
    dom=$(basename "$dom_dir")
    for src_key in "$dom_dir"/*.private; do
      [ -f "$src_key" ] || continue
      sel=$(basename "$src_key" .private)
      mkdir -p "/etc/opendkim/keys/${dom}"
      key_file="/etc/opendkim/keys/${dom}/${sel}.private"
      cp "$src_key" "$key_file"
      chmod 600 "$key_file"
      echo "${sel}._domainkey.${dom} ${dom}:${sel}:${key_file}" >> /etc/opendkim/KeyTable
      echo "*@${dom} ${sel}._domainkey.${dom}" >> /etc/opendkim/SigningTable
      echo "*.${dom}" >> /etc/opendkim/TrustedHosts
      echo "${dom}" >> /etc/opendkim/TrustedHosts
      KEY_COUNT=$((KEY_COUNT + 1))
    done
  done
fi

# 2) Fallback: Postgres'te düz PEM formatında kayıtlı anahtarlar
if [ "$KEY_COUNT" -eq 0 ] && command -v psql >/dev/null 2>&1 && [ -n "$DB_PASS" ]; then
  psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" -t -A -F '|' 2>/dev/null \
    -c "SELECT name, dkim_record, encode(convert_to(dkim_private_key, 'UTF8'), 'base64') FROM core_maildomain WHERE is_active = true AND dkim_enabled = true AND COALESCE(dkim_private_key, '') LIKE '-----BEGIN%'" \
    | while IFS='|' read -r dom rec key_b64; do
        [ -z "$dom" ] && continue
        [ -z "$key_b64" ] && continue
        sel=$(echo "$rec" | sed -n 's/^\([a-zA-Z0-9._-]*\)\._domainkey\..*/\1/p')
        [ -z "$sel" ] && sel="mail"
        mkdir -p "/etc/opendkim/keys/${dom}"
        key_file="/etc/opendkim/keys/${dom}/${sel}.private"
        echo "$key_b64" | base64 -d > "$key_file" 2>/dev/null || continue
        chmod 600 "$key_file"
        echo "${sel}._domainkey.${dom} ${dom}:${sel}:${key_file}" >> /etc/opendkim/KeyTable
        echo "*@${dom} ${sel}._domainkey.${dom}" >> /etc/opendkim/SigningTable
        echo "*.${dom}" >> /etc/opendkim/TrustedHosts
        echo "${dom}" >> /etc/opendkim/TrustedHosts
      done || true
fi

chown -R opendkim:opendkim /etc/opendkim /run/opendkim

cat <<'EOF' > /etc/opendkim.conf
Syslog                  yes
UMask                   007
Mode                    sv
Canonicalization        relaxed/relaxed
AutoRestart             yes
AutoRestartRate         10/1h
SubDomains              no
OversignHeaders         From
Socket                  inet:8891@127.0.0.1
PidFile                 /run/opendkim/opendkim.pid
UserID                  opendkim
KeyTable                refile:/etc/opendkim/KeyTable
SigningTable            refile:/etc/opendkim/SigningTable
ExternalIgnoreList      refile:/etc/opendkim/TrustedHosts
InternalHosts           refile:/etc/opendkim/TrustedHosts
EOF

if [ -s /etc/opendkim/KeyTable ]; then
  pkill -x opendkim 2>/dev/null || true
  opendkim -x /etc/opendkim.conf 2>/dev/null || true
  postconf -e 'milter_protocol=6'
  postconf -e 'milter_default_action=accept'
  postconf -e 'smtpd_milters=inet:127.0.0.1:8891'
  postconf -e 'non_smtpd_milters=inet:127.0.0.1:8891'
  echo "[jirmail-postfix] OpenDKIM milter aktif (inet:127.0.0.1:8891)"
else
  echo "[jirmail-postfix] OpenDKIM için henüz PEM anahtar yok (webmail dkimpy aktif)"
fi
