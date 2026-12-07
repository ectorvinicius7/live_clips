from datetime import timedelta

from sqlalchemy import update

from app.models import Corte, Processamento, TaskAttempt, TaskOutbox, utcnow
from extensions import db


def begin_task(task_id, target_id, task_kind):
    task = TaskOutbox.query.filter_by(task_id=task_id).first()
    if not task:
        return None
    if task.status in {"completed", "failed"}:
        return None

    now = utcnow()
    result = db.session.execute(
        update(TaskOutbox)
        .where(
            TaskOutbox.id == task.id,
            TaskOutbox.status.in_(("pending", "dispatching", "dispatched", "retry_wait")),
        )
        .values(status="running", locked_at=now, attempts=TaskOutbox.attempts + 1)
    )
    if result.rowcount != 1:
        db.session.rollback()
        return None
    task = db.session.get(TaskOutbox, task.id)

    if task_kind == "processing":
        processing = db.session.get(Processamento, target_id)
        if not processing or processing.status in {"concluido", "aguardando_aprovacao"}:
            task.status = "completed"
            task.finished_at = now
            db.session.commit()
            return None
        if processing.status not in {"aguardando", "retrying"}:
            task.status = "retry_wait"
            task.available_at = now + timedelta(minutes=1)
            task.last_error = "Processamento ja esta em execucao; aguardando recuperacao."
            db.session.commit()
            return None
        processing.atualizar_status("processando", "iniciando pipeline")
    else:
        corte = db.session.get(Corte, target_id)
        if not corte or corte.status != "aprovado":
            task.status = "failed"
            task.finished_at = now
            task.last_error = "Corte ausente ou nao aprovado; geracao recusada."
            db.session.commit()
            return None
        if corte.generation_status == "completed":
            task.status = "completed"
            task.finished_at = now
            db.session.commit()
            return None
        if corte.generation_status not in {"pending", "retrying"}:
            task.status = "retry_wait"
            task.available_at = now + timedelta(minutes=1)
            task.last_error = "Geracao ja esta em execucao; aguardando recuperacao."
            db.session.commit()
            return None
        corte.generation_status = "running"
        corte.generation_attempts += 1
        corte.generation_error = None
        corte.processamento.atualizar_status("gerando_videos", "gerando corte aprovado")

    attempt = TaskAttempt(
        outbox_id=task.id,
        attempt_number=task.attempts,
    )
    db.session.add(attempt)
    db.session.commit()
    return task.id, attempt.id


def finish_task(outbox_id, attempt_id):
    now = utcnow()
    task = db.session.get(TaskOutbox, outbox_id)
    attempt = db.session.get(TaskAttempt, attempt_id)
    if not task or not attempt:
        return
    task.status = "completed"
    task.finished_at = now
    task.locked_at = None
    task.last_error = None
    attempt.outcome = "succeeded"
    attempt.finished_at = now
    db.session.commit()


def retry_task(outbox_id, attempt_id, error, countdown):
    now = utcnow()
    task = db.session.get(TaskOutbox, outbox_id)
    attempt = db.session.get(TaskAttempt, attempt_id)
    if not task or not attempt:
        return
    task.status = "retry_wait"
    task.available_at = now + timedelta(seconds=countdown)
    task.locked_at = None
    task.last_error = str(error)[:2000]
    attempt.outcome = "retry"
    attempt.finished_at = now
    attempt.error = str(error)[:2000]
    if task.processing_id:
        processing = db.session.get(Processamento, task.processing_id)
        processing.atualizar_status("retrying", "nova tentativa agendada", str(error)[:2000])
    if task.cut_id:
        corte = db.session.get(Corte, task.cut_id)
        corte.generation_status = "retrying"
        corte.generation_error = str(error)[:2000]
    db.session.commit()


def fail_task(outbox_id, attempt_id, error):
    now = utcnow()
    task = db.session.get(TaskOutbox, outbox_id)
    attempt = db.session.get(TaskAttempt, attempt_id)
    if not task or not attempt:
        return
    task.status = "failed"
    task.finished_at = now
    task.locked_at = None
    task.last_error = str(error)[:2000]
    attempt.outcome = "failed"
    attempt.finished_at = now
    attempt.error = str(error)[:2000]
    if task.processing_id:
        processing = db.session.get(Processamento, task.processing_id)
        processing.atualizar_status("falhou", "falha permanente", str(error)[:2000])
    if task.cut_id:
        corte = db.session.get(Corte, task.cut_id)
        corte.generation_status = "failed"
        corte.generation_error = str(error)[:2000]
        processing = corte.processamento
        if processing.status == "gerando_videos":
            processing.atualizar_status(
                "aguardando_aprovacao",
                "falha na geracao; aprovacao preservada",
            )
    db.session.commit()
