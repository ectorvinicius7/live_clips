import re
from pathlib import Path
from uuid import uuid4

from flask import current_app
from werkzeug.datastructures import FileStorage

from app.models import Arquivo
from app.services.storage import get_storage


class UploadError(ValueError):
    pass


def _looks_like_mp4(stream):
    header = stream.read(16)
    stream.seek(0)
    return b"ftyp" in header


def save_original_upload(culto, file: FileStorage):
    if not file.filename:
        raise UploadError("Nenhum arquivo foi enviado.")

    filename = Path(file.filename).name
    if Path(filename).suffix.lower() != ".mp4":
        raise UploadError("O arquivo deve possuir a extensao .mp4.")
    if file.mimetype not in {"video/mp4", "application/mp4", "application/octet-stream"}:
        raise UploadError("Tipo MIME do arquivo nao corresponde a um MP4.")
    if not _looks_like_mp4(file.stream):
        raise UploadError("O conteudo nao possui assinatura valida de MP4.")

    file.stream.seek(0, 2)
    size = file.stream.tell()
    file.stream.seek(0)
    max_size = current_app.config["MAX_UPLOAD_SIZE_MB"] * 1024 * 1024
    if size <= 0:
        raise UploadError("O arquivo esta vazio.")
    if size > max_size:
        raise UploadError("O arquivo excede o limite permitido.")

    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", filename)
    relative_path = f"uploads/culto-{culto.id}/{uuid4().hex}-{safe_name}"
    get_storage().save(relative_path, file.stream)
    return Arquivo(
        culto_id=culto.id,
        tipo="video_original",
        caminho=relative_path,
        tamanho=size,
    )
