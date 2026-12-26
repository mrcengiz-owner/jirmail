# Django başladığında Celery uygulamasını yükle (@shared_task broker bağlanması için)
from .celery import app as celery_app

__all__ = ('celery_app',)