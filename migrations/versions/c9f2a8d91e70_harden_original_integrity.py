"""Harden source integrity and culto deletion policy.

Revision ID: c9f2a8d91e70
Revises: e1c4b8a73d20
Create Date: 2026-12-07 21:45:00

"""
from alembic import op
import sqlalchemy as sa


revision = "c9f2a8d91e70"
down_revision = "e1c4b8a73d20"
branch_labels = None
depends_on = None


ACTIVE_PROCESSING_STATUSES = (
    "'aguardando','processando','transcrevendo','analisando',"
    "'aguardando_aprovacao','gerando_videos','retrying'"
)


SQLITE_TRIGGERS = (
    f"""
    CREATE TRIGGER trg_processamentos_prevent_replace
    BEFORE INSERT ON processamentos
    WHEN EXISTS (
        SELECT 1
        FROM processamentos existing
        WHERE existing.id = NEW.id
           OR (
                NEW.celery_task_id IS NOT NULL
                AND existing.celery_task_id = NEW.celery_task_id
           )
           OR (
                NEW.status IN ({ACTIVE_PROCESSING_STATUSES})
                AND existing.status IN ({ACTIVE_PROCESSING_STATUSES})
                AND existing.culto_id = NEW.culto_id
           )
    )
    BEGIN
        SELECT RAISE(ABORT, 'Substituicao de processamento existente nao permitida');
    END
    """,
    """
    CREATE TRIGGER trg_arquivos_prevent_replace_associated_source
    BEFORE INSERT ON arquivos
    WHEN EXISTS (
        SELECT 1
        FROM arquivos existing
        WHERE (existing.id = NEW.id OR existing.caminho = NEW.caminho)
          AND EXISTS (
              SELECT 1
              FROM processamentos
              WHERE processamentos.arquivo_id = existing.id
          )
    )
    BEGIN
        SELECT RAISE(ABORT, 'Substituicao de arquivo original associado nao permitida');
    END
    """,
    """
    CREATE TRIGGER trg_cultos_prevent_replace_with_processing
    BEFORE INSERT ON cultos
    WHEN EXISTS (
        SELECT 1
        FROM cultos existing
        WHERE (
            (NEW.id IS NOT NULL AND existing.id = NEW.id)
            OR (
                NEW.youtube_video_id IS NOT NULL
                AND existing.youtube_video_id = NEW.youtube_video_id
            )
        )
        AND EXISTS (
            SELECT 1
            FROM processamentos
            WHERE processamentos.culto_id = existing.id
              AND processamentos.arquivo_id IS NOT NULL
        )
    )
    BEGIN
        SELECT RAISE(ABORT, 'Substituicao de culto com processamento associado nao permitida');
    END
    """,
    """
    CREATE TRIGGER trg_cultos_prevent_delete_with_processing
    BEFORE DELETE ON cultos
    WHEN EXISTS (
        SELECT 1
        FROM processamentos
        WHERE processamentos.culto_id = OLD.id
          AND processamentos.arquivo_id IS NOT NULL
    )
    BEGIN
        SELECT RAISE(ABORT, 'Culto com processamento associado nao pode ser excluido');
    END
    """,
)


POSTGRESQL_FUNCTIONS = (
    """
    CREATE FUNCTION require_live_clips_read_committed()
    RETURNS trigger
    LANGUAGE plpgsql
    AS $$
    BEGIN
        IF current_setting('transaction_isolation') <> 'read committed' THEN
            RAISE EXCEPTION USING
                ERRCODE = 'P0001',
                MESSAGE = 'Operacoes de integridade exigem READ COMMITTED';
        END IF;

        IF TG_OP = 'DELETE' THEN
            RETURN OLD;
        END IF;
        RETURN NEW;
    END;
    $$
    """,
    """
    CREATE FUNCTION guard_culto_delete_with_processing()
    RETURNS trigger
    LANGUAGE plpgsql
    AS $$
    BEGIN
        IF EXISTS (
            SELECT 1
            FROM processamentos
            WHERE culto_id = OLD.id
              AND arquivo_id IS NOT NULL
        ) THEN
            RAISE EXCEPTION USING
                ERRCODE = 'P0001',
                MESSAGE = 'Culto com processamento associado nao pode ser excluido';
        END IF;
        RETURN OLD;
    END;
    $$
    """,
)


POSTGRESQL_TRIGGERS = (
    """
    CREATE TRIGGER aaa_live_clips_require_read_committed_processing_insert
    BEFORE INSERT ON processamentos
    FOR EACH ROW EXECUTE FUNCTION require_live_clips_read_committed()
    """,
    """
    CREATE TRIGGER aaa_live_clips_require_read_committed_processing_update
    BEFORE UPDATE OF arquivo_id, culto_id ON processamentos
    FOR EACH ROW EXECUTE FUNCTION require_live_clips_read_committed()
    """,
    """
    CREATE TRIGGER aaa_live_clips_require_read_committed_file_update
    BEFORE UPDATE OF id, culto_id, tipo, caminho ON arquivos
    FOR EACH ROW EXECUTE FUNCTION require_live_clips_read_committed()
    """,
    """
    CREATE TRIGGER aaa_live_clips_require_read_committed_file_delete
    BEFORE DELETE ON arquivos
    FOR EACH ROW EXECUTE FUNCTION require_live_clips_read_committed()
    """,
    """
    CREATE TRIGGER aaa_live_clips_require_read_committed_culto_delete
    BEFORE DELETE ON cultos
    FOR EACH ROW EXECUTE FUNCTION require_live_clips_read_committed()
    """,
    """
    CREATE TRIGGER trg_cultos_prevent_delete_with_processing
    BEFORE DELETE ON cultos
    FOR EACH ROW EXECUTE FUNCTION guard_culto_delete_with_processing()
    """,
)


def upgrade():
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        for trigger in SQLITE_TRIGGERS:
            op.execute(sa.text(trigger))
        return

    if dialect != "postgresql":
        raise RuntimeError(f"Banco de dados nao suportado pela migracao: {dialect}")

    for function in POSTGRESQL_FUNCTIONS:
        op.execute(sa.text(function))
    for trigger in POSTGRESQL_TRIGGERS:
        op.execute(sa.text(trigger))


def downgrade():
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        for trigger_name in (
            "trg_cultos_prevent_delete_with_processing",
            "trg_cultos_prevent_replace_with_processing",
            "trg_arquivos_prevent_replace_associated_source",
            "trg_processamentos_prevent_replace",
        ):
            op.execute(sa.text(f"DROP TRIGGER IF EXISTS {trigger_name}"))
        return

    if dialect != "postgresql":
        raise RuntimeError(f"Banco de dados nao suportado pela migracao: {dialect}")

    for trigger_name, table_name in (
        ("trg_cultos_prevent_delete_with_processing", "cultos"),
        ("aaa_live_clips_require_read_committed_culto_delete", "cultos"),
        ("aaa_live_clips_require_read_committed_file_delete", "arquivos"),
        ("aaa_live_clips_require_read_committed_file_update", "arquivos"),
        ("aaa_live_clips_require_read_committed_processing_update", "processamentos"),
        ("aaa_live_clips_require_read_committed_processing_insert", "processamentos"),
    ):
        op.execute(sa.text(f"DROP TRIGGER {trigger_name} ON {table_name}"))

    op.execute(sa.text("DROP FUNCTION guard_culto_delete_with_processing()"))
    op.execute(sa.text("DROP FUNCTION require_live_clips_read_committed()"))
