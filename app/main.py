"""RB WHATSAPP MANAGER - application factory and lifecycle."""
from __future__ import annotations

import asyncio
import logging
import sys
import time
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles


from . import config
from .bootstrap import ensure_admin
from .database import SessionLocal, init_db
from .deps import client_ip, current_session
from .models import ApiLog
from .routes import api, auth, pages
from .services import messaging
from .services.activity import log_event
from .services.messaging import MessagingError
from .services.queue_worker import run_queue_worker
from .timeutil import utcnow
from .whatsapp.manager import WhatsAppManager


def _configure_logging() -> None:
    config.ensure_directories()
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger("rbwm")
    if not root.handlers:
        root.addHandler(handler)
    root.setLevel(logging.INFO)
    logging.getLogger("rbwm.whatsapp").setLevel(logging.INFO)


_configure_logging()
logger = logging.getLogger("rbwm")


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.ensure_directories()
    config.load_or_create_secrets()
    init_db()
    pin = ensure_admin()
    if pin:
        bar = "=" * 60
        logger.warning(bar)
        logger.warning("FIRST BOOT: admin login PIN is %s", pin)
        logger.warning("Save it now. It is stored only as a hash and will not be shown again.")
        logger.warning(bar)
    with SessionLocal() as db:
        messaging.recover_stuck_messages(db)

    manager = WhatsAppManager(on_event=log_event)
    app.state.wa = manager
    stop = asyncio.Event()
    await manager.start()
    worker = asyncio.create_task(run_queue_worker(manager, stop), name="queue-worker")
    log_event("system", f"{config.APP_NAME} {config.APP_VERSION} started")
    try:
        yield
    finally:
        stop.set()
        with suppress(asyncio.TimeoutError, asyncio.CancelledError):
            await asyncio.wait_for(worker, timeout=5)
        worker.cancel()
        await manager.stop()
        log_event("system", "shutdown complete")


app = FastAPI(
    title=config.APP_NAME,
    version=config.APP_VERSION,
    description=(
        "Consent-based WhatsApp management API by RB Developments. "
        "Browser-based WhatsApp Web connection is UNOFFICIAL and may break or be restricted by WhatsApp."
    ),
    lifespan=lifespan,
    docs_url="/api/docs",
    redoc_url=None,
    openapi_url="/api/openapi.json",
)

app.mount("/static", StaticFiles(directory=str(config.BASE_DIR / "app" / "static")), name="static")
app.include_router(pages.router)
app.include_router(auth.router)
app.include_router(api.router)


@app.middleware("http")
async def security_and_request_log(request: Request, call_next):
    started = time.perf_counter()
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; "
        "connect-src 'self' ws: wss:; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    )
    if request.url.path.startswith("/api/"):
        try:
            with SessionLocal() as db:
                db.add(
                    ApiLog(
                        method=request.method,
                        path=request.url.path[:200],
                        status=response.status_code,
                        client=client_ip(request)[:64],
                        duration_ms=(time.perf_counter() - started) * 1000,
                        auth_kind=getattr(request.state, "auth_kind", "none"),
                        created_at=utcnow(),
                    )
                )
                db.commit()
        except Exception:
            logger.exception("could not write API log")
    return response


@app.exception_handler(MessagingError)
async def messaging_error_handler(request: Request, exc: MessagingError):
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.message, "code": exc.code})


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    problems = [f"{'.'.join(str(p) for p in err.get('loc', [])[1:])}: {err.get('msg')}" for err in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": "; ".join(problems)[:500], "code": "validation_error"})


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception):
    logger.exception("unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Internal server error", "code": "internal_error"})


@app.websocket("/ws/status")
async def status_socket(websocket: WebSocket):
    """Pushes connection and queue status every 2 seconds to an authenticated dashboard session."""
    from .database import SessionLocal as Session_

    with Session_() as db:
        if current_session(websocket, db) is None:
            await websocket.close(code=4401)
            return
    await websocket.accept()
    try:
        while True:
            with Session_() as db:
                from .routes.api import _queue_counts

                payload = {
                    "connection": websocket.app.state.wa.snapshot(),
                    "queue": _queue_counts(db),
                    "time": utcnow().isoformat(),
                }
            await websocket.send_json(payload)
            await asyncio.sleep(2)
    except WebSocketDisconnect:
        return
    except Exception:
        logger.exception("status socket closed")
        return
