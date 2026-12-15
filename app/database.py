"""SQLite engine, session factory, schema creation and safe upgrades."""
from __future__ import annotations

import logging

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from . import config

logger = logging.getLogger("rbwm.db")


class Base(DeclarativeBase):
    pass


engine = create_engine(
    f"sqlite:///{config.DB_PATH}",
    connect_args={"check_same_thread": False, "timeout": 30},
)


@event.listens_for(engine, "connect")
def _sqlite_pragmas(dbapi_connection, _record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA busy_timeout=30000")
    cursor.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

SCHEMA_VERSION = 1

# Ordered, idempotent upgrade steps keyed by the schema version they produce.
# Version 1 is the baseline created by create_all(). Future changes append here.
MIGRATIONS: dict[int, list[str]] = {}


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    from . import models as _models  # noqa: F401  (registers tables)

    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        from .models import Setting

        row = db.get(Setting, "schema_version")
        current = int(row.value) if row and row.value.isdigit() else 0
        for target in sorted(MIGRATIONS):
            if target <= current:
                continue
            with engine.begin() as conn:
                for statement in MIGRATIONS[target]:
                    conn.exec_driver_sql(statement)
            logger.info("applied schema migration to version %s", target)
        if row is None:
            db.add(Setting(key="schema_version", value=str(SCHEMA_VERSION)))
        else:
            row.value = str(SCHEMA_VERSION)
        db.commit()
