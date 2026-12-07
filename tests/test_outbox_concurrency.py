from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
import uuid

import pytest
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError

from app import create_app
from app.models import Culto, Processamento, TaskAttempt, TaskOutbox, utcnow
from app.services.outbox import recover_stale_tasks
from config import TestConfig
from extensions import db
from worker.tasks.task_state import begin_task


def _create_processing_task(app, *, status="dispatched"):
    with app.app_context():
        culto = Culto(titulo="Concurrency test")
        db.session.add(culto)
        db.session.flush()
        task_id = str(uuid.uuid4())
        processing = Processamento(
            culto_id=culto.id,
            celery_task_id=task_id,
        )
        db.session.add(processing)
        db.session.flush()
        task = TaskOutbox(
            task_name="worker.tasks.processing.process_video",
            processing_id=processing.id,
            task_id=task_id,
            dedupe_key=f"process:{processing.id}",
            status=status,
        )
        db.session.add(task)
        db.session.commit()
        return processing.id, task.id, task_id


def test_distinct_active_outbox_rows_cannot_target_one_processing(app):
    processing_id, _, _ = _create_processing_task(app)

    with app.app_context():
        duplicate = TaskOutbox(
            task_name="worker.tasks.processing.process_video",
            processing_id=processing_id,
            task_id=str(uuid.uuid4()),
            dedupe_key="another-key-for-same-processing",
        )
        db.session.add(duplicate)
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()


def test_concurrent_claims_of_same_processing_are_exclusive(tmp_path):
    db_path = tmp_path / "outbox-concurrency.sqlite"
    config = type(
        "ConcurrentConfig",
        (TestConfig,),
        {
            "SQLALCHEMY_DATABASE_URI": URL.create(
                "sqlite", database=db_path.as_posix()
            ).render_as_string(hide_password=False)
        },
    )
    app = create_app(config)
    with app.app_context():
        db.create_all()
    processing_id, _, task_id = _create_processing_task(app)
    barrier = Barrier(2)

    def claim():
        with app.app_context():
            barrier.wait(timeout=10)
            try:
                return begin_task(task_id, processing_id, "processing")
            finally:
                db.session.remove()

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: claim(), range(2)))

        assert sum(result is not None for result in results) == 1
        with app.app_context():
            processing = db.session.get(Processamento, processing_id)
            task = TaskOutbox.query.filter_by(task_id=task_id).one()
            attempts = TaskAttempt.query.filter_by(outbox_id=task.id).all()
            assert processing.tentativas == 1
            assert task.attempts == 1
            assert len(attempts) == 1
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def test_inconsistent_task_ids_and_targets_are_rejected(app):
    processing_id, task_id, celery_task_id = _create_processing_task(app)
    with app.app_context():
        other_culto = Culto(titulo="Other")
        db.session.add(other_culto)
        db.session.flush()
        other_processing = Processamento(culto_id=other_culto.id)
        db.session.add(other_processing)
        db.session.commit()
        other_processing_id = other_processing.id

        assert begin_task("unknown-task-id", processing_id, "processing") is None
        assert begin_task(celery_task_id, other_processing_id, "processing") is None
        assert begin_task(celery_task_id, processing_id, "generation") is None

        task = db.session.get(TaskOutbox, task_id)
        processing = db.session.get(Processamento, processing_id)
        assert task.status == "dispatched"
        assert task.attempts == 0
        assert processing.status == "aguardando"
        assert processing.tentativas == 0


def test_recovered_task_runs_once_and_keeps_attempt_history(app):
    processing_id, task_id, celery_task_id = _create_processing_task(app)
    with app.app_context():
        processing = db.session.get(Processamento, processing_id)
        processing.status = "processando"
        processing.tentativas = 1
        task = db.session.get(TaskOutbox, task_id)
        task.status = "running"
        task.attempts = 1
        task.locked_at = utcnow() - timedelta(hours=8)
        previous_attempt = TaskAttempt(
            outbox_id=task.id,
            attempt_number=1,
            started_at=task.locked_at,
        )
        db.session.add(previous_attempt)
        db.session.commit()

        assert recover_stale_tasks() == 1
        assert task.status == "retry_wait"
        assert previous_attempt.outcome == "abandoned"
        next_attempt = begin_task(celery_task_id, processing_id, "processing")
        assert next_attempt is not None
        assert begin_task(celery_task_id, processing_id, "processing") is None

        db.session.refresh(task)
        db.session.refresh(processing)
        attempts = TaskAttempt.query.filter_by(outbox_id=task.id).order_by(
            TaskAttempt.attempt_number
        ).all()
        assert task.attempts == processing.tentativas == 2
        assert [attempt.outcome for attempt in attempts] == ["abandoned", "running"]
