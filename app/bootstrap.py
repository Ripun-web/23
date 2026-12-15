"""First-boot admin creation and PIN reset."""
from __future__ import annotations

from sqlalchemy import delete, select

from .database import SessionLocal
from .models import AdminUser, AuthSession
from .security import hash_secret, new_pin


def ensure_admin() -> str | None:
    """Create the admin PIN on first boot. Returns the PIN only when created."""
    with SessionLocal() as db:
        if db.scalar(select(AdminUser.id).limit(1)) is not None:
            return None
        pin = new_pin()
        db.add(AdminUser(pin_hash=hash_secret(pin)))
        db.commit()
        return pin


def reset_admin_pin() -> str:
    """Replace the admin PIN and sign out every dashboard session."""
    with SessionLocal() as db:
        db.execute(delete(AdminUser))
        db.execute(delete(AuthSession))
        pin = new_pin()
        db.add(AdminUser(pin_hash=hash_secret(pin)))
        db.commit()
        return pin
