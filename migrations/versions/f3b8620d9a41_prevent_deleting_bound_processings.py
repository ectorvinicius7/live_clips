"""Prevent deletion of processings bound to original files.

Revision ID: f3b8620d9a41
Revises: c9f2a8d91e70
Create Date: 2026-12-07 21:55:00

"""
from alembic import op
import sqlalchemy as sa


revision = "f3b8620d9a41"
down_revision = "c9f2a8d91e70"
branch_labels = None
depends_on = None


SQLITE_TRIGGER = """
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


POSTGRESQL_FUNCTION = """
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
        op.execute(sa.text(SQLITE_TRIGGER))
        return

    if dialect != "postgresql":
        raise RuntimeError(f"Banco de dados nao suportado pela migracao: {dialect}")

    op.execute(sa.text(POSTGRESQL_FUNCTION))
    op.execute(
        sa.text(
            """
            CREATE TRIGGER trg_processamentos_prevent_delete_bound_original
            BEFORE DELETE ON processamentos
            FOR EACH ROW EXECUTE FUNCTION prevent_deleting_bound_processing()
            """
        )
    )


def downgrade():
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        op.execute(
            sa.text(
                "DROP TRIGGER IF EXISTS "
                "trg_processamentos_prevent_delete_bound_original"
            )
        )
        return

    if dialect != "postgresql":
        raise RuntimeError(f"Banco de dados nao suportado pela migracao: {dialect}")

    op.execute(
        sa.text(
            "DROP TRIGGER trg_processamentos_prevent_delete_bound_original "
            "ON processamentos"
        )
    )
    op.execute(sa.text("DROP FUNCTION prevent_deleting_bound_processing()"))
