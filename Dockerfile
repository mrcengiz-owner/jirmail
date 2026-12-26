FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq-dev gcc curl postgresql-client gosu \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
ENV PIP_DEFAULT_TIMEOUT=180 \
    PIP_RETRIES=10
RUN pip install --no-cache-dir --timeout=180 --retries=10 -r requirements.txt

COPY . .

RUN groupadd -g 5000 vmail && useradd -u 5000 -g 5000 -M -s /usr/sbin/nologin vmail \
    && mkdir -p /app/staticfiles /app/media /etc/jir-mail/tls /var/mail/vhosts \
    && sed -i 's/\r$//' /app/docker-entrypoint.sh \
    && chmod +x manage.py docker-entrypoint.sh \
    && chown -R 5000:5000 /app /etc/jir-mail/tls /var/mail/vhosts

# Statik dosyalar image içinde hazır — build-only SECRET_KEY imaj ENV'ine gömülmez
RUN SECRET_KEY=build-collectstatic-only DEBUG=False python manage.py collectstatic --noinput 2>/dev/null || true \
    && chown -R 5000:5000 /app/staticfiles \
    && test -f /app/staticfiles/css/webmail-app.css || test -f /app/static/css/webmail-app.css

# Not: Entrypoint mevcut Docker volume izinlerini (5000:5000) düzelttikten sonra gosu ile non-root vmail'e düşer.
ENTRYPOINT ["./docker-entrypoint.sh"]
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--worker-class", "gthread", "--workers", "4", "--threads", "8", "--timeout", "300", "config.wsgi:application"]