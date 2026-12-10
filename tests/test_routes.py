from io import BytesIO
from pathlib import Path

from app.models import Arquivo, Corte, Culto, Processamento, VideoGerado
from extensions import db
from tests.conftest import csrf_token


def test_dashboard_empty(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"Dashboard" in response.data


def test_dashboard_links_approved_generated_cut(client, app):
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
            fim=30,
            transcricao="Mensagem",
            titulo="Corte aprovado",
            status="aprovado",
            generation_status="completed",
        )
        db.session.add(corte)
        db.session.flush()
        video = VideoGerado(
            corte_id=corte.id,
            caminho="generated/corte.mp4",
            tamanho=128,
        )
        db.session.add(video)
        db.session.commit()
        video_id = video.id

    response = client.get("/")

    assert response.status_code == 200
    assert b"Corte aprovado" in response.data
    assert f"/videos/{video_id}/stream".encode() in response.data
    assert f"/videos/{video_id}".encode() in response.data


def test_generated_video_can_be_streamed_and_downloaded(client, app, tmp_path):
    video_path = Path(tmp_path) / "generated" / "corte.mp4"
    video_path.parent.mkdir()
    video_path.write_bytes(b"generated cut bytes")
    app.config["LOCAL_STORAGE_PATH"] = str(tmp_path)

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
            fim=30,
            transcricao="Mensagem",
            titulo="Corte",
            status="aprovado",
            generation_status="completed",
        )
        db.session.add(corte)
        db.session.flush()
        video = VideoGerado(
            corte_id=corte.id,
            caminho="generated/corte.mp4",
            tamanho=video_path.stat().st_size,
        )
        db.session.add(video)
        db.session.commit()
        video_id = video.id

    streamed = client.get(f"/videos/{video_id}/stream")
    downloaded = client.get(f"/videos/{video_id}")

    assert streamed.status_code == 200
    assert streamed.data == b"generated cut bytes"
    assert streamed.headers["Content-Disposition"].startswith("inline;")
    assert downloaded.status_code == 200
    assert downloaded.data == b"generated cut bytes"
    assert downloaded.headers["Content-Disposition"].startswith("attachment;")


def test_create_culto(client, app):
    response = client.post(
        "/cultos/novo",
        data={
            "csrf_token": csrf_token(client, "/cultos/novo"),
            "youtube_url": "",
            "titulo": "Culto de domingo",
            "pregador": "Pr. Joao",
            "data_culto": "2026-12-06",
        },
        follow_redirects=False,
    )
    assert response.status_code == 302, response.data
    with app.app_context():
        assert Culto.query.filter_by(titulo="Culto de domingo").first()


def test_upload_requires_real_mp4_signature(client, app):
    with app.app_context():
        culto = Culto(titulo="Culto")
        db.session.add(culto)
        db.session.commit()
        culto_id = culto.id

    response = client.post(
        f"/cultos/{culto_id}/upload",
        data={
            "csrf_token": csrf_token(client, f"/cultos/{culto_id}"),
            "video": (BytesIO(b"not an mp4"), "fake.mp4"),
        },
        content_type="multipart/form-data",
        follow_redirects=False,
    )
    assert response.status_code == 302
    with app.app_context():
        assert Arquivo.query.filter_by(culto_id=culto_id).count() == 0


def test_start_processing_requires_original_file(client, app):
    with app.app_context():
        culto = Culto(titulo="Culto")
        db.session.add(culto)
        db.session.commit()
        culto_id = culto.id

    response = client.post(
        f"/cultos/{culto_id}/processar",
        data={"csrf_token": csrf_token(client, f"/cultos/{culto_id}")},
        follow_redirects=False,
    )
    assert response.status_code == 302
