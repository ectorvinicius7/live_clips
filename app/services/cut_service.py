import math

from sqlalchemy import select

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
        corte = db.session.execute(
            select(Corte).where(Corte.id == cut_id).with_for_update()
        ).scalar_one()
        if corte.status != "sugerido":
            raise CutTransitionError("Somente cortes sugeridos podem ser aprovados.")
        if corte.generation_status != "not_requested":
            raise CutTransitionError("Este corte ja possui uma solicitacao de geracao.")

        corte.titulo = title.strip()[:255]
        corte.inicio = start
        corte.fim = end
        corte.status = "aprovado"
        corte.generation_status = "pending"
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
        corte = db.session.execute(
            select(Corte).where(Corte.id == cut_id).with_for_update()
        ).scalar_one()
        if corte.status != "sugerido":
            raise CutTransitionError("Somente cortes sugeridos podem ser rejeitados.")
        corte.status = "rejeitado"
        db.session.commit()
        return corte
    except Exception:
        db.session.rollback()
        raise
