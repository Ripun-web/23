"""Background worker that drains the outbound queue at a configured pace."""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select

from ..database import SessionLocal
from ..models import Message
from ..timeutil import utcnow
from ..whatsapp.manager import SendResult
from .activity import log_event
from .contacts import REASON_TEXT, messaging_status
from .messaging import MAX_ATTEMPTS, resolve_media_path
from .settings import get_int

logger = logging.getLogger("rbwm.queue")
IDLE_SECONDS = 2


async def process_next(manager) -> bool:
    """Send at most one queued message. Returns True when a message was handled."""
    if not manager.is_connected():
        return False

    with SessionLocal() as db:
        msg = db.scalar(
            select(Message)
            .where(Message.status == "queued", Message.scheduled_at <= utcnow())
            .order_by(Message.id)
            .limit(1)
        )
        if msg is None:
            return False
        allowed, reason = messaging_status(db, msg.phone)
        if not allowed:
            msg.status = "blocked"
            msg.error = REASON_TEXT[reason]
            msg.payload = None
            db.commit()
            log_event("messaging", f"message {msg.id} blocked: {reason}", "warning")
            return True
        msg.status = "sending"
        db.commit()
        job = {
            "id": msg.id,
            "kind": msg.kind,
            "phone": msg.phone,
            "text": msg.payload or msg.body,
            "media_path": msg.media_path,
            "caption": msg.body,
        }

    try:
        if job["kind"] in ("text", "otp"):
            result = await manager.send_text(job["phone"], job["text"] or "")
        else:
            path: Path = resolve_media_path(job["media_path"])
            result = await manager.send_media(job["phone"], path, job["kind"], job["caption"])
    except Exception as exc:  # never leave a message stuck in 'sending'
        result = SendResult(False, error=f"{type(exc).__name__}: {str(exc)[:200]}", retryable=False)

    with SessionLocal() as db:
        msg = db.get(Message, job["id"])
        if msg is None:
            return True
        msg.attempts += 1
        if result.ok:
            msg.status = result.status or "sent"
            msg.sent_at = utcnow()
            msg.error = None
            msg.payload = None
        else:
            msg.error = result.error[:500]
            if result.retryable and msg.attempts < MAX_ATTEMPTS:
                msg.status = "queued"
                msg.scheduled_at = utcnow() + timedelta(seconds=60)
            else:
                msg.status = "failed"
                msg.payload = None
        msg.updated_at = utcnow()
        db.commit()
        final_status = msg.status
    level = "info" if result.ok else "warning"
    log_event("messaging", f"message {job['id']} {final_status}" + ("" if result.ok else f": {result.error}"), level)
    return True


async def run_queue_worker(manager, stop: asyncio.Event) -> None:
    while not stop.is_set():
        handled = False
        try:
            handled = await process_next(manager)
        except Exception:
            logger.exception("queue worker iteration failed")
        if handled:
            with SessionLocal() as db:
                wait = get_int(db, "message_delay_seconds")
        else:
            wait = IDLE_SECONDS
        try:
            await asyncio.wait_for(stop.wait(), timeout=wait)
        except asyncio.TimeoutError:
            pass
