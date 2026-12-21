from celery import Celery
from app.core.config import settings

celery_app = Celery("omni_tasks")

celery_app.conf.broker_url = settings.REDIS_BROKER_URL
celery_app.conf.result_backend = settings.REDIS_CACHE_URL

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_track_started=True,
    task_soft_time_limit=240,
    task_time_limit=300,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_reject_on_worker_lost=True,
    broker_connection_retry_on_startup=True,
)

celery_app.autodiscover_tasks(["app.tasks.email_tasks", "app.tasks.ai_tasks", "app.tasks.maintenance_tasks"])

# Alias for CLI convenience
celery = celery_app
