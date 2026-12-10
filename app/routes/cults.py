from datetime import datetime

from flask import Blueprint, flash, redirect, render_template, request, url_for

from app.models import Arquivo, Culto
from app.routes.auth import login_required
from app.services.culto_service import CultoDeletionError, delete_culto
from app.services.youtube import YouTubeService
from extensions import db


cults_bp = Blueprint("cults", __name__, url_prefix="/cultos")


@cults_bp.route("/novo", methods=["GET", "POST"])
@login_required
def novo():
    youtube = YouTubeService()
    metadata = None
    if request.method == "POST":
        url = request.form.get("youtube_url", "").strip()
        titulo = request.form.get("titulo", "").strip()
        pregador = request.form.get("pregador", "").strip() or None
        data_culto = request.form.get("data_culto", "").strip()

        video_id = youtube.extract_video_id(url)
        if url and not video_id:
            flash("Informe um link valido do YouTube.", "danger")
            return render_template("culto_form.html", metadata=None)

        if video_id:
            metadata = youtube.get_metadata(video_id)
            if titulo == "":
                titulo = metadata["titulo"] if metadata else ""
            if data_culto == "" and metadata and metadata["data_publicacao"]:
                data_culto = metadata["data_publicacao"].isoformat()

        if not titulo:
            flash("O titulo do culto e obrigatorio.", "danger")
            return render_template("culto_form.html", metadata=metadata)

        existing = Culto.query.filter_by(youtube_video_id=video_id).first() if video_id else None
        if existing:
            flash("Este culto ja esta cadastrado.", "warning")
            return redirect(url_for("cults.detalhes", culto_id=existing.id))

        parsed_date = None
        if data_culto:
            try:
                parsed_date = datetime.strptime(data_culto, "%Y-%m-%d").date()
            except ValueError:
                flash("Data do culto invalida.", "danger")
                return render_template("culto_form.html", metadata=metadata)

        culto = Culto(
            youtube_video_id=video_id,
            titulo=titulo,
            pregador=pregador,
            data_culto=parsed_date,
        )
        db.session.add(culto)
        db.session.commit()
        flash("Culto cadastrado com sucesso.", "success")
        return redirect(url_for("cults.detalhes", culto_id=culto.id))

    return render_template("culto_form.html", metadata=metadata)


@cults_bp.route("/<int:culto_id>")
@login_required
def detalhes(culto_id):
    culto = db.get_or_404(Culto, culto_id)
    return render_template("culto_detail.html", culto=culto)


@cults_bp.route("/<int:culto_id>/excluir", methods=["POST"])
@login_required
def excluir(culto_id):
    culto = db.get_or_404(Culto, culto_id)
    titulo = culto.titulo
    try:
        files_removed = delete_culto(culto.id)
    except CultoDeletionError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("cults.detalhes", culto_id=culto.id))

    if files_removed:
        flash(f"Culto '{titulo}' e todos os dados associados foram removidos.", "success")
    else:
        flash(
            f"Culto '{titulo}' foi removido, mas alguns arquivos armazenados nao puderam ser apagados.",
            "warning",
        )
    return redirect(url_for("main.dashboard"))
