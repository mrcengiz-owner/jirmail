FROM alpine:3.19

# Alpine 3.19: IMAP ana dovecot paketinde; postfix ayrı konteyner (jir_postfix)
RUN apk add --no-cache \
    dovecot \
    dovecot-pop3d \
    dovecot-lmtpd \
    dovecot-pgsql \
    ca-certificates \
    bash \
    gettext \
    openssl

RUN addgroup -g 5000 -S vmail && adduser -u 5000 -S -G vmail -H -D vmail && \
    mkdir -p /etc/dovecot /var/mail/vhosts /usr/share/jir-mail/dovecot-templates && \
    chown -R 5000:5000 /var/mail/vhosts && \
    chmod 775 /var/mail /var/mail/vhosts

# Şablonlar volume dışında — jir_dovecot_data /etc/dovecot'u mount edince silinmesin diye
COPY dovecot.conf.tpl /usr/share/jir-mail/dovecot-templates/dovecot.conf.tpl
COPY dovecot-sql.conf.ext.tpl /usr/share/jir-mail/dovecot-templates/dovecot-sql.conf.ext.tpl
COPY entrypoint.sh /entrypoint.sh
RUN sed -i 's/\r$//' /entrypoint.sh && chmod +x /entrypoint.sh

# Şablon + entrypoint ile üretilen config geçerli mi; build sırasında üretilen geçici anahtarı imajda bırakma
RUN DB_HOST=127.0.0.1 DB_PORT=5432 DB_NAME=jir DB_USER=jir DB_PASS=jir MAIL_DOMAIN=mail.local \
    /entrypoint.sh doveconf -n >/dev/null \
    && rm -rf /etc/dovecot/ssl /etc/dovecot/dovecot-sql.conf.ext

EXPOSE 993

ENTRYPOINT ["/entrypoint.sh"]
CMD ["dovecot", "-F"]
