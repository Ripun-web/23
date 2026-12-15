"""Media upload validation: extension allow-list, magic bytes, size limits, private storage."""
from __future__ import annotations

import re
import secrets
from pathlib import Path

from fastapi import UploadFile

from .. import config

MB = 1024 * 1024
CHUNK = 64 * 1024
KIND_LIMITS = {"image": 16 * MB, "document": 64 * MB, "audio": 64 * MB, "video": 64 * MB}
EXT_KIND = {
    ".jpg": "image", ".jpeg": "image", ".png": "image", ".webp": "image", ".gif": "image",
    ".pdf": "document", ".docx": "document", ".xlsx": "document",
    ".mp3": "audio", ".ogg": "audio", ".m4a": "audio", ".wav": "audio",
    ".mp4": "video", ".3gp": "video",
}
_STORED = re.compile(r"[a-f0-9]{32}\.[a-z0-9]{2,4}")


class UploadError(ValueError):
    pass


def _magic_ok(ext: str, head: bytes) -> bool:
    if ext in (".jpg", ".jpeg"):
        return head.startswith(b"\xff\xd8\xff")
    if ext == ".png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if ext == ".gif":
        return head.startswith((b"GIF87a", b"GIF89a"))
    if ext == ".webp":
        return head[0:4] == b"RIFF" and head[8:12] == b"WEBP"
    if ext == ".pdf":
        return head.startswith(b"%PDF-")
    if ext in (".docx", ".xlsx"):
        return head.startswith(b"PK\x03\x04")
    if ext == ".mp3":
        return head.startswith((b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"))
    if ext == ".ogg":
        return head.startswith(b"OggS")
    if ext == ".wav":
        return head[0:4] == b"RIFF" and head[8:12] == b"WAVE"
    if ext in (".mp4", ".m4a", ".3gp"):
        return head[4:8] == b"ftyp"
    return False


def safe_display_name(name: str | None) -> str:
    base = Path(name or "file").name
    cleaned = re.sub(r"[^A-Za-z0-9._ -]", "_", base)[:120].strip(" .")
    return cleaned or "file"


async def save_upload(file: UploadFile) -> dict:
    display = safe_display_name(file.filename)
    ext = Path(display).suffix.lower()
    if ext not in EXT_KIND:
        raise UploadError("File type is not allowed")
    kind = EXT_KIND[ext]
    limit = KIND_LIMITS[kind]
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    incoming = config.UPLOAD_DIR / f".incoming-{secrets.token_hex(8)}"
    size = 0
    head = b""
    try:
        with incoming.open("wb") as out:
            while True:
                chunk = await file.read(CHUNK)
                if not chunk:
                    break
                size += len(chunk)
                if size > limit:
                    raise UploadError(f"File is larger than {limit // MB} MB")
                if len(head) < 16:
                    head = (head + chunk)[:16]
                out.write(chunk)
        if size == 0:
            raise UploadError("File is empty")
        if not _magic_ok(ext, head):
            raise UploadError("File content does not match its extension")
        stored = f"{secrets.token_hex(16)}{ext}"
        incoming.replace(config.UPLOAD_DIR / stored)
    except BaseException:
        incoming.unlink(missing_ok=True)
        raise
    return {"kind": kind, "stored_name": stored, "display_name": display, "size": size}


def resolve_stored(stored_name: str) -> Path:
    if not _STORED.fullmatch(stored_name or ""):
        raise UploadError("Invalid media reference")
    base = config.UPLOAD_DIR.resolve()
    candidate = (base / stored_name).resolve()
    if candidate.parent != base or not candidate.is_file():
        raise UploadError("Media file is missing")
    return candidate
