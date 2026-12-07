from app.models import Corte, Culto, Processamento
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
