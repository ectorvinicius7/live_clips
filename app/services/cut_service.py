import math

from flask import current_app
from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError

from app.models import Corte, Processamento, TaskOutbox, VideoGerado
from app.services.outbox import TASK_GENERATE_VIDEO, create_outbox_task
from app.services.storage import get_storage
from extensions import db


class CutTransitionError(ValueError):
    pass


class CutDeletionError(ValueError):
    pass


ACTIVE_TASK_STATUSES = ("pending", "dispatching", "dispatched", "running", "retry_wait")


def approve_cut(cut_id, title, start, end):
    if not math.isfinite(start) or not math.isfinite(end):
        raise CutTransitionError("Os timestamps devem ser valores numericos finitos.")
    if start < 0 or end <= start:
        raise CutTransitionError("O fim deve ser maior que o inicio.")
    if not title.strip():
        raise CutTransitionError("O titulo do corte nao pode estar vazio.")

    try:
        result = db.session.execute(
            update(Corte)
            .where(
                Corte.id == cut_id,
                Corte.status == "sugerido",
                Corte.generation_status == "not_requested",
            )
            .values(
                titulo=title.strip()[:255],
                inicio=start,
                fim=end,
                status="aprovado",
                generation_status="pending",
            )
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            raise CutTransitionError("Somente cortes sugeridos podem ser aprovados.")

        corte = db.session.get(Corte, cut_id)
        db.session.refresh(corte)
        create_outbox_task(
            TASK_GENERATE_VIDEO,
            dedupe_key=f"generate-cut:{corte.id}",
            cut_id=corte.id,
        )

        processamento = db.session.get(Processamento, corte.processamento_id)
        processamento.atualizar_status("gerando_videos", "geracao de videos solicitada")
        db.session.commit()
        return corte
    except Exception:
        db.session.rollback()
        raise


def delete_approved_cut(cut_id):
    corte = db.session.execute(
        select(Corte).where(Corte.id == cut_id).with_for_update()
    ).scalar_one_or_none()
    if corte is None:
        db.session.rollback()
        raise CutDeletionError("Corte nao encontrado.")
    if corte.status != "aprovado":
        db.session.rollback()
        raise CutDeletionError("Somente cortes aprovados podem ser removidos.")

    active_task = db.session.execute(
        select(TaskOutbox.id)
        .where(
            TaskOutbox.cut_id == corte.id,
            TaskOutbox.status.in_(ACTIVE_TASK_STATUSES),
        )
        .with_for_update()
    ).first()
    if active_task:
        db.session.rollback()
        raise CutDeletionError(
            "Nao e possivel remover o corte enquanto o video estiver sendo gerado."
        )

    video = db.session.execute(
        select(VideoGerado)
        .where(VideoGerado.corte_id == corte.id)
        .with_for_update()
    ).scalar_one_or_none()
    if video is None:
        db.session.rollback()
        raise CutDeletionError("O video do corte ainda nao esta disponivel.")

    storage = get_storage()
    if not storage.supports_prefix_deletion:
        db.session.rollback()
        raise CutDeletionError(
            "O armazenamento configurado nao permite remover o arquivo do corte."
        )

    video_path = video.caminho
    try:
        db.session.delete(corte)
        db.session.commit()
    except SQLAlchemyError as exc:
        db.session.rollback()
        current_app.logger.exception("Falha ao remover o corte %s do banco de dados.", cut_id)
        raise CutDeletionError(
            "Nao foi possivel remover o corte e seus dados associados."
        ) from exc

    try:
        storage.delete_prefix(video_path)
    except (NotImplementedError, OSError, ValueError):
        current_app.logger.exception(
            "Corte %s removido do banco, mas houve falha ao limpar o arquivo.", cut_id
        )
        return False
    return True


def reject_cut(cut_id):
    try:
        result = db.session.execute(
            update(Corte)
            .where(
                Corte.id == cut_id,
                Corte.status == "sugerido",
                Corte.generation_status == "not_requested",
            )
            .values(status="rejeitado")
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            raise CutTransitionError("Somente cortes sugeridos podem ser rejeitados.")

        corte = db.session.get(Corte, cut_id)
        db.session.refresh(corte)
        processamento = db.session.get(Processamento, corte.processamento_id)
        remaining_suggestions = Corte.query.filter_by(
            processamento_id=processamento.id,
            status="sugerido",
        ).count()
        if (
            remaining_suggestions == 0
            and processamento.status == "aguardando_aprovacao"
        ):
            processamento.atualizar_status(
                "concluido",
                "revisao de cortes concluida",
            )
        db.session.commit()
        return corte
    except Exception:
        db.session.rollback()
        raise
