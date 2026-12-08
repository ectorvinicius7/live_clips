from datetime import timedelta
import re

import pytest
from celery.exceptions import OperationalError
from sqlalchemy.exc import IntegrityError

from app import create_app
from app.models import Arquivo, Culto, Processamento, TaskAttempt, TaskOutbox, utcnow
from app.services.outbox import dispatch_pending_tasks, recover_stale_tasks
from config import TestConfig, validate_runtime_config
from extensions import db
from worker.tasks.task_state import begin_task


class _StorageAvailability:
    def __init__(self, available):
        self.available = available

    def exists(self, _path):
        return self.available


def _login_token(client):
    response = client.get("/login")
    match = re.search(rb'name="csrf_token" value="([^"]+)"', response.data)
    assert match
    return match.group(1).decode()


def test_missing_admin_configuration_fails_closed():
    class InvalidConfig(TestConfig):
        SECRET_KEY = None

    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        create_app(InvalidConfig)

    class MissingPasswordHash(TestConfig):
        ADMIN_PASSWORD_HASH = None

    with pytest.raises(RuntimeError, match="ADMIN_PASSWORD_HASH"):
        create_app(MissingPasswordHash)


@pytest.mark.parametrize(
    "secret_key",
    [
        "SUBSTITUA_POR_UMA_CHAVE_ALEATORIA",
        "replace-with-at-least-32-random-characters",
        "test-only-secret-key-not-for-production-123456",
        "a" * 64,
        "12345678901234567890123456789012",
    ],
)
def test_predictable_secret_keys_are_rejected(secret_key):
    config = {
        "APP_ENV": "production",
        "TESTING": False,
        "SECRET_KEY": secret_key,
        "ADMIN_USERNAME": "admin",
        "ADMIN_PASSWORD_HASH": TestConfig.ADMIN_PASSWORD_HASH,
        "SESSION_COOKIE_SECURE": True,
        "RATELIMIT_STORAGE_URI": "redis://localhost:6379/1",
    }

    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        validate_runtime_config(config)


def test_secure_random_secret_key_is_accepted():
    import secrets

    config = {
        "APP_ENV": "production",
        "TESTING": False,
        "SECRET_KEY": secrets.token_hex(32),
        "ADMIN_USERNAME": "admin",
        "ADMIN_PASSWORD_HASH": TestConfig.ADMIN_PASSWORD_HASH,
        "SESSION_COOKIE_SECURE": True,
        "RATELIMIT_STORAGE_URI": "redis://localhost:6379/1",
    }

    validate_runtime_config(config)


def test_administrative_routes_require_authentication(app):
    anonymous = app.test_client()
    assert anonymous.get("/").status_code == 302
    assert anonymous.get("/cultos/1").status_code == 302
    assert anonymous.get("/arquivos/1").status_code == 302
    assert anonymous.get("/videos").status_code == 302


def test_csrf_is_required_for_mutations(client):
    response = client.post("/logout")
    assert response.status_code == 400
    assert client.get("/").status_code == 200


def test_login_uses_password_hash_and_rejects_bad_credentials(app):
    anonymous = app.test_client()
    token = _login_token(anonymous)
    response = anonymous.post(
        "/login",
        data={
            "csrf_token": token,
            "username": "test-admin",
            "password": "wrong-password",
        },
    )
    assert response.status_code == 200
    assert b"invalidos" in response.data

    with app.app_context():
        assert app.config["ADMIN_PASSWORD_HASH"] != "test-password"


def test_login_rate_limit_blocks_excessive_attempts(app):
    anonymous = app.test_client()
    anonymous.environ_base["REMOTE_ADDR"] = "192.0.2.77"
    token = _login_token(anonymous)
    for _ in range(5):
        response = anonymous.post(
            "/login",
            data={
                "csrf_token": token,
                "username": "test-admin",
                "password": "wrong-password",
            },
        )
        assert response.status_code == 200
    response = anonymous.post(
        "/login",
        data={
            "csrf_token": token,
            "username": "test-admin",
            "password": "wrong-password",
        },
    )
    assert response.status_code == 429


def test_processing_request_survives_broker_failure(app, monkeypatch):
    from app.services import processing_service
    from worker.celery_app import celery_app

    monkeypatch.setattr(
        processing_service,
        "get_storage",
        lambda: _StorageAvailability(available=True),
    )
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
        db.session.add(original)
        db.session.commit()
        culto_id = culto.id
        original_id = original.id

    def broker_offline(*_args, **_kwargs):
        raise OperationalError("redis unavailable")

    monkeypatch.setattr(celery_app, "send_task", broker_offline)
    with app.app_context():
        culto = db.session.get(Culto, culto_id)
        processing = processing_service.create_processing_request(culto)
        task = TaskOutbox.query.filter_by(processing_id=processing.id).one()
        assert processing.arquivo_id == original_id
        assert processing.status == "aguardando"
        assert task.status == "pending"
        assert task.last_error == "Broker indisponivel: OperationalError"
        assert processing.tentativas == task.attempts == 0
        assert task.dispatch_attempts == 1

        task.available_at = utcnow()
        db.session.commit()
        monkeypatch.setattr(
            celery_app,
            "send_task",
            lambda *_args, **_kwargs: None,
        )
        assert dispatch_pending_tasks() == 1
        db.session.refresh(task)
        db.session.refresh(processing)
        assert task.status == "dispatched"
        assert task.dispatch_attempts == 2
        assert task.attempts == processing.tentativas == 0
        assert TaskAttempt.query.filter_by(outbox_id=task.id).count() == 0


def test_processing_request_requires_the_original_file_to_exist(app, monkeypatch):
    from app.services import processing_service

    monkeypatch.setattr(
        processing_service,
        "get_storage",
        lambda: _StorageAvailability(available=False),
    )
    with app.app_context():
        culto = Culto(titulo="Culto sem arquivo fisico")
        db.session.add(culto)
        db.session.flush()
        db.session.add(
            Arquivo(
                culto_id=culto.id,
                tipo="video_original",
                caminho="uploads/missing.mp4",
                tamanho=128,
            )
        )
        db.session.commit()

        with pytest.raises(ValueError, match="nao esta disponivel"):
            processing_service.create_processing_request(culto)

        assert Processamento.query.filter_by(culto_id=culto.id).count() == 0
        assert TaskOutbox.query.count() == 0


def test_pending_outbox_is_dispatched_when_broker_returns(app, monkeypatch):
    from worker.celery_app import celery_app

    sent = []
    monkeypatch.setattr(
        celery_app,
        "send_task",
        lambda name, args, task_id: sent.append((name, args, task_id)),
    )
    with app.app_context():
        culto = Culto(titulo="Culto")
        db.session.add(culto)
        db.session.flush()
        processing = Processamento(culto_id=culto.id)
        db.session.add(processing)
        db.session.flush()
        task = TaskOutbox(
            task_name="worker.tasks.processing.process_video",
            processing_id=processing.id,
            task_id="00000000-0000-0000-0000-000000000001",
            dedupe_key="test-dispatch-process",
        )
        processing.celery_task_id = task.task_id
        db.session.add(task)
        db.session.commit()
        assert dispatch_pending_tasks() == 1
        db.session.refresh(task)
        assert task.status == "dispatched"
        assert sent[0][1] == [processing.id]


def test_stale_running_task_is_recovered_and_recorded(app):
    with app.app_context():
        culto = Culto(titulo="Culto")
        db.session.add(culto)
        db.session.flush()
        processing = Processamento(
            culto_id=culto.id,
            status="processando",
            celery_task_id="00000000-0000-0000-0000-000000000002",
            tentativas=1,
        )
        db.session.add(processing)
        db.session.flush()
        outbox = TaskOutbox(
            task_name="worker.tasks.processing.process_video",
            processing_id=processing.id,
            task_id="00000000-0000-0000-0000-000000000002",
            dedupe_key="test-recover-process",
            status="running",
            attempts=1,
            locked_at=utcnow() - timedelta(hours=8),
        )
        db.session.add(outbox)
        db.session.flush()
        attempt = TaskAttempt(
            outbox_id=outbox.id,
            attempt_number=1,
        )
        db.session.add(attempt)
        db.session.commit()

        assert recover_stale_tasks() == 1
        assert outbox.status == "retry_wait"
        assert processing.status == "retrying"
        assert attempt.outcome == "abandoned"


def test_worker_registers_all_tasks():
    from worker.celery_app import celery_app

    celery_app.loader.import_default_modules()
    assert "worker.tasks.processing" in celery_app.conf.include
    assert "worker.tasks.processing.process_video" in celery_app.tasks
    assert "worker.tasks.processing.generate_video" in celery_app.tasks
    assert "worker.tasks.processing.dispatch_pending_tasks" in celery_app.tasks


def test_sqlite_enforces_foreign_keys(app):
    with app.app_context():
        db.session.add(
            Arquivo(
                culto_id=999,
                tipo="video_original",
                caminho="uploads/orphan.mp4",
                tamanho=10,
            )
        )
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()


def test_task_claim_is_exclusive(app):
    with app.app_context():
        culto = Culto(titulo="Culto")
        db.session.add(culto)
        db.session.flush()
        processing = Processamento(culto_id=culto.id)
        db.session.add(processing)
        db.session.flush()
        task_id = "00000000-0000-0000-0000-000000000003"
        processing.celery_task_id = task_id
        task = TaskOutbox(
            task_name="worker.tasks.processing.process_video",
            processing_id=processing.id,
            task_id=task_id,
            dedupe_key="test-exclusive-process",
            status="dispatched",
        )
        db.session.add(task)
        db.session.commit()

        assert begin_task(task.task_id, processing.id, "processing") is not None
        assert begin_task(task.task_id, processing.id, "processing") is None
        db.session.refresh(task)
        assert task.attempts == 1
