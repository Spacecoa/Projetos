"""Configuração da aplicação Celery."""

from __future__ import annotations

from celery import Celery
from celery.schedules import crontab
from celery.signals import setup_logging as celery_setup_logging

from app.config import settings

celery_app = Celery(
    "whatsapp_sales_agent",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=["app.tasks.celery_tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    # Confirma a task só depois de executada: se o worker cair no meio, a
    # mensagem volta para a fila em vez de se perder.
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_track_started=True,
    task_time_limit=300,
    task_soft_time_limit=240,
    result_expires=3600,
    broker_connection_retry_on_startup=True,
    task_default_retry_delay=60,
    task_max_retries=3,
    task_routes={
        "app.tasks.celery_tasks.process_inbound_message_task": {"queue": "messages"},
        "app.tasks.celery_tasks.notify_*": {"queue": "notifications"},
        "app.tasks.celery_tasks.send_*": {"queue": "notifications"},
    },
    beat_schedule={
        "release-expired-reservations": {
            "task": "app.tasks.celery_tasks.release_expired_reservations_task",
            "schedule": crontab(minute="*/5"),
        },
        "check-abandoned-carts": {
            "task": "app.tasks.celery_tasks.check_abandoned_carts_task",
            "schedule": crontab(minute=0, hour="*/2"),
        },
        "check-pending-payments": {
            "task": "app.tasks.celery_tasks.check_pending_payments_task",
            "schedule": crontab(minute="*/10"),
        },
        "check-state-timeouts": {
            "task": "app.tasks.celery_tasks.check_state_timeouts_task",
            "schedule": crontab(minute="*/5"),
        },
        "update-shipping-tracking": {
            "task": "app.tasks.celery_tasks.update_shipping_tracking_task",
            "schedule": crontab(minute=0, hour="9,15,20"),
        },
        "request-delivery-reviews": {
            "task": "app.tasks.celery_tasks.request_delivery_reviews_task",
            "schedule": crontab(minute=0, hour=10),
        },
        "daily-report": {
            "task": "app.tasks.celery_tasks.send_daily_report_task",
            # 20h em São Paulo (UTC-3) = 23h UTC.
            "schedule": crontab(minute=0, hour=23),
        },
        "aggregate-daily-metrics": {
            "task": "app.tasks.celery_tasks.aggregate_daily_metrics_task",
            "schedule": crontab(minute=30, hour=0),
        },
    },
)


@celery_setup_logging.connect
def configure_celery_logging(**_kwargs: object) -> None:
    """Faz o worker usar o mesmo logger JSON estruturado da API."""
    from app.core.logging import setup_logging

    setup_logging()


__all__ = ["celery_app"]
