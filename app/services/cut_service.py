import math

from sqlalchemy import update

from app.models import Corte, Processamento
from app.services.outbox import TASK_GENERATE_VIDEO, create_outbox_task
from extensions import db


class CutTransitionError(ValueError):
    pass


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
