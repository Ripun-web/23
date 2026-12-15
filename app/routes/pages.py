from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from .. import config
from ..database import get_db
from ..deps import current_session

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory=str(config.BASE_DIR / "app" / "templates"))

SECTIONS = [
    ("overview", "Overview", "dashboard"),
    ("connection", "WhatsApp Connection", "link"),
    ("send", "Send Message", "send"),
    ("media", "Send Media", "image"),
    ("contacts", "Contacts", "users"),
    ("csv", "CSV Import", "upload"),
    ("history", "Message History", "history"),
    ("otp", "OTP Manager", "key"),
    ("apidocs", "API Documentation", "book"),
    ("explorer", "API Explorer", "terminal"),
    ("activity", "Activity Logs", "list"),
    ("settings", "Settings", "sliders"),
    ("security", "Security", "shield"),
    ("health", "System Health", "pulse"),
]


@router.get("/")
def root(request: Request, db: Session = Depends(get_db)):
    if current_session(request, db) is not None:
        return RedirectResponse("/app", status_code=303)
    return RedirectResponse("/login", status_code=303)


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, db: Session = Depends(get_db)):
    if current_session(request, db) is not None:
        return RedirectResponse("/app", status_code=303)
    return templates.TemplateResponse(request, "login.html", {"app_name": config.APP_NAME, "powered_by": config.POWERED_BY, "version": config.APP_VERSION})


@router.get("/app", response_class=HTMLResponse)
def dashboard(request: Request, db: Session = Depends(get_db)):
    row = current_session(request, db)
    if row is None:
        return RedirectResponse("/login", status_code=303)
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {
            "app_name": config.APP_NAME,
            "powered_by": config.POWERED_BY,
            "version": config.APP_VERSION,
            "csrf_token": row.csrf_token,
            "sections": SECTIONS,
        },
    )
