import pytest
from sqlalchemy.exc import IntegrityError

from app.models import Arquivo, Corte, Culto, Processamento
from extensions import db


def test_culto_processing_and_cut_relationship(app):
    with app.app_context():
        culto = Culto(titulo="Culto dominical", pregador="Pastor")
        db.session.add(culto)
        db.session.flush()

        processamento = Processamento(culto_id=culto.id)
        db.session.add(processamento)
        db.session.flush()

        corte = Corte(
            culto_id=culto.id,
            processamento_id=processamento.id,
            inicio=10,
            fim=70,
            transcricao="Uma mensagem completa.",
            titulo="Esperanca",
        )
        db.session.add(corte)
        db.session.commit()

        assert culto.processamentos == [processamento]
        assert processamento.cortes == [corte]
        assert corte.status == "sugerido"


def test_invalid_processing_status(app):
    with app.app_context():
        processamento = Processamento(culto_id=1)
        try:
            processamento.atualizar_status("status_inexistente")
        except ValueError:
            return
        raise AssertionError("Status invalido deveria gerar ValueError")


def test_processing_original_file_reference_is_immutable(app):
    with app.app_context():
        culto = Culto(titulo="Culto")
        db.session.add(culto)
        db.session.flush()
        original = Arquivo(
            culto_id=culto.id,
            tipo="video_original",
            caminho="uploads/original.mp4",
            tamanho=128,
        )
        newer = Arquivo(
            culto_id=culto.id,
            tipo="video_original",
            caminho="uploads/newer.mp4",
            tamanho=128,
        )
        db.session.add_all([original, newer])
        db.session.flush()
        processamento = Processamento(culto_id=culto.id, arquivo_id=original.id)
        db.session.add(processamento)
        db.session.commit()

        with pytest.raises(ValueError, match="imutavel"):
            processamento.arquivo_id = newer.id

        assert processamento.arquivo_id == original.id


def test_processing_rejects_nonexistent_original_file_reference(app):
    with app.app_context():
        culto = Culto(titulo="Culto")
        db.session.add(culto)
        db.session.flush()
        db.session.add(Processamento(culto_id=culto.id, arquivo_id=999))

        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()


def test_culto_with_bound_original_processing_cannot_be_deleted_through_orm(app):
    with app.app_context():
        culto = Culto(titulo="Culto com origem")
        db.session.add(culto)
        db.session.flush()
        original = Arquivo(
            culto_id=culto.id,
            tipo="video_original",
            caminho="uploads/original.mp4",
            tamanho=128,
        )
        db.session.add(original)
        db.session.flush()
        db.session.add(
            Processamento(culto_id=culto.id, arquivo_id=original.id, status="falhou")
        )
        db.session.commit()
        culto_id = culto.id

        db.session.delete(culto)
        with pytest.raises(ValueError, match="processamento associado"):
            db.session.flush()
        db.session.rollback()
        assert db.session.get(Culto, culto_id) is not None


def test_culto_without_bound_processing_can_be_deleted_through_orm(app):
    with app.app_context():
        culto = Culto(titulo="Culto sem processamento associado")
        culto.arquivos.append(
            Arquivo(
                tipo="video_original",
                caminho="uploads/unprocessed.mp4",
                tamanho=128,
            )
        )
        db.session.add(culto)
        db.session.commit()
        culto_id = culto.id
        arquivo_id = culto.arquivos[0].id

        db.session.delete(culto)
        db.session.commit()

        assert db.session.get(Culto, culto_id) is None
        assert db.session.get(Arquivo, arquivo_id) is None
