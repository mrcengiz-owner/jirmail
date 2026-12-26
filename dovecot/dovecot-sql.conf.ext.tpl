# Dovecot PostgreSQL — şablon (sırlar repoda yok).
# Çalışma anında entrypoint: envsubst ile /etc/dovecot/dovecot-sql.conf.ext üretilir.
# Gerekli ortam: DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASS

driver = pgsql
connect = host=$DB_HOST port=$DB_PORT dbname=$DB_NAME user=$DB_USER password=$DB_PASS

# Alpine/Dovecot 2.3: şema adı BLF-CRYPT ($2b$ Django bcrypt ile uyumlu)
default_pass_scheme = BLF-CRYPT

# Hem ana hesap parolası hem de aktif Uygulama Parolaları (core_mailapppassword) desteklenir
password_query = SELECT a.email as user, a.password_hash AS password, \
  '/var/mail/vhosts/%d/%n' AS userdb_home, \
  'maildir:/var/mail/vhosts/%d/%n' AS mail, \
  5000 AS uid, 5000 AS gid, \
  CASE WHEN COALESCE(a.quota_bytes, 0) <= 0 THEN 10737418240 ELSE a.quota_bytes END AS quota_bytes \
  FROM core_mailaccount a \
  INNER JOIN core_maildomain d ON d.id = a.domain_id \
  WHERE a.email = '%u' AND a.is_active = true AND d.is_active = true \
  UNION ALL \
  SELECT a.email as user, ap.password_hash AS password, \
  '/var/mail/vhosts/%d/%n' AS userdb_home, \
  'maildir:/var/mail/vhosts/%d/%n' AS mail, \
  5000 AS uid, 5000 AS gid, \
  CASE WHEN COALESCE(a.quota_bytes, 0) <= 0 THEN 10737418240 ELSE a.quota_bytes END AS quota_bytes \
  FROM core_mailapppassword ap \
  INNER JOIN core_mailaccount a ON a.id = ap.account_id \
  INNER JOIN core_maildomain d ON d.id = a.domain_id \
  WHERE a.email = '%u' AND ap.is_active = true AND a.is_active = true AND d.is_active = true

user_query = SELECT '/var/mail/vhosts/%d/%n' AS home, \
  'maildir:/var/mail/vhosts/%d/%n' AS mail, \
  5000 AS uid, 5000 AS gid, \
  CASE WHEN COALESCE(a.quota_bytes, 0) <= 0 THEN 10737418240 ELSE a.quota_bytes END AS quota_bytes \
  FROM core_mailaccount a \
  INNER JOIN core_maildomain d ON d.id = a.domain_id \
  WHERE a.email = '%u' AND a.is_active = true AND d.is_active = true
