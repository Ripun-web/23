"""Request authentication: dashboard sessions (cookie + CSRF) or API keys (bearer)."""
from __future__ import annotations

import hmac
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import config
from .database import get_db
from .models import AuthSession, Setting
from .security import api_limiter, token_hash
from .services.settings import get_int
from .timeutil import utcnow


@dataclass
class Principal:
    kind: str  # "session" or "apikey"
    session: AuthSession | None = None


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def current_session(request: Request, db: Session) -> AuthSession | None:
    token = request.cookies.get(config.SESSION_COOKIE)
    if not token:
        return None
    row = db.scalar(select(AuthSession).where(AuthSession.token_hash == token_hash(token)))
    if row is None or row.expires_at < utcnow():
        return None
    return row


def authenticate(request: Request, db: Session) -> Principal:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        key = header[7:].strip()
        stored = db.get(Setting, "api_key_hash")
        if key and stored and stored.value and hmac.compare_digest(token_hash(key), stored.value):
            request.state.auth_kind = "apikey"
            return Principal("apikey")
        request.state.auth_kind = "apikey-invalid"
        raise HTTPException(401, "Invalid API key")
    row = current_session(request, db)
    if row is not None:
        request.state.auth_kind = "session"
        return Principal("session", row)
    request.state.auth_kind = "none"
    raise HTTPException(401, "Authentication required")


def require_auth(request: Request, db: Session = Depends(get_db)) -> Principal:
    principal = authenticate(request, db)
    limit = get_int(db, "api_rate_limit_per_minute")
    if request.url.path.startswith("/api/") and not api_limiter.hit(
        f"{client_ip(request)}|{principal.kind}", limit, 60
    ):
        raise HTTPException(429, "Rate limit exceeded. Slow down and retry shortly.")
    return principal


def require_session(request: Request, db: Session = Depends(get_db)) -> Principal:
    principal = require_auth(request, db)
    if principal.kind != "session":
        raise HTTPException(403, "This endpoint needs a dashboard session")
    return principal


def require_write(request: Request, principal: Principal = Depends(require_auth)) -> Principal:
    """Mutations from a browser session must carry the CSRF token. API keys are not CSRF-prone."""
    if principal.kind == "session":
        sent = request.headers.get("x-csrf-token", "")
        if not sent or not hmac.compare_digest(sent, principal.session.csrf_token):
            raise HTTPException(403, "CSRF token missing or invalid")
    return principal


def require_session_write(request: Request, principal: Principal = Depends(require_session)) -> Principal:
    sent = request.headers.get("x-csrf-token", "")
    if not sent or not hmac.compare_digest(sent, principal.session.csrf_token):
        raise HTTPException(403, "CSRF token missing or invalid")
    return principal
