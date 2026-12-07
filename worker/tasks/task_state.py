from datetime import timedelta

from flask import current_app
from sqlalchemy import update

from app.models import Corte, Processamento, TaskAttempt, TaskOutbox, utcnow
from app.services.outbox import TASK_GENERATE_VIDEO, TASK_PROCESS_VIDEO
from extensions import db


def begin_task(task_id, target_id, task_kind):
    task = TaskOutbox.query.filter_by(task_id=task_id).first()
    if not task:
        return None
    if task.status in {"completed", "failed"}:
        return None

    expected_task_name = {
        "processing": TASK_PROCESS_VIDEO,
        "generation": TASK_GENERATE_VIDEO,
    }.get(task_kind)
    if expected_task_name is None:
        current_app.logger.error("Tipo de tarefa invalido para o task_id %s.", task_id)
        return None

    expected_target = task.processing_id if task_kind == "processing" else task.cut_id
    has_valid_target = (
        task.task_name == expected_task_name
        and expected_target == target_id
        and (
            task.cut_id is None
            if task_kind == "processing"
            else task.processing_id is None
        )
    )
    if not has_valid_target:
        current_app.logger.error(
            "Mensagem Celery inconsistente para o task_id %s; tarefa recusada.",
            task_id,
        )
        return None

    if task_kind == "processing":
        processing = db.session.get(Processamento, target_id)
        if not processing or processing.celery_task_id != task_id:
            current_app.logger.error(
                "O task_id %s nao corresponde ao processamento %s.",
                task_id,
                target_id,
            )
            return None

    now = utcnow()
    result = db.session.execute(
        update(TaskOutbox)
        .where(
            TaskOutbox.id == task.id,
            TaskOutbox.task_id == task_id,
            TaskOutbox.status.in_(("pending", "dispatching", "dispatched", "retry_wait")),
        )
        .values(status="running", locked_at=now)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        db.session.rollback()
        return None
    task = db.session.get(TaskOutbox, task.id)
    db.session.refresh(task)

    if task_kind == "processing":
        claim = db.session.execute(
            update(Processamento)
            .where(
                Processamento.id == target_id,
                Processamento.celery_task_id == task_id,
                Processamento.status.in_(("aguardando", "retrying")),
            )
            .values(
                status="processando",
                etapa_atual="iniciando pipeline",
                atualizado_em=now,
                tentativas=Processamento.tentativas + 1,
            )
            .execution_options(synchronize_session=False)
        )
        if claim.rowcount != 1:
            processing = db.session.get(Processamento, target_id)
            if processing:
                db.session.refresh(processing)
            if processing and processing.status in {"concluido", "aguardando_aprovacao"}:
                task.status = "completed"
                task.finished_at = now
                task.locked_at = None
                db.session.commit()
                return None
            task.status = "retry_wait"
            task.available_at = now + timedelta(minutes=1)
            task.locked_at = None
            task.last_error = "Processamento ja esta em execucao; aguardando recuperacao."
            db.session.commit()
            return None

        task.attempts += 1
        attempt = TaskAttempt(
            outbox_id=task.id,
            attempt_number=task.attempts,
        )
        db.session.add(attempt)
        db.session.commit()
        return task.id, attempt.id

    corte = db.session.get(Corte, target_id)
    if not corte:
        task.status = "failed"
        task.finished_at = now
        task.locked_at = None
        task.last_error = "Corte associado a tarefa nao encontrado."
        db.session.commit()
        return None

    claim = db.session.execute(
        update(Corte)
        .where(
            Corte.id == target_id,
            Corte.status == "aprovado",
            Corte.generation_status.in_(("pending", "retrying")),
        )
        .values(
            generation_status="running",
            generation_attempts=Corte.generation_attempts + 1,
            generation_error=None,
        )
        .execution_options(synchronize_session=False)
    )
    if claim.rowcount != 1:
        db.session.refresh(corte)
        if corte.status != "aprovado":
            task.status = "failed"
            task.finished_at = now
            task.last_error = "Corte ausente ou nao aprovado; geracao recusada."
        elif corte.generation_status == "completed":
            task.status = "completed"
            task.finished_at = now
        else:
            task.status = "retry_wait"
            task.available_at = now + timedelta(minutes=1)
            task.locked_at = None
            task.last_error = "Processamento ja esta em execucao; aguardando recuperacao."
        db.session.commit()
        return None

    db.session.refresh(corte)
    corte.processamento.atualizar_status("gerando_videos", "gerando corte aprovado")
    task.attempts += 1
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
