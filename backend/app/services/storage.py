"""Local filesystem storage for uploads (swap for S3/GCS in production behind the same interface)."""

import hashlib
import os
import uuid
from dataclasses import dataclass
from pathlib import Path

from fastapi import UploadFile

from app.core.config import settings

CHUNK = 1024 * 1024


class FileTooLargeError(Exception):
    pass


@dataclass
class StoredFile:
    path: Path
    size: int
    sha256: str


def _owner_dir(owner_id: uuid.UUID) -> Path:
    d = settings.storage_dir / "uploads" / str(owner_id)
    d.mkdir(parents=True, exist_ok=True, mode=0o750)
    return d


async def save_upload(upload: UploadFile, owner_id: uuid.UUID, ext: str) -> StoredFile:
    """Stream an upload to disk under a random name, enforcing the size cap and hashing on the fly."""
    target = _owner_dir(owner_id) / f"{uuid.uuid4().hex}{ext.lower()}"
    h = hashlib.sha256()
    size = 0
    try:
        with open(target, "wb") as out:
            while chunk := await upload.read(CHUNK):
                size += len(chunk)
                if size > settings.max_upload_bytes:
                    raise FileTooLargeError(f"File exceeds the {settings.max_upload_mb} MB limit")
                h.update(chunk)
                out.write(chunk)
        os.chmod(target, 0o640)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return StoredFile(path=target, size=size, sha256=h.hexdigest())


def resolve_stored(path: str) -> Path:
    """Resolve a stored path and make sure it stays inside the storage root (path traversal guard)."""
    p = Path(path).resolve()
    root = settings.storage_dir.resolve()
    if root not in p.parents:
        raise PermissionError("Stored path escapes the storage directory")
    return p


def delete_stored(path: str) -> None:
    try:
        resolve_stored(path).unlink(missing_ok=True)
    except PermissionError:
        pass


def find_orphans() -> list[Path]:
    """Upload files that no Document row references (e.g. a crash between saving and committing)."""
    from sqlalchemy import select

    from app.db.session import sync_session
    from app.models import Document

    root = settings.storage_dir / "uploads"
    if not root.exists():
        return []
    with sync_session() as s:
        known = {str(resolve_stored(p)) for p in s.scalars(select(Document.stored_path))}
    return sorted(f for f in root.rglob("*") if f.is_file() and str(f.resolve()) not in known)
