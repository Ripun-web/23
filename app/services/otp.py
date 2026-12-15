"""One-time codes: consent-gated delivery, cooldowns, hourly limits, attempt limits."""
from __future__ import annotations

import math
import secrets
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Message, OtpRecord
from ..security import keyed_code_hash
from ..timeutil import iso, utcnow
from .. import config
from .messaging import MessagingError, check_allowed, enqueue_raw, normalize_or_raise
from .settings import get_int

REDACTED_BODY = "[OTP message - code redacted]"


def request_otp(db: Session, phone_raw: str, purpose: str, source: str) -> dict:
    phone = normalize_or_raise(phone_raw)
    purpose = (purpose or "verification").strip()[:40] or "verification"
    check_allowed(db, phone)

    cooldown = get_int(db, "otp_cooldown_seconds")
    last = db.scalar(
        select(OtpRecord).where(OtpRecord.phone == phone).order_by(OtpRecord.id.desc()).limit(1)
    )
    if last is not None:
        elapsed = (utcnow() - last.created_at).total_seconds()
        if elapsed < cooldown:
            wait = math.ceil(cooldown - elapsed)
            raise MessagingError(f"Wait {wait} seconds before requesting another code.", 429, "cooldown")

    hourly = get_int(db, "otp_hourly_limit")
    recent = db.scalar(
        select(func.count())
        .select_from(OtpRecord)
        .where(OtpRecord.phone == phone, OtpRecord.created_at >= utcnow() - timedelta(hours=1))
    )
    if (recent or 0) >= hourly:
        raise MessagingError("Hourly code limit reached for this number.", 429, "hourly_limit")

    code = f"{secrets.randbelow(10**6):06d}"
    expiry = get_int(db, "otp_expiry_seconds")
    record = OtpRecord(
        phone=phone,
        purpose=purpose,
        code_hash=keyed_code_hash(config.session_secret(), phone, code),
        expires_at=utcnow() + timedelta(seconds=expiry),
        attempts=0,
        consumed=False,
    )
    db.add(record)
    db.flush()
    payload = (
        f"Your verification code is {code}. It expires in {max(1, expiry // 60)} minute(s). "
        "Never share this code with anyone."
    )
    message = enqueue_raw(db, phone, "otp", REDACTED_BODY, payload, source)
    record.message_id = message.id
    db.commit()
    return {
        "otp_id": record.id,
        "phone": phone,
        "purpose": purpose,
        "expires_at": iso(record.expires_at),
        "message_id": message.id,
        "delivery_status": message.status,
    }


def verify_otp(db: Session, phone_raw: str, code: str, purpose: str) -> dict:
    phone = normalize_or_raise(phone_raw)
    purpose = (purpose or "verification").strip()[:40] or "verification"
    record = db.scalar(
        select(OtpRecord)
        .where(OtpRecord.phone == phone, OtpRecord.purpose == purpose, OtpRecord.consumed.is_(False))
        .order_by(OtpRecord.id.desc())
        .limit(1)
    )
    if record is None:
        return {"valid": False, "reason": "no_active_code"}
    if record.expires_at < utcnow():
        return {"valid": False, "reason": "expired"}
    max_attempts = get_int(db, "otp_max_attempts")
    if record.attempts >= max_attempts:
        return {"valid": False, "reason": "too_many_attempts"}

    record.attempts += 1
    expected = keyed_code_hash(config.session_secret(), phone, (code or "").strip())
    if secrets.compare_digest(expected, record.code_hash):
        record.consumed = True
        db.commit()
        return {"valid": True, "reason": "ok"}
    db.commit()
    return {
        "valid": False,
        "reason": "incorrect_code",
        "attempts_left": max(0, max_attempts - record.attempts),
    }


def otp_view(db: Session, record: OtpRecord) -> dict:
    delivery = None
    if record.message_id is not None:
        message = db.get(Message, record.message_id)
        delivery = message.status if message else None
    return {
        "id": record.id,
        "phone": record.phone,
        "purpose": record.purpose,
        "attempts": record.attempts,
        "consumed": record.consumed,
        "expires_at": iso(record.expires_at),
        "created_at": iso(record.created_at),
        "delivery_status": delivery,
    }
