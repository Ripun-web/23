"""Contacts, consent records, opt-outs, and CSV import."""
from __future__ import annotations

import csv
import io

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Contact, ConsentRecord, OptOut
from ..timeutil import utcnow
from .phone import normalize_phone

REASON_TEXT = {
    "opted_out": "This number is on the opt-out list and cannot be messaged.",
    "no_consent": "No consent is recorded for this number. Record consent before messaging.",
    "consent_withdrawn": "Consent for this number was withdrawn. It cannot be messaged.",
}


def upsert_contact(db: Session, phone: str, name: str = "", tags: str = "") -> tuple[Contact, bool]:
    contact = db.scalar(select(Contact).where(Contact.phone == phone))
    created = contact is None
    if created:
        contact = Contact(phone=phone, name=name[:120], tags=tags[:200])
        db.add(contact)
    else:
        if name:
            contact.name = name[:120]
        if tags:
            contact.tags = tags[:200]
        contact.updated_at = utcnow()
    return contact, created


def is_opted_out(db: Session, phone: str) -> bool:
    return db.scalar(select(OptOut.id).where(OptOut.phone == phone).limit(1)) is not None


def record_consent(db: Session, phone: str, granted: bool, source: str) -> None:
    if granted and is_opted_out(db, phone):
        raise ValueError("This number is on the opt-out list. It cannot be re-consented from here.")
    db.add(ConsentRecord(phone=phone, granted=granted, source=source[:120]))


def add_opt_out(db: Session, phone: str, reason: str) -> None:
    if not is_opted_out(db, phone):
        db.add(OptOut(phone=phone, reason=reason[:200]))
    db.add(ConsentRecord(phone=phone, granted=False, source="opt-out"))


def messaging_status(db: Session, phone: str) -> tuple[bool, str]:
    if is_opted_out(db, phone):
        return False, "opted_out"
    latest = db.scalar(
        select(ConsentRecord)
        .where(ConsentRecord.phone == phone)
        .order_by(ConsentRecord.id.desc())
        .limit(1)
    )
    if latest is None:
        return False, "no_consent"
    if not latest.granted:
        return False, "consent_withdrawn"
    return True, "ok"


def contact_view(db: Session, contact: Contact) -> dict:
    allowed, reason = messaging_status(db, contact.phone)
    return {
        "phone": contact.phone,
        "name": contact.name,
        "tags": contact.tags,
        "messageable": allowed,
        "consent_state": reason,
        "created_at": contact.created_at.isoformat(),
    }


def import_csv(db: Session, raw: bytes, filename: str) -> dict:
    """Import contacts from CSV. Columns: phone (required), name, tags, consent (yes/no)."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("CSV must be UTF-8 encoded") from None
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValueError("CSV is empty")
    headers = [(name or "").strip().lower() for name in reader.fieldnames]
    if "phone" not in headers:
        raise ValueError("CSV needs a header row containing a 'phone' column")
    rows = []
    for row in reader:
        rows.append({(k or "").strip().lower(): (v or "").strip() for k, v in row.items()})
        if len(rows) > 5000:
            raise ValueError("CSV has more than 5000 rows. Split the file and import again.")

    summary = {"rows": 0, "created": 0, "updated": 0, "consent_recorded": 0, "skipped": 0, "errors": []}
    seen: set[str] = set()
    for line_no, row in enumerate(rows, start=2):
        summary["rows"] += 1
        try:
            phone = normalize_phone(row.get("phone", ""))
        except ValueError as exc:
            summary["skipped"] += 1
            if len(summary["errors"]) < 50:
                summary["errors"].append(f"row {line_no}: {exc}")
            continue
        if phone in seen:
            summary["skipped"] += 1
            if len(summary["errors"]) < 50:
                summary["errors"].append(f"row {line_no}: duplicate number in this file")
            continue
        seen.add(phone)
        _contact, created = upsert_contact(db, phone, row.get("name", ""), row.get("tags", ""))
        summary["created" if created else "updated"] += 1
        if row.get("consent", "").lower() in {"yes", "true", "1", "y"}:
            try:
                record_consent(db, phone, True, f"csv:{filename}")
                summary["consent_recorded"] += 1
            except ValueError as exc:
                if len(summary["errors"]) < 50:
                    summary["errors"].append(f"row {line_no}: {exc}")
    db.commit()
    return summary
