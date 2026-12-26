"""S3 / Cloudflare R2 / MinIO offsite yedek yükleme ve saklama (retention) politikası."""
from __future__ import annotations

import logging
import os
from typing import Any

logger = logging.getLogger(__name__)


def s3_is_configured() -> bool:
    return bool(
        (os.getenv('BACKUP_S3_BUCKET') or '').strip()
        and (os.getenv('BACKUP_S3_ACCESS_KEY') or '').strip()
        and (os.getenv('BACKUP_S3_SECRET_KEY') or '').strip()
    )


def _s3_client():
    import boto3

    endpoint = (os.getenv('BACKUP_S3_ENDPOINT') or '').strip() or None
    region = (os.getenv('BACKUP_S3_REGION') or 'auto').strip()
    return boto3.client(
        's3',
        endpoint_url=endpoint,
        region_name=region,
        aws_access_key_id=(os.getenv('BACKUP_S3_ACCESS_KEY') or '').strip(),
        aws_secret_access_key=(os.getenv('BACKUP_S3_SECRET_KEY') or '').strip(),
    )


def upload_backup_to_s3(local_path: str, *, key_prefix: str = 'jirmail-backups/') -> dict[str, Any]:
    """Yedek arşivini S3 / R2 bucket'ına yükle ve eski arşivleri retention sınırına göre temizle."""
    if not s3_is_configured():
        return {'uploaded': False, 'skipped': True, 'reason': 'BACKUP_S3_BUCKET tanımlı değil'}
    if not local_path or not os.path.isfile(local_path):
        return {'uploaded': False, 'error': 'Yerel yedek dosyası yok'}

    bucket = (os.getenv('BACKUP_S3_BUCKET') or '').strip()
    key = key_prefix.rstrip('/') + '/' + os.path.basename(local_path)
    try:
        client = _s3_client()
        client.upload_file(local_path, bucket, key)
        pruned = prune_s3_backups(client, bucket=bucket, key_prefix=key_prefix)
        logger.info('Offsite S3 yedek yüklendi: s3://%s/%s (pruned=%s)', bucket, key, pruned)
        return {'uploaded': True, 'bucket': bucket, 'key': key, 'pruned': pruned}
    except Exception as exc:
        logger.warning('S3 offsite yedek hatası: %s', exc)
        return {'uploaded': False, 'error': str(exc)}


def prune_s3_backups(client, *, bucket: str, key_prefix: str = 'jirmail-backups/') -> int:
    retention = max(1, int(os.getenv('BACKUP_RETENTION_COUNT', '14') or '14'))
    try:
        resp = client.list_objects_v2(Bucket=bucket, Prefix=key_prefix)
        objs = sorted(resp.get('Contents') or [], key=lambda x: x['LastModified'], reverse=True)
        to_delete = objs[retention:]
        if not to_delete:
            return 0
        client.delete_objects(
            Bucket=bucket,
            Delete={'Objects': [{'Key': o['Key']} for o in to_delete]},
        )
        return len(to_delete)
    except Exception as exc:
        logger.debug('S3 prune atlandı: %s', exc)
        return 0


def prune_local_backups(keep: int | None = None) -> int:
    """Son N tamamlanmış yerel yedeği sakla, fazlasını diskten ve DB'den temizle."""
    from core.models import Backup

    limit = max(1, int(keep if keep is not None else (os.getenv('BACKUP_RETENTION_COUNT', '14') or '14')))
    completed = list(Backup.objects.filter(status='completed').order_by('-created_at'))
    stale = completed[limit:]
    removed = 0
    for b in stale:
        try:
            if b.file_path and os.path.isfile(b.file_path):
                os.remove(b.file_path)
            b.delete()
            removed += 1
        except Exception:
            pass
    return removed
