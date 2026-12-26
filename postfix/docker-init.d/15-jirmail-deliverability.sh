#!/bin/sh
# Spama düşmeyi önleme (Deliverability) + sanal alias/yönlendirme (virtual_alias_maps)
set -e

. /docker-init.d/_jirmail-common.sh

MAIL_HOST="${HOSTNAME:-${POSTFIX_myhostname:-mail.local}}"

# 1) IPv4 zorunlu: IPv6 rDNS/PTR olmayan VPS'lerde Gmail 550-5.7.25 / spam engeli önlenir
postconf -e 'inet_protocols=ipv4'

# 2) Giden SMTP TLS (Gmail/Outlook TLS'siz iletileri kırmızı kilit / spam işaretler)
postconf -e 'smtp_tls_security_level=may'
postconf -e 'smtp_tls_loglevel=1'
postconf -e 'smtp_tls_CAfile=/etc/ssl/certs/ca-certificates.crt'
postconf -e 'smtp_tls_session_cache_database=btree:${data_directory}/smtp_scache'
postconf -e 'smtp_dns_support_level=enabled'

# 3) EHLO/HELO adı PTR ile hizalı olsun + temel güvenlik sertleştirmesi
postconf -e "smtp_helo_name=${MAIL_HOST}"
postconf -e 'smtpd_helo_required=yes'
postconf -e 'disable_vrfy_command=yes'

# 4) İç Docker/özel ağ IP'lerini giden Received başlıklarından gizle (SpamAssassin PBL false-positive önler)
cat <<'EOF' > /etc/postfix/outbound_header_checks.regexp
/^Received:.*\b(127\.0\.0\.1|172\.(1[6-9]|2[0-9]|3[0-1])\.[0-9]+\.[0-9]+|10\.[0-9]+\.[0-9]+\.[0-9]+)\b/ IGNORE
/^X-Originating-IP:/ IGNORE
/^X-Mailer:/ IGNORE
/^User-Agent:/ IGNORE
EOF
chmod 644 /etc/postfix/outbound_header_checks.regexp
postconf -e 'smtp_header_checks=regexp:/etc/postfix/outbound_header_checks.regexp'

# 5) Sanal alias & mail forwarding (core_mailalias + core_mailaccount.forward_to)
_write_pgsql_cf /etc/postfix/pgsql-virtual-aliases.cf \
  "SELECT destination_email FROM (SELECT destination_email FROM core_mailalias a INNER JOIN core_maildomain d ON d.id = a.domain_id WHERE a.is_active = true AND d.is_active = true AND a.source_email = '%s' UNION SELECT CASE WHEN acc.keep_copy THEN acc.email || ',' || acc.forward_to ELSE acc.forward_to END AS destination_email FROM core_mailaccount acc INNER JOIN core_maildomain d ON d.id = acc.domain_id WHERE acc.is_active = true AND d.is_active = true AND acc.forward_enabled = true AND COALESCE(acc.forward_to, '') <> '' AND acc.email = '%s') AS t LIMIT 1"
postconf -e 'virtual_alias_maps=pgsql:/etc/postfix/pgsql-virtual-aliases.cf'

echo "[jirmail-postfix] Deliverability (IPv4, TLS, header scrub) + virtual_alias_maps aktif"
