from flask import Blueprint, render_template

from app.models import Culto, Corte, Processamento
from app.routes.auth import login_required
from extensions import db


main_bp = Blueprint("main", __name__)


@main_bp.route("/")
@login_required
def dashboard():
    cultos = Culto.query.order_by(Culto.data_culto.desc(), Culto.criado_em.desc()).all()
    processamentos = Processamento.query.order_by(Processamento.criado_em.desc()).limit(8).all()
    cortes_aprovados = Corte.query.filter_by(status="aprovado").count()
    ultimos_cortes_aprovados = (
        Corte.query.filter_by(status="aprovado")
        .order_by(Corte.criado_em.desc())
        .limit(8)
        .all()
    )
    return render_template(
        "dashboard.html",
        cultos=cultos,
        processamentos=processamentos,
        cortes_aprovados=cortes_aprovados,
        ultimos_cortes_aprovados=ultimos_cortes_aprovados,
    )
