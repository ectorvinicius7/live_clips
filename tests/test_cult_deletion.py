from pathlib import Path

from app.models import (
    Arquivo,
    Corte,
    Culto,
    Processamento,
    TaskAttempt,
    TaskOutbox,
    VideoGerado,
)
from extensions import db
from tests.conftest import csrf_token


def test_delete_culto_removes_database_records_and_local_files(client, app, tmp_path):
    app.config["LOCAL_STORAGE_PATH"] = str(tmp_path)
    with app.app_context():
        culto = Culto(titulo="Culto removivel")
        db.session.add(culto)
        db.session.flush()
        original = Arquivo(
            culto_id=culto.id,
            tipo="video_original",
            caminho=f"uploads/culto-{culto.id}/original.mp4",
            tamanho=128,
        )
        db.session.add(original)
        db.session.flush()
        processamento = Processamento(
            culto_id=culto.id,
            arquivo_id=original.id,
            status="concluido",
        )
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
        db.session.flush()
        video = VideoGerado(
            corte_id=corte.id,
            caminho=(
                f"generated/culto-{culto.id}/processamento-{processamento.id}/"
                f"corte-{corte.id}.mp4"
            ),
            tamanho=128,
        )
        task = TaskOutbox(
            task_name="worker.tasks.processing.process_video",
            processing_id=processamento.id,
            dedupe_key=f"process:{processamento.id}",
            status="completed",
        )
        db.session.add_all([video, task])
        db.session.flush()
        db.session.add(
            TaskAttempt(
                outbox_id=task.id,
                attempt_number=1,
                outcome="succeeded",
            )
        )
        db.session.commit()
        culto_id = culto.id
        original_id = original.id
        processamento_id = processamento.id
        corte_id = corte.id

    prefixes = (
        f"uploads/culto-{culto_id}",
        f"audio/culto-{culto_id}",
        f"generated/culto-{culto_id}",
    )
    for prefix in prefixes:
        path = tmp_path / Path(prefix)
        path.mkdir(parents=True)
        (path / "artifact.dat").write_bytes(b"test")

    detail_path = f"/cultos/{culto_id}"
    assert b"Remover culto" in client.get(detail_path).data
    response = client.post(
        f"{detail_path}/excluir",
        data={"csrf_token": csrf_token(client, detail_path)},
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/")
    with app.app_context():
        assert db.session.get(Culto, culto_id) is None
        assert db.session.get(Arquivo, original_id) is None
        assert db.session.get(Processamento, processamento_id) is None
        assert db.session.get(Corte, corte_id) is None
        assert VideoGerado.query.count() == 0
        assert TaskOutbox.query.count() == 0
        assert TaskAttempt.query.count() == 0
    assert all(not (tmp_path / Path(prefix)).exists() for prefix in prefixes)


def test_delete_culto_is_blocked_while_tasks_are_active(client, app):
    with app.app_context():
        culto = Culto(titulo="Culto em processamento")
        db.session.add(culto)
        db.session.flush()
        processamento = Processamento(culto_id=culto.id)
        db.session.add(processamento)
        db.session.flush()
        db.session.add(
            TaskOutbox(
                task_name="worker.tasks.processing.process_video",
                processing_id=processamento.id,
                dedupe_key=f"process:{processamento.id}",
                status="pending",
            )
        )
        db.session.commit()
        culto_id = culto.id
        processamento_id = processamento.id

    detail_path = f"/cultos/{culto_id}"
    response = client.post(
        f"{detail_path}/excluir",
        data={"csrf_token": csrf_token(client, detail_path)},
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert "enquanto houver tarefas em andamento" in response.get_data(as_text=True)
    with app.app_context():
        assert db.session.get(Culto, culto_id) is not None
        assert db.session.get(Processamento, processamento_id) is not None
