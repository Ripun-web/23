"""Hashing, tokens, and in-memory rate limiting."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque

PBKDF2_ITERATIONS = 310_000


def hash_secret(secret: str) -> str:
    """Salted PBKDF2-SHA256 for low-entropy secrets such as the admin PIN."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_secret(secret: str, stored: str) -> bool:
    try:
        algorithm, iterations, salt_hex, digest_hex = stored.split("$")
    except ValueError:
        return False
    if algorithm != "pbkdf2_sha256":
        return False
    digest = hashlib.pbkdf2_hmac(
        "sha256", secret.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations)
    )
    return hmac.compare_digest(digest.hex(), digest_hex)


def new_pin() -> str:
    return f"{secrets.randbelow(10**8):08d}"


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    """Fast hash for high-entropy bearer tokens and session identifiers."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def keyed_code_hash(secret: str, phone: str, code: str) -> str:
    return hmac.new(secret.encode("utf-8"), f"{phone}:{code}".encode("utf-8"), hashlib.sha256).hexdigest()


class SlidingWindowLimiter:
    """Thread-safe sliding-window counter keyed by an arbitrary string."""

    def __init__(self) -> None:
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, key: str, window: float) -> deque[float]:
        now = time.monotonic()
        events = self._events[key]
        while events and now - events[0] > window:
            events.popleft()
        return events

    def is_limited(self, key: str, limit: int, window: float) -> bool:
        with self._lock:
            return len(self._prune(key, window)) >= limit

    def record(self, key: str, window: float) -> None:
        with self._lock:
            self._prune(key, window).append(time.monotonic())

    def hit(self, key: str, limit: int, window: float) -> bool:
        """Record one event; return False if the limit was already reached."""
        with self._lock:
            events = self._prune(key, window)
            if len(events) >= limit:
                return False
            events.append(time.monotonic())
            return True

    def clear(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)


login_limiter = SlidingWindowLimiter()
api_limiter = SlidingWindowLimiter()
