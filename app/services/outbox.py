from datetime import timedelta

from celery.exceptions import OperationalError
from flask import current_app
from redis.exceptions import RedisError
from sqlalchemy import or_, update

from app.models import Corte, Processamento, TaskAttempt, TaskOutbox, utcnow
from extensions import db


TASK_PROCESS_VIDEO = "worker.tasks.processing.process_video"
TASK_GENERATE_VIDEO = "worker.tasks.processing.generate_video"
MAX_TASK_EXECUTIONS = 6


def create_outbox_task(task_name, dedupe_key, processing_id=None, cut_id=None):
    task = TaskOutbox(
        task_name=task_name,
        dedupe_key=dedupe_key,
        processing_id=processing_id,
        cut_id=cut_id,
    )
    db.session.add(task)
    return task


def _target_id(task):
    return task.processing_id if task.processing_id is not None else task.cut_id


def dispatch_outbox_task(outbox_id):
    now = utcnow()
    claim = db.session.execute(
        update(TaskOutbox)
        .where(
            TaskOutbox.id == outbox_id,
            TaskOutbox.status.in_(("pending", "retry_wait")),
            TaskOutbox.available_at <= now,
        )
        .values(
            status="dispatching",
            locked_at=now,
            dispatch_attempts=TaskOutbox.dispatch_attempts + 1,
        )
        .execution_options(synchronize_session=False)
    )
    db.session.commit()
    if claim.rowcount != 1:
        return False

    task = db.session.get(TaskOutbox, outbox_id)
    if task is None:
        return False
    from worker.celery_app import celery_app

    try:
        celery_app.send_task(
            task.task_name,
            args=[_target_id(task)],
            task_id=task.task_id,
        )
    except (OperationalError, RedisError, OSError) as exc:
        db.session.execute(
            update(TaskOutbox)
            .where(TaskOutbox.id == outbox_id, TaskOutbox.status == "dispatching")
            .values(
                status="pending",
                available_at=now + timedelta(seconds=30),
                last_error=f"Broker indisponivel: {type(exc).__name__}",
                locked_at=None,
            )
            .execution_options(synchronize_session=False)
        )
        db.session.commit()
        current_app.logger.warning(
            "Outbox %s aguardando broker: %s", task.id, type(exc).__name__
        )
        return False

    db.session.execute(
        update(TaskOutbox)
        .where(TaskOutbox.id == outbox_id, TaskOutbox.status == "dispatching")
        .values(
            status="dispatched",
            dispatched_at=utcnow(),
            locked_at=None,
            last_error=None,
        )
        .execution_options(synchronize_session=False)
    )
    db.session.commit()
    return True


def dispatch_pending_tasks(limit=100):
    now = utcnow()
    task_ids = [
        row.id
        for row in TaskOutbox.query.filter(
            TaskOutbox.status.in_(("pending", "retry_wait")),
            TaskOutbox.available_at <= now,
        )
        .order_by(TaskOutbox.criado_em)
        .limit(limit)
        .all()
    ]
    return sum(1 for task_id in task_ids if dispatch_outbox_task(task_id))


def recover_stale_tasks():
    now = utcnow()
    stale_before = now - timedelta(
        seconds=current_app.config["TASK_OUTBOX_STALE_AFTER_SECONDS"]
    )
    stuck_before = now - timedelta(minutes=2)

    TaskOutbox.query.filter(
        TaskOutbox.status == "dispatching",
        TaskOutbox.locked_at <= stuck_before,
    ).update(
        {TaskOutbox.status: "pending", TaskOutbox.locked_at: None},
        synchronize_session=False,
    )

    stale = TaskOutbox.query.filter(
        or_(
            (TaskOutbox.status == "running") & (TaskOutbox.locked_at <= stale_before),
            (TaskOutbox.status == "dispatched") & (TaskOutbox.dispatched_at <= stale_before),
        )
    ).all()
    for task in stale:
        attempt = (
            TaskAttempt.query.filter_by(outbox_id=task.id, outcome="running")
            .order_by(TaskAttempt.attempt_number.desc())
            .first()
        )
        if attempt:
            attempt.outcome = "abandoned"
            attempt.finished_at = now
            attempt.error = "Worker nao concluiu a tarefa dentro do limite de recuperacao."
        task.locked_at = None
        if task.attempts >= MAX_TASK_EXECUTIONS:
            task.status = "failed"
            task.finished_at = now
            task.last_error = "Limite de tentativas atingido apos interrupcao do worker."
        else:
            task.status = "retry_wait"
            task.available_at = now
            task.last_error = "Tarefa recuperada apos worker interrompido."
        if task.processing_id:
            processing = db.session.get(Processamento, task.processing_id)
            if processing and processing.status not in {"concluido", "aguardando_aprovacao"}:
                status = "falhou" if task.status == "failed" else "retrying"
                processing.atualizar_status(status, "recuperando tarefa interrompida")
        if task.cut_id:
            cut = db.session.get(Corte, task.cut_id)
            if cut and cut.status == "aprovado" and cut.generation_status != "completed":
                cut.generation_status = "failed" if task.status == "failed" else "retrying"
                cut.generation_error = task.last_error
                if task.status == "failed" and cut.processamento.status == "gerando_videos":
                    cut.processamento.atualizar_status(
                        "aguardando_aprovacao",
                        "falha na geracao; aprovacao preservada",
                    )

    db.session.commit()
    return len(stale)
