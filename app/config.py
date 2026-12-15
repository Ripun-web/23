"""Runtime configuration.

Everything here is derived automatically. Nothing needs to be edited by hand:
directories are created on boot, and the session secret is generated once and
persisted in the data directory.
"""
from __future__ import annotations

import json
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path

APP_NAME = "RB WHATSAPP MANAGER"
APP_VERSION = "1.0.0"
POWERED_BY = "RB Developments"

BASE_DIR = Path(__file__).resolve().parent.parent


def _pick_data_dir() -> Path:
    explicit = os.environ.get("RB_DATA_DIR")
    if explicit:
        return Path(explicit).resolve()
    if Path("/data").is_dir() and os.access("/data", os.W_OK):
        return Path("/data")
    return BASE_DIR / "data"


DATA_DIR = _pick_data_dir()
UPLOAD_DIR = DATA_DIR / "uploads"
PROFILE_DIR = DATA_DIR / "wa-profile"
LOG_DIR = DATA_DIR / "logs"
DB_PATH = DATA_DIR / "rb_whatsapp.sqlite3"
SECRETS_PATH = DATA_DIR / "secrets.json"

SESSION_COOKIE = "rbwm_session"
SESSION_TTL_SECONDS = 8 * 60 * 60
LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_SECONDS = 15 * 60

MAX_CSV_BYTES = 2 * 1024 * 1024
MAX_CSV_ROWS = 5000

WA_BROWSER_ENABLED = os.environ.get("RB_WA_BROWSER", "1") != "0"
WA_URL = "https://web.whatsapp.com/"

_secrets_cache: dict | None = None


def port() -> int:
    return int(os.environ.get("PORT", "8000"))


def ensure_directories() -> None:
    for path in (DATA_DIR, UPLOAD_DIR, PROFILE_DIR, LOG_DIR):
        path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(DATA_DIR, 0o700)
    except OSError:
        pass


def load_or_create_secrets() -> dict:
    """Return persisted secrets, generating them on first boot."""
    global _secrets_cache
    if _secrets_cache is not None:
        return _secrets_cache
    if SECRETS_PATH.exists():
        _secrets_cache = json.loads(SECRETS_PATH.read_text(encoding="utf-8"))
        return _secrets_cache
    data = {
        "session_secret": secrets.token_urlsafe(48),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    tmp = SECRETS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(SECRETS_PATH)
    _secrets_cache = data
    return data


def session_secret() -> str:
    return load_or_create_secrets()["session_secret"]
