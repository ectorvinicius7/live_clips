"""Allow explicit deletion of cultos with associated processing data.

Revision ID: 8a5d7c2e9b41
Revises: f3b8620d9a41
Create Date: 2026-12-10 11:00:00

"""
from alembic import op
import sqlalchemy as sa


revision = "8a5d7c2e9b41"
down_revision = "f3b8620d9a41"
branch_labels = None
depends_on = None


SQLITE_CULTO_TRIGGER = """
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
"""

SQLITE_PROCESSING_TRIGGER = """
CREATE TRIGGER trg_processamentos_prevent_delete_bound_original
BEFORE DELETE ON processamentos
WHEN OLD.arquivo_id IS NOT NULL
BEGIN
    SELECT RAISE(
        ABORT,
        'Processamento associado a arquivo original nao pode ser excluido'
    );
END
"""

POSTGRESQL_CULTO_FUNCTION = """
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
"""

POSTGRESQL_PROCESSING_FUNCTION = """
CREATE FUNCTION prevent_deleting_bound_processing()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF OLD.arquivo_id IS NOT NULL THEN
        RAISE EXCEPTION USING
            ERRCODE = 'P0001',
            MESSAGE = 'Processamento associado a arquivo original nao pode ser excluido';
    END IF;
    RETURN OLD;
END;
$$
"""


def upgrade():
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        op.execute(
            sa.text("DROP TRIGGER IF EXISTS trg_cultos_prevent_delete_with_processing")
        )
        op.execute(
            sa.text("DROP TRIGGER IF EXISTS trg_processamentos_prevent_delete_bound_original")
        )
        return

    if dialect != "postgresql":
        raise RuntimeError(f"Banco de dados nao suportado pela migracao: {dialect}")

    op.execute(
        sa.text("DROP TRIGGER trg_cultos_prevent_delete_with_processing ON cultos")
    )
    op.execute(
        sa.text(
            "DROP FUNCTION guard_culto_delete_with_processing()"
        )
    )
    op.execute(
        sa.text(
            "DROP TRIGGER trg_processamentos_prevent_delete_bound_original "
            "ON processamentos"
        )
    )
    op.execute(sa.text("DROP FUNCTION prevent_deleting_bound_processing()"))


def downgrade():
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        op.execute(sa.text(SQLITE_CULTO_TRIGGER))
        op.execute(sa.text(SQLITE_PROCESSING_TRIGGER))
        return

    if dialect != "postgresql":
        raise RuntimeError(f"Banco de dados nao suportado pela migracao: {dialect}")

    op.execute(sa.text(POSTGRESQL_CULTO_FUNCTION))
    op.execute(
        sa.text(
            """
            CREATE TRIGGER trg_cultos_prevent_delete_with_processing
            BEFORE DELETE ON cultos
            FOR EACH ROW EXECUTE FUNCTION guard_culto_delete_with_processing()
            """
        )
    )
    op.execute(sa.text(POSTGRESQL_PROCESSING_FUNCTION))
    op.execute(
        sa.text(
            """
            CREATE TRIGGER trg_processamentos_prevent_delete_bound_original
            BEFORE DELETE ON processamentos
            FOR EACH ROW EXECUTE FUNCTION prevent_deleting_bound_processing()
            """
        )
    )
