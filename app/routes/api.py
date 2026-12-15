"""REST API. Public: health and version only. Everything else requires a session or an API key."""
from __future__ import annotations

import secrets
import shutil
import time

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from .. import config
from ..database import get_db
from ..deps import Principal, require_auth, require_session, require_session_write, require_write
from ..models import ActivityLog, ApiLog, Contact, Message, OtpRecord, Setting
from ..security import token_hash
from ..services import contacts as contact_service
from ..services import messaging, otp as otp_service
from ..services.activity import log_event
from ..services.settings import all_settings, update_settings
from ..services.uploads import UploadError, safe_display_name, save_upload
from ..timeutil import iso, utcnow

router = APIRouter(prefix="/api", tags=["api"])
START_TIME = time.monotonic()


class SendTextIn(BaseModel):
    phone: str = Field(min_length=5, max_length=24)
    message: str = Field(min_length=1, max_length=4096)
    force: bool = False


class OtpSendIn(BaseModel):
    phone: str = Field(min_length=5, max_length=24)
    purpose: str = Field(default="verification", max_length=40)


class OtpVerifyIn(BaseModel):
    phone: str = Field(min_length=5, max_length=24)
    code: str = Field(min_length=4, max_length=12)
    purpose: str = Field(default="verification", max_length=40)


class ContactIn(BaseModel):
    phone: str = Field(min_length=5, max_length=24)
    name: str = Field(default="", max_length=120)
    tags: str = Field(default="", max_length=200)


class ConsentIn(BaseModel):
    phone: str = Field(min_length=5, max_length=24)
    granted: bool
    source: str = Field(default="dashboard", max_length=120)


class OptOutIn(BaseModel):
    phone: str = Field(min_length=5, max_length=24)
    reason: str = Field(default="", max_length=200)


def _wa(request: Request):
    return request.app.state.wa


def _validation_error(exc: ValueError) -> HTTPException:
    return HTTPException(422, str(exc))


# ----- public -----------------------------------------------------------------

@router.get("/health")
def health(db: Session = Depends(get_db)):
    try:
        db.execute(text("select 1"))
        database = "ok"
    except Exception:
        database = "error"
    return {
        "status": "ok" if database == "ok" else "degraded",
        "database": database,
        "app": config.APP_NAME,
        "version": config.APP_VERSION,
        "time": iso(utcnow()),
    }


@router.get("/version")
def version():
    return {"name": config.APP_NAME, "version": config.APP_VERSION, "powered_by": config.POWERED_BY}


# ----- status and connection --------------------------------------------------

def _queue_counts(db: Session) -> dict:
    rows = db.execute(select(Message.status, func.count()).group_by(Message.status)).all()
    counts = {status: total for status, total in rows}
    return {key: counts.get(key, 0) for key in ("queued", "sending", "sent", "delivered", "failed", "blocked")}


@router.get("/status")
def status(request: Request, principal: Principal = Depends(require_auth), db: Session = Depends(get_db)):
    contacts = db.scalar(select(func.count()).select_from(Contact)) or 0
    messageable = sum(
        1 for c in db.scalars(select(Contact)).all() if contact_service.messaging_status(db, c.phone)[0]
    )
    since = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    today = db.scalar(select(func.count()).select_from(Message).where(Message.created_at >= since)) or 0
    return {
        "app": config.APP_NAME,
        "version": config.APP_VERSION,
        "uptime_seconds": int(time.monotonic() - START_TIME),
        "connection": _wa(request).snapshot(),
        "queue": _queue_counts(db),
        "contacts": contacts,
        "messageable_contacts": messageable,
        "messages_today": today,
    }


@router.get("/connection")
def connection(request: Request, principal: Principal = Depends(require_auth)):
    return _wa(request).snapshot()


@router.post("/connection/refresh")
def connection_refresh(request: Request, principal: Principal = Depends(require_write)):
    _wa(request).refresh()
    log_event("whatsapp", "QR refresh requested from dashboard")
    return {"ok": True, "connection": _wa(request).snapshot()}


@router.post("/connection/logout")
async def connection_logout(request: Request, principal: Principal = Depends(require_session_write)):
    await _wa(request).logout()
    log_event("whatsapp", "local WhatsApp session cleared by operator", "warning")
    return {"ok": True, "connection": _wa(request).snapshot()}


# ----- messages ---------------------------------------------------------------

@router.post("/message/send", status_code=202)
def send_message(payload: SendTextIn, principal: Principal = Depends(require_write), db: Session = Depends(get_db)):
    try:
        msg = messaging.enqueue_text(db, payload.phone, payload.message, principal.kind, payload.force)
    except messaging.MessagingError:
        raise
    return {"queued": True, "message": messaging.message_view(msg)}


@router.post("/message/media", status_code=202)
async def send_media(
    phone: str = Form(..., min_length=5, max_length=24),
    caption: str = Form(default="", max_length=1024),
    force: bool = Form(default=False),
    file: UploadFile = File(...),
    principal: Principal = Depends(require_write),
    db: Session = Depends(get_db),
):
    try:
        saved = await save_upload(file)
    except UploadError as exc:
        raise HTTPException(422, str(exc)) from None
    try:
        msg = messaging.enqueue_media(
            db, phone, saved["kind"], saved["stored_name"], saved["display_name"], caption, principal.kind, force
        )
    except messaging.MessagingError as exc:
        (config.UPLOAD_DIR / saved["stored_name"]).unlink(missing_ok=True)
        raise HTTPException(exc.status_code, {"message": exc.message, "code": exc.code}) from None
    return {"queued": True, "message": messaging.message_view(msg)}


@router.post("/message/location")
def send_location(principal: Principal = Depends(require_write)):
    raise HTTPException(
        501,
        {
            "message": "Location messages are not available through the browser connection in this build.",
            "code": "not_implemented",
        },
    )


@router.get("/messages")
def list_messages(
    status: str | None = Query(default=None, max_length=20),
    phone: str | None = Query(default=None, max_length=24),
    limit: int = Query(default=100, ge=1, le=500),
    principal: Principal = Depends(require_auth),
    db: Session = Depends(get_db),
):
    stmt = select(Message).order_by(Message.id.desc()).limit(limit)
    if status:
        stmt = stmt.where(Message.status == status)
    if phone:
        stmt = stmt.where(Message.phone == "".join(ch for ch in phone if ch.isdigit()))
    return {"items": [messaging.message_view(m) for m in db.scalars(stmt).all()]}


# ----- OTP --------------------------------------------------------------------

@router.post("/otp/send", status_code=202)
def otp_send(payload: OtpSendIn, principal: Principal = Depends(require_write), db: Session = Depends(get_db)):
    try:
        return otp_service.request_otp(db, payload.phone, payload.purpose, principal.kind)
    except messaging.MessagingError:
        raise


@router.post("/otp/verify")
def otp_verify(payload: OtpVerifyIn, principal: Principal = Depends(require_write), db: Session = Depends(get_db)):
    try:
        return otp_service.verify_otp(db, payload.phone, payload.code, payload.purpose)
    except messaging.MessagingError:
        raise


@router.get("/otp")
def otp_list(
    limit: int = Query(default=100, ge=1, le=500),
    principal: Principal = Depends(require_auth),
    db: Session = Depends(get_db),
):
    records = db.scalars(select(OtpRecord).order_by(OtpRecord.id.desc()).limit(limit)).all()
    return {"items": [otp_service.otp_view(db, r) for r in records]}


# ----- contacts ---------------------------------------------------------------

@router.get("/contacts")
def list_contacts(
    search: str | None = Query(default=None, max_length=60),
    limit: int = Query(default=200, ge=1, le=1000),
    principal: Principal = Depends(require_auth),
    db: Session = Depends(get_db),
):
    stmt = select(Contact).order_by(Contact.id.desc()).limit(limit)
    if search:
        like = f"%{search.strip()}%"
        stmt = stmt.where((Contact.name.like(like)) | (Contact.phone.like(like)) | (Contact.tags.like(like)))
    return {"items": [contact_service.contact_view(db, c) for c in db.scalars(stmt).all()]}


@router.post("/contacts", status_code=201)
def upsert_contact(payload: ContactIn, principal: Principal = Depends(require_write), db: Session = Depends(get_db)):
    try:
        phone = messaging.normalize_or_raise(payload.phone)
    except messaging.MessagingError:
        raise
    contact, created = contact_service.upsert_contact(db, phone, payload.name.strip(), payload.tags.strip())
    db.commit()
    return {"created": created, "contact": contact_service.contact_view(db, contact)}


@router.post("/contacts/import")
async def import_contacts(
    file: UploadFile = File(...),
    principal: Principal = Depends(require_write),
    db: Session = Depends(get_db),
):
    raw = await file.read(config.MAX_CSV_BYTES + 1)
    if len(raw) > config.MAX_CSV_BYTES:
        raise HTTPException(413, "CSV is larger than 2 MB")
    if not raw:
        raise HTTPException(422, "CSV is empty")
    try:
        summary = contact_service.import_csv(db, raw, safe_display_name(file.filename))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    log_event("contacts", f"CSV import: {summary['created']} created, {summary['updated']} updated")
    return summary


@router.post("/contacts/consent", status_code=201)
def record_consent(payload: ConsentIn, principal: Principal = Depends(require_write), db: Session = Depends(get_db)):
    try:
        phone = messaging.normalize_or_raise(payload.phone)
        contact_service.record_consent(db, phone, payload.granted, payload.source)
    except messaging.MessagingError:
        raise
    except ValueError as exc:
        raise _validation_error(exc) from None
    db.commit()
    return {"phone": phone, "granted": payload.granted, "messageable": contact_service.messaging_status(db, phone)[0]}


@router.post("/contacts/optout", status_code=201)
def opt_out(payload: OptOutIn, principal: Principal = Depends(require_write), db: Session = Depends(get_db)):
    try:
        phone = messaging.normalize_or_raise(payload.phone)
    except messaging.MessagingError:
        raise
    contact_service.add_opt_out(db, phone, payload.reason.strip())
    db.commit()
    log_event("contacts", f"opt-out recorded for {phone[-4:].rjust(len(phone), '*')}")
    return {"phone": phone, "opted_out": True}


# ----- logs, settings, security, health (dashboard only) ----------------------

@router.get("/logs")
def activity_logs(
    limit: int = Query(default=200, ge=1, le=1000),
    category: str | None = Query(default=None, max_length=40),
    principal: Principal = Depends(require_session),
    db: Session = Depends(get_db),
):
    stmt = select(ActivityLog).order_by(ActivityLog.id.desc()).limit(limit)
    if category:
        stmt = stmt.where(ActivityLog.category == category)
    rows = db.scalars(stmt).all()
    return {
        "items": [
            {"id": r.id, "level": r.level, "category": r.category, "message": r.message, "created_at": iso(r.created_at)}
            for r in rows
        ]
    }


@router.get("/api-logs")
def api_logs(
    limit: int = Query(default=200, ge=1, le=1000),
    principal: Principal = Depends(require_session),
    db: Session = Depends(get_db),
):
    rows = db.scalars(select(ApiLog).order_by(ApiLog.id.desc()).limit(limit)).all()
    return {
        "items": [
            {
                "method": r.method,
                "path": r.path,
                "status": r.status,
                "client": r.client,
                "duration_ms": round(r.duration_ms, 1),
                "auth_kind": r.auth_kind,
                "created_at": iso(r.created_at),
            }
            for r in rows
        ]
    }


@router.get("/settings")
def get_settings(principal: Principal = Depends(require_session), db: Session = Depends(get_db)):
    return all_settings(db)


@router.put("/settings")
def put_settings(payload: dict, principal: Principal = Depends(require_session_write), db: Session = Depends(get_db)):
    try:
        updated = update_settings(db, payload)
    except ValueError as exc:
        raise _validation_error(exc) from None
    log_event("settings", "operator updated settings")
    return updated


@router.post("/security/rotate-api-key")
def rotate_api_key(principal: Principal = Depends(require_session_write), db: Session = Depends(get_db)):
    key = "rbwm_" + secrets.token_urlsafe(32)
    row = db.get(Setting, "api_key_hash")
    value = token_hash(key)
    if row is None:
        db.add(Setting(key="api_key_hash", value=value))
    else:
        row.value = value
    db.commit()
    log_event("security", "API key rotated", "warning")
    return {"api_key": key, "note": "Shown once. Store it now; it cannot be displayed again."}


@router.get("/system/health")
def system_health(request: Request, principal: Principal = Depends(require_session), db: Session = Depends(get_db)):
    try:
        db.execute(text("select 1"))
        database = "ok"
    except Exception:
        database = "error"
    usage = shutil.disk_usage(config.DATA_DIR)
    return {
        "database": database,
        "app_version": config.APP_VERSION,
        "disk_free_mb": usage.free // (1024 * 1024),
        "disk_total_mb": usage.total // (1024 * 1024),
        "uptime_seconds": int(time.monotonic() - START_TIME),
        "queue": _queue_counts(db),
        "whatsapp": _wa(request).snapshot()["status"],
        "browser_enabled": config.WA_BROWSER_ENABLED,
    }
