import re

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask import send_file
from werkzeug.utils import secure_filename

from app.models import Arquivo, Corte, Culto, Processamento, TaskOutbox, VideoGerado
from app.routes.auth import login_required
from app.services.cut_service import (
    CutDeletionError,
    CutTransitionError,
    approve_cut,
    delete_approved_cut,
    reject_cut,
)
from app.services.outbox import dispatch_outbox_task
from app.services.processing_service import create_processing_request
from app.services.upload_service import UploadError, save_original_upload
from extensions import db


processing_bp = Blueprint("processing", __name__)


def _parse_cut_time(value):
    match = re.fullmatch(r"(\d+):([0-5]\d)", value.strip())
    if match is None:
        raise ValueError
    return int(match.group(1)) * 60 + int(match.group(2))


@processing_bp.route("/cultos/<int:culto_id>/upload", methods=["POST"])
@login_required
def upload(culto_id):
    culto = db.get_or_404(Culto, culto_id)
    file = request.files.get("video")
    if not file or not file.filename:
        flash("Selecione um arquivo MP4.", "danger")
        return redirect(url_for("cults.detalhes", culto_id=culto.id))

    try:
        arquivo = save_original_upload(culto, file)
    except UploadError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("cults.detalhes", culto_id=culto.id))

    db.session.add(arquivo)
    db.session.commit()
    flash("Arquivo enviado com sucesso.", "success")
    return redirect(url_for("cults.detalhes", culto_id=culto.id))


@processing_bp.route("/cultos/<int:culto_id>/processar", methods=["POST"])
@login_required
def iniciar(culto_id):
    culto = db.get_or_404(Culto, culto_id)
    try:
        processamento = create_processing_request(culto)
    except ValueError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("cults.detalhes", culto_id=culto.id))

    flash("Processamento registrado e aguardando um worker.", "success")
    return redirect(url_for("processing.acompanhar", processamento_id=processamento.id))


@processing_bp.route("/processamentos/<int:processamento_id>")
@login_required
def acompanhar(processamento_id):
    processamento = db.get_or_404(Processamento, processamento_id)
    return render_template("processing_detail.html", processamento=processamento)


@processing_bp.route("/processamentos/<int:processamento_id>/cortes")
@login_required
def cortes(processamento_id):
    processamento = db.get_or_404(Processamento, processamento_id)
    return render_template("cut_review.html", processamento=processamento)


@processing_bp.route("/cortes/<int:corte_id>/aprovar", methods=["POST"])
@login_required
def aprovar(corte_id):
    corte = db.get_or_404(Corte, corte_id)
    titulo = request.form.get("titulo", corte.titulo).strip()[:255]
    try:
        inicio = corte.inicio
        fim = corte.fim
        if "inicio" in request.form:
            inicio = _parse_cut_time(request.form["inicio"])
        if "fim" in request.form:
            fim = _parse_cut_time(request.form["fim"])
    except (TypeError, ValueError):
        flash("Informe os tempos no formato minutos:segundos, por exemplo 7:45.", "danger")
        return redirect(url_for("processing.cortes", processamento_id=corte.processamento_id))

    try:
        approve_cut(corte.id, titulo, inicio, fim)
    except CutTransitionError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("processing.cortes", processamento_id=corte.processamento_id))

    outbox = TaskOutbox.query.filter_by(dedupe_key=f"generate-cut:{corte.id}").one()
    dispatched = dispatch_outbox_task(outbox.id)
    if dispatched:
        flash("Corte aprovado e video enviado para geracao.", "success")
    else:
        flash("Corte aprovado; geracao registrada e aguardando o broker.", "warning")
    return redirect(url_for("processing.cortes", processamento_id=corte.processamento_id))


@processing_bp.route("/cortes/<int:corte_id>/rejeitar", methods=["POST"])
@login_required
def rejeitar(corte_id):
    corte = db.get_or_404(Corte, corte_id)
    try:
        reject_cut(corte.id)
    except CutTransitionError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("processing.cortes", processamento_id=corte.processamento_id))
    flash("Corte rejeitado.", "success")
    return redirect(url_for("processing.cortes", processamento_id=corte.processamento_id))


@processing_bp.route("/cortes/<int:corte_id>/remover", methods=["POST"])
@login_required
def remover_corte(corte_id):
    try:
        file_removed = delete_approved_cut(corte_id)
    except CutDeletionError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("main.dashboard"))

    if file_removed:
        flash("Corte aprovado e video gerado removidos.", "success")
    else:
        flash(
            "Corte removido, mas nao foi possivel limpar o arquivo gerado.",
            "warning",
        )
    return redirect(url_for("main.dashboard"))


@processing_bp.route("/videos")
@login_required
def videos():
    videos = VideoGerado.query.order_by(VideoGerado.criado_em.desc()).all()
    return render_template("videos.html", videos=videos)


@processing_bp.route("/videos/<int:video_id>/stream")
@login_required
def reproduzir_video(video_id):
    video = db.get_or_404(VideoGerado, video_id)
    from app.services.storage import get_storage

    storage = get_storage()
    try:
        path = storage.absolute_path(video.caminho)
    except RuntimeError:
        flash("O video nao esta disponivel no armazenamento configurado.", "danger")
        return redirect(url_for("processing.videos"))
    if not path.is_file():
        flash("Arquivo fisico nao encontrado.", "danger")
        return redirect(url_for("processing.videos"))
    return send_file(path, mimetype="video/mp4", as_attachment=False)


@processing_bp.route("/arquivos/<int:arquivo_id>")
@login_required
def arquivo_original(arquivo_id):
    arquivo = db.get_or_404(Arquivo, arquivo_id)
    from app.services.storage import get_storage

    storage = get_storage()
    try:
        path = storage.absolute_path(arquivo.caminho)
    except RuntimeError:
        flash("O arquivo nao esta disponivel no armazenamento configurado.", "danger")
        return redirect(url_for("cults.detalhes", culto_id=arquivo.culto_id))
    if not path.is_file():
        flash("Arquivo fisico nao encontrado.", "danger")
        return redirect(url_for("cults.detalhes", culto_id=arquivo.culto_id))
    return send_file(path, mimetype="video/mp4", as_attachment=False)


@processing_bp.route("/videos/<int:video_id>")
@login_required
def baixar_video(video_id):
    video = db.get_or_404(VideoGerado, video_id)
    from app.services.storage import get_storage

    storage = get_storage()
    try:
        path = storage.absolute_path(video.caminho)
    except RuntimeError:
        flash("O video nao esta disponivel no armazenamento configurado.", "danger")
        return redirect(url_for("processing.videos"))
    if not path.is_file():
        flash("Arquivo fisico nao encontrado.", "danger")
        return redirect(url_for("processing.videos"))
    filename = secure_filename(video.corte.titulo) or f"corte-{video.id}"
    return send_file(
        path,
        mimetype="video/mp4",
        as_attachment=True,
        download_name=f"{filename}.mp4",
    )
