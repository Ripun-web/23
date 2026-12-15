from __future__ import annotations

import re

_PHONE = re.compile(r"\+?[1-9]\d{7,14}")


def normalize_phone(raw: str) -> str:
    """Return digits only (E.164 without '+'), or raise ValueError."""
    cleaned = re.sub(r"[\s\-().]", "", str(raw or ""))
    if not _PHONE.fullmatch(cleaned):
        raise ValueError("Phone must be an international number such as +919876543210")
    return cleaned.lstrip("+")
