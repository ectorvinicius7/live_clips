import os
from pathlib import Path

from dotenv import load_dotenv


load_dotenv()


class Config:
    BASE_DIR = Path(__file__).resolve().parent
    APP_ENV = os.getenv("APP_ENV", "development").lower()
    SECRET_KEY = os.getenv("SECRET_KEY")
    SQLALCHEMY_DATABASE_URI = os.getenv("DATABASE_URL", "sqlite:///churchclips.db")
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0")
    CELERY_RESULT_BACKEND = os.getenv("CELERY_RESULT_BACKEND", "redis://localhost:6379/0")
    CELERY_TASK_IGNORE_RESULT = True
    ADMIN_USERNAME = os.getenv("ADMIN_USERNAME")
    ADMIN_PASSWORD_HASH = os.getenv("ADMIN_PASSWORD_HASH")
    RATELIMIT_STORAGE_URI = os.getenv("RATELIMIT_STORAGE_URI", "memory://")
    RATELIMIT_HEADERS_ENABLED = True
    SESSION_COOKIE_SECURE = APP_ENV == "production"
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    PERMANENT_SESSION_LIFETIME = 3600
    WTF_CSRF_ENABLED = True
    WTF_CSRF_TIME_LIMIT = 3600
    YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY")
    AI_PROVIDER = os.getenv("AI_PROVIDER", "openai")
    AI_API_KEY = os.getenv("AI_API_KEY")
    AI_API_URL = os.getenv("AI_API_URL", "https://api.openai.com/v1/chat/completions")
    AI_MODEL = os.getenv("AI_MODEL", "gpt-4o-mini")
    WHISPER_MODEL = os.getenv("WHISPER_MODEL", "small")
    MAX_UPLOAD_SIZE_MB = int(os.getenv("MAX_UPLOAD_SIZE_MB", "500"))
    STORAGE_BACKEND = os.getenv("STORAGE_BACKEND", "local")
    LOCAL_STORAGE_PATH = os.getenv("LOCAL_STORAGE_PATH", str(BASE_DIR / "storage"))
    R2_ENDPOINT_URL = os.getenv("R2_ENDPOINT_URL")
    R2_ACCESS_KEY_ID = os.getenv("R2_ACCESS_KEY_ID")
    R2_SECRET_ACCESS_KEY = os.getenv("R2_SECRET_ACCESS_KEY")
    R2_BUCKET = os.getenv("R2_BUCKET")
    TASK_OUTBOX_STALE_AFTER_SECONDS = int(os.getenv("TASK_OUTBOX_STALE_AFTER_SECONDS", "21600"))


class TestConfig(Config):
    TESTING = True
    APP_ENV = "testing"
    SECRET_KEY = "test-only-secret-key-not-for-production-123456"
    ADMIN_USERNAME = "test-admin"
    from werkzeug.security import generate_password_hash

    ADMIN_PASSWORD_HASH = generate_password_hash("test-password")
    RATELIMIT_STORAGE_URI = "memory://"
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    CELERY_BROKER_URL = "memory://"
    CELERY_RESULT_BACKEND = "cache+memory://"


def validate_runtime_config(config):
    from werkzeug.security import check_password_hash

    secret_key = config.get("SECRET_KEY")
    if not isinstance(secret_key, str) or len(secret_key) < 32:
        raise RuntimeError("SECRET_KEY deve ser configurada com pelo menos 32 caracteres.")

    username = config.get("ADMIN_USERNAME")
    password_hash = config.get("ADMIN_PASSWORD_HASH")
    if not isinstance(username, str) or not username.strip():
        raise RuntimeError("ADMIN_USERNAME deve ser configurado.")
    if not isinstance(password_hash, str) or not password_hash.strip():
        raise RuntimeError("ADMIN_PASSWORD_HASH deve conter o hash da senha administrativa.")
    try:
        check_password_hash(password_hash, "configuration-validation")
    except (ValueError, TypeError) as exc:
        raise RuntimeError("ADMIN_PASSWORD_HASH possui formato invalido.") from exc

    if config.get("APP_ENV") == "production":
        if not config.get("SESSION_COOKIE_SECURE"):
            raise RuntimeError("SESSION_COOKIE_SECURE deve estar ativo em producao.")
        if config.get("RATELIMIT_STORAGE_URI", "memory://").startswith("memory://"):
            raise RuntimeError("Configure um armazenamento compartilhado de rate limit em producao.")
    elif config.get("APP_ENV") not in {"development", "testing"}:
        raise RuntimeError("APP_ENV deve ser development, testing ou production.")
