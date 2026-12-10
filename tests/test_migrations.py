import runpy
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError

from app.models import Arquivo


MIGRATION_DIR = Path(__file__).resolve().parents[1] / "migrations" / "versions"
MIGRATIONS = (
    "079f19d15bed_initial_churchclips_models.py",
    "b1861b7ba58e_add_durable_outbox_and_harden_states.py",
    "f14c7a6b93e1_add_integrity_and_active_task_claims.py",
    "d73a1e9c5b42_bind_processings_to_original_files.py",
    "e1c4b8a73d20_enforce_processing_original_integrity.py",
    "c9f2a8d91e70_harden_original_integrity.py",
    "f3b8620d9a41_prevent_deleting_bound_processings.py",
    "8a5d7c2e9b41_allow_culto_deletion.py",
)


def _apply_migrations(connection, count=len(MIGRATIONS)):
    modules = []
    for filename in MIGRATIONS[:count]:
        migration = runpy.run_path(str(MIGRATION_DIR / filename))
        with Operations.context(MigrationContext.configure(connection)):
            migration["upgrade"]()
        modules.append(migration)
    return modules


def _insert_parent_records(connection, include_original=False):
    connection.exec_driver_sql(
        "INSERT INTO cultos (titulo, criado_em) VALUES ('audit', '2026-12-06 00:00:00')"
    )
    if include_original:
        connection.exec_driver_sql(
            "INSERT INTO arquivos (culto_id, tipo, caminho, tamanho, criado_em) "
            "VALUES (1, 'video_original', 'migration-original.mp4', 128, "
            "'2026-12-06 00:00:00')"
        )
        connection.exec_driver_sql(
            "INSERT INTO processamentos "
            "(culto_id, arquivo_id, status, etapa_atual, tentativas, criado_em, "
            "atualizado_em) VALUES "
            "(1, 1, 'aguardando', 'aguardando', 0, '2026-12-06 00:00:00', "
            "'2026-12-06 00:00:00')"
        )
    else:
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
        _insert_parent_records(connection, include_original=True)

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
        assert compare_metadata(MigrationContext.configure(connection), Arquivo.metadata) == []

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


def test_original_file_migration_only_backfills_unambiguous_processings():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        _apply_migrations(connection, count=3)
        _insert_parent_records(connection)
        connection.exec_driver_sql(
            "INSERT INTO arquivos (culto_id, tipo, caminho, tamanho, criado_em) "
            "VALUES (1, 'video_original', 'one-original.mp4', 128, "
            "'2026-12-06 00:00:00')"
        )
        connection.exec_driver_sql(
            "INSERT INTO cultos (titulo, criado_em) "
            "VALUES ('ambiguous', '2026-12-06 00:00:00')"
        )
        connection.exec_driver_sql(
            "INSERT INTO processamentos "
            "(culto_id, status, etapa_atual, tentativas, criado_em, atualizado_em) "
            "VALUES (2, 'falhou', 'falhou', 1, '2026-12-06 00:00:00', "
            "'2026-12-06 00:00:00')"
        )
        connection.exec_driver_sql(
            "INSERT INTO arquivos (culto_id, tipo, caminho, tamanho, criado_em) "
            "VALUES (2, 'video_original', 'ambiguous-a.mp4', 128, "
            "'2026-12-06 00:00:00'), "
            "(2, 'video_original', 'ambiguous-b.mp4', 128, "
            "'2026-12-06 00:00:00')"
        )
        connection.exec_driver_sql(
            "INSERT INTO cultos (titulo, criado_em) "
            "VALUES ('missing', '2026-12-06 00:00:00')"
        )
        connection.exec_driver_sql(
            "INSERT INTO processamentos "
            "(culto_id, status, etapa_atual, tentativas, criado_em, atualizado_em) "
            "VALUES (3, 'falhou', 'falhou', 1, '2026-12-06 00:00:00', "
            "'2026-12-06 00:00:00')"
        )

        migration = runpy.run_path(str(MIGRATION_DIR / MIGRATIONS[3]))
        with Operations.context(MigrationContext.configure(connection)):
            migration["upgrade"]()

        processing_sources = dict(
            connection.exec_driver_sql(
                "SELECT id, arquivo_id FROM processamentos ORDER BY id"
            ).all()
        )
        assert processing_sources == {1: 1, 2: None, 3: None}
        assert connection.exec_driver_sql(
            "SELECT COUNT(*) FROM processamentos"
        ).scalar_one() == 3
        foreign_keys = connection.exec_driver_sql(
            "PRAGMA foreign_key_list(processamentos)"
        ).all()
        assert any(row[2] == "arquivos" and row[3] == "arquivo_id" for row in foreign_keys)

        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.exec_driver_sql(
                    "INSERT INTO processamentos "
                    "(culto_id, arquivo_id, status, etapa_atual, tentativas, "
                    "criado_em, atualizado_em) VALUES "
                    "(1, 999, 'falhou', 'falhou', 0, '2026-12-06 00:00:00', "
                    "'2026-12-06 00:00:00')"
                )
    engine.dispose()


def test_original_file_triggers_enforce_direct_sql_and_legacy_resolution():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        _apply_migrations(connection, count=3)
        connection.exec_driver_sql(
            "INSERT INTO cultos (id, titulo, criado_em) VALUES "
            "(1, 'unique', '2026-12-06 00:00:00'), "
            "(2, 'ambiguous', '2026-12-06 00:00:00'), "
            "(3, 'missing', '2026-12-06 00:00:00')"
        )
        connection.exec_driver_sql(
            "INSERT INTO arquivos (id, culto_id, tipo, caminho, tamanho, criado_em) "
            "VALUES "
            "(11, 1, 'video_original', 'unique.mp4', 128, '2026-12-06 00:00:00'), "
            "(22, 2, 'video_original', 'ambiguous-a.mp4', 128, '2026-12-06 00:00:00'), "
            "(23, 2, 'video_original', 'ambiguous-b.mp4', 128, '2026-12-06 00:00:00'), "
            "(14, 1, 'audio', 'audio.wav', 128, '2026-12-06 00:00:00')"
        )
        connection.exec_driver_sql(
            "INSERT INTO processamentos "
            "(id, culto_id, status, etapa_atual, tentativas, criado_em, atualizado_em) "
            "VALUES "
            "(101, 1, 'falhou', 'falhou', 0, '2026-12-06 00:00:00', '2026-12-06 00:00:00'), "
            "(102, 2, 'falhou', 'falhou', 0, '2026-12-06 00:00:00', '2026-12-06 00:00:00'), "
            "(103, 3, 'falhou', 'falhou', 0, '2026-12-06 00:00:00', '2026-12-06 00:00:00')"
        )

        binding_migration = runpy.run_path(str(MIGRATION_DIR / MIGRATIONS[3]))
        with Operations.context(MigrationContext.configure(connection)):
            binding_migration["upgrade"]()
        integrity_migration = runpy.run_path(str(MIGRATION_DIR / MIGRATIONS[4]))
        with Operations.context(MigrationContext.configure(connection)):
            integrity_migration["upgrade"]()
        hardening_migration = runpy.run_path(str(MIGRATION_DIR / MIGRATIONS[5]))
        with Operations.context(MigrationContext.configure(connection)):
            hardening_migration["upgrade"]()
        deletion_migration = runpy.run_path(str(MIGRATION_DIR / MIGRATIONS[6]))
        with Operations.context(MigrationContext.configure(connection)):
            deletion_migration["upgrade"]()

        sources = dict(
            connection.exec_driver_sql(
                "SELECT id, arquivo_id FROM processamentos ORDER BY id"
            ).all()
        )
        assert sources == {101: 11, 102: None, 103: None}

        insert_sql = (
            "INSERT INTO processamentos "
            "(id, culto_id, arquivo_id, status, etapa_atual, tentativas, criado_em, "
            "atualizado_em) VALUES (?, ?, ?, 'falhou', 'falhou', 0, "
            "'2026-12-06 00:00:00', '2026-12-06 00:00:00')"
        )
        connection.exec_driver_sql(insert_sql, (104, 1, 11))
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.exec_driver_sql(insert_sql, (105, 1, None))
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.exec_driver_sql(insert_sql, (106, 1, 22))
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.exec_driver_sql(insert_sql, (107, 1, 14))
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.exec_driver_sql(insert_sql, (108, 1, 999))

        connection.exec_driver_sql(
            "INSERT INTO arquivos (id, culto_id, tipo, caminho, tamanho, criado_em) "
            "VALUES (12, 1, 'video_original', 'second.mp4', 128, "
            "'2026-12-07 00:00:00')"
        )
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.exec_driver_sql(
                    "UPDATE processamentos SET arquivo_id = 12 WHERE id = 101"
                )
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.exec_driver_sql(
                    "UPDATE processamentos SET arquivo_id = NULL WHERE id = 101"
                )

        connection.exec_driver_sql(
            "UPDATE processamentos SET arquivo_id = 22 WHERE id = 102"
        )
        with pytest.raises(IntegrityError, match="Processamento associado a arquivo original"):
            with connection.begin_nested():
                connection.exec_driver_sql(
                    "DELETE FROM processamentos WHERE id = 102"
                )
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.exec_driver_sql(
                    "UPDATE processamentos SET arquivo_id = 23 WHERE id = 102"
                )
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.exec_driver_sql(
                    "UPDATE processamentos SET arquivo_id = NULL WHERE id = 102"
                )
        connection.exec_driver_sql(
            "UPDATE processamentos SET status = 'falhou' WHERE id = 103"
        )
        assert connection.exec_driver_sql(
            "SELECT arquivo_id FROM processamentos WHERE id = 103"
        ).scalar_one() is None

        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.exec_driver_sql(
                    "UPDATE arquivos SET tipo = 'audio' WHERE id = 22"
                )
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.exec_driver_sql(
                    "UPDATE arquivos SET culto_id = 1 WHERE id = 22"
                )
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.exec_driver_sql(
                    "UPDATE arquivos SET caminho = 'substituido.mp4' WHERE id = 22"
                )
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.exec_driver_sql("DELETE FROM arquivos WHERE id = 22")

        with Operations.context(MigrationContext.configure(connection)):
            deletion_migration["downgrade"]()
        with Operations.context(MigrationContext.configure(connection)):
            hardening_migration["downgrade"]()
        with Operations.context(MigrationContext.configure(connection)):
            integrity_migration["downgrade"]()
        with Operations.context(MigrationContext.configure(connection)):
            binding_migration["downgrade"]()
        trigger_names = {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type = 'trigger'"
            )
        }
        assert not {
            "trg_processamentos_original_insert",
            "trg_processamentos_original_update",
            "trg_arquivos_preserve_processing_source",
            "trg_arquivos_preserve_processing_source_delete",
            "trg_processamentos_prevent_replace",
            "trg_arquivos_prevent_replace_associated_source",
            "trg_cultos_prevent_replace_with_processing",
            "trg_cultos_prevent_delete_with_processing",
            "trg_processamentos_prevent_delete_bound_original",
        } & trigger_names
        columns = {
            row[1]
            for row in connection.exec_driver_sql(
                "PRAGMA table_info(processamentos)"
            )
        }
        assert "arquivo_id" not in columns
        assert connection.exec_driver_sql(
            "SELECT COUNT(*) FROM processamentos"
        ).scalar_one() == 4
    engine.dispose()


def test_bound_processing_delete_guard_preserves_dependents_and_allows_legacy_delete():
    engine = create_engine("sqlite:///:memory:")
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
        connection.exec_driver_sql("PRAGMA recursive_triggers=OFF")
        connection.commit()
        with connection.begin():
            migrations = _apply_migrations(connection, count=3)
            _insert_parent_records(connection)
            connection.exec_driver_sql(
                "INSERT INTO arquivos (culto_id, tipo, caminho, tamanho, criado_em) "
                "VALUES (1, 'video_original', 'bound.mp4', 128, "
                "'2026-12-07 00:00:00')"
            )
            connection.exec_driver_sql(
                "INSERT INTO cultos (id, titulo, criado_em) "
                "VALUES (2, 'legacy', '2026-12-07 00:00:00')"
            )
            connection.exec_driver_sql(
                "INSERT INTO processamentos "
                "(id, culto_id, status, etapa_atual, tentativas, criado_em, atualizado_em) "
                "VALUES (2, 2, 'falhou', 'falhou', 0, '2026-12-07 00:00:00', "
                "'2026-12-07 00:00:00')"
            )

            for filename in MIGRATIONS[3:-1]:
                migration = runpy.run_path(str(MIGRATION_DIR / filename))
                with Operations.context(MigrationContext.configure(connection)):
                    migration["upgrade"]()
                migrations.append(migration)

            connection.exec_driver_sql(
                "INSERT INTO arquivos "
                "(id, culto_id, tipo, caminho, tamanho, criado_em) VALUES "
                "(2, 1, 'video_original', 'replacement.mp4', 128, "
                "'2026-12-07 00:00:00')"
            )
            connection.exec_driver_sql("PRAGMA recursive_triggers=OFF")
            assert connection.exec_driver_sql("PRAGMA recursive_triggers").scalar_one() == 0
            connection.exec_driver_sql(
                "INSERT INTO task_outbox "
                "(task_name, processing_id, task_id, dedupe_key, status, attempts, "
                "dispatch_attempts, available_at, criado_em, atualizado_em) VALUES "
                "('worker.tasks.processing.process_video', 1, 'delete-test-task', "
                "'delete-test-processing', 'pending', 0, 0, '2026-12-07 00:00:00', "
                "'2026-12-07 00:00:00', '2026-12-07 00:00:00')"
            )

            with pytest.raises(
                IntegrityError, match="Processamento associado a arquivo original"
            ):
                with connection.begin_nested():
                    connection.exec_driver_sql(
                        "DELETE FROM processamentos WHERE id = 1"
                    )
            with pytest.raises(
                IntegrityError, match="Processamento associado a arquivo original"
            ):
                with connection.begin_nested():
                    connection.exec_driver_sql(
                        "DELETE FROM processamentos WHERE id = 1"
                    )
                    connection.exec_driver_sql(
                        "INSERT INTO processamentos "
                        "(id, culto_id, arquivo_id, status, etapa_atual, tentativas, "
                        "criado_em, atualizado_em) VALUES "
                        "(1, 1, 2, 'falhou', 'falhou', 0, "
                        "'2026-12-07 00:00:00', '2026-12-07 00:00:00')"
                    )
            assert connection.exec_driver_sql(
                "SELECT COUNT(*) FROM processamentos "
                "WHERE id = 1 AND arquivo_id = 1"
            ).scalar_one() == 1
            assert connection.exec_driver_sql(
                "SELECT COUNT(*) FROM cortes WHERE processamento_id = 1"
            ).scalar_one() == 1
            assert connection.exec_driver_sql(
                "SELECT COUNT(*) FROM task_outbox WHERE processing_id = 1"
            ).scalar_one() == 1

            savepoint = connection.begin_nested()
            connection.exec_driver_sql(
                "DROP TRIGGER trg_cultos_prevent_delete_with_processing"
            )
            connection.exec_driver_sql(
                "DROP TRIGGER trg_arquivos_preserve_processing_source_delete"
            )
            with pytest.raises(
                IntegrityError, match="Processamento associado a arquivo original"
            ):
                connection.exec_driver_sql("DELETE FROM cultos WHERE id = 1")
            savepoint.rollback()
            assert connection.exec_driver_sql(
                "SELECT COUNT(*) FROM cultos WHERE id = 1"
            ).scalar_one() == 1
            assert connection.exec_driver_sql(
                "SELECT COUNT(*) FROM processamentos WHERE id = 1"
            ).scalar_one() == 1
            assert connection.exec_driver_sql(
                "SELECT COUNT(*) FROM cortes WHERE processamento_id = 1"
            ).scalar_one() == 1
            assert connection.exec_driver_sql(
                "SELECT COUNT(*) FROM task_outbox WHERE processing_id = 1"
            ).scalar_one() == 1

            connection.exec_driver_sql(
                "DELETE FROM processamentos WHERE id = 2 AND arquivo_id IS NULL"
            )
            assert connection.exec_driver_sql(
                "SELECT COUNT(*) FROM processamentos WHERE id = 2"
            ).scalar_one() == 0
            assert connection.exec_driver_sql(
                "SELECT COUNT(*) FROM processamentos WHERE id = 1"
            ).scalar_one() == 1
    engine.dispose()


def test_sqlite_delete_trigger_protects_sources_without_foreign_keys():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        _apply_migrations(connection)
        _insert_parent_records(connection, include_original=True)

    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 0
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.exec_driver_sql("DELETE FROM arquivos WHERE id = 1")
    engine.dispose()


def test_sqlite_replace_cannot_change_processing_or_associated_file():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        _apply_migrations(connection)
        _insert_parent_records(connection, include_original=True)
        connection.exec_driver_sql(
            "INSERT INTO arquivos (id, culto_id, tipo, caminho, tamanho, criado_em) "
            "VALUES (2, 1, 'video_original', 'second.mp4', 128, "
            "'2026-12-07 00:00:00'), "
            "(3, 1, 'video_original', 'third.mp4', 128, '2026-12-07 00:00:00')"
        )
        connection.exec_driver_sql("PRAGMA recursive_triggers=OFF")
        assert connection.exec_driver_sql("PRAGMA recursive_triggers").scalar_one() == 0

        with pytest.raises(IntegrityError, match="Substituicao de processamento"):
            with connection.begin_nested():
                connection.exec_driver_sql(
                    "INSERT OR REPLACE INTO processamentos "
                    "(id, culto_id, arquivo_id, status, etapa_atual, tentativas, "
                    "criado_em, atualizado_em) VALUES "
                    "(1, 1, 2, 'falhou', 'falhou', 0, '2026-12-07 00:00:00', "
                    "'2026-12-07 00:00:00')"
                )
        assert connection.exec_driver_sql(
            "SELECT arquivo_id FROM processamentos WHERE id = 1"
        ).scalar_one() == 1

        connection.exec_driver_sql(
            "INSERT INTO processamentos "
            "(id, culto_id, arquivo_id, celery_task_id, status, etapa_atual, "
            "tentativas, criado_em, atualizado_em) VALUES "
            "(2, 1, 1, 'unique-task', 'falhou', 'falhou', 0, "
            "'2026-12-07 00:00:00', '2026-12-07 00:00:00')"
        )
        with pytest.raises(IntegrityError, match="Substituicao de processamento"):
            with connection.begin_nested():
                connection.exec_driver_sql(
                    "INSERT OR REPLACE INTO processamentos "
                    "(id, culto_id, arquivo_id, celery_task_id, status, etapa_atual, "
                    "tentativas, criado_em, atualizado_em) VALUES "
                    "(3, 1, 2, 'unique-task', 'falhou', 'falhou', 0, "
                    "'2026-12-07 00:00:00', '2026-12-07 00:00:00')"
                )
        with pytest.raises(IntegrityError, match="Substituicao de processamento"):
            with connection.begin_nested():
                connection.exec_driver_sql(
                    "INSERT OR REPLACE INTO processamentos "
                    "(id, culto_id, arquivo_id, status, etapa_atual, tentativas, "
                    "criado_em, atualizado_em) VALUES "
                    "(4, 1, 2, 'aguardando', 'aguardando', 0, "
                    "'2026-12-07 00:00:00', '2026-12-07 00:00:00')"
                )

        with pytest.raises(IntegrityError, match="Substituicao de arquivo original"):
            with connection.begin_nested():
                connection.exec_driver_sql(
                    "INSERT OR REPLACE INTO arquivos "
                    "(id, culto_id, tipo, caminho, tamanho, criado_em) VALUES "
                    "(1, 1, 'video_original', 'replacement.mp4', 256, "
                    "'2026-12-07 00:00:00')"
                )
        with pytest.raises(IntegrityError, match="Substituicao de arquivo original"):
            with connection.begin_nested():
                connection.exec_driver_sql(
                    "INSERT OR REPLACE INTO arquivos "
                    "(id, culto_id, tipo, caminho, tamanho, criado_em) VALUES "
                    "(4, 1, 'video_original', 'migration-original.mp4', 256, "
                    "'2026-12-07 00:00:00')"
                )
        assert connection.exec_driver_sql(
            "SELECT caminho FROM arquivos WHERE id = 1"
        ).scalar_one() == "migration-original.mp4"
        connection.exec_driver_sql(
            "INSERT INTO arquivos (id, culto_id, tipo, caminho, tamanho, criado_em) "
            "VALUES (5, 1, 'video_original', 'new-valid.mp4', 128, "
            "'2026-12-07 00:00:00')"
        )
        connection.exec_driver_sql(
            "INSERT INTO processamentos "
            "(id, culto_id, arquivo_id, status, etapa_atual, tentativas, criado_em, "
            "atualizado_em) VALUES "
            "(5, 1, 5, 'falhou', 'falhou', 0, '2026-12-07 00:00:00', "
            "'2026-12-07 00:00:00')"
        )
        assert connection.exec_driver_sql(
            "SELECT arquivo_id FROM processamentos WHERE id = 5"
        ).scalar_one() == 5
    engine.dispose()


def test_culto_deletion_migration_and_downgrade():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        migrations = _apply_migrations(connection)
        _insert_parent_records(connection, include_original=True)

        with pytest.raises(IntegrityError, match="Substituicao de culto"):
            with connection.begin_nested():
                connection.exec_driver_sql(
                    "INSERT OR REPLACE INTO cultos "
                    "(id, titulo, criado_em) VALUES "
                    "(1, 'substituido', '2026-12-07 00:00:00')"
                )
        connection.exec_driver_sql("DELETE FROM processamentos WHERE id = 1")
        connection.exec_driver_sql("DELETE FROM cultos WHERE id = 1")
        assert connection.exec_driver_sql(
            "SELECT COUNT(*) FROM arquivos WHERE culto_id = 1"
        ).scalar_one() == 0
        assert connection.exec_driver_sql(
            "SELECT COUNT(*) FROM cortes WHERE culto_id = 1"
        ).scalar_one() == 0

        connection.exec_driver_sql(
            "INSERT INTO cultos (id, titulo, criado_em) "
            "VALUES (2, 'sem processamento', '2026-12-07 00:00:00')"
        )
        connection.exec_driver_sql(
            "INSERT INTO arquivos (id, culto_id, tipo, caminho, tamanho, criado_em) "
            "VALUES (2, 2, 'video_original', 'unprocessed.mp4', 128, "
            "'2026-12-07 00:00:00')"
        )
        connection.exec_driver_sql("DELETE FROM cultos WHERE id = 2")
        assert connection.exec_driver_sql(
            "SELECT COUNT(*) FROM arquivos WHERE id = 2"
        ).scalar_one() == 0

        with Operations.context(MigrationContext.configure(connection)):
            migrations[-1]["downgrade"]()
        with Operations.context(MigrationContext.configure(connection)):
            migrations[-2]["downgrade"]()
        with Operations.context(MigrationContext.configure(connection)):
            migrations[-3]["downgrade"]()
        trigger_names = {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type = 'trigger'"
            )
        }
        assert not {
            "trg_processamentos_prevent_replace",
            "trg_arquivos_prevent_replace_associated_source",
            "trg_cultos_prevent_replace_with_processing",
            "trg_cultos_prevent_delete_with_processing",
            "trg_processamentos_prevent_delete_bound_original",
        } & trigger_names
        assert connection.exec_driver_sql(
            "SELECT COUNT(*) FROM processamentos"
        ).scalar_one() == 0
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
