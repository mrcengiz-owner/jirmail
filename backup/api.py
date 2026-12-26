from ninja import Router, Schema
from ninja.errors import HttpError
from jir_core.dashboard_auth import require_panel_api, safe_extract_tar
from django.conf import settings
from django.http import FileResponse
from django.utils import timezone
from core.models import Backup, MailAccount, MailDomain
from datetime import timedelta
import os
import subprocess
import tarfile
import json
import shutil

router = Router()


def _require_panel(request):
    denied = require_panel_api(request)
    if denied:
        raise HttpError(403, denied.get('message', 'Yetkisiz'))



class BackupConfigSchema(Schema):
    backup_type: str
    include_emails: bool = False
    include_configs: bool = False
    include_database: bool = True


class RestoreConfigSchema(Schema):
    backup_id: int
    restore_emails: bool = True
    restore_configs: bool = True
    restore_database: bool = True


class BackupListSchema(Schema):
    id: int
    name: str
    backup_type: str
    status: str
    file_path: str
    file_size_mb: float
    created_at: str
    includes_emails: bool
    includes_configs: bool
    includes_database: bool


def get_backup_directory():
    # Önce SystemConfig'ten bak
    backup_dir = None
    try:
        from saas.models import SystemConfig
        config = SystemConfig.objects.first()
        if config and config.backup_dir:
            backup_dir = config.backup_dir
    except Exception:
        pass

    # Settings'ten bak
    if not backup_dir:
        backup_dir = getattr(settings, 'BACKUP_DIR', None)

    # Fallback: proje içinde backups/ klasörü (her zaman yazılabilir)
    if not backup_dir or backup_dir == '/var/backups/jirmail':
        backup_dir = str(settings.BASE_DIR / 'backups')

    try:
        os.makedirs(backup_dir, exist_ok=True)
        # Yazma izni testi
        test_file = os.path.join(backup_dir, '.write_test')
        with open(test_file, 'w') as f:
            f.write('ok')
        os.remove(test_file)
        return backup_dir
    except (PermissionError, OSError):
        # Son çare: sistem temp dizini
        import tempfile
        fallback = os.path.join(tempfile.gettempdir(), 'jirmail_backups')
        os.makedirs(fallback, exist_ok=True)
        return fallback


def create_database_dump(backup_dir):
    db_config = settings.DATABASES.get('default') or {}
    db_engine = str(db_config.get('ENGINE', ''))
    dump_file = os.path.join(backup_dir, 'database.sql')

    try:
        if 'sqlite' in db_engine:
            db_path = str(db_config.get('NAME') or (settings.BASE_DIR / 'db.sqlite3'))
            if not os.path.exists(db_path):
                return False, f"SQLite veritabanı bulunamadı: {db_path}"
            shutil.copy2(db_path, dump_file)
            return True, dump_file
        elif 'postgres' in db_engine:
            host = str(db_config.get('HOST') or 'localhost')
            port = str(db_config.get('PORT') or 5432)
            name = str(db_config.get('NAME') or 'jirmail')
            user = str(db_config.get('USER') or 'postgres')
            password = str(db_config.get('PASSWORD') or '')

            env = os.environ.copy()
            env['PGPASSWORD'] = password

            result = subprocess.run(
                ['pg_dump', '-h', host, '-p', port, '-U', user, '-f', dump_file, name],
                capture_output=True, text=True, env=env, timeout=300
            )
            if result.returncode != 0:
                return False, f"pg_dump hatası: {result.stderr}"
            return True, dump_file
    except FileNotFoundError:
        return False, "pg_dump komutu kurulu değil (postgresql-client paketi gerekli)."
    except Exception as e:
        return False, str(e)

    return False, "Desteklenmeyen veritabanı türü"


def create_email_backup(backup_dir):
    mail_root = getattr(settings, 'POSTFIX_MAIL_ROOT', '/var/mail/vhosts')
    if not os.path.exists(mail_root):
        return False, "Mail dizini bulunamadı"

    email_backup = os.path.join(backup_dir, 'emails.tar.gz')
    try:
        with tarfile.open(email_backup, 'w:gz') as tar:
            for domain in MailDomain.objects.filter(is_active=True):
                domain_path = os.path.join(mail_root, domain.name)
                if os.path.exists(domain_path):
                    tar.add(domain_path, arcname=domain.name)

        file_size = os.path.getsize(email_backup) / (1024 * 1024)
        return True, {'path': email_backup, 'size_mb': file_size}
    except Exception as e:
        return False, str(e)


def create_config_backup(backup_dir):
    config_files = [
        settings.BASE_DIR / 'config' / 'db_config.json',
        settings.BASE_DIR / '.env',
    ]

    config_backup = os.path.join(backup_dir, 'configs.tar.gz')
    try:
        with tarfile.open(config_backup, 'w:gz') as tar:
            for config_file in config_files:
                if os.path.exists(config_file):
                    tar.add(config_file, arcname=os.path.basename(config_file))

        file_size = os.path.getsize(config_backup) / (1024 * 1024)
        return True, {'path': config_backup, 'size_mb': file_size}
    except Exception as e:
        return False, str(e)


@router.post("/create-backup", summary="Yedekleme Oluştur")
def create_backup(request, data: BackupConfigSchema):
    _require_panel(request)
    return create_backup_logic(
        backup_type=data.backup_type,
        include_emails=data.include_emails,
        include_configs=data.include_configs,
        include_database=data.include_database,
        is_auto_backup=False,
    )


def create_backup_logic(
    backup_type='full',
    include_emails=False,
    include_configs=True,
    include_database=True,
    is_auto_backup=True,
):
    """Yedek oluşturma (API ve Celery ortak mantığı)."""
    backup = None
    try:
        backup_dir = get_backup_directory()
        now = timezone.now()
        timestamp = now.strftime('%Y%m%d_%H%M%S')
        prefix = 'Auto_Backup' if is_auto_backup else 'Backup'

        backup = Backup.objects.create(
            name=f"{prefix}_{timestamp}",
            backup_type=backup_type,
            status='running',
            includes_emails=include_emails,
            includes_configs=include_configs,
            includes_database=include_database,
            is_auto_backup=is_auto_backup,
        )

        session_backup_dir = os.path.join(backup_dir, f"backup_{backup.id}")
        os.makedirs(session_backup_dir, exist_ok=True)

        results = {'database': False, 'emails': False, 'configs': False}
        errors = []
        requested = 0

        if include_database:
            requested += 1
            success, result = create_database_dump(session_backup_dir)
            results['database'] = success
            if not success:
                errors.append(f"DB: {result}")

        if include_emails:
            requested += 1
            success, result = create_email_backup(session_backup_dir)
            results['emails'] = success
            if not success:
                errors.append(f"Emails: {result}")

        if include_configs:
            requested += 1
            success, result = create_config_backup(session_backup_dir)
            results['configs'] = success
            if not success:
                errors.append(f"Configs: {result}")

        succeeded = sum(1 for v in results.values() if v)
        if requested > 0 and succeeded == 0:
            shutil.rmtree(session_backup_dir, ignore_errors=True)
            backup.status = 'failed'
            backup.error_message = '; '.join(errors) or 'Hiçbir yedek bileşeni oluşturulamadı.'
            backup.save()
            return {
                "status": "error",
                "backup_id": backup.id,
                "message": backup.error_message,
                "results": results,
            }

        archive_path = os.path.join(backup_dir, f"jirmail_backup_{backup.id}.tar.gz")
        with tarfile.open(archive_path, 'w:gz') as tar:
            tar.add(session_backup_dir, arcname='backup')

        shutil.rmtree(session_backup_dir, ignore_errors=True)

        archive_size_mb = round(os.path.getsize(archive_path) / (1024 * 1024), 2) if os.path.exists(archive_path) else 0.0
        backup.file_path = archive_path
        backup.file_size_mb = archive_size_mb
        backup.status = 'completed'
        backup.error_message = '; '.join(errors) if errors else ''
        backup.completed_at = timezone.now()
        backup.save()

        offsite = {}
        try:
            from backup.s3_offsite import prune_local_backups, upload_backup_to_s3
            offsite = upload_backup_to_s3(archive_path)
            prune_local_backups()
        except Exception:
            pass

        return {
            "status": "success",
            "backup_id": backup.id,
            "file_path": archive_path,
            "file_size_mb": archive_size_mb,
            "results": results,
            "offsite": offsite,
        }

    except Exception as e:
        if backup is not None:
            backup.status = 'failed'
            backup.error_message = str(e)
            backup.save()
        return {
            "status": "error",
            "message": f"Yedekleme hatası: {str(e)}"
        }


@router.get("/list-backups", response={200: list[BackupListSchema]}, summary="Yedekleri Listele")
def list_backups(request):
    _require_panel(request)
    backups = Backup.objects.all()[:50]
    return [
        {
            "id": b.id,
            "name": b.name,
            "backup_type": b.backup_type,
            "status": b.status,
            "file_path": b.file_path,
            "file_size_mb": b.file_size_mb,
            "created_at": b.created_at.isoformat(),
            "includes_emails": b.includes_emails,
            "includes_configs": b.includes_configs,
            "includes_database": b.includes_database,
        }
        for b in backups
    ]


@router.post("/restore-backup", summary="Yedekten Geri Yükle")
def restore_backup(request, data: RestoreConfigSchema):
    _require_panel(request)
    try:
        backup = Backup.objects.get(id=data.backup_id)
        if backup.status != 'completed':
            return {"status": "error", "message": "Tamamlanmış yedek seçin"}

        backup_dir = get_backup_directory()
        archive_path = backup.file_path

        if not os.path.exists(archive_path):
            return {"status": "error", "message": "Yedek dosyası bulunamadı"}

        restore_dir = os.path.join(backup_dir, f"restore_{backup.id}")
        os.makedirs(restore_dir, exist_ok=True)

        try:
            with tarfile.open(archive_path, 'r:gz') as tar:
                safe_extract_tar(tar, restore_dir)
        except Exception as e:
            return {"status": "error", "message": f"Arşiv açma hatası: {str(e)}"}

        results = {}

        if data.restore_database:
            db_dump = os.path.join(restore_dir, 'backup', 'database.sql')
            if os.path.exists(db_dump):
                db_config = settings.DATABASES.get('default') or {}
                engine = str(db_config.get('ENGINE', ''))
                if 'sqlite' in engine:
                    target_db = str(db_config.get('NAME') or (settings.BASE_DIR / 'db.sqlite3'))
                    shutil.copy2(db_dump, target_db)
                    results['database'] = 'restored'
                elif 'postgres' in engine:
                    results['database'] = 'requires_manual_postgres'
                else:
                    results['database'] = 'unknown_engine'
            else:
                results['database'] = 'not_found_in_backup'

        if data.restore_configs:
            configs_tar = os.path.join(restore_dir, 'backup', 'configs.tar.gz')
            if os.path.exists(configs_tar):
                results['configs'] = 'archived_manual_review'

        if data.restore_emails:
            emails_tar = os.path.join(restore_dir, 'backup', 'emails.tar.gz')
            mail_root = getattr(settings, 'POSTFIX_MAIL_ROOT', '/var/mail/vhosts')
            if os.path.exists(emails_tar):
                with tarfile.open(emails_tar, 'r:gz') as tar:
                    safe_extract_tar(tar, mail_root)
                results['emails'] = 'restored'

        shutil.rmtree(restore_dir)

        return {
            "status": "success",
            "message": "Geri yükleme tamamlandı",
            "results": results
        }

    except Backup.DoesNotExist:
        return {"status": "error", "message": "Yedek bulunamadı"}
    except Exception as e:
        return {"status": "error", "message": f"Geri yükleme hatası: {str(e)}"}


@router.get("/download/{backup_id}", summary="Yedek Arşivini İndir")
def download_backup(request, backup_id: int):
    _require_panel(request)
    try:
        backup = Backup.objects.get(id=backup_id)
    except Backup.DoesNotExist:
        raise HttpError(404, "Yedek bulunamadı")
    if not backup.file_path or not os.path.isfile(backup.file_path):
        raise HttpError(404, "Yedek dosyası diskte bulunamadı")
    filename = os.path.basename(backup.file_path)
    return FileResponse(open(backup.file_path, 'rb'), as_attachment=True, filename=filename)


@router.delete("/delete-backup/{backup_id}", summary="Yedek Sil")
def delete_backup(request, backup_id: int):
    _require_panel(request)
    try:
        backup = Backup.objects.get(id=backup_id)
        if backup.file_path and os.path.exists(backup.file_path):
            os.remove(backup.file_path)
        backup.delete()
        return {"status": "success", "message": "Yedek silindi"}
    except Backup.DoesNotExist:
        return {"status": "error", "message": "Yedek bulunamadı"}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@router.post("/schedule-backup", summary="Otomatik Yedekleme Planla")
def schedule_backup(request, data: BackupConfigSchema):
    _require_panel(request)
    try:
        backup = Backup.objects.create(
            name=f"Auto_Backup_{timezone.now().strftime('%Y%m%d_%H%M%S')}",
            backup_type=data.backup_type,
            status='pending',
            includes_emails=data.include_emails,
            includes_configs=data.include_configs,
            includes_database=data.include_database,
            is_auto_backup=True,
            scheduled_for=timezone.now() + timedelta(hours=1)
        )
        return {
            "status": "success",
            "message": "Otomatik yedekleme planlandı",
            "backup_id": backup.id
        }
    except Exception as e:
        return {"status": "error", "message": str(e)}