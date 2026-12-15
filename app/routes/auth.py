from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import config
from ..database import get_db
from ..deps import Principal, client_ip, current_session, require_session_write
from ..models import AdminUser, AuthSession
from ..security import hash_secret, login_limiter, new_token, token_hash, verify_secret
from ..services.activity import log_event
from ..timeutil import utcnow

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginIn(BaseModel):
    pin: str = Field(min_length=4, max_length=32)


class ChangePinIn(BaseModel):
    current_pin: str = Field(min_length=4, max_length=32)
    new_pin: str = Field(min_length=8, max_length=32)


def _set_session_cookie(response: JSONResponse, request: Request, token: str) -> None:
    secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(
        config.SESSION_COOKIE,
        token,
        max_age=config.SESSION_TTL_SECONDS,
        httponly=True,
        secure=secure,
        samesite="strict",
        path="/",
    )


@router.post("/login")
def login(payload: LoginIn, request: Request, db: Session = Depends(get_db)):
    ip = client_ip(request)
    window = config.LOGIN_WINDOW_SECONDS
    if login_limiter.is_limited(ip, config.LOGIN_MAX_FAILURES, window):
        raise HTTPException(429, "Too many failed attempts. Try again in 15 minutes.")
    admin = db.scalar(select(AdminUser).limit(1))
    if admin is None or not verify_secret(payload.pin.strip(), admin.pin_hash):
        login_limiter.record(ip, window)
        log_event("auth", f"failed dashboard login from {ip}", "warning")
        raise HTTPException(401, "Invalid PIN")

    login_limiter.clear(ip)
    token = new_token()
    db.add(
        AuthSession(
            token_hash=token_hash(token),
            csrf_token=new_token(),
            ip=ip,
            user_agent=request.headers.get("user-agent", "")[:200],
            expires_at=utcnow() + timedelta(seconds=config.SESSION_TTL_SECONDS),
        )
    )
    db.commit()
    response = JSONResponse({"ok": True, "redirect": "/app"})
    _set_session_cookie(response, request, token)
    log_event("auth", f"dashboard login from {ip}")
    return response


@router.post("/logout")
def logout(request: Request, principal: Principal = Depends(require_session_write), db: Session = Depends(get_db)):
    db.execute(delete(AuthSession).where(AuthSession.id == principal.session.id))
    db.commit()
    response = JSONResponse({"ok": True})
    response.delete_cookie(config.SESSION_COOKIE, path="/")
    log_event("auth", "dashboard logout")
    return response


@router.get("/me")
def me(request: Request, db: Session = Depends(get_db)):
    row = current_session(request, db)
    return {"authenticated": row is not None, "csrf_token": row.csrf_token if row else None}


@router.post("/change-pin")
def change_pin(
    payload: ChangePinIn,
    principal: Principal = Depends(require_session_write),
    db: Session = Depends(get_db),
):
    admin = db.scalar(select(AdminUser).limit(1))
    if admin is None or not verify_secret(payload.current_pin.strip(), admin.pin_hash):
        raise HTTPException(401, "Current PIN is incorrect")
    new_pin = payload.new_pin.strip()
    if not new_pin.isalnum():
        raise HTTPException(422, "New PIN must be letters and digits only")
    admin.pin_hash = hash_secret(new_pin)
    db.execute(delete(AuthSession).where(AuthSession.id != principal.session.id))
    db.commit()
    log_event("auth", "admin PIN changed; other sessions signed out", "warning")
    return {"ok": True}
