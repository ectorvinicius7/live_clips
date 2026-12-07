"""Add missing integrity checks and active outbox claims

Revision ID: f14c7a6b93e1
Revises: b1861b7ba58e
Create Date: 2026-12-06 22:55:00

"""
from alembic import op
import sqlalchemy as sa


revision = "f14c7a6b93e1"
down_revision = "b1861b7ba58e"
branch_labels = None
depends_on = None


ACTIVE_STATUSES = "'pending','dispatching','dispatched','running','retry_wait'"


def _assert_no_rows(query, message):
    rows = op.get_bind().execute(sa.text(query)).fetchmany(10)
    if rows:
        identifiers = ", ".join(str(tuple(row)) for row in rows)
        raise RuntimeError(f"{message} Registros encontrados (ate 10): {identifiers}")


def upgrade():
    _assert_no_rows(
        "SELECT id, tamanho FROM arquivos WHERE tamanho IS NULL OR tamanho <= 0 "
        "ORDER BY id LIMIT 10",
        "Nao e possivel adicionar ck_arquivos_tamanho: existem arquivos com tamanho invalido.",
    )
    _assert_no_rows(
        "SELECT id, tipo FROM arquivos "
        "WHERE tipo IS NULL OR tipo NOT IN ('video_original','audio','video_gerado') "
        "ORDER BY id LIMIT 10",
        "Nao e possivel adicionar ck_arquivos_tipo: existem arquivos com tipo invalido.",
    )
    _assert_no_rows(
        "SELECT id, tamanho FROM videos_gerados "
        "WHERE tamanho IS NULL OR tamanho <= 0 ORDER BY id LIMIT 10",
        "Nao e possivel adicionar ck_videos_gerados_tamanho: existem videos com tamanho invalido.",
    )
    _assert_no_rows(
        "SELECT processing_id, COUNT(*) FROM task_outbox "
        "WHERE task_name = 'worker.tasks.processing.process_video' "
        f"AND processing_id IS NOT NULL AND status IN ({ACTIVE_STATUSES}) "
        "GROUP BY processing_id HAVING COUNT(*) > 1 LIMIT 10",
        "Nao e possivel criar a exclusividade da outbox: ha tarefas ativas duplicadas por processamento.",
    )
    _assert_no_rows(
        "SELECT cut_id, COUNT(*) FROM task_outbox "
        "WHERE task_name = 'worker.tasks.processing.generate_video' "
        f"AND cut_id IS NOT NULL AND status IN ({ACTIVE_STATUSES}) "
        "GROUP BY cut_id HAVING COUNT(*) > 1 LIMIT 10",
        "Nao e possivel criar a exclusividade da outbox: ha tarefas ativas duplicadas por corte.",
    )

    op.execute(
        sa.text(
            "UPDATE task_outbox SET attempts = "
            "(SELECT COUNT(*) FROM task_attempts "
            "WHERE task_attempts.outbox_id = task_outbox.id)"
        )
    )
    op.execute(
        sa.text(
            "UPDATE processamentos SET tentativas = "
            "(SELECT COUNT(*) FROM task_attempts "
            "JOIN task_outbox ON task_outbox.id = task_attempts.outbox_id "
            "WHERE task_outbox.processing_id = processamentos.id "
            "AND task_outbox.task_name = 'worker.tasks.processing.process_video')"
        )
    )
    op.execute(
        sa.text(
            "UPDATE cortes SET generation_attempts = "
            "(SELECT COUNT(*) FROM task_attempts "
            "JOIN task_outbox ON task_outbox.id = task_attempts.outbox_id "
            "WHERE task_outbox.cut_id = cortes.id "
            "AND task_outbox.task_name = 'worker.tasks.processing.generate_video')"
        )
    )

    with op.batch_alter_table("arquivos") as batch_op:
        batch_op.create_check_constraint("ck_arquivos_tamanho", "tamanho > 0")
        batch_op.create_check_constraint(
            "ck_arquivos_tipo",
            "tipo IN ('video_original','audio','video_gerado')",
        )

    with op.batch_alter_table("videos_gerados") as batch_op:
        batch_op.create_check_constraint("ck_videos_gerados_tamanho", "tamanho > 0")

    processing_predicate = (
        "processing_id IS NOT NULL "
        "AND task_name = 'worker.tasks.processing.process_video' "
        f"AND status IN ({ACTIVE_STATUSES})"
    )
    cut_predicate = (
        "cut_id IS NOT NULL "
        "AND task_name = 'worker.tasks.processing.generate_video' "
        f"AND status IN ({ACTIVE_STATUSES})"
    )
    op.create_index(
        "uq_task_outbox_active_processing",
        "task_outbox",
        ["processing_id"],
        unique=True,
        sqlite_where=sa.text(processing_predicate),
        postgresql_where=sa.text(processing_predicate),
    )
    op.create_index(
        "uq_task_outbox_active_cut",
        "task_outbox",
        ["cut_id"],
        unique=True,
        sqlite_where=sa.text(cut_predicate),
        postgresql_where=sa.text(cut_predicate),
    )


def downgrade():
    op.drop_index("uq_task_outbox_active_cut", table_name="task_outbox")
    op.drop_index("uq_task_outbox_active_processing", table_name="task_outbox")

    with op.batch_alter_table("videos_gerados") as batch_op:
        batch_op.drop_constraint("ck_videos_gerados_tamanho", type_="check")

    with op.batch_alter_table("arquivos") as batch_op:
        batch_op.drop_constraint("ck_arquivos_tipo", type_="check")
        batch_op.drop_constraint("ck_arquivos_tamanho", type_="check")
