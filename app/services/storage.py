from abc import ABC, abstractmethod
from pathlib import Path
import shutil
from urllib.parse import quote

from flask import current_app, url_for


class StorageBackend(ABC):
    @property
    def supports_prefix_deletion(self):
        return True

    @abstractmethod
    def save(self, relative_path, source):
        raise NotImplementedError

    @abstractmethod
    def delete_prefix(self, prefix):
        raise NotImplementedError

    @abstractmethod
    def exists(self, relative_path):
        raise NotImplementedError

    @abstractmethod
    def absolute_path(self, relative_path):
        raise NotImplementedError


class LocalStorage(StorageBackend):
    def __init__(self, base_path):
        self.base_path = Path(base_path).resolve()
        self.base_path.mkdir(parents=True, exist_ok=True)

    def _safe_path(self, relative_path):
        relative = Path(relative_path)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Caminho de armazenamento invalido")
        target = (self.base_path / relative).resolve()
        if self.base_path not in target.parents and target != self.base_path:
            raise ValueError("Caminho de armazenamento invalido")
        return target

    def save(self, relative_path, source):
        target = self._safe_path(relative_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        if hasattr(source, "read"):
            with open(target, "wb") as output:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    output.write(chunk)
        else:
            target.write_bytes(source)
        return relative_path

    def delete_prefix(self, prefix):
        relative = Path(prefix)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Caminho de armazenamento invalido")
        target = self.base_path / relative
        current = self.base_path
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                if current == target:
                    current.unlink()
                    return
                raise ValueError("Caminho de armazenamento invalido")
        target = self._safe_path(prefix)
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()

    def exists(self, relative_path):
        return self._safe_path(relative_path).is_file()

    def absolute_path(self, relative_path):
        return self._safe_path(relative_path)


class S3CompatibleStorage(StorageBackend):
    def __init__(self, endpoint, access_key, secret_key, bucket):
        if not all((endpoint, access_key, secret_key, bucket)):
            raise RuntimeError(
                "O armazenamento R2/S3 nao esta configurado. "
                "Defina R2_ENDPOINT_URL, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY e R2_BUCKET."
            )
        self.endpoint = endpoint
        self.bucket = bucket

    @property
    def supports_prefix_deletion(self):
        return False

    def save(self, relative_path, source):
        raise NotImplementedError("Implemente a integracao R2 usando boto3 antes do envio.")

    def delete_prefix(self, prefix):
        del prefix
        raise NotImplementedError("Implemente a exclusao de arquivos R2 antes de remover cultos.")

    def exists(self, relative_path):
        raise NotImplementedError("Implemente a integracao R2 usando boto3 antes da consulta.")

    def absolute_path(self, relative_path):
        raise RuntimeError("Arquivos em R2 devem ser obtidos por download temporario.")


def get_storage():
    backend = current_app.config["STORAGE_BACKEND"].lower()
    if backend == "local":
        return LocalStorage(current_app.config["LOCAL_STORAGE_PATH"])
    if backend in {"r2", "s3"}:
        return S3CompatibleStorage(
            current_app.config["R2_ENDPOINT_URL"],
            current_app.config["R2_ACCESS_KEY_ID"],
            current_app.config["R2_SECRET_ACCESS_KEY"],
            current_app.config["R2_BUCKET"],
        )
    raise RuntimeError(f"Backend de armazenamento desconhecido: {backend}")
