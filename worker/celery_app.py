import os

from celery import Celery
from dotenv import load_dotenv


load_dotenv()

celery_app = Celery(
    "live_clips",
    broker=os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0"),
    backend=os.getenv("CELERY_RESULT_BACKEND", "redis://localhost:6379/0"),
    include=["worker.tasks.processing"],
)
celery_app.conf.update(
    task_track_started=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_serializer="json",
    accept_content=["json"],
    task_ignore_result=True,
    broker_connection_retry_on_startup=True,
    broker_connection_max_retries=None,
    broker_transport_options={"visibility_timeout": 21600},
    beat_schedule={
        "dispatch-durable-outbox": {
            "task": "worker.tasks.processing.dispatch_pending_tasks",
            "schedule": 30.0,
        }
    },
)
