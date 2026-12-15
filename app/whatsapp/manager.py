"""WhatsApp Web connection via Playwright (Chromium, headless).

UNOFFICIAL. This drives the public WhatsApp Web page in a browser. WhatsApp may
change the page, restrict the linked account, or block the approach entirely.
Nothing here claims official API access or guaranteed account safety.

Every status and every "sent" result comes from observed page state. If the
page does not confirm a send, the message is reported as failed, never as sent.
"""
from __future__ import annotations

import asyncio
import base64
import logging
import re
import shutil
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import quote

from .. import config
from ..timeutil import iso, utcnow

logger = logging.getLogger("rbwm.whatsapp")
EventFn = Callable[[str, str, str], None]

DISABLED = "disabled"
STARTING = "starting"
AWAITING_SCAN = "awaiting_scan"
CONNECTED = "connected"
DISCONNECTED = "disconnected"
CRASHED = "crashed"

BROWSER_ARGS = [
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-gpu",
    "--disable-background-timer-throttling",
]
LOGGED_IN = "#pane-side"
QR_SELECTORS = [
    'canvas[aria-label*="QR" i]',
    'canvas[aria-label*="scan" i]',
    "div[data-ref] canvas",
    "div[data-ref]",
]
RELOAD_QR = "div[role='button']:has-text('Click to reload QR code')"
COMPOSER = 'div[contenteditable="true"][data-tab="10"]'
SEND_BUTTON = 'span[data-icon="send"]'
ATTACH_BUTTON = 'span[data-icon="plus"], span[data-icon="attach-menu-plus"]'
OUT_CHECKS = 'div.message-out span[data-icon="msg-check"], div.message-out span[data-icon="msg-dblcheck"]'
OUT_DOUBLE = 'div.message-out span[data-icon="msg-dblcheck"]'
INVALID_NUMBER = re.compile(r"phone number shared via url is invalid|invalid phone number", re.I)

UNAVAILABLE_FEATURES = {
    "location": "Location messages are not available through the browser connection in this build.",
    "audio_video_verified": "Audio and video use the same attachment path as documents. Not verified against live WhatsApp Web in this build.",
    "media_verified": "Media sending follows WhatsApp Web's attachment flow. Not verified against live WhatsApp Web in this build.",
}


@dataclass
class SendResult:
    ok: bool
    status: str = ""
    error: str = ""
    retryable: bool = True


class WhatsAppManager:
    def __init__(self, on_event: EventFn | None = None) -> None:
        self._on_event: EventFn = on_event or (lambda category, message, level: None)
        self.enabled = config.WA_BROWSER_ENABLED
        self.status = DISCONNECTED if self.enabled else DISABLED
        self.qr_data_url: str | None = None
        self.last_error = ""
        self.connected_since = None
        self.restarts = 0
        self._playwright = None
        self._context = None
        self._task: asyncio.Task | None = None
        self._send_lock: asyncio.Lock | None = None
        self._stopping = False
        self._logout_requested = False
        self._refresh_requested = False

    # ----- state -------------------------------------------------------------

    def is_connected(self) -> bool:
        return self.status == CONNECTED

    def snapshot(self) -> dict:
        return {
            "status": self.status,
            "connected": self.is_connected(),
            "qr_data_url": self.qr_data_url if self.status == AWAITING_SCAN else None,
            "last_error": self.last_error,
            "connected_since": iso(self.connected_since),
            "restarts": self.restarts,
            "browser_enabled": self.enabled,
            "unofficial": True,
            "unavailable_features": UNAVAILABLE_FEATURES,
            "updated_at": iso(utcnow()),
        }

    def _set_status(self, status: str, error: str = "") -> None:
        if error:
            self.last_error = error
        if status == self.status:
            return
        previous = self.status
        self.status = status
        if status == CONNECTED:
            self.connected_since = utcnow()
            self.qr_data_url = None
        else:
            self.connected_since = None
        level = "warning" if status in (DISCONNECTED, CRASHED) else "info"
        suffix = f": {error}" if error else ""
        self._on_event("whatsapp", f"connection {previous} -> {status}{suffix}", level)

    # ----- lifecycle ---------------------------------------------------------

    async def start(self) -> None:
        if not self.enabled:
            self._on_event("whatsapp", "browser connection disabled (RB_WA_BROWSER=0)", "info")
            return
        self._send_lock = asyncio.Lock()
        self._task = asyncio.create_task(self._supervise(), name="whatsapp-supervisor")

    async def stop(self) -> None:
        self._stopping = True
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await self._task
        await self._close_browser()

    async def _supervise(self) -> None:
        backoff = 5
        while not self._stopping:
            started = time.monotonic()
            try:
                await self._run_browser_session()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # crash recovery: log, back off, restart
                logger.exception("whatsapp browser session failed")
                self._set_status(CRASHED, f"{type(exc).__name__}: {str(exc)[:200]}")
            finally:
                await self._close_browser()
            if self._stopping:
                break
            self.restarts += 1
            if time.monotonic() - started > 300:
                backoff = 5
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 120)

    async def _run_browser_session(self) -> None:
        from playwright.async_api import async_playwright

        self._logout_requested = False
        self._set_status(STARTING)
        self._playwright = await async_playwright().start()
        self._context = await self._playwright.chromium.launch_persistent_context(
            str(config.PROFILE_DIR),
            headless=True,
            args=BROWSER_ARGS,
            viewport={"width": 1280, "height": 900},
            locale="en-US",
        )
        page = self._context.pages[0] if self._context.pages else await self._context.new_page()
        await page.goto(config.WA_URL, wait_until="domcontentloaded", timeout=90_000)

        while not self._stopping:
            if self._logout_requested:
                return
            if page.is_closed():
                raise RuntimeError("the browser page closed unexpectedly")
            if self._refresh_requested:
                self._refresh_requested = False
                await page.reload(wait_until="domcontentloaded", timeout=90_000)

            if await page.locator(LOGGED_IN).count() > 0:
                self._set_status(CONNECTED)
            else:
                if self.status == CONNECTED:
                    self._set_status(DISCONNECTED, "lost the WhatsApp Web session; waiting to reconnect")
                qr = await self._capture_qr(page)
                if qr:
                    self.qr_data_url = qr
                    self._set_status(AWAITING_SCAN)
            await asyncio.sleep(3)

    async def _capture_qr(self, page) -> str | None:
        reload_button = page.locator(RELOAD_QR).first
        if await reload_button.count() > 0:
            with suppress(Exception):
                await reload_button.click(timeout=3000)
        for selector in QR_SELECTORS:
            target = page.locator(selector).first
            try:
                if await target.count() > 0 and await target.is_visible():
                    png = await target.screenshot(type="png", timeout=5000)
                    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")
            except Exception:
                continue
        return None

    async def _close_browser(self) -> None:
        context, playwright = self._context, self._playwright
        self._context = None
        self._playwright = None
        if context is not None:
            with suppress(Exception):
                await context.close()
        if playwright is not None:
            with suppress(Exception):
                await playwright.stop()

    # ----- operator actions ----------------------------------------------------

    def refresh(self) -> None:
        """Reload WhatsApp Web, which issues a fresh QR code when not paired."""
        self._refresh_requested = True

    async def logout(self) -> None:
        """Clear the local browser session. The linked device must also be removed on the phone."""
        self._logout_requested = True
        await self._close_browser()
        shutil.rmtree(config.PROFILE_DIR, ignore_errors=True)
        config.PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        self.qr_data_url = None
        self._set_status(DISCONNECTED, "local session cleared")

    # ----- sending -------------------------------------------------------------

    async def send_text(self, phone: str, text: str) -> SendResult:
        return await self._send(phone, text, None, "", "text")

    async def send_media(self, phone: str, path: Path, kind: str, caption: str) -> SendResult:
        return await self._send(phone, caption, path, caption, kind)

    async def _send(self, phone: str, text: str, media: Path | None, caption: str, kind: str) -> SendResult:
        if not self.is_connected() or self._context is None or self._send_lock is None:
            return SendResult(False, error="WhatsApp is not connected", retryable=True)
        async with self._send_lock:
            if not self.is_connected() or self._context is None:
                return SendResult(False, error="WhatsApp is not connected", retryable=True)
            page = await self._context.new_page()
            try:
                url = f"https://web.whatsapp.com/send?phone={phone}&app_absent=0"
                if kind == "text":
                    url += f"&text={quote(text)}"
                await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
                composer = page.locator(COMPOSER).first
                invalid = page.get_by_text(INVALID_NUMBER)
                opened = False
                deadline = time.monotonic() + 60
                while time.monotonic() < deadline:
                    if await invalid.count() > 0:
                        return SendResult(False, error="This number is not on WhatsApp or is invalid", retryable=False)
                    if await composer.count() > 0 and await composer.is_visible():
                        opened = True
                        break
                    await asyncio.sleep(1)
                if not opened:
                    return SendResult(False, error="The chat did not open in time", retryable=True)

                baseline = await page.locator(OUT_CHECKS).count()
                if kind == "text":
                    await composer.click()
                    await page.locator(SEND_BUTTON).last.click(timeout=15_000)
                else:
                    await page.locator(ATTACH_BUTTON).first.click(timeout=15_000)
                    await page.locator('input[type="file"]').last.set_input_files(str(media), timeout=15_000)
                    await asyncio.sleep(2)
                    if caption:
                        await page.locator(COMPOSER).first.click()
                        await page.keyboard.type(caption)
                    await page.locator(SEND_BUTTON).last.click(timeout=30_000)

                status = await self._wait_for_confirmation(page, baseline, 45)
                if status is None:
                    # Not confirmed: the message may still have left. Never auto-retry, to avoid duplicates.
                    return SendResult(
                        False,
                        error="Sending was not confirmed by WhatsApp Web. Check the chat before resending.",
                        retryable=False,
                    )
                return SendResult(True, status=status)
            except Exception as exc:
                logger.exception("send via WhatsApp Web failed")
                return SendResult(False, error=f"{type(exc).__name__}: {str(exc)[:200]}", retryable=True)
            finally:
                with suppress(Exception):
                    await page.close()

    async def _wait_for_confirmation(self, page, baseline: int, seconds: int) -> str | None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if await page.locator(OUT_CHECKS).count() > baseline:
                if await page.locator(OUT_DOUBLE).count() > 0:
                    return "delivered"
                return "sent"
            await asyncio.sleep(1)
        return None
