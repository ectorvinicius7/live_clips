from flask import Blueprint, current_app, g, redirect, render_template, request, session, url_for
from flask_wtf.csrf import generate_csrf
from werkzeug.security import check_password_hash
from urllib.parse import urlsplit

from extensions import limiter


auth_bp = Blueprint("auth", __name__)


def login_required(view):
    from functools import wraps

    @wraps(view)
    def protected(*args, **kwargs):
        if not session.get("authenticated"):
            return redirect(url_for("auth.login", next=request.path))
        return view(*args, **kwargs)

    return protected


@auth_bp.route("/login", methods=["GET", "POST"])
@limiter.limit("5 per minute; 20 per hour", methods=["POST"])
def login():
    error = None
    if request.method == "POST":
        username = request.form.get("username", "")
        password = request.form.get("password", "")
        configured_username = current_app.config["ADMIN_USERNAME"]
        password_hash = current_app.config["ADMIN_PASSWORD_HASH"]
        password_matches = check_password_hash(password_hash, password)
        if username == configured_username and password_matches:
            session.clear()
            session["authenticated"] = True
            session.permanent = True
            g.pop(current_app.config.get("WTF_CSRF_FIELD_NAME", "csrf_token"), None)
            generate_csrf()
            next_path = request.args.get("next", "")
            if (
                next_path.startswith("/")
                and not next_path.startswith("//")
                and "\\" not in next_path
            ):
                parsed = urlsplit(next_path)
                if not parsed.netloc:
                    return redirect(next_path)
            return redirect(url_for("main.dashboard"))
        error = "Usuario ou senha invalidos."
    return render_template("login.html", error=error)


@auth_bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("auth.login"))
