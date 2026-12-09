import json
import subprocess
from pathlib import Path

from celery.exceptions import Retry
from sqlalchemy.exc import OperationalError as DatabaseOperationalError

from app import create_app
from app.models import Corte, Processamento, VideoGerado
from app.services.ai import get_ai_provider
from app.services.errors import ConfigurationError, PermanentServiceError, TemporaryServiceError
from app.services.outbox import dispatch_pending_tasks as dispatch_outbox
from app.services.outbox import recover_stale_tasks
from app.services.storage import get_storage
from extensions import db
from worker.celery_app import celery_app
from worker.tasks.task_state import (
    begin_task,
    fail_task,
    finish_task,
    retry_task,
)


MAX_TASK_RETRIES = 5


def run_ffmpeg(arguments, timeout=7200, cwd=None):
    try:
        completed = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *arguments],
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
            check=False,
        )
    except FileNotFoundError as exc:
        raise ConfigurationError("FFmpeg nao esta instalado ou nao esta no PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise TemporaryServiceError("FFmpeg excedeu o tempo limite.") from exc
    if completed.returncode != 0:
        raise PermanentServiceError(completed.stderr[-2000:] or "FFmpeg falhou")


def probe_duration(video_path):
    try:
        completed = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "json",
                str(video_path),
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except FileNotFoundError as exc:
        raise ConfigurationError("FFprobe nao esta instalado ou nao esta no PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise TemporaryServiceError("FFprobe excedeu o tempo limite.") from exc
    if completed.returncode != 0:
        raise PermanentServiceError(
            completed.stderr[-1000:] or "Nao foi possivel validar o MP4"
        )
    try:
        duration = float(json.loads(completed.stdout)["format"]["duration"])
    except (ValueError, KeyError, TypeError) as exc:
        raise PermanentServiceError("O arquivo nao possui duracao valida.") from exc
    if duration <= 0:
        raise PermanentServiceError("O arquivo possui duracao invalida.")
    return duration


def transcribe(audio_path, model_name):
    try:
        import whisper
    except ImportError as exc:
        raise ConfigurationError(
            "Whisper nao esta instalado no ambiente do worker."
        ) from exc

    try:
        model = whisper.load_model(model_name)
        result = model.transcribe(str(audio_path), verbose=False, word_timestamps=False)
    except (OSError, TimeoutError) as exc:
        raise TemporaryServiceError("Falha ao carregar ou executar Whisper.") from exc
    segments = [
        {
            "inicio": float(segment["start"]),
            "fim": float(segment["end"]),
            "texto": str(segment["text"]).strip(),
        }
        for segment in result.get("segments", [])
        if str(segment.get("text", "")).strip()
    ]
    if not segments:
        raise PermanentServiceError("A transcricao nao produziu segmentos.")
    return segments


def make_ai_windows(segments, window_seconds=120, overlap_seconds=20):
    if window_seconds <= 0 or overlap_seconds < 0 or overlap_seconds >= window_seconds:
        raise ValueError("A janela e a sobreposicao de transcricao sao invalidas.")
    windows = []
    if not segments:
        return windows
    end = max(float(segment["fim"]) for segment in segments)
    start = 0.0
    while start < end:
        window_end = min(start + window_seconds, end)
        window_segments = [
            {
                "inicio": segment["inicio"],
                "fim": segment["fim"],
                "texto": segment["texto"],
            }
            for segment in segments
            if segment["fim"] >= start and segment["inicio"] <= window_end
        ]
        text = " ".join(segment["texto"] for segment in window_segments)
        if text:
            windows.append(
                {
                    "inicio": start,
                    "fim": window_end,
                    "texto": text,
                    "segmentos": window_segments,
                }
            )
        if window_end >= end:
            break
        start = window_end - overlap_seconds
    return windows


def subtitle_segments_for_cut(segments, start, end):
    selected = []
    for segment in segments:
        segment_start = max(float(segment["inicio"]), start)
        segment_end = min(float(segment["fim"]), end)
        if segment_end > segment_start:
            selected.append(
                {
                    "inicio": segment_start - start,
                    "fim": segment_end - start,
                    "texto": segment["texto"],
                }
            )
    return selected


def format_srt_timestamp(seconds):
    milliseconds = max(0, int(round(seconds * 1000)))
    hours, milliseconds = divmod(milliseconds, 3600000)
    minutes, milliseconds = divmod(milliseconds, 60000)
    secs, milliseconds = divmod(milliseconds, 1000)
    return f"{hours:02}:{minutes:02}:{secs:02},{milliseconds:03}"


def write_subtitle_file(path, segments, duration):
    path.parent.mkdir(parents=True, exist_ok=True)
    usable = [
        item
        for item in segments
        if item["fim"] > item["inicio"] and str(item["texto"]).strip()
    ]
    if not usable:
        raise PermanentServiceError("Nao ha timestamps de legenda para o corte.")
    with open(path, "w", encoding="utf-8") as subtitle:
        for index, segment in enumerate(usable, start=1):
            start = max(0, min(float(segment["inicio"]), duration))
            end = max(start, min(float(segment["fim"]), duration))
            if end <= start:
                continue
            subtitle.write(f"{index}\n")
            subtitle.write(
                f"{format_srt_timestamp(start)} --> {format_srt_timestamp(end)}\n"
            )
            subtitle.write(str(segment["texto"]).replace("\n", " ").strip()[:500])
            subtitle.write("\n\n")


def _record_failure(task_id, target_id, task_kind, exc, app):
    started = begin_task(task_id, target_id, task_kind)
    if started:
        fail_task(started[0], started[1], exc)
    app.logger.exception("Tarefa %s (%s) falhou permanentemente", task_id, target_id)


def _run_task(task, target_id, task_kind, operation):
    app = create_app()
    with app.app_context():
        started = begin_task(task.request.id, target_id, task_kind)
        if not started:
            return
        outbox_id, attempt_id = started
        try:
            operation(app)
        except TemporaryServiceError as exc:
            retry_number = task.request.retries
            if retry_number >= MAX_TASK_RETRIES:
                fail_task(outbox_id, attempt_id, exc)
                return
            countdown = min(30 * (2**retry_number), 900)
            retry_task(outbox_id, attempt_id, exc, countdown)
            raise task.retry(
                exc=exc,
                countdown=countdown,
                max_retries=MAX_TASK_RETRIES,
            )
        except (ConfigurationError, PermanentServiceError, ValueError, KeyError) as exc:
            fail_task(outbox_id, attempt_id, exc)
            app.logger.error("Tarefa %s falhou: %s", task.request.id, exc)
        except DatabaseOperationalError as exc:
            db.session.rollback()
            retry_number = task.request.retries
            if retry_number >= MAX_TASK_RETRIES:
                fail_task(outbox_id, attempt_id, exc)
                return
            countdown = min(30 * (2**retry_number), 900)
            retry_task(outbox_id, attempt_id, exc, countdown)
            raise task.retry(
                exc=exc,
                countdown=countdown,
                max_retries=MAX_TASK_RETRIES,
            )
        except Exception as exc:
            db.session.rollback()
            fail_task(outbox_id, attempt_id, f"Erro inesperado: {type(exc).__name__}: {exc}")
            app.logger.exception("Erro inesperado na tarefa %s", task.request.id)
            raise
        else:
            finish_task(outbox_id, attempt_id)


@celery_app.task(
    bind=True,
    name="worker.tasks.processing.process_video",
    acks_late=True,
    reject_on_worker_lost=True,
)
def process_video(self, processamento_id):
    def operation(app):
        processamento = db.session.get(Processamento, processamento_id)
        if not processamento:
            raise PermanentServiceError("Processamento nao encontrado.")
        original = processamento.arquivo_original
        if (
            original is None
            or original.tipo != "video_original"
            or original.culto_id != processamento.culto_id
        ):
            raise PermanentServiceError(
                "O arquivo original associado ao processamento nao existe ou e invalido."
            )

        storage = get_storage()
        video_path = storage.absolute_path(original.caminho)
        if not video_path.is_file():
            raise PermanentServiceError("Arquivo original fisico nao encontrado.")
        duration = probe_duration(video_path)

        processamento.atualizar_status("processando", "extraindo audio")
        db.session.commit()
        audio_relative = (
            f"audio/culto-{processamento.culto_id}/"
            f"processamento-{processamento.id}.wav"
        )
        audio_path = storage.absolute_path(audio_relative)
        audio_path.parent.mkdir(parents=True, exist_ok=True)
        run_ffmpeg(
            [
                "-i",
                str(video_path),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-b:a",
                "128k",
                str(audio_path),
            ]
        )

        processamento.atualizar_status("transcrevendo", "transcrevendo com Whisper")
        db.session.commit()
        segments = transcribe(audio_path, app.config["WHISPER_MODEL"])

        processamento.atualizar_status("analisando", "analisando transcricao")
        db.session.commit()
        windows = make_ai_windows(segments)
        cuts = get_ai_provider().analyze_segments(windows, duration)

        for existing in Corte.query.filter_by(processamento_id=processamento.id).all():
            db.session.delete(existing)
        for cut in cuts:
            db.session.add(
                Corte(
                    culto_id=processamento.culto_id,
                    processamento_id=processamento.id,
                    inicio=cut["inicio"],
                    fim=cut["fim"],
                    transcricao=cut["transcricao"],
                    transcript_segments=subtitle_segments_for_cut(
                        segments, cut["inicio"], cut["fim"]
                    ),
                    titulo=cut["titulo"],
                    status="sugerido",
                )
            )

        processamento.atualizar_status(
            "aguardando_aprovacao",
            "aguardando aprovacao humana",
        )
        db.session.commit()

    _run_task(self, processamento_id, "processing", operation)


@celery_app.task(
    bind=True,
    name="worker.tasks.processing.generate_video",
    acks_late=True,
    reject_on_worker_lost=True,
)
def generate_video(self, corte_id):
    def operation(app):
        corte = db.session.get(Corte, corte_id)
        if not corte:
            raise PermanentServiceError("Corte nao encontrado.")
        if corte.status != "aprovado":
            raise PermanentServiceError("Somente cortes aprovados podem ser gerados.")
        processamento = db.session.get(Processamento, corte.processamento_id)
        if not processamento or processamento.culto_id != corte.culto_id:
            raise PermanentServiceError("O processamento associado ao corte e invalido.")
        original = processamento.arquivo_original
        if (
            original is None
            or original.tipo != "video_original"
            or original.culto_id != processamento.culto_id
        ):
            raise PermanentServiceError(
                "O arquivo original associado ao processamento nao existe ou e invalido."
            )
        if VideoGerado.query.filter_by(corte_id=corte.id).first():
            corte.generation_status = "completed"
            db.session.commit()
            return

        storage = get_storage()
        source = storage.absolute_path(original.caminho)
        if not source.is_file():
            raise PermanentServiceError("Arquivo original fisico nao encontrado.")
        video_duration = probe_duration(source)
        if corte.fim > video_duration:
            raise PermanentServiceError("O timestamp aprovado excede a duracao do video.")

        output_relative = (
            f"generated/culto-{corte.culto_id}/"
            f"processamento-{corte.processamento_id}/corte-{corte.id}.mp4"
        )
        output_path = storage.absolute_path(output_relative)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        subtitle_path = output_path.with_suffix(".srt")
        duration = corte.fim - corte.inicio
        write_subtitle_file(subtitle_path, corte.transcript_segments or [], duration)

        subtitle_filename = subtitle_path.name.replace("'", r"\'")
        run_ffmpeg(
            [
                "-i",
                str(source),
                "-ss",
                str(corte.inicio),
                "-t",
                str(duration),
                "-vf",
                (
                    "scale=1080:1920:force_original_aspect_ratio=increase,"
                    "crop=1080:1920,"
                    f"subtitles='{subtitle_filename}':force_style="
                    "'FontName=Arial,FontSize=18,PrimaryColour=&HFFFFFF,"
                    "OutlineColour=&H000000,BorderStyle=1,Outline=2,"
                    "Alignment=2,MarginV=70'"
                ),
                "-c:v",
                "libx264",
                "-preset",
                "medium",
                "-crf",
                "23",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-movflags",
                "+faststart",
                str(output_path),
            ],
            cwd=str(output_path.parent),
        )
        file_size = output_path.stat().st_size
        if file_size <= 0:
            raise PermanentServiceError("FFmpeg produziu um arquivo vazio.")

        db.session.add(
            VideoGerado(
                corte_id=corte.id,
                caminho=output_relative,
                tamanho=file_size,
            )
        )
        corte.generation_status = "completed"
        corte.generation_error = None
        db.session.flush()
        unfinished = Corte.query.filter(
            Corte.processamento_id == corte.processamento_id,
            Corte.status == "aprovado",
            Corte.generation_status != "completed",
        ).count()
        if unfinished == 0:
            corte.processamento.atualizar_status("concluido", "concluido")
        else:
            corte.processamento.atualizar_status(
                "aguardando_aprovacao",
                "aguardando geracao dos demais cortes aprovados",
            )
        db.session.commit()

    _run_task(self, corte_id, "generation", operation)


@celery_app.task(name="worker.tasks.processing.dispatch_pending_tasks")
def dispatch_pending_tasks():
    app = create_app()
    with app.app_context():
        recovered = recover_stale_tasks()
        dispatched = dispatch_outbox()
        return {"recovered": recovered, "dispatched": dispatched}
