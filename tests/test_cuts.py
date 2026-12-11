from app.models import Arquivo, Corte, Culto, Processamento, TaskOutbox
from extensions import db
from tests.conftest import csrf_token


def test_cut_review_previews_the_processing_original(client, app):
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
        db.session.flush()
        db.session.add(
            Corte(
                culto_id=culto.id,
                processamento_id=processamento.id,
                inicio=10,
                fim=70,
                transcricao="Mensagem",
                titulo="Corte",
            )
        )
        db.session.commit()
        processing_id = processamento.id
        original_id = original.id
        newer_id = newer.id

    response = client.get(f"/processamentos/{processing_id}/cortes")

    assert response.status_code == 200
    assert f"/arquivos/{original_id}#t=".encode() in response.data
    assert f"/arquivos/{newer_id}#t=".encode() not in response.data
    assert b'name="inicio"' in response.data
    assert b'name="fim"' in response.data
    assert b"Inicio (min:seg)" in response.data
    assert b"Fim (min:seg)" in response.data
    assert b'value="0:10"' in response.data
    assert b'value="1:10"' in response.data


def test_approve_cut_uses_adjusted_timestamps(client, app, monkeypatch):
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
            "inicio": "7:45",
            "fim": "8:30",
        },
        follow_redirects=False,
    )
    assert response.status_code == 302
    with app.app_context():
        corte = db.session.get(Corte, corte_id)
        assert corte.status == "aprovado"
        assert corte.titulo == "Titulo ajustado"
        assert corte.inicio == 465
        assert corte.fim == 510


def test_approve_cut_rejects_invalid_minute_second_format(client, app):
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
            "inicio": "1:60",
            "fim": "2:00",
        },
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert "minutos:segundos" in response.get_data(as_text=True)
    with app.app_context():
        corte = db.session.get(Corte, corte_id)
        assert corte.status == "sugerido"
        assert corte.inicio == 10
        assert corte.fim == 70


def test_cut_state_transitions_are_one_way(client, app, monkeypatch):
    from worker.celery_app import celery_app

    monkeypatch.setattr(celery_app, "send_task", lambda *args, **kwargs: None)
    with app.app_context():
        culto = Culto(titulo="Culto")
        db.session.add(culto)
        db.session.flush()
        processamento = Processamento(culto_id=culto.id, status="aguardando_aprovacao")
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
            "inicio": "0:10",
            "fim": "1:10",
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
        assert db.session.get(Processamento, processamento_id).status == "concluido"


def test_rejecting_cut_keeps_processing_awaiting_when_other_suggestions_remain(
    client, app
):
    with app.app_context():
        culto = Culto(titulo="Culto")
        db.session.add(culto)
        db.session.flush()
        processamento = Processamento(culto_id=culto.id, status="aguardando_aprovacao")
        db.session.add(processamento)
        db.session.flush()
        cortes = [
            Corte(
                culto_id=culto.id,
                processamento_id=processamento.id,
                inicio=10 + index * 60,
                fim=70 + index * 60,
                transcricao=f"Mensagem {index}",
                titulo=f"Corte {index}",
            )
            for index in range(2)
        ]
        db.session.add_all(cortes)
        db.session.commit()
        corte_id = cortes[0].id
        processamento_id = processamento.id

    response = client.post(
        f"/cortes/{corte_id}/rejeitar",
        data={"csrf_token": csrf_token(client, f"/processamentos/{processamento_id}/cortes")},
    )

    assert response.status_code == 302
    with app.app_context():
        assert db.session.get(Processamento, processamento_id).status == "aguardando_aprovacao"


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
            "inicio": "0:10",
            "fim": "1:10",
        },
    )
    assert response.status_code == 302

    for action, data in (
        (
            "aprovar",
            {
                "titulo": "Segunda aprovacao",
                "inicio": "0:10",
                "fim": "1:10",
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
