import os
from celery import Celery
from celery.schedules import crontab

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

app = Celery('jirmail', include=['tls.renewal_task'])
app.config_from_object('django.conf:settings', namespace='CELERY')
app.autodiscover_tasks()

app.conf.beat_schedule = {
    'check-alert-thresholds-every-5-minutes': {
        'task': 'alerts.tasks.evaluate_all_thresholds',
        'schedule': 300.0,
    },
    'check-mail-queue-every-1-minute': {
        'task': 'alerts.tasks.check_mail_queue_status',
        'schedule': 60.0,
    },
    'cleanup-old-alerts-daily': {
        'task': 'alerts.tasks.cleanup_resolved_alerts',
        'schedule': 86400.0,
    },
    # DNS Auto-Check — her 6 saatte bir tüm domainleri kontrol et
    'check-all-domains-dns-every-6-hours': {
        'task': 'alerts.tasks.check_all_domains_dns',
        'schedule': 21600.0,
    },
    'renew-tls-certificates-weekly': {
        'task': 'tls.renew_certificates',
        'schedule': 604800.0,
    },
    'auto-heal-mail-stack-every-10-minutes': {
        'task': 'management.auto_heal_mail_stack',
        'schedule': 600.0,
    },
    'process-scheduled-mail-every-minute': {
        'task': 'webmail.process_scheduled_mail',
        'schedule': 60.0,
    },
    'ai-agent-triage-every-15-minutes': {
        'task': 'webmail.ai_agent_scheduled',
        'schedule': 900.0,
    },
    'ai-digest-hourly-check': {
        'task': 'webmail.ai_digest_scheduled',
        'schedule': crontab(minute=0),
    },
    'run-scheduled-backups-hourly': {
        'task': 'backup.run_scheduled_backups',
        'schedule': crontab(minute=15),
    },
    'sync-active-webmail-inboxes-every-2-minutes': {
        'task': 'webmail.sync_active_inboxes',
        'schedule': 120.0,
    },
}