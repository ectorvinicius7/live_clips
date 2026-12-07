import runpy
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError

from extensions import db


MIGRATION_DIR = Path(__file__).resolve().parents[1] / "migrations" / "versions"
MIGRATIONS = (
    "079f19d15bed_initial_churchclips_models.py",
    "b1861b7ba58e_add_durable_outbox_and_harden_states.py",
    "f14c7a6b93e1_add_integrity_and_active_task_claims.py",
)


def _apply_migrations(connection, count=len(MIGRATIONS)):
    modules = []
    for filename in MIGRATIONS[:count]:
        migration = runpy.run_path(str(MIGRATION_DIR / filename))
        with Operations.context(MigrationContext.configure(connection)):
            migration["upgrade"]()
        modules.append(migration)
    return modules


def _insert_parent_records(connection):
    connection.exec_driver_sql(
        "INSERT INTO cultos (titulo, criado_em) VALUES ('audit', '2026-12-06 00:00:00')"
    )
    connection.exec_driver_sql(
        "INSERT INTO processamentos "
        "(culto_id, status, etapa_atual, tentativas, criado_em, atualizado_em) "
        "VALUES (1, 'aguardando', 'aguardando', 0, '2026-12-06 00:00:00', "
        "'2026-12-06 00:00:00')"
    )
    connection.exec_driver_sql(
        "INSERT INTO cortes "
        "(culto_id, processamento_id, inicio, fim, transcricao, titulo, status, criado_em) "
        "VALUES (1, 1, 0, 20, 'texto', 'titulo', 'sugerido', '2026-12-06 00:00:00')"
    )


def test_incremental_migration_adds_checks_and_active_outbox_indexes():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        _apply_migrations(connection)
        _insert_parent_records(connection)

        for table, constraint in (
            ("arquivos", "ck_arquivos_tamanho"),
            ("arquivos", "ck_arquivos_tipo"),
            ("videos_gerados", "ck_videos_gerados_tamanho"),
        ):
            ddl = connection.exec_driver_sql(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
                (table,),
            ).scalar_one()
            assert constraint in ddl

        indexes = {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'task_outbox'"
            )
        }
        assert "uq_task_outbox_active_processing" in indexes
        assert "uq_task_outbox_active_cut" in indexes
        assert compare_metadata(MigrationContext.configure(connection), db.metadata) == []

        invalid_rows = (
            (
                "INSERT INTO arquivos (culto_id, tipo, caminho, tamanho, criado_em) "
                "VALUES (1, 'video_original', 'bad-size.mp4', 0, '2026-12-06 00:00:00')"
            ),
            (
                "INSERT INTO arquivos (culto_id, tipo, caminho, tamanho, criado_em) "
                "VALUES (1, 'unknown', 'bad-type.mp4', 1, '2026-12-06 00:00:00')"
            ),
            (
                "INSERT INTO videos_gerados (corte_id, caminho, tamanho, criado_em) "
                "VALUES (1, 'bad-output.mp4', 0, '2026-12-06 00:00:00')"
            ),
        )
        for statement in invalid_rows:
            with pytest.raises(IntegrityError):
                with connection.begin_nested():
                    connection.exec_driver_sql(statement)
    engine.dispose()


def test_migration_refuses_invalid_legacy_rows_without_discarding_them():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        _apply_migrations(connection, count=2)
        _insert_parent_records(connection)
        connection.exec_driver_sql(
            "INSERT INTO arquivos (culto_id, tipo, caminho, tamanho, criado_em) "
            "VALUES (1, 'video_original', 'legacy-invalid.mp4', 0, '2026-12-06 00:00:00')"
        )

        migration = runpy.run_path(str(MIGRATION_DIR / MIGRATIONS[2]))
        with pytest.raises(RuntimeError, match="ck_arquivos_tamanho"):
            with Operations.context(MigrationContext.configure(connection)):
                migration["upgrade"]()

        assert connection.exec_driver_sql(
            "SELECT COUNT(*) FROM arquivos WHERE caminho = 'legacy-invalid.mp4'"
        ).scalar_one() == 1
    engine.dispose()


def test_migration_refuses_duplicate_active_processing_tasks():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        _apply_migrations(connection, count=2)
        _insert_parent_records(connection)
        for task_id, dedupe_key in (
            ("legacy-task-1", "legacy-process-1"),
            ("legacy-task-2", "legacy-process-2"),
        ):
            connection.exec_driver_sql(
                "INSERT INTO task_outbox "
                "(task_name, processing_id, task_id, dedupe_key, status, attempts, "
                "dispatch_attempts, available_at, criado_em, atualizado_em) "
                "VALUES ('worker.tasks.processing.process_video', 1, ?, ?, 'pending', "
                "0, 0, '2026-12-06 00:00:00', '2026-12-06 00:00:00', "
                "'2026-12-06 00:00:00')",
                (task_id, dedupe_key),
            )

        migration = runpy.run_path(str(MIGRATION_DIR / MIGRATIONS[2]))
        with pytest.raises(RuntimeError, match="tarefas ativas duplicadas"):
            with Operations.context(MigrationContext.configure(connection)):
                migration["upgrade"]()

        assert connection.exec_driver_sql(
            "SELECT COUNT(*) FROM task_outbox WHERE processing_id = 1"
        ).scalar_one() == 2
    engine.dispose()


def test_migration_reconciles_execution_counts_from_attempt_history():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        _apply_migrations(connection, count=2)
        _insert_parent_records(connection)
        connection.exec_driver_sql(
            "INSERT INTO task_outbox "
            "(task_name, processing_id, task_id, dedupe_key, status, attempts, "
            "dispatch_attempts, available_at, criado_em, atualizado_em) "
            "VALUES ('worker.tasks.processing.process_video', 1, 'old-task', "
            "'old-process', 'failed', 5, 6, '2026-12-06 00:00:00', "
            "'2026-12-06 00:00:00', '2026-12-06 00:00:00')"
        )
        connection.exec_driver_sql(
            "INSERT INTO task_attempts "
            "(outbox_id, attempt_number, started_at, outcome) "
            "VALUES (1, 1, '2026-12-06 00:00:00', 'retry'), "
            "(1, 2, '2026-12-06 00:01:00', 'failed')"
        )

        migration = runpy.run_path(str(MIGRATION_DIR / MIGRATIONS[2]))
        with Operations.context(MigrationContext.configure(connection)):
            migration["upgrade"]()

        assert connection.exec_driver_sql(
            "SELECT attempts FROM task_outbox WHERE id = 1"
        ).scalar_one() == 2
        assert connection.exec_driver_sql(
            "SELECT tentativas FROM processamentos WHERE id = 1"
        ).scalar_one() == 2
    engine.dispose()
