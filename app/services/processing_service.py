from sqlalchemy.exc import IntegrityError

from app.models import Arquivo, Processamento
from app.services.outbox import TASK_PROCESS_VIDEO, create_outbox_task, dispatch_outbox_task
from app.services.storage import get_storage
from extensions import db


def create_processing_request(culto):
    active = Processamento.query.filter(
        Processamento.culto_id == culto.id,
        Processamento.status.notin_(["concluido", "falhou"]),
    ).first()
    if active:
        raise ValueError("Este culto ja possui um processamento ativo.")

    original = Arquivo.query.filter_by(
        culto_id=culto.id,
        tipo="video_original",
    ).order_by(Arquivo.criado_em.desc()).first()
    if not original:
        raise ValueError("Envie o arquivo MP4 original antes de iniciar o processamento.")
    if not get_storage().exists(original.caminho):
        raise ValueError("O arquivo MP4 original nao esta disponivel no armazenamento.")

    processing = Processamento(culto_id=culto.id, arquivo_id=original.id)
    db.session.add(processing)
    try:
        db.session.flush()
        outbox = create_outbox_task(
            TASK_PROCESS_VIDEO,
            dedupe_key=f"process:{processing.id}",
            processing_id=processing.id,
        )
        db.session.flush()
        processing.celery_task_id = outbox.task_id
        db.session.commit()
    except IntegrityError as exc:
        db.session.rollback()
        raise ValueError("Este culto ja possui um processamento ativo.") from exc

    dispatch_outbox_task(outbox.id)
    return processing
