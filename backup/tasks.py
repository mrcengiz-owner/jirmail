"""Zamanlanmış ve otomatik günlük yedekleme Celery görevleri."""
from __future__ import annotations

import logging
import os
from datetime import timedelta

from celery import shared_task
from django.utils import timezone

logger = logging.getLogger(__name__)


@shared_task(name='backup.run_scheduled_backups')
def run_scheduled_backups():
    """Bekleyen zamanlanmış yedekleri çalıştır ve BACKUP_AUTO_DAILY=1 ise günlük yedek al."""
    from backup.api import create_backup_logic
    from core.models import Backup

    now = timezone.now()
    executed = 0

    due = list(
        Backup.objects.filter(
            status='pending',
            scheduled_for__isnull=False,
            scheduled_for__lte=now,
        ).order_by('scheduled_for')[:5]
    )
    for item in due:
        item.status = 'running'
        item.save(update_fields=['status'])
        res = create_backup_logic(
            backup_type=item.backup_type,
            include_emails=item.includes_emails,
            include_configs=item.includes_configs,
            include_database=item.includes_database,
            is_auto_backup=True,
        )
        item.status = 'completed' if res.get('status') == 'success' else 'failed'
        item.completed_at = timezone.now()
        item.file_path = res.get('file_path') or item.file_path
        item.file_size_mb = float(res.get('file_size_mb') or 0)
        item.error_message = res.get('message', '') if res.get('status') != 'success' else ''
        item.save()
        executed += 1

    if os.getenv('BACKUP_AUTO_DAILY', '0').lower() in ('1', 'true', 'yes'):
        recent = Backup.objects.filter(
            is_auto_backup=True,
            status='completed',
            created_at__gte=now - timedelta(hours=23),
        ).exists()
        if not recent:
            create_backup_logic(
                backup_type='full',
                include_emails=True,
                include_configs=True,
                include_database=True,
                is_auto_backup=True,
            )
            executed += 1

    return {'executed': executed}
