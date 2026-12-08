import os
import queue
import runpy
import threading
import time
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError


MIGRATION_DIR = Path(__file__).resolve().parents[1] / "migrations" / "versions"
MIGRATIONS = (
    "079f19d15bed_initial_churchclips_models.py",
    "b1861b7ba58e_add_durable_outbox_and_harden_states.py",
    "f14c7a6b93e1_add_integrity_and_active_task_claims.py",
    "d73a1e9c5b42_bind_processings_to_original_files.py",
    "e1c4b8a73d20_enforce_processing_original_integrity.py",
    "c9f2a8d91e70_harden_original_integrity.py",
    "f3b8620d9a41_prevent_deleting_bound_processings.py",
)


def _apply_migrations(connection, filenames=MIGRATIONS):
    migrations = []
    for filename in filenames:
        migration = runpy.run_path(str(MIGRATION_DIR / filename))
        with Operations.context(MigrationContext.configure(connection)):
            migration["upgrade"]()
        migrations.append(migration)
    return migrations


def _connect_to_schema(engine, schema):
    connection = engine.connect()
    connection.exec_driver_sql(f'SET search_path TO "{schema}"')
    connection.exec_driver_sql(
        "SET SESSION CHARACTERISTICS AS TRANSACTION ISOLATION LEVEL READ COMMITTED"
    )
    connection.commit()
    return connection


@pytest.fixture
def postgres_integrity_database():
    url = os.environ.get("LIVE_CLIPS_TEST_POSTGRESQL_URL")
    if not url:
        pytest.skip("Set LIVE_CLIPS_TEST_POSTGRESQL_URL to run PostgreSQL integration tests.")

    engine = create_engine(url, pool_size=5, max_overflow=2)
    schema = f"live_clips_integrity_{uuid4().hex}"
    schema_created = False
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
            connection.commit()
        schema_created = True

        with _connect_to_schema(engine, schema) as connection:
            with connection.begin():
                migrations = _apply_migrations(connection, MIGRATIONS[:3])
                connection.exec_driver_sql(
                    "INSERT INTO cultos (id, titulo, criado_em) VALUES "
                    "(1, 'source', '2026-12-07 00:00:00'), "
                    "(2, 'other', '2026-12-07 00:00:00')"
                )
                connection.exec_driver_sql(
                    "INSERT INTO arquivos "
                    "(id, culto_id, tipo, caminho, tamanho, criado_em) VALUES "
                    "(1, 1, 'video_original', 'one.mp4', 128, '2026-12-07 00:00:00'), "
                    "(2, 1, 'video_original', 'two.mp4', 128, '2026-12-07 00:00:00'), "
                    "(3, 2, 'audio', 'audio.wav', 128, '2026-12-07 00:00:00'), "
                    "(4, 1, 'video_original', 'four.mp4', 128, '2026-12-07 00:00:00')"
                )
                connection.exec_driver_sql(
                    "INSERT INTO processamentos "
                    "(id, culto_id, status, etapa_atual, tentativas, criado_em, "
                    "atualizado_em) VALUES "
                    "(99, 2, 'falhou', 'falhou', 0, "
                    "'2026-12-07 00:00:00', '2026-12-07 00:00:00')"
                )
                migrations.extend(_apply_migrations(connection, MIGRATIONS[3:]))
        yield engine, schema, migrations
    finally:
        try:
            if schema_created:
                with engine.connect() as connection:
                    connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
                    connection.commit()
        finally:
            engine.dispose()


def test_postgresql_guards_repeatable_read_and_serializes_concurrent_file_update(
    postgres_integrity_database,
):
    engine, schema, migrations = postgres_integrity_database

    with _connect_to_schema(engine, schema) as connection:
        with connection.begin():
            connection.exec_driver_sql(
                "INSERT INTO processamentos "
                "(id, culto_id, arquivo_id, status, etapa_atual, tentativas, "
                "criado_em, atualizado_em) VALUES "
                "(1, 1, 1, 'falhou', 'falhou', 0, "
                "'2026-12-07 00:00:00', '2026-12-07 00:00:00')"
            )
            connection.exec_driver_sql(
                "INSERT INTO cortes "
                "(id, culto_id, processamento_id, inicio, fim, transcricao, titulo, "
                "status, criado_em) VALUES "
                "(1, 1, 1, 0, 20, 'texto', 'titulo', 'sugerido', "
                "'2026-12-07 00:00:00')"
            )
            connection.exec_driver_sql(
                "INSERT INTO task_outbox "
                "(task_name, processing_id, task_id, dedupe_key, status, attempts, "
                "dispatch_attempts, available_at, criado_em, atualizado_em) VALUES "
                "('worker.tasks.processing.process_video', 1, 'delete-test-task', "
                "'delete-test-processing', 'pending', 0, 0, "
                "'2026-12-07 00:00:00', '2026-12-07 00:00:00', "
                "'2026-12-07 00:00:00')"
            )
        with pytest.raises(DBAPIError, match="Processamento associado a arquivo original"):
            with connection.begin():
                connection.exec_driver_sql(
                    "DELETE FROM processamentos WHERE id = 1"
                )
        with connection.begin():
            cascade_savepoint = connection.begin_nested()
            connection.exec_driver_sql(
                "DROP TRIGGER trg_cultos_prevent_delete_with_processing ON cultos"
            )
            connection.exec_driver_sql(
                "DROP TRIGGER trg_arquivos_preserve_processing_source_delete "
                "ON arquivos"
            )
            with pytest.raises(
                DBAPIError, match="Processamento associado a arquivo original"
            ):
                connection.exec_driver_sql("DELETE FROM cultos WHERE id = 1")
            cascade_savepoint.rollback()
            assert connection.exec_driver_sql(
                "SELECT COUNT(*) FROM processamentos WHERE id = 1"
            ).scalar_one() == 1
            assert connection.exec_driver_sql(
                "SELECT COUNT(*) FROM cortes WHERE processamento_id = 1"
            ).scalar_one() == 1
            assert connection.exec_driver_sql(
                "SELECT COUNT(*) FROM task_outbox WHERE processing_id = 1"
            ).scalar_one() == 1
        with connection.begin():
            assert connection.exec_driver_sql(
                "SELECT COUNT(*) FROM cortes WHERE processamento_id = 1"
            ).scalar_one() == 1
            assert connection.exec_driver_sql(
                "SELECT COUNT(*) FROM task_outbox WHERE processing_id = 1"
            ).scalar_one() == 1
            connection.exec_driver_sql(
                "DELETE FROM processamentos WHERE id = 99 AND arquivo_id IS NULL"
            )
            assert connection.exec_driver_sql(
                "SELECT COUNT(*) FROM processamentos WHERE id = 99"
            ).scalar_one() == 0
        transaction = connection.begin()
        connection.exec_driver_sql(
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"
        )
        with pytest.raises(DBAPIError, match="READ COMMITTED"):
            connection.exec_driver_sql(
                "UPDATE processamentos SET arquivo_id = 2 WHERE id = 1"
            )
        transaction.rollback()

    stale = _connect_to_schema(engine, schema)
    try:
        stale.begin()
        stale.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        stale.exec_driver_sql("SELECT COUNT(*) FROM processamentos").scalar_one()

        with _connect_to_schema(engine, schema) as connection:
            with connection.begin():
                connection.exec_driver_sql(
                    "INSERT INTO processamentos "
                    "(id, culto_id, arquivo_id, status, etapa_atual, tentativas, "
                    "criado_em, atualizado_em) VALUES "
                    "(2, 1, 4, 'falhou', 'falhou', 0, "
                    "'2026-12-07 00:00:00', '2026-12-07 00:00:00')"
                )

        with pytest.raises(DBAPIError, match="READ COMMITTED"):
            stale.exec_driver_sql(
                "UPDATE arquivos SET caminho = 'stale-update.mp4' WHERE id = 4"
            )
    finally:
        if stale.in_transaction():
            stale.rollback()
        stale.close()

    association = _connect_to_schema(engine, schema)
    association_transaction = association.begin()
    association_pid = association.exec_driver_sql(
        "SELECT pg_backend_pid()"
    ).scalar_one()
    association.exec_driver_sql(
        "INSERT INTO processamentos "
        "(id, culto_id, arquivo_id, status, etapa_atual, tentativas, "
        "criado_em, atualizado_em) VALUES "
        "(3, 1, 2, 'falhou', 'falhou', 0, "
        "'2026-12-07 00:00:00', '2026-12-07 00:00:00')"
    )

    updater_ready = threading.Event()
    updater_pid = queue.Queue()
    updater_result = queue.Queue()

    def update_file():
        connection = _connect_to_schema(engine, schema)
        transaction = connection.begin()
        try:
            connection.exec_driver_sql("SET LOCAL lock_timeout = '10s'")
            updater_pid.put(
                connection.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
            )
            updater_ready.set()
            connection.exec_driver_sql(
                "UPDATE arquivos SET caminho = 'concurrent-update.mp4' WHERE id = 2"
            )
            transaction.commit()
            updater_result.put(("committed", ""))
        except DBAPIError as error:
            transaction.rollback()
            updater_result.put(("rejected", str(error)))
        finally:
            connection.close()

    updater = threading.Thread(target=update_file, daemon=True)
    updater.start()
    blocked = False
    try:
        assert updater_ready.wait(timeout=5)
        pid = updater_pid.get(timeout=5)
        with _connect_to_schema(engine, schema) as monitor:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                blockers = monitor.execute(
                    text("SELECT pg_blocking_pids(:pid)"), {"pid": pid}
                ).scalar_one()
                if association_pid in blockers:
                    blocked = True
                    break
                if not updater.is_alive():
                    break
                time.sleep(0.02)
    finally:
        association_transaction.commit()
        association.close()
        updater.join(timeout=10)

    assert blocked, "The file update did not wait for the in-flight association."
    assert not updater.is_alive()
    outcome, error_text = updater_result.get(timeout=1)
    assert outcome == "rejected"
    assert "imutavel" in error_text

    with _connect_to_schema(engine, schema) as connection:
        transaction = connection.begin()
        with pytest.raises(DBAPIError, match="Culto com processamento associado"):
            connection.exec_driver_sql("DELETE FROM cultos WHERE id = 1")
        transaction.rollback()

        with connection.begin():
            connection.exec_driver_sql("DELETE FROM cultos WHERE id = 2")
        assert connection.exec_driver_sql(
            "SELECT COUNT(*) FROM cultos WHERE id = 2"
        ).scalar_one() == 0

    with _connect_to_schema(engine, schema) as connection:
        transaction = connection.begin()
        with Operations.context(MigrationContext.configure(connection)):
            migrations[-1]["downgrade"]()
        transaction.commit()

    engine.dispose()
    with _connect_to_schema(engine, schema) as verification:
        with verification.begin():
            residual_trigger = verification.execute(
                text(
                    "SELECT COUNT(*) FROM pg_trigger t "
                    "JOIN pg_class c ON c.oid = t.tgrelid "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = :schema AND NOT t.tgisinternal "
                    "AND t.tgname = 'trg_processamentos_prevent_delete_bound_original'"
                ),
                {"schema": schema},
            ).scalar_one()
            residual_function = verification.execute(
                text(
                    "SELECT COUNT(*) FROM pg_proc p "
                    "JOIN pg_namespace n ON n.oid = p.pronamespace "
                    "WHERE n.nspname = :schema "
                    "AND p.proname = 'prevent_deleting_bound_processing'"
                ),
                {"schema": schema},
            ).scalar_one()
            assert residual_trigger == 0
            assert residual_function == 0
            assert verification.exec_driver_sql(
                "SELECT COUNT(*) FROM processamentos p "
                "LEFT JOIN arquivos a ON a.id = p.arquivo_id "
                "WHERE p.arquivo_id IS NOT NULL AND a.id IS NULL"
            ).scalar_one() == 0
            assert verification.exec_driver_sql(
                "SELECT COUNT(*) FROM cultos"
            ).scalar_one() == 1
            assert verification.execute(
                text(
                    "SELECT COUNT(*) FROM information_schema.tables "
                    "WHERE table_schema = :schema AND table_name IN "
                    "('cultos', 'arquivos', 'processamentos', 'cortes', 'task_outbox')"
                ),
                {"schema": schema},
            ).scalar_one() == 5
