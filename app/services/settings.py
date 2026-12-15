"""Operator-tunable settings, validated against fixed bounds."""
from __future__ import annotations

from sqlalchemy.orm import Session

from ..models import Setting

# name: (default, minimum, maximum)
INT_SETTINGS: dict[str, tuple[int, int, int]] = {
    "message_delay_seconds": (8, 3, 300),
    "duplicate_window_seconds": (300, 0, 86_400),
    "otp_expiry_seconds": (300, 60, 900),
    "otp_cooldown_seconds": (60, 30, 900),
    "otp_max_attempts": (5, 1, 10),
    "otp_hourly_limit": (5, 1, 50),
    "api_rate_limit_per_minute": (120, 10, 6_000),
}


def get_raw(db: Session, key: str) -> str | None:
    row = db.get(Setting, key)
    return row.value if row else None


def set_raw(db: Session, key: str, value: str) -> None:
    row = db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=value))
    else:
        row.value = value


def get_int(db: Session, key: str) -> int:
    default, _lo, _hi = INT_SETTINGS[key]
    raw = get_raw(db, key)
    try:
        return int(raw) if raw is not None else default
    except ValueError:
        return default


def all_settings(db: Session) -> dict[str, int]:
    return {key: get_int(db, key) for key in INT_SETTINGS}


def update_settings(db: Session, values: dict) -> dict[str, int]:
    for key, raw in values.items():
        if key not in INT_SETTINGS:
            raise ValueError(f"Unknown setting: {key}")
        _default, lo, hi = INT_SETTINGS[key]
        try:
            number = int(raw)
        except (TypeError, ValueError):
            raise ValueError(f"{key} must be a whole number") from None
        if not lo <= number <= hi:
            raise ValueError(f"{key} must be between {lo} and {hi}")
        set_raw(db, key, str(number))
    db.commit()
    return all_settings(db)
