from __future__ import annotations

import logging

from ..database import SessionLocal
from ..models import ActivityLog

logger = logging.getLogger("rbwm")
_LEVELS = {"info", "warning", "error"}


def log_event(category: str, message: str, level: str = "info") -> None:
    level = level if level in _LEVELS else "info"
    try:
        with SessionLocal() as db:
            db.add(ActivityLog(level=level, category=category[:40], message=message[:2000]))
            db.commit()
    except Exception:  # logging must never break the request that triggered it
        logger.exception("could not persist activity log entry")
    line = "[%s] %s", category, message
    if level == "error":
        logger.error(*line)
    elif level == "warning":
        logger.warning(*line)
    else:
        logger.info(*line)
