"""Where uploaded bytes live.

Every private upload in Nhaav — KYC/verification documents, company brochures
and payment receipts — is stored through this module and read back only through
an endpoint that re-checks authorization. Nothing here is a public URL.

Two backends:

``local``
    A directory on this machine (``UPLOAD_DIR``). Fine for development and for
    a single host that mounts a persistent volume.

``s3``
    Any S3-compatible bucket: Supabase Storage, AWS S3, Cloudflare R2, MinIO.
    This is the ONLY backend allowed in production, because a container's
    filesystem is thrown away on every redeploy — taking every uploaded KYC
    document with it.

Keys, not paths
---------------
The database stores a *storage key* such as
``documents/<user-id>/<uuid4>.pdf`` — never a filesystem path and never the
name the user uploaded. Keys are generated server-side (so two people
uploading ``invoice.pdf`` cannot collide) and validated on every read (so a
crafted value cannot traverse out of the bucket root). Rows written before
this module existed hold filesystem paths; :func:`read_stored` still reads
those, so an upgrade does not orphan existing files.
"""
from __future__ import annotations

import os
import re
import tempfile
import uuid
from contextlib import contextmanager
from typing import Iterator

from fastapi import HTTPException, status

from app.config import settings


class StorageError(Exception):
    """The storage backend could not satisfy the request.

    Carries no path or bucket detail to the client: routers translate it into a
    generic 500 so an operator-only failure never leaks storage layout.
    """


# A key is one or more slash-separated segments of safe characters. No leading
# slash, no empty segment, no '.'/'..', no drive letters or backslashes.
_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9._-]+$")

_MEDIA_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "doc": "application/msword",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "tif": "image/tiff",
    "tiff": "image/tiff",
    "txt": "text/plain",
    "csv": "text/csv",
}

# Which sniffed signature family each declared extension must belong to.
# Aliases collapse to the one extension the platform stores and serves.
_CANONICAL_EXTENSION = {
    "jpeg": "jpg",
    "tiff": "tif",
}
_SIGNATURE_FAMILY = {
    "pdf": ".pdf",
    "jpg": ".jpg",
    "jpeg": ".jpg",
    "png": ".png",
    "webp": ".webp",
    "tif": ".tif",
    "tiff": ".tif",
    "docx": ".zip",
    "xlsx": ".zip",
    "doc": ".doc",
    "txt": ".txt",
    "csv": ".txt",
}


# --------------------------------------------------------------------- keys
def is_safe_storage_key(key: str | None) -> bool:
    """True only for a relative, normalized, slash-separated object key."""
    if not key or not isinstance(key, str):
        return False
    if key.startswith("/") or "\\" in key or ":" in key:
        return False
    segments = key.split("/")
    if any(segment in ("", ".", "..") for segment in segments):
        return False
    return all(_SAFE_SEGMENT.match(segment) for segment in segments)


def generate_storage_key(prefix: str, owner_id, extension: str) -> str:
    """A server-generated key: ``<prefix>/<owner>/<uuid4><ext>``.

    The uploaded filename never appears in it, so it cannot be used to smuggle
    markup, probe for a known file, or collide with another upload.
    ``extension`` is accepted with or without its leading dot.
    """
    ext = (extension or "").lower()
    if ext and not ext.startswith("."):
        ext = f".{ext}"
    return f"{prefix}/{owner_id}/{uuid.uuid4()}{ext}"


# --------------------------------------------------------------- validation
def media_type_for(extension: str) -> str:
    """Response Content-Type for a stored extension (never the browser's)."""
    return _MEDIA_TYPES.get((extension or "").lower().lstrip("."), "application/octet-stream")


def sniff_type(data: bytes) -> str | None:
    """The signature family of ``data`` by magic bytes, or None if unknown.

    Returns a dotted extension where one exists (``.jpg`` for JPEG, ``.zip``
    for the OOXML container) and a family name otherwise.
    """
    if not data:
        return None
    head = data[:4096]
    if b"%PDF-" in head[:1024]:
        return ".pdf"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return ".webp"
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return ".tif"
    if head.startswith(b"PK\x03\x04"):
        return ".zip"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return ".doc"
    # No magic number exists for plain text; accept it only if it really is
    # UTF-8 without NUL bytes.
    if b"\x00" not in head:
        try:
            head.decode("utf-8")
            return ".txt"
        except UnicodeDecodeError:
            return None
    return None


def validate_upload(filename: str | None, data: bytes) -> str:
    """Validate an upload and return its canonical extension (no dot).

    Raises 415 for a type this platform does not accept or a payload whose
    bytes contradict its extension, and 400 for an empty file.
    """
    name = os.path.basename((filename or "").replace("\\", "/")).strip()
    extension = os.path.splitext(name)[1].lower().lstrip(".")
    allowed = {
        item.strip().lower()
        for item in settings.DOCUMENT_UPLOAD_ALLOWED_EXTENSIONS.split(",")
        if item.strip()
    }
    if not name or not extension or extension not in allowed:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=(
                "Unsupported file type. Allowed types: "
                + ", ".join(sorted(allowed))
            ),
        )
    if not data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The uploaded file is empty.",
        )

    actual = sniff_type(data)
    expected = _SIGNATURE_FAMILY.get(extension)
    if expected is None or actual != expected:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="The file content does not match its type.",
        )
    return "." + _CANONICAL_EXTENSION.get(extension, extension)


# ---------------------------------------------------------------- backends
class LocalStorageBackend:
    """Filesystem storage under ``UPLOAD_DIR`` (or an explicit root)."""

    def __init__(self, root: str | None = None):
        self._explicit_root = root

    def _root(self) -> str:
        return os.path.abspath(self._explicit_root or settings.UPLOAD_DIR)

    def _path(self, key: str) -> str:
        if not is_safe_storage_key(key):
            raise StorageError("unsafe storage key")
        root = self._root()
        path = os.path.abspath(os.path.join(root, *key.split("/")))
        if path != root and not path.startswith(root + os.sep):
            raise StorageError("unsafe storage key")
        return path

    def save(self, key: str, data: bytes) -> None:
        path = self._path(key)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            # Write beside the target and rename, so a crash mid-write can
            # never leave a truncated object under the real key.
            tmp = f"{path}.part"
            with open(tmp, "wb") as handle:
                handle.write(data)
            os.replace(tmp, path)
        except OSError as exc:
            raise StorageError("could not store object") from exc

    def read(self, key: str) -> bytes:
        path = self._path(key)
        try:
            with open(path, "rb") as handle:
                return handle.read()
        except OSError as exc:
            raise StorageError("stored object not found") from exc

    def exists(self, key: str) -> bool:
        try:
            return os.path.isfile(self._path(key))
        except StorageError:
            return False

    def delete(self, key: str) -> None:
        path = self._path(key)
        try:
            os.remove(path)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise StorageError("could not delete object") from exc

    @contextmanager
    def local_path(self, key: str) -> Iterator[str]:
        """A readable filesystem path (parsers need one). No copy for local."""
        yield self._path(key)


def _get_boto3():
    """Imported lazily: the local backend must work without the SDK installed."""
    import boto3  # noqa: PLC0415 - deliberate optional dependency

    return boto3


class S3StorageBackend:
    """S3-compatible object storage (Supabase Storage, S3, R2, MinIO)."""

    def __init__(self):
        self.bucket = settings.S3_BUCKET
        self._client = None

    def _s3(self):
        if self._client is None:
            kwargs = {
                "region_name": settings.S3_REGION or "us-east-1",
                "aws_access_key_id": settings.S3_ACCESS_KEY_ID or None,
                "aws_secret_access_key": settings.S3_SECRET_ACCESS_KEY or None,
            }
            if settings.S3_ENDPOINT_URL:
                kwargs["endpoint_url"] = settings.S3_ENDPOINT_URL
            self._client = _get_boto3().client("s3", **kwargs)
        return self._client

    def _key(self, key: str) -> str:
        if not is_safe_storage_key(key):
            raise StorageError("unsafe storage key")
        prefix = settings.S3_PREFIX
        return f"{prefix}/{key}" if prefix else key

    def save(self, key: str, data: bytes) -> None:
        try:
            self._s3().put_object(Bucket=self.bucket, Key=self._key(key), Body=data)
        except StorageError:
            raise
        except Exception as exc:  # boto3 raises provider-specific error types
            raise StorageError("could not store object") from exc

    def read(self, key: str) -> bytes:
        try:
            response = self._s3().get_object(Bucket=self.bucket, Key=self._key(key))
            return response["Body"].read()
        except StorageError:
            raise
        except Exception as exc:
            raise StorageError("stored object not found") from exc

    def exists(self, key: str) -> bool:
        try:
            self._s3().head_object(Bucket=self.bucket, Key=self._key(key))
            return True
        except StorageError:
            return False
        except Exception:
            return False

    def delete(self, key: str) -> None:
        try:
            self._s3().delete_object(Bucket=self.bucket, Key=self._key(key))
        except StorageError:
            raise
        except Exception as exc:
            raise StorageError("could not delete object") from exc

    @contextmanager
    def local_path(self, key: str) -> Iterator[str]:
        """Parsers need a local file: fetch it, then always clean it up."""
        payload = self.read(key)
        handle = tempfile.NamedTemporaryFile(
            delete=False, suffix=os.path.splitext(key)[1] or ".bin"
        )
        try:
            handle.write(payload)
            handle.close()
            yield handle.name
        finally:
            try:
                os.unlink(handle.name)
            except OSError:
                pass


_backend = None


def get_storage_backend():
    """The configured backend (one per process)."""
    global _backend
    if _backend is None:
        if settings.STORAGE_BACKEND == "s3":
            _backend = S3StorageBackend()
        elif settings.STORAGE_BACKEND == "local":
            _backend = LocalStorageBackend()
        else:
            raise StorageError("unknown storage backend")
    return _backend


def reset_storage_backend_cache() -> None:
    """Drop the cached backend after a configuration change (tests, ops)."""
    global _backend
    _backend = None


# ------------------------------------------------------- reference helpers
def read_stored(reference: str | None) -> bytes:
    """Read a stored object by key, or by a legacy filesystem path.

    Rows written before the storage subsystem existed hold a path. Trying the
    backend first (and then the path) keeps those readable after an upgrade.
    """
    if not reference:
        raise StorageError("no stored reference")
    if is_safe_storage_key(reference):
        try:
            return get_storage_backend().read(reference)
        except StorageError:
            pass
    if os.path.isfile(reference):
        try:
            with open(reference, "rb") as handle:
                return handle.read()
        except OSError as exc:
            raise StorageError("stored object not found") from exc
    raise StorageError("stored object not found")


def exists_stored(reference: str | None) -> bool:
    if not reference:
        return False
    if is_safe_storage_key(reference) and get_storage_backend().exists(reference):
        return True
    return os.path.isfile(reference)


def delete_stored(reference: str | None) -> None:
    """Best-effort delete of a key or a legacy path."""
    if not reference:
        return
    if is_safe_storage_key(reference):
        try:
            get_storage_backend().delete(reference)
        except StorageError:
            pass
    if os.path.isfile(reference):
        try:
            os.remove(reference)
        except OSError:
            pass
