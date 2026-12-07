import uuid

import pytest

from app.models import (
    Arquivo,
    Corte,
    Culto,
    Processamento,
    TaskAttempt,
    TaskOutbox,
)
from app.services.errors import PermanentServiceError, TemporaryServiceError
from app.services.outbox import TASK_GENERATE_VIDEO, TASK_PROCESS_VIDEO
from config import TestConfig
from extensions import db
from worker.celery_app import celery_app
from worker.tasks import processing as worker_tasks


class _MemoryPath:
    def __init__(self, value):
        self.value = value

    @property
    def parent(self):
        return self

    def is_file(self):
        return True

    def mkdir(self, **_kwargs):
        return None

    def __str__(self):
        return self.value


class _MemoryStorage:
    def absolute_path(self, relative_path):
        return _MemoryPath(relative_path)


class _FakeAIProvider:
    def analyze_segments(self, _windows, _duration):
        return [
            {
                "inicio": 0.0,
                "fim": 20.0,
                "titulo": "Titulo",
                "transcricao": "Transcricao",
            }
        ]


def _create_processing_task(app):
    with app.app_context():
        culto = Culto(titulo="Retry test")
        db.session.add(culto)
        db.session.flush()
        task_id = str(uuid.uuid4())
        processamento = Processamento(
            culto_id=culto.id,
            celery_task_id=task_id,
        )
        db.session.add(processamento)
        db.session.flush()
        db.session.add(
            Arquivo(
                culto_id=culto.id,
                tipo="video_original",
                caminho="uploads/original.mp4",
                tamanho=128,
            )
        )
        outbox = TaskOutbox(
            task_name=TASK_PROCESS_VIDEO,
            processing_id=processamento.id,
            task_id=task_id,
            dedupe_key=f"process:{processamento.id}",
            status="dispatched",
            dispatch_attempts=1,
        )
        db.session.add(outbox)
        db.session.commit()
        return processamento.id, task_id, outbox.id


def _create_generation_task(app, cut_status, generation_status):
    with app.app_context():
        culto = Culto(titulo="Generation test")
        db.session.add(culto)
        db.session.flush()
        processamento = Processamento(
            culto_id=culto.id,
            status="gerando_videos",
        )
        db.session.add(processamento)
        db.session.flush()
        corte = Corte(
            culto_id=culto.id,
            processamento_id=processamento.id,
            inicio=0,
            fim=20,
            transcricao="Transcricao",
            titulo="Titulo",
            status=cut_status,
            generation_status=generation_status,
        )
        db.session.add(corte)
        db.session.flush()
        db.session.add(
            Arquivo(
                culto_id=culto.id,
                tipo="video_original",
                caminho="uploads/original.mp4",
                tamanho=128,
            )
        )
        task_id = str(uuid.uuid4())
        outbox = TaskOutbox(
            task_name=TASK_GENERATE_VIDEO,
            cut_id=corte.id,
            task_id=task_id,
            dedupe_key=f"generate-cut:{corte.id}",
            status="dispatched",
            dispatch_attempts=1,
        )
        db.session.add(outbox)
        db.session.commit()
        return corte.id, processamento.id, outbox.id, task_id


def _prepare_worker(monkeypatch, app):
    monkeypatch.setattr(worker_tasks, "create_app", lambda: app)
    monkeypatch.setattr(worker_tasks, "get_storage", lambda: _MemoryStorage())


def _apply_eager(task, args, task_id, monkeypatch):
    monkeypatch.setitem(celery_app.conf, "task_always_eager", True)
    monkeypatch.setitem(celery_app.conf, "task_eager_propagates", False)
    return task.apply(args=args, task_id=task_id, throw=False)


def test_real_celery_retry_reexecutes_pipeline_and_counts_execution_attempts(
    app, monkeypatch
):
    processamento_id, task_id, outbox_id = _create_processing_task(app)
    _prepare_worker(monkeypatch, app)
    monkeypatch.setattr(worker_tasks, "probe_duration", lambda _path: 60.0)
    monkeypatch.setattr(
        worker_tasks,
        "transcribe",
        lambda *_args: [{"inicio": 0.0, "fim": 30.0, "texto": "Mensagem"}],
    )
    monkeypatch.setattr(worker_tasks, "get_ai_provider", lambda: _FakeAIProvider())
    ffmpeg_calls = []

    def temporary_failure_twice(*_args, **_kwargs):
        ffmpeg_calls.append(1)
        if len(ffmpeg_calls) <= 2:
            raise TemporaryServiceError("temporary ffmpeg error")

    monkeypatch.setattr(worker_tasks, "run_ffmpeg", temporary_failure_twice)
    result = _apply_eager(
        worker_tasks.process_video,
        [processamento_id],
        task_id,
        monkeypatch,
    )

    assert result.state == "SUCCESS"
    assert len(ffmpeg_calls) == 3
    with app.app_context():
        processamento = db.session.get(Processamento, processamento_id)
        outbox = db.session.get(TaskOutbox, outbox_id)
        attempts = TaskAttempt.query.filter_by(outbox_id=outbox_id).order_by(
            TaskAttempt.attempt_number
        ).all()
        assert processamento.status == "aguardando_aprovacao"
        assert processamento.tentativas == outbox.attempts == 3
        assert outbox.dispatch_attempts == 1
        assert [attempt.outcome for attempt in attempts] == [
            "retry",
            "retry",
            "succeeded",
        ]


def test_retry_limit_exhaustion_persists_all_six_execution_attempts(app, monkeypatch):
    processamento_id, task_id, outbox_id = _create_processing_task(app)
    _prepare_worker(monkeypatch, app)
    monkeypatch.setattr(worker_tasks, "probe_duration", lambda _path: 60.0)
    ffmpeg_calls = []

    def always_fail_temporarily(*_args, **_kwargs):
        ffmpeg_calls.append(1)
        raise TemporaryServiceError("temporary ffmpeg error")

    monkeypatch.setattr(worker_tasks, "run_ffmpeg", always_fail_temporarily)
    result = _apply_eager(
        worker_tasks.process_video,
        [processamento_id],
        task_id,
        monkeypatch,
    )

    assert result.state == "SUCCESS"
    assert len(ffmpeg_calls) == 6
    with app.app_context():
        processamento = db.session.get(Processamento, processamento_id)
        outbox = db.session.get(TaskOutbox, outbox_id)
        attempts = TaskAttempt.query.filter_by(outbox_id=outbox_id).order_by(
            TaskAttempt.attempt_number
        ).all()
        assert processamento.status == "falhou"
        assert processamento.tentativas == outbox.attempts == 6
        assert [attempt.outcome for attempt in attempts] == [
            "retry",
            "retry",
            "retry",
            "retry",
            "retry",
            "failed",
        ]


def test_permanent_failure_is_not_retried(app, monkeypatch):
    processamento_id, task_id, outbox_id = _create_processing_task(app)
    _prepare_worker(monkeypatch, app)

    def invalid_video(_path):
        raise PermanentServiceError("invalid video")

    monkeypatch.setattr(worker_tasks, "probe_duration", invalid_video)
    result = worker_tasks.process_video.apply(
        args=[processamento_id],
        task_id=task_id,
        throw=False,
    )

    assert result.state == "SUCCESS"
    with app.app_context():
        processamento = db.session.get(Processamento, processamento_id)
        outbox = db.session.get(TaskOutbox, outbox_id)
        attempts = TaskAttempt.query.filter_by(outbox_id=outbox_id).all()
        assert processamento.status == "falhou"
        assert processamento.tentativas == outbox.attempts == 1
        assert len(attempts) == 1
        assert attempts[0].outcome == "failed"


def test_rejected_cut_cannot_start_video_generation(app, monkeypatch):
    corte_id, processamento_id, outbox_id, task_id = _create_generation_task(
        app,
        cut_status="rejeitado",
        generation_status="not_requested",
    )
    _prepare_worker(monkeypatch, app)
    result = worker_tasks.generate_video.apply(
        args=[corte_id],
        task_id=task_id,
        throw=False,
    )

    assert result.state == "SUCCESS"
    with app.app_context():
        corte = db.session.get(Corte, corte_id)
        processamento = db.session.get(Processamento, processamento_id)
        outbox = db.session.get(TaskOutbox, outbox_id)
        assert corte.status == "rejeitado"
        assert corte.generation_status == "not_requested"
        assert outbox.status == "failed"
        assert outbox.attempts == 0
        assert TaskAttempt.query.filter_by(outbox_id=outbox_id).count() == 0
        assert processamento.status == "gerando_videos"


def test_generation_failure_preserves_approved_cut(app, monkeypatch):
    corte_id, processamento_id, outbox_id, task_id = _create_generation_task(
        app,
        cut_status="aprovado",
        generation_status="pending",
    )
    _prepare_worker(monkeypatch, app)

    def invalid_video(_path):
        raise PermanentServiceError("invalid video")

    monkeypatch.setattr(worker_tasks, "probe_duration", invalid_video)
    result = worker_tasks.generate_video.apply(
        args=[corte_id],
        task_id=task_id,
        throw=False,
    )

    assert result.state == "SUCCESS"
    with app.app_context():
        corte = db.session.get(Corte, corte_id)
        processamento = db.session.get(Processamento, processamento_id)
        outbox = db.session.get(TaskOutbox, outbox_id)
        attempt = TaskAttempt.query.filter_by(outbox_id=outbox_id).one()
        assert corte.status == "aprovado"
        assert corte.generation_status == "failed"
        assert corte.generation_error == "invalid video"
        assert processamento.status == "aguardando_aprovacao"
        assert outbox.status == "failed"
        assert attempt.outcome == "failed"
