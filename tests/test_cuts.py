from app.models import Corte, Culto, Processamento, TaskOutbox
from extensions import db
from tests.conftest import csrf_token


def test_reject_and_edit_cut(client, app, monkeypatch):
    from worker.celery_app import celery_app

    monkeypatch.setattr(celery_app, "send_task", lambda *args, **kwargs: None)
    with app.app_context():
        culto = Culto(titulo="Culto")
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
            transcricao="Mensagem completa",
            titulo="Titulo antigo",
        )
        db.session.add(corte)
        db.session.commit()
        corte_id = corte.id
        processamento_id = processamento.id

    response = client.post(
        f"/cortes/{corte_id}/aprovar",
        data={
            "csrf_token": csrf_token(client, f"/processamentos/{processamento_id}/cortes"),
            "titulo": "Titulo ajustado",
            "inicio": "12",
            "fim": "72",
        },
        follow_redirects=False,
    )
    assert response.status_code == 302
    with app.app_context():
        corte = db.session.get(Corte, corte_id)
        assert corte.status == "aprovado"
        assert corte.titulo == "Titulo ajustado"
        assert corte.inicio == 12
        assert corte.fim == 72


def test_cut_state_transitions_are_one_way(client, app, monkeypatch):
    from worker.celery_app import celery_app

    monkeypatch.setattr(celery_app, "send_task", lambda *args, **kwargs: None)
    with app.app_context():
        culto = Culto(titulo="Culto")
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
            transcricao="Mensagem",
            titulo="Corte",
        )
        db.session.add(corte)
        db.session.commit()
        corte_id = corte.id
        processamento_id = processamento.id

    response = client.post(
        f"/cortes/{corte_id}/rejeitar",
        data={"csrf_token": csrf_token(client, f"/processamentos/{processamento_id}/cortes")},
    )
    assert response.status_code == 302
    response = client.post(
        f"/cortes/{corte_id}/aprovar",
        data={
            "csrf_token": csrf_token(client, f"/processamentos/{processamento_id}/cortes"),
            "titulo": "Nao deve aprovar",
            "inicio": "10",
            "fim": "70",
        },
    )
    assert response.status_code == 302
    response = client.post(
        f"/cortes/{corte_id}/rejeitar",
        data={"csrf_token": csrf_token(client, f"/processamentos/{processamento_id}/cortes")},
    )
    assert response.status_code == 302
    with app.app_context():
        assert db.session.get(Corte, corte_id).status == "rejeitado"
        assert db.session.get(Processamento, processamento_id).status == "aguardando"


def test_approved_cut_cannot_be_approved_again_or_rejected(client, app, monkeypatch):
    from worker.celery_app import celery_app

    monkeypatch.setattr(celery_app, "send_task", lambda *args, **kwargs: None)
    with app.app_context():
        culto = Culto(titulo="Culto")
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
            transcricao="Mensagem",
            titulo="Corte",
        )
        db.session.add(corte)
        db.session.commit()
        corte_id = corte.id
        processamento_id = processamento.id

    review_path = f"/processamentos/{processamento_id}/cortes"
    response = client.post(
        f"/cortes/{corte_id}/aprovar",
        data={
            "csrf_token": csrf_token(client, review_path),
            "titulo": "Corte aprovado",
            "inicio": "10",
            "fim": "70",
        },
    )
    assert response.status_code == 302

    for action, data in (
        (
            "aprovar",
            {
                "titulo": "Segunda aprovacao",
                "inicio": "10",
                "fim": "70",
            },
        ),
        ("rejeitar", {}),
    ):
        data["csrf_token"] = csrf_token(client, review_path)
        response = client.post(f"/cortes/{corte_id}/{action}", data=data)
        assert response.status_code == 302

    with app.app_context():
        corte = db.session.get(Corte, corte_id)
        assert corte.status == "aprovado"
        assert corte.generation_status == "pending"
        assert TaskOutbox.query.filter_by(cut_id=corte_id).count() == 1
