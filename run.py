from app import create_app


app = create_app()


if __name__ == "__main__":
    if app.config["APP_ENV"] == "production":
        raise RuntimeError("Use Gunicorn para executar live_clips em producao.")
    app.run(debug=app.config["APP_ENV"] == "development")
