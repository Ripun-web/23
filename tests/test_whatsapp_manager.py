"""Tests for WhatsApp manager decision logic, using stub objects instead of a real browser.

Live WhatsApp Web behaviour is NOT covered here. Chromium cannot be downloaded in the
build sandbox, so these tests only check how the manager reacts to crashes and to
page signals.
"""
import asyncio

import pytest

import playwright.async_api as pa

from app.whatsapp import manager as wm


class _Locator:
    def __init__(self, count):
        self._count = count

    async def count(self):
        return self._count


class _Page:
    """Stub page whose confirmation counters can be changed between polls."""

    def __init__(self, checks=0, double=0):
        self.checks = checks
        self.double = double

    def locator(self, selector):
        if selector == wm.OUT_DOUBLE:
            return _Locator(self.double)
        return _Locator(self.checks)


def test_confirmation_requires_new_check_mark():
    page = _Page(checks=3)
    # baseline equals current count: nothing new was confirmed
    assert asyncio.run(wm.WhatsAppManager()._wait_for_confirmation(page, baseline=3, seconds=1)) is None


def test_confirmation_reports_sent_then_delivered():
    manager = wm.WhatsAppManager()
    page = _Page(checks=1)
    assert asyncio.run(manager._wait_for_confirmation(page, baseline=0, seconds=2)) == "sent"
    page.double = 1
    assert asyncio.run(manager._wait_for_confirmation(page, baseline=0, seconds=2)) == "delivered"


def test_send_refuses_when_not_connected():
    manager = wm.WhatsAppManager()
    result = asyncio.run(manager.send_text("919800000000", "hello"))
    assert result.ok is False
    assert result.error == "WhatsApp is not connected"
    assert result.retryable is True


def test_browser_startup_failure_is_surfaced(monkeypatch):
    class _BrokenPlaywright:
        async def start(self):
            raise RuntimeError("chromium is not installed")

    monkeypatch.setattr(pa, "async_playwright", lambda: _BrokenPlaywright())
    events = []
    manager = wm.WhatsAppManager(on_event=lambda c, m, l: events.append((c, m, l)))
    manager.enabled = True
    with pytest.raises(RuntimeError, match="chromium is not installed"):
        asyncio.run(manager._run_browser_session())
    assert manager.status == wm.STARTING  # the supervisor, not this method, records CRASHED


def test_status_transitions_are_logged_once():
    events = []
    manager = wm.WhatsAppManager(on_event=lambda c, m, l: events.append((c, m, l)))
    manager._set_status(wm.CONNECTED)
    manager._set_status(wm.CONNECTED)
    manager._set_status(wm.DISCONNECTED, "lost session")
    assert [e[1] for e in events] == [
        "connection disabled -> connected",
        "connection connected -> disconnected: lost session",
    ]
    assert events[1][2] == "warning"


def test_snapshot_is_honest_about_unofficial_mode():
    snap = wm.WhatsAppManager().snapshot()
    assert snap["unofficial"] is True
    assert "location" in snap["unavailable_features"]
    assert snap["qr_data_url"] is None
