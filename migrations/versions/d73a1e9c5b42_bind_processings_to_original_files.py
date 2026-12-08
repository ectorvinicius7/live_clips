"""Bind processings to their original video file.

Revision ID: d73a1e9c5b42
Revises: f14c7a6b93e1
Create Date: 2026-12-07 21:15:00

"""
from alembic import op
import sqlalchemy as sa


revision = "d73a1e9c5b42"
down_revision = "f14c7a6b93e1"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_bind().dialect.name == "sqlite":
        op.execute(
            sa.text(
                "ALTER TABLE processamentos ADD COLUMN arquivo_id INTEGER "
                "CONSTRAINT fk_processamentos_arquivo "
                "REFERENCES arquivos (id)"
            )
        )
    else:
        op.add_column(
            "processamentos",
            sa.Column("arquivo_id", sa.Integer(), nullable=True),
        )
        op.create_foreign_key(
            "fk_processamentos_arquivo",
            "processamentos",
            "arquivos",
            ["arquivo_id"],
            ["id"],
        )
    op.create_index(
        "ix_processamentos_arquivo_id",
        "processamentos",
        ["arquivo_id"],
        unique=False,
    )

    op.execute(
        sa.text(
            "UPDATE processamentos SET arquivo_id = ("
            "SELECT MIN(arquivos.id) FROM arquivos "
            "WHERE arquivos.culto_id = processamentos.culto_id "
            "AND arquivos.tipo = 'video_original') "
            "WHERE (SELECT COUNT(*) FROM arquivos "
            "WHERE arquivos.culto_id = processamentos.culto_id "
            "AND arquivos.tipo = 'video_original') = 1"
        )
    )


def downgrade():
    op.drop_index("ix_processamentos_arquivo_id", table_name="processamentos")
    op.drop_column("processamentos", "arquivo_id")
