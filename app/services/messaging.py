"""Outbound message queue: validation, consent gates, duplicate prevention, history."""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .. import config
from ..models import Message
from ..timeutil import iso, utcnow
from .contacts import REASON_TEXT, messaging_status
from .phone import normalize_phone
from .settings import get_int

ACTIVE_STATUSES = ("queued", "sending", "sent", "delivered")
MAX_ATTEMPTS = 3


class MessagingError(Exception):
    def __init__(self, message: str, status_code: int = 400, code: str = "bad_request"):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


def normalize_or_raise(raw: str) -> str:
    try:
        return normalize_phone(raw)
    except ValueError as exc:
        raise MessagingError(str(exc), 422, "invalid_phone") from None


def check_allowed(db: Session, phone: str) -> None:
    allowed, reason = messaging_status(db, phone)
    if not allowed:
        raise MessagingError(REASON_TEXT[reason], 403, reason)


def check_duplicate(db: Session, phone: str, kind: str, body: str, force: bool) -> None:
    if force:
        return
    window = get_int(db, "duplicate_window_seconds")
    if window <= 0:
        return
    cutoff = utcnow() - timedelta(seconds=window)
    duplicate = db.scalar(
        select(Message.id)
        .where(
            Message.phone == phone,
            Message.kind == kind,
            Message.body == body,
            Message.status.in_(ACTIVE_STATUSES),
            Message.created_at >= cutoff,
        )
        .limit(1)
    )
    if duplicate is not None:
        raise MessagingError(
            "An identical message to this number was queued or sent recently. Send with force=true to override.",
            409,
            "duplicate",
        )


def enqueue_raw(
    db: Session,
    phone: str,
    kind: str,
    body: str,
    payload: str | None,
    source: str,
    media_path: str | None = None,
    media_name: str | None = None,
) -> Message:
    msg = Message(
        direction="out",
        phone=phone,
        kind=kind,
        body=body,
        payload=payload,
        media_path=media_path,
        media_name=media_name,
        status="queued",
        source=source[:40],
        scheduled_at=utcnow(),
    )
    db.add(msg)
    db.commit()
    db.refresh(msg)
    return msg


def enqueue_text(db: Session, phone_raw: str, body: str, source: str, force: bool = False) -> Message:
    phone = normalize_or_raise(phone_raw)
    body = (body or "").strip()
    if not body or len(body) > 4096:
        raise MessagingError("Message must be 1 to 4096 characters", 422, "invalid_message")
    check_allowed(db, phone)
    check_duplicate(db, phone, "text", body, force)
    return enqueue_raw(db, phone, "text", body, body, source)


def enqueue_media(
    db: Session,
    phone_raw: str,
    kind: str,
    stored_name: str,
    display_name: str,
    caption: str,
    source: str,
    force: bool = False,
) -> Message:
    phone = normalize_or_raise(phone_raw)
    caption = (caption or "").strip()[:1024]
    check_allowed(db, phone)
    check_duplicate(db, phone, kind, f"{display_name}|{caption}", force)
    return enqueue_raw(
        db, phone, kind, caption, None, source, media_path=stored_name, media_name=display_name
    )


def resolve_media_path(stored_name: str) -> Path:
    base = config.UPLOAD_DIR.resolve()
    candidate = (base / stored_name).resolve()
    if candidate.parent != base or not candidate.is_file():
        raise MessagingError("Media file is missing", 410, "media_missing")
    return candidate


def recover_stuck_messages(db: Session) -> None:
    """Messages left in 'sending' by a crash go back to the queue."""
    db.execute(update(Message).where(Message.status == "sending").values(status="queued"))
    db.commit()


def message_view(msg: Message) -> dict:
    return {
        "id": msg.id,
        "direction": msg.direction,
        "phone": msg.phone,
        "kind": msg.kind,
        "body": msg.body,
        "media_name": msg.media_name,
        "status": msg.status,
        "error": msg.error,
        "attempts": msg.attempts,
        "source": msg.source,
        "created_at": iso(msg.created_at),
        "sent_at": iso(msg.sent_at),
    }
