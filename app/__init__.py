from flask import Flask

from config import Config, validate_runtime_config
from extensions import csrf, db, limiter, migrate


def create_app(config_object=None):
    app = Flask(__name__)
    app.config.from_object(config_object or Config)
    app.config["MAX_CONTENT_LENGTH"] = app.config["MAX_UPLOAD_SIZE_MB"] * 1024 * 1024
    validate_runtime_config(app.config)

    db.init_app(app)
    migrate.init_app(app, db)
    csrf.init_app(app)
    limiter.init_app(app)

    with app.app_context():
        from app import models  # noqa: F401

    from app.routes.auth import auth_bp
    from app.routes.main import main_bp
    from app.routes.cults import cults_bp
    from app.routes.processing import processing_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(main_bp)
    app.register_blueprint(cults_bp)
    app.register_blueprint(processing_bp)

    @app.cli.command("dispatch-pending")
    def dispatch_pending():
        from app.services.outbox import dispatch_pending_tasks, recover_stale_tasks

        recovered = recover_stale_tasks()
        dispatched = dispatch_pending_tasks()
        print(f"Recovered {recovered} task(s); dispatched {dispatched} task(s).")

    @app.errorhandler(413)
    def request_too_large(error):
        from flask import flash, redirect, request

        flash("O arquivo excede o limite permitido.", "danger")
        return redirect(request.referrer or "/")

    return app
