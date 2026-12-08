"""Enforce immutable processing source associations.

Revision ID: e1c4b8a73d20
Revises: d73a1e9c5b42
Create Date: 2026-12-07 21:32:00

"""
from alembic import op
import sqlalchemy as sa


revision = "e1c4b8a73d20"
down_revision = "d73a1e9c5b42"
branch_labels = None
depends_on = None


SQLITE_TRIGGERS = (
    """
    CREATE TRIGGER trg_processamentos_original_insert
    BEFORE INSERT ON processamentos
    BEGIN
        SELECT CASE
            WHEN NEW.arquivo_id IS NULL
            THEN RAISE(ABORT, 'Novo processamento exige arquivo_id')
        END;
        SELECT CASE
            WHEN NOT EXISTS (
                SELECT 1
                FROM arquivos
                WHERE id = NEW.arquivo_id
                  AND culto_id = NEW.culto_id
                  AND tipo = 'video_original'
            )
            THEN RAISE(ABORT, 'Arquivo original invalido para o processamento')
        END;
    END
    """,
    """
    CREATE TRIGGER trg_processamentos_original_update
    BEFORE UPDATE OF arquivo_id, culto_id ON processamentos
    BEGIN
        SELECT CASE
            WHEN OLD.arquivo_id IS NOT NULL
             AND NEW.arquivo_id IS NOT OLD.arquivo_id
            THEN RAISE(ABORT, 'Arquivo original do processamento e imutavel')
        END;
        SELECT CASE
            WHEN NEW.arquivo_id IS NOT NULL
             AND NOT EXISTS (
                SELECT 1
                FROM arquivos
                WHERE id = NEW.arquivo_id
                  AND culto_id = NEW.culto_id
                  AND tipo = 'video_original'
            )
            THEN RAISE(ABORT, 'Arquivo original invalido para o processamento')
        END;
    END
    """,
    """
    CREATE TRIGGER trg_arquivos_preserve_processing_source
    BEFORE UPDATE OF id, culto_id, tipo, caminho ON arquivos
    WHEN EXISTS (
        SELECT 1 FROM processamentos WHERE arquivo_id = OLD.id
    )
     AND (
        NEW.id IS NOT OLD.id
        OR NEW.culto_id IS NOT OLD.culto_id
        OR NEW.tipo IS NOT OLD.tipo
        OR NEW.caminho IS NOT OLD.caminho
     )
    BEGIN
        SELECT RAISE(ABORT, 'Arquivo associado a processamento e imutavel');
    END
    """,
    """
    CREATE TRIGGER trg_arquivos_preserve_processing_source_delete
    BEFORE DELETE ON arquivos
    WHEN EXISTS (
        SELECT 1 FROM processamentos WHERE arquivo_id = OLD.id
    )
    BEGIN
        SELECT RAISE(ABORT, 'Arquivo associado a processamento nao pode ser excluido');
    END
    """,
)


POSTGRESQL_FUNCTIONS = (
    """
    CREATE FUNCTION guard_processamento_original_file()
    RETURNS trigger
    LANGUAGE plpgsql
    AS $$
    DECLARE
        source_type VARCHAR(32);
        source_culto_id INTEGER;
    BEGIN
        IF TG_OP = 'UPDATE' THEN
            IF OLD.arquivo_id IS NOT NULL
               AND NEW.arquivo_id IS DISTINCT FROM OLD.arquivo_id THEN
                RAISE EXCEPTION 'Arquivo original do processamento e imutavel';
            END IF;
        ELSIF NEW.arquivo_id IS NULL THEN
            RAISE EXCEPTION 'Novo processamento exige arquivo_id';
        END IF;

        IF NEW.arquivo_id IS NULL THEN
            RETURN NEW;
        END IF;

        SELECT tipo, culto_id
          INTO source_type, source_culto_id
          FROM arquivos
         WHERE id = NEW.arquivo_id
         FOR SHARE;

        IF NOT FOUND THEN
            RAISE EXCEPTION 'Arquivo original associado nao existe';
        END IF;
        IF source_type <> 'video_original'
           OR source_culto_id <> NEW.culto_id THEN
            RAISE EXCEPTION 'Arquivo original invalido para o processamento';
        END IF;
        RETURN NEW;
    END;
    $$
    """,
    """
    CREATE FUNCTION guard_referenced_original_file()
    RETURNS trigger
    LANGUAGE plpgsql
    AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            IF EXISTS (
                SELECT 1 FROM processamentos WHERE arquivo_id = OLD.id
            ) THEN
                RAISE EXCEPTION 'Arquivo associado a processamento nao pode ser excluido';
            END IF;
            RETURN OLD;
        END IF;

        IF EXISTS (
            SELECT 1 FROM processamentos WHERE arquivo_id = OLD.id
        ) AND (
            NEW.id IS DISTINCT FROM OLD.id
            OR NEW.culto_id IS DISTINCT FROM OLD.culto_id
            OR NEW.tipo IS DISTINCT FROM OLD.tipo
            OR NEW.caminho IS DISTINCT FROM OLD.caminho
        ) THEN
            RAISE EXCEPTION 'Arquivo associado a processamento e imutavel';
        END IF;
        RETURN NEW;
    END;
    $$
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
    op.execute(
        sa.text(
            """
            CREATE TRIGGER trg_processamentos_original_insert
            BEFORE INSERT ON processamentos
            FOR EACH ROW EXECUTE FUNCTION guard_processamento_original_file()
            """
        )
    )
    op.execute(
        sa.text(
            """
            CREATE TRIGGER trg_processamentos_original_update
            BEFORE UPDATE OF arquivo_id, culto_id ON processamentos
            FOR EACH ROW EXECUTE FUNCTION guard_processamento_original_file()
            """
        )
    )
    op.execute(
        sa.text(
            """
            CREATE TRIGGER trg_arquivos_preserve_processing_source
            BEFORE UPDATE OF id, culto_id, tipo, caminho ON arquivos
            FOR EACH ROW EXECUTE FUNCTION guard_referenced_original_file()
            """
        )
    )
    op.execute(
        sa.text(
            """
            CREATE TRIGGER trg_arquivos_preserve_processing_source_delete
            BEFORE DELETE ON arquivos
            FOR EACH ROW EXECUTE FUNCTION guard_referenced_original_file()
            """
        )
    )


def downgrade():
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        for trigger_name in (
            "trg_arquivos_preserve_processing_source_delete",
            "trg_arquivos_preserve_processing_source",
            "trg_processamentos_original_update",
            "trg_processamentos_original_insert",
        ):
            op.execute(sa.text(f"DROP TRIGGER IF EXISTS {trigger_name}"))
        return

    if dialect != "postgresql":
        raise RuntimeError(f"Banco de dados nao suportado pela migracao: {dialect}")

    op.execute(
        sa.text(
            "DROP TRIGGER trg_arquivos_preserve_processing_source ON arquivos"
        )
    )
    op.execute(
        sa.text(
            "DROP TRIGGER trg_arquivos_preserve_processing_source_delete ON arquivos"
        )
    )
    op.execute(
        sa.text(
            "DROP TRIGGER trg_processamentos_original_update ON processamentos"
        )
    )
    op.execute(
        sa.text(
            "DROP TRIGGER trg_processamentos_original_insert ON processamentos"
        )
    )
    op.execute(sa.text("DROP FUNCTION guard_referenced_original_file()"))
    op.execute(sa.text("DROP FUNCTION guard_processamento_original_file()"))
