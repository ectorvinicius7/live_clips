from io import BytesIO

from app.models import Arquivo, Culto
from extensions import db
from tests.conftest import csrf_token


def test_dashboard_empty(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"Dashboard" in response.data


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
