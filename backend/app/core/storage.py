from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import closing
import logging
import mimetypes
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import BinaryIO

from app.core.config import get_settings

logger = logging.getLogger(__name__)


class StorageBackend(ABC):
    @abstractmethod
    def save(self, key: str, data: bytes) -> None: ...

    @abstractmethod
    def open(self, key: str) -> BinaryIO: ...

    @abstractmethod
    def read(self, key: str) -> bytes: ...

    @abstractmethod
    def delete(self, key: str) -> None: ...

    @abstractmethod
    def exists(self, key: str) -> bool: ...

    @abstractmethod
    def health(self) -> tuple[bool, str]: ...


class LocalStorage(StorageBackend):
    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir.resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str, *, create_parent: bool = False) -> Path:
        if not key or "\x00" in key:
            raise ValueError("Invalid storage key")
        safe = Path(key)
        if safe.is_absolute() or ".." in safe.parts:
            raise ValueError("Invalid storage key")
        resolved = (self.base_dir / safe).resolve()
        if resolved == self.base_dir or not resolved.is_relative_to(self.base_dir):
            raise ValueError("Invalid storage key")
        if create_parent:
            resolved.parent.mkdir(parents=True, exist_ok=True)
        return resolved

    def save(self, key: str, data: bytes) -> None:
        path = self._path(key, create_parent=True)
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=path.parent,
                prefix=f".{path.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_path = tmp.name
                tmp.write(data)
                tmp.flush()
            os.replace(tmp_path, path)
            tmp_path = None
        finally:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def open(self, key: str) -> BinaryIO:
        return self._path(key).open("rb")

    def read(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def exists(self, key: str) -> bool:
        return self._path(key).exists()

    def health(self) -> tuple[bool, str]:
        return self.base_dir.exists(), str(self.base_dir)


class S3Storage(StorageBackend):
    """S3-compatible storage (AWS S3, Cloudflare R2, Backblaze B2, MinIO)."""

    def __init__(self) -> None:
        import boto3
        from botocore.config import Config

        settings = get_settings()
        self.bucket = (settings.s3_bucket or "").strip()
        self.endpoint_url = (settings.s3_endpoint_url or "").strip() or None
        self.region = (settings.s3_region or "").strip() or "us-east-1"
        self._health_lock = threading.Lock()
        self._health_cache: tuple[float, tuple[bool, str]] | None = None
        self.client = boto3.client(
            "s3",
            endpoint_url=self.endpoint_url,
            aws_access_key_id=(settings.s3_access_key_id or "").strip() or None,
            aws_secret_access_key=(settings.s3_secret_access_key or "").strip() or None,
            region_name=self.region,
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                connect_timeout=5,
                read_timeout=15,
                max_pool_connections=25,
                retries={"max_attempts": 2, "mode": "standard"},
            ),
        )

    @staticmethod
    def _is_not_found(exc: Exception) -> bool:
        response = getattr(exc, "response", None) or {}
        error = response.get("Error") or {}
        meta = response.get("ResponseMetadata") or {}
        code = str(error.get("Code") or "")
        status = meta.get("HTTPStatusCode")
        return status == 404 or code in {"404", "NoSuchBucket", "NoSuchKey", "NotFound"}

    def ensure_bucket(self) -> None:
        from botocore.exceptions import ClientError

        try:
            self.client.head_bucket(Bucket=self.bucket)
        except ClientError as exc:
            if not self._is_not_found(exc):
                raise
            kwargs: dict[str, object] = {"Bucket": self.bucket}
            if not self.endpoint_url and self.region != "us-east-1":
                kwargs["CreateBucketConfiguration"] = {"LocationConstraint": self.region}
            self.client.create_bucket(**kwargs)

    def save(self, key: str, data: bytes) -> None:
        from botocore.exceptions import ClientError

        content_type = mimetypes.guess_type(key)[0] or "application/octet-stream"
        try:
            self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)
        except ClientError as exc:
            if not self._is_not_found(exc):
                raise
            self.ensure_bucket()
            self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)

    def open(self, key: str) -> BinaryIO:  # type: ignore[override]
        response = self.client.get_object(Bucket=self.bucket, Key=key)
        return response["Body"]

    def read(self, key: str) -> bytes:
        response = self.client.get_object(Bucket=self.bucket, Key=key)
        with closing(response["Body"]) as body:
            return body.read()

    def delete(self, key: str) -> None:
        try:
            self.client.delete_object(Bucket=self.bucket, Key=key)
        except Exception:
            logger.warning("Failed to delete object '%s' from s3://%s", key, self.bucket, exc_info=True)

    def exists(self, key: str) -> bool:
        from botocore.exceptions import ClientError

        try:
            self.client.head_object(Bucket=self.bucket, Key=key)
            return True
        except ClientError as exc:
            if self._is_not_found(exc):
                return False
            raise

    def health(self) -> tuple[bool, str]:
        now = time.monotonic()
        with self._health_lock:
            if self._health_cache is not None and now - self._health_cache[0] < 60.0:
                return self._health_cache[1]
        try:
            self.client.head_bucket(Bucket=self.bucket)
            result = (True, f"s3://{self.bucket}")
        except Exception as exc:  # pragma: no cover - infra dependent
            result = (False, str(exc))
        with self._health_lock:
            self._health_cache = (time.monotonic(), result)
        return result


_storage: StorageBackend | None = None
_storage_lock = threading.Lock()


def get_storage() -> StorageBackend:
    global _storage
    if _storage is None:
        with _storage_lock:
            if _storage is None:
                settings = get_settings()
                if settings.storage_backend.lower() == "s3":
                    _storage = S3Storage()
                else:
                    _storage = LocalStorage(settings.upload_path)
    return _storage
