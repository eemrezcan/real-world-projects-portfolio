from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime
from pathlib import Path
from typing import IO
from urllib.parse import urlparse

from fastapi import UploadFile

from app.settings import settings

logger = logging.getLogger(__name__)

ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
MAX_UPLOAD_BYTES = 100 * 1024 * 1024


def _safe_media_root() -> Path:
    root = Path(settings.media_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _normalize_media_path(url: str) -> str | None:
    if not url:
        return None
    if url.startswith("/media/"):
        return url
    parsed = urlparse(url)
    if parsed.path.startswith("/media/"):
        return parsed.path
    return None


def extract_uuid_from_local_media_url(url: str) -> str | None:
    path = _normalize_media_path(url)
    if not path:
        return None
    name = Path(path).name
    stem = name.split(".")[0]
    try:
        return str(uuid.UUID(stem))
    except ValueError:
        return None


def delete_local_media(url: str | None) -> None:
    if not url:
        return
    path = _normalize_media_path(url)
    if not path:
        return

    relative = path[len("/media/") :]
    media_root = _safe_media_root()
    target = (media_root / relative).resolve()

    if not str(target).startswith(str(media_root)):
        logger.warning("Refusing to delete outside media root: %s", target)
        return

    try:
        if target.exists():
            target.unlink()
        else:
            logger.info("Media file not found: %s", target)
    except Exception:
        logger.exception("Failed to delete media file: %s", target)


def _build_public_url(relative_path: str) -> str:
    base = settings.app_base_url
    if base:
        return f"{base.rstrip('/')}/{relative_path.lstrip('/')}"
    return f"/{relative_path.lstrip('/')}"


def save_upload(upload_file: UploadFile) -> tuple[str, str]:
    filename = upload_file.filename or ""
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError("invalid_extension")

    file_uuid = str(uuid.uuid4())
    now = datetime.utcnow()
    subdir = f"{now.year:04d}/{now.month:02d}"
    relative = f"media/{subdir}/{file_uuid}{ext}"

    media_root = _safe_media_root()
    target_dir = media_root / subdir
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / f"{file_uuid}{ext}"

    bytes_written = 0
    try:
        with open(target_path, "wb") as out:
            while True:
                chunk = upload_file.file.read(1024 * 1024)
                if not chunk:
                    break
                bytes_written += len(chunk)
                if bytes_written > MAX_UPLOAD_BYTES:
                    raise ValueError("file_too_large")
                out.write(chunk)
    except ValueError:
        if target_path.exists():
            target_path.unlink(missing_ok=True)
        raise
    except Exception:
        if target_path.exists():
            target_path.unlink(missing_ok=True)
        logger.exception("Failed to save upload")
        raise

    public_url = _build_public_url(relative)
    return file_uuid, public_url
