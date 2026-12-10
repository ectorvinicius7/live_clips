from flask import current_app
from sqlalchemy import delete, or_, select
from sqlalchemy.exc import SQLAlchemyError

from app.models import Corte, Culto, Processamento, TaskOutbox
from app.services.storage import get_storage
from extensions import db


ACTIVE_TASK_STATUSES = ("pending", "dispatching", "dispatched", "running", "retry_wait")


class CultoDeletionError(ValueError):
    pass


def delete_culto(culto_id):
    culto_exists = db.session.execute(
        select(Culto.id).where(Culto.id == culto_id).with_for_update()
    ).scalar_one_or_none()
    if culto_exists is None:
        raise CultoDeletionError("Culto nao encontrado.")

    active_task = db.session.execute(
        select(TaskOutbox.id)
        .where(
            TaskOutbox.status.in_(ACTIVE_TASK_STATUSES),
            or_(
                TaskOutbox.processing_id.in_(
                    select(Processamento.id).where(Processamento.culto_id == culto_id)
                ),
                TaskOutbox.cut_id.in_(
                    select(Corte.id).where(Corte.culto_id == culto_id)
                ),
            ),
        )
        .with_for_update()
    ).first()
    if active_task:
        db.session.rollback()
        raise CultoDeletionError(
            "Nao e possivel remover um culto enquanto houver tarefas em andamento."
        )

    storage = get_storage()
    if not storage.supports_prefix_deletion:
        db.session.rollback()
        raise CultoDeletionError(
            "O armazenamento configurado nao permite remover arquivos do culto."
        )
    try:
        db.session.execute(
            delete(Processamento)
            .where(Processamento.culto_id == culto_id)
            .execution_options(synchronize_session=False)
        )
        db.session.execute(
            delete(Culto)
            .where(Culto.id == culto_id)
            .execution_options(synchronize_session=False)
        )
        db.session.commit()
    except SQLAlchemyError as exc:
        db.session.rollback()
        current_app.logger.exception("Falha ao remover o culto %s do banco de dados.", culto_id)
        raise CultoDeletionError(
            "Nao foi possivel remover o culto e seus dados associados."
        ) from exc

    try:
        for prefix in (
            f"uploads/culto-{culto_id}",
            f"audio/culto-{culto_id}",
            f"generated/culto-{culto_id}",
        ):
            storage.delete_prefix(prefix)
    except (NotImplementedError, OSError, ValueError):
        current_app.logger.exception(
            "Culto %s removido do banco, mas houve falha ao limpar arquivos.", culto_id
        )
        return False
    return True
