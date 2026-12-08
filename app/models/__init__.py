from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import CheckConstraint, ForeignKeyConstraint, Index, UniqueConstraint, event, select, text
from sqlalchemy.orm import Session, validates

from extensions import db


def utcnow():
    return datetime.now(timezone.utc)


class Culto(db.Model):
    __tablename__ = "cultos"

    id = db.Column(db.Integer, primary_key=True)
    youtube_video_id = db.Column(db.String(32), nullable=True)
    titulo = db.Column(db.String(255), nullable=False)
    pregador = db.Column(db.String(255), nullable=True)
    data_culto = db.Column(db.Date, nullable=True)
    criado_em = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    processamentos = db.relationship(
        "Processamento", back_populates="culto", cascade="all, delete-orphan"
    )
    cortes = db.relationship(
        "Corte",
        back_populates="culto",
        cascade="all, delete-orphan",
        foreign_keys="Corte.culto_id",
        overlaps="cortes,processamento",
    )
    arquivos = db.relationship("Arquivo", back_populates="culto", cascade="all, delete-orphan")

    __table_args__ = (
        UniqueConstraint("youtube_video_id", name="uq_cultos_youtube_video_id"),
        Index("ix_cultos_data_criado", "data_culto", "criado_em"),
    )


class Processamento(db.Model):
    __tablename__ = "processamentos"

    id = db.Column(db.Integer, primary_key=True)
    culto_id = db.Column(db.Integer, db.ForeignKey("cultos.id", ondelete="CASCADE"), nullable=False)
    arquivo_id = db.Column(
        db.Integer,
        db.ForeignKey("arquivos.id", name="fk_processamentos_arquivo"),
        nullable=True,
    )
    status = db.Column(db.String(32), nullable=False, default="aguardando")
    etapa_atual = db.Column(db.String(64), nullable=False, default="aguardando")
    erro = db.Column(db.Text, nullable=True)
    tentativas = db.Column(db.Integer, nullable=False, default=0)
    celery_task_id = db.Column(db.String(36), nullable=True)
    criado_em = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    atualizado_em = db.Column(
        db.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    culto = db.relationship("Culto", back_populates="processamentos")
    arquivo_original = db.relationship(
        "Arquivo",
        back_populates="processamentos",
        foreign_keys=[arquivo_id],
    )
    cortes = db.relationship(
        "Corte",
        back_populates="processamento",
        cascade="all, delete-orphan",
        foreign_keys="Corte.processamento_id",
        overlaps="culto,cortes",
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('aguardando','processando','transcrevendo','analisando','aguardando_aprovacao','gerando_videos','retrying','concluido','falhou')",
            name="ck_processamentos_status",
        ),
        UniqueConstraint("celery_task_id", name="uq_processamentos_celery_task_id"),
        UniqueConstraint("id", "culto_id", name="uq_processamentos_id_culto"),
        Index(
            "uq_processamento_ativo_por_culto",
            "culto_id",
            unique=True,
            sqlite_where=text(
                "status IN ('aguardando','processando','transcrevendo','analisando','aguardando_aprovacao','gerando_videos','retrying')"
            ),
            postgresql_where=text(
                "status IN ('aguardando','processando','transcrevendo','analisando','aguardando_aprovacao','gerando_videos','retrying')"
            ),
        ),
        Index("ix_processamentos_culto_status", "culto_id", "status"),
        Index("ix_processamentos_arquivo_id", "arquivo_id"),
    )

    @validates("arquivo_id")
    def validar_arquivo_original_imutavel(self, _key, arquivo_id):
        del _key
        if self.arquivo_id is not None and arquivo_id != self.arquivo_id:
            raise ValueError("O arquivo original de um processamento e imutavel.")
        return arquivo_id

    def atualizar_status(self, status, etapa=None, erro=None):
        statuses = {
            "aguardando",
            "processando",
            "transcrevendo",
            "analisando",
            "aguardando_aprovacao",
            "gerando_videos",
            "retrying",
            "concluido",
            "falhou",
        }
        if status not in statuses:
            raise ValueError(f"Status invalido: {status}")
        self.status = status
        self.etapa_atual = etapa or status
        self.erro = erro
        self.atualizado_em = utcnow()


class Corte(db.Model):
    __tablename__ = "cortes"

    id = db.Column(db.Integer, primary_key=True)
    culto_id = db.Column(db.Integer, db.ForeignKey("cultos.id", ondelete="CASCADE"), nullable=False)
    processamento_id = db.Column(
        db.Integer,
        db.ForeignKey("processamentos.id", ondelete="CASCADE"),
        nullable=False,
    )
    inicio = db.Column(db.Float, nullable=False)
    fim = db.Column(db.Float, nullable=False)
    transcricao = db.Column(db.Text, nullable=False)
    transcript_segments = db.Column(
        db.JSON, nullable=False, default=list, server_default=text("'[]'")
    )
    titulo = db.Column(db.String(255), nullable=False)
    status = db.Column(db.String(32), nullable=False, default="sugerido")
    generation_status = db.Column(
        db.String(32),
        nullable=False,
        default="not_requested",
        server_default="not_requested",
    )
    generation_attempts = db.Column(
        db.Integer, nullable=False, default=0, server_default="0"
    )
    generation_error = db.Column(db.Text, nullable=True)
    criado_em = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    culto = db.relationship(
        "Culto",
        back_populates="cortes",
        foreign_keys=[culto_id],
        overlaps="cortes,processamento",
    )
    processamento = db.relationship(
        "Processamento",
        back_populates="cortes",
        foreign_keys=[processamento_id],
        overlaps="cortes,culto",
    )
    videos = db.relationship("VideoGerado", back_populates="corte", cascade="all, delete-orphan")

    __table_args__ = (
        ForeignKeyConstraint(
            ["processamento_id", "culto_id"],
            ["processamentos.id", "processamentos.culto_id"],
            ondelete="CASCADE",
            name="fk_cortes_processamento_culto",
        ),
        CheckConstraint("status IN ('sugerido','aprovado','rejeitado')", name="ck_cortes_status"),
        CheckConstraint("inicio >= 0 AND fim > inicio", name="ck_cortes_intervalo"),
        CheckConstraint(
            "generation_status IN ('not_requested','pending','running','retrying','completed','failed')",
            name="ck_cortes_generation_status",
        ),
        CheckConstraint("generation_attempts >= 0", name="ck_cortes_generation_attempts"),
        Index("ix_cortes_processamento_status", "processamento_id", "status"),
        Index("ix_cortes_culto_id", "culto_id"),
    )


class Arquivo(db.Model):
    __tablename__ = "arquivos"

    id = db.Column(db.Integer, primary_key=True)
    culto_id = db.Column(db.Integer, db.ForeignKey("cultos.id", ondelete="CASCADE"), nullable=False)
    tipo = db.Column(db.String(32), nullable=False)
    caminho = db.Column(db.String(1024), nullable=False)
    tamanho = db.Column(db.Integer, nullable=False)
    criado_em = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    culto = db.relationship("Culto", back_populates="arquivos")
    processamentos = db.relationship(
        "Processamento",
        back_populates="arquivo_original",
        foreign_keys="Processamento.arquivo_id",
    )

    __table_args__ = (
        CheckConstraint("tamanho > 0", name="ck_arquivos_tamanho"),
        CheckConstraint(
            "tipo IN ('video_original','audio','video_gerado')",
            name="ck_arquivos_tipo",
        ),
        UniqueConstraint("caminho", name="uq_arquivos_caminho"),
        Index("ix_arquivos_culto_tipo", "culto_id", "tipo"),
    )


class VideoGerado(db.Model):
    __tablename__ = "videos_gerados"

    id = db.Column(db.Integer, primary_key=True)
    corte_id = db.Column(
        db.Integer, db.ForeignKey("cortes.id", ondelete="CASCADE"), nullable=False
    )
    caminho = db.Column(db.String(1024), nullable=False)
    tamanho = db.Column(db.Integer, nullable=False)
    criado_em = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    corte = db.relationship("Corte", back_populates="videos")

    __table_args__ = (
        UniqueConstraint("corte_id", name="uq_videos_gerados_corte"),
        CheckConstraint("tamanho > 0", name="ck_videos_gerados_tamanho"),
        Index("ix_videos_gerados_criado", "criado_em"),
    )


class TaskOutbox(db.Model):
    __tablename__ = "task_outbox"

    id = db.Column(db.Integer, primary_key=True)
    task_name = db.Column(db.String(100), nullable=False)
    processing_id = db.Column(
        db.Integer, db.ForeignKey("processamentos.id", ondelete="CASCADE"), nullable=True
    )
    cut_id = db.Column(db.Integer, db.ForeignKey("cortes.id", ondelete="CASCADE"), nullable=True)
    task_id = db.Column(db.String(36), nullable=False, default=lambda: str(uuid4()))
    dedupe_key = db.Column(db.String(128), nullable=False)
    status = db.Column(db.String(24), nullable=False, default="pending")
    attempts = db.Column(db.Integer, nullable=False, default=0)
    dispatch_attempts = db.Column(db.Integer, nullable=False, default=0)
    available_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    locked_at = db.Column(db.DateTime(timezone=True), nullable=True)
    dispatched_at = db.Column(db.DateTime(timezone=True), nullable=True)
    finished_at = db.Column(db.DateTime(timezone=True), nullable=True)
    last_error = db.Column(db.Text, nullable=True)
    criado_em = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    atualizado_em = db.Column(
        db.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    processing = db.relationship("Processamento")
    cut = db.relationship("Corte")
    task_attempts = db.relationship(
        "TaskAttempt", back_populates="outbox", cascade="all, delete-orphan"
    )

    __table_args__ = (
        UniqueConstraint("task_id", name="uq_task_outbox_task_id"),
        UniqueConstraint("dedupe_key", name="uq_task_outbox_dedupe_key"),
        CheckConstraint(
            "status IN ('pending','dispatching','dispatched','running','retry_wait','completed','failed')",
            name="ck_task_outbox_status",
        ),
        CheckConstraint(
            "(processing_id IS NOT NULL AND cut_id IS NULL) OR "
            "(processing_id IS NULL AND cut_id IS NOT NULL)",
            name="ck_task_outbox_target",
        ),
        CheckConstraint(
            "(task_name = 'worker.tasks.processing.process_video' AND processing_id IS NOT NULL AND cut_id IS NULL) OR "
            "(task_name = 'worker.tasks.processing.generate_video' AND processing_id IS NULL AND cut_id IS NOT NULL)",
            name="ck_task_outbox_task_target",
        ),
        CheckConstraint("attempts >= 0", name="ck_task_outbox_attempts"),
        CheckConstraint("dispatch_attempts >= 0", name="ck_task_outbox_dispatch_attempts"),
        Index("ix_task_outbox_dispatch", "status", "available_at"),
        Index("ix_task_outbox_processing", "processing_id"),
        Index("ix_task_outbox_cut", "cut_id"),
        Index(
            "uq_task_outbox_active_processing",
            "processing_id",
            unique=True,
            sqlite_where=text(
                "processing_id IS NOT NULL AND "
                "task_name = 'worker.tasks.processing.process_video' AND "
                "status IN ('pending','dispatching','dispatched','running','retry_wait')"
            ),
            postgresql_where=text(
                "processing_id IS NOT NULL AND "
                "task_name = 'worker.tasks.processing.process_video' AND "
                "status IN ('pending','dispatching','dispatched','running','retry_wait')"
            ),
        ),
        Index(
            "uq_task_outbox_active_cut",
            "cut_id",
            unique=True,
            sqlite_where=text(
                "cut_id IS NOT NULL AND "
                "task_name = 'worker.tasks.processing.generate_video' AND "
                "status IN ('pending','dispatching','dispatched','running','retry_wait')"
            ),
            postgresql_where=text(
                "cut_id IS NOT NULL AND "
                "task_name = 'worker.tasks.processing.generate_video' AND "
                "status IN ('pending','dispatching','dispatched','running','retry_wait')"
            ),
        ),
    )


class TaskAttempt(db.Model):
    __tablename__ = "task_attempts"

    id = db.Column(db.Integer, primary_key=True)
    outbox_id = db.Column(
        db.Integer, db.ForeignKey("task_outbox.id", ondelete="CASCADE"), nullable=False
    )
    attempt_number = db.Column(db.Integer, nullable=False)
    started_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    finished_at = db.Column(db.DateTime(timezone=True), nullable=True)
    outcome = db.Column(db.String(16), nullable=False, default="running")
    error = db.Column(db.Text, nullable=True)

    outbox = db.relationship("TaskOutbox", back_populates="task_attempts")

    __table_args__ = (
        UniqueConstraint("outbox_id", "attempt_number", name="uq_task_attempt_number"),
        CheckConstraint(
            "outcome IN ('running','succeeded','retry','failed','abandoned')",
            name="ck_task_attempt_outcome",
        ),
        Index("ix_task_attempts_outbox", "outbox_id", "attempt_number"),
    )


@event.listens_for(Session, "before_flush")
def prevent_deleting_cultos_with_bound_originals(session, _flush_context, _instances):
    for instance in session.deleted:
        if not isinstance(instance, Culto):
            continue
        associated_processing = session.connection().execute(
            select(Processamento.id).where(
                Processamento.culto_id == instance.id,
                Processamento.arquivo_id.is_not(None),
            )
        ).first()
        if associated_processing:
            raise ValueError(
                "Culto com processamento associado nao pode ser excluido."
            )
