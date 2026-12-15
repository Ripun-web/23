import asyncio

import pytest
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.database import SessionLocal
from app.models import Message, OtpRecord
from app.services import queue_worker
from app.services.uploads import resolve_stored
from app.whatsapp.manager import SendResult

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 120
HEADERS = {}


def csrf_headers(session):
    return {"X-CSRF-Token": session["csrf"]}


def test_health_and_version_are_public(client):
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["database"] == "ok"
    version = client.get("/api/version").json()
    assert version["name"] == "RB WHATSAPP MANAGER"
    assert version["powered_by"] == "RB Developments"


def test_protected_endpoints_require_auth(client):
    client.cookies.clear()
    assert client.get("/api/status").status_code == 401
    assert client.post("/api/message/send", json={"phone": "+919876543210", "message": "x"}).status_code == 401
    assert client.get("/api/logs").status_code == 401


def test_login_rejects_wrong_pin_and_accepts_right_pin(client, admin_pin):
    client.cookies.clear()
    assert client.post("/auth/login", json={"pin": "00000000"}).status_code == 401
    ok = client.post("/auth/login", json={"pin": admin_pin})
    assert ok.status_code == 200
    assert "rbwm_session" in ok.cookies or client.cookies.get("rbwm_session")
    assert client.get("/api/status").status_code == 200


def test_security_headers_present(client):
    response = client.get("/api/health")
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert "default-src 'self'" in response.headers["Content-Security-Policy"]


def test_dashboard_redirects_when_signed_out(client):
    client.cookies.clear()
    response = client.get("/app", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert client.get("/login").status_code == 200


def test_dashboard_mutations_require_csrf(client, session):
    body = {"phone": "+919876543210", "message": "hello"}
    assert client.post("/api/message/send", json=body).status_code == 403
    assert client.post("/api/message/send", json=body, headers={"X-CSRF-Token": "bad"}).status_code == 403


def test_message_blocked_without_consent(client, session):
    response = client.post(
        "/api/message/send",
        json={"phone": "+919800000001", "message": "hi"},
        headers=csrf_headers(session),
    )
    assert response.status_code == 403
    assert response.json()["code"] == "no_consent"


def test_consent_then_queue_then_duplicate_then_force(client, session):
    h = csrf_headers(session)
    phone = "+919800000002"
    consent = client.post("/api/contacts/consent", json={"phone": phone, "granted": True, "source": "form-123"}, headers=h)
    assert consent.status_code == 201 and consent.json()["messageable"] is True

    first = client.post("/api/message/send", json={"phone": phone, "message": "Hello there"}, headers=h)
    assert first.status_code == 202
    assert first.json()["message"]["status"] == "queued"

    dup = client.post("/api/message/send", json={"phone": phone, "message": "Hello there"}, headers=h)
    assert dup.status_code == 409 and dup.json()["code"] == "duplicate"

    forced = client.post("/api/message/send", json={"phone": phone, "message": "Hello there", "force": True}, headers=h)
    assert forced.status_code == 202


def test_invalid_phone_rejected(client, session):
    response = client.post(
        "/api/message/send", json={"phone": "12ab", "message": "x"}, headers=csrf_headers(session)
    )
    assert response.status_code == 422


def test_opt_out_blocks_and_cannot_be_reconsented(client, session):
    h = csrf_headers(session)
    phone = "+919800000003"
    client.post("/api/contacts/consent", json={"phone": phone, "granted": True}, headers=h)
    assert client.post("/api/contacts/optout", json={"phone": phone, "reason": "asked to stop"}, headers=h).status_code == 201
    blocked = client.post("/api/message/send", json={"phone": phone, "message": "again"}, headers=h)
    assert blocked.status_code == 403 and blocked.json()["code"] == "opted_out"
    reconsent = client.post("/api/contacts/consent", json={"phone": phone, "granted": True}, headers=h)
    assert reconsent.status_code == 422


def test_withdrawn_consent_blocks(client, session):
    h = csrf_headers(session)
    phone = "+919800000004"
    client.post("/api/contacts/consent", json={"phone": phone, "granted": True}, headers=h)
    client.post("/api/contacts/consent", json={"phone": phone, "granted": False}, headers=h)
    response = client.post("/api/message/send", json={"phone": phone, "message": "ping"}, headers=h)
    assert response.status_code == 403 and response.json()["code"] == "consent_withdrawn"


def test_csv_import_counts_and_validation(client, session):
    h = csrf_headers(session)
    csv_bytes = (
        "phone,name,tags,consent\n"
        "+919800000010,Asha,vip,yes\n"
        "+919800000011,Ravi,,no\n"
        "not-a-number,Bad,,yes\n"
        "+919800000010,Dupe,,yes\n"
    ).encode()
    response = client.post(
        "/api/contacts/import",
        files={"file": ("contacts.csv", csv_bytes, "text/csv")},
        headers=h,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["rows"] == 4
    assert body["created"] == 2
    assert body["consent_recorded"] == 1
    assert body["skipped"] == 2

    no_phone = client.post(
        "/api/contacts/import",
        files={"file": ("bad.csv", b"name,tags\nA,B\n", "text/csv")},
        headers=h,
    )
    assert no_phone.status_code == 422

    not_utf8 = client.post(
        "/api/contacts/import",
        files={"file": ("bad.csv", b"phone\n\xff\xfe\xfd", "text/csv")},
        headers=h,
    )
    assert not_utf8.status_code == 422


def test_upload_rejects_disallowed_extension(client, session):
    response = client.post(
        "/api/message/media",
        data={"phone": "+919800000020"},
        files={"file": ("payload.exe", b"MZ" + b"\x00" * 50, "application/octet-stream")},
        headers=csrf_headers(session),
    )
    assert response.status_code == 422


def test_upload_rejects_mismatched_magic_bytes(client, session):
    response = client.post(
        "/api/message/media",
        data={"phone": "+919800000020"},
        files={"file": ("fake.png", b"this is not an image at all", "image/png")},
        headers=csrf_headers(session),
    )
    assert response.status_code == 422
    assert "does not match" in response.json()["detail"]


def test_media_accepted_with_consent_and_path_is_private(client, session):
    h = csrf_headers(session)
    phone = "+919800000021"
    client.post("/api/contacts/consent", json={"phone": phone, "granted": True}, headers=h)
    response = client.post(
        "/api/message/media",
        data={"phone": phone, "caption": "Invoice"},
        files={"file": ("../../evil/invoice.png", PNG, "image/png")},
        headers=h,
    )
    assert response.status_code == 202, response.text
    msg = response.json()["message"]
    assert msg["kind"] == "image"
    assert msg["media_name"] == "invoice.png"
    with SessionLocal() as db:
        stored = db.scalar(select(Message).where(Message.id == msg["id"])).media_path
    assert "/" not in stored and ".." not in stored
    with pytest.raises(Exception):
        resolve_stored("../secrets.json")
    with pytest.raises(Exception):
        resolve_stored("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.png")


def test_location_is_explicitly_unavailable(client, session):
    response = client.post("/api/message/location", headers=csrf_headers(session))
    assert response.status_code == 501
    assert response.json()["detail"]["code"] == "not_implemented"


def test_otp_requires_consent_then_verifies(client, session):
    h = csrf_headers(session)
    phone = "+919800000030"
    assert client.post("/api/otp/send", json={"phone": phone}, headers=h).status_code == 403

    client.post("/api/contacts/consent", json={"phone": phone, "granted": True}, headers=h)
    sent = client.post("/api/otp/send", json={"phone": phone, "purpose": "login"}, headers=h)
    assert sent.status_code == 202, sent.text
    assert sent.json()["delivery_status"] == "queued"

    cooldown = client.post("/api/otp/send", json={"phone": phone, "purpose": "login"}, headers=h)
    assert cooldown.status_code == 429 and cooldown.json()["code"] == "cooldown"

    with SessionLocal() as db:
        record = db.scalar(select(OtpRecord).where(OtpRecord.phone == phone.lstrip("+")))
        assert record.code_hash and len(record.code_hash) == 64
        message = db.get(Message, record.message_id)
        assert "[OTP message" in message.body  # the stored body is redacted
        code = message.payload.split("code is ")[1].split(".")[0]

    wrong = client.post("/api/otp/verify", json={"phone": phone, "code": "000000", "purpose": "login"}, headers=h)
    assert wrong.json()["valid"] is False and wrong.json()["reason"] == "incorrect_code"
    ok = client.post("/api/otp/verify", json={"phone": phone, "code": code, "purpose": "login"}, headers=h)
    assert ok.json() == {"valid": True, "reason": "ok"}
    again = client.post("/api/otp/verify", json={"phone": phone, "code": code, "purpose": "login"}, headers=h)
    assert again.json()["valid"] is False


def test_otp_locks_after_max_attempts(client, session):
    h = csrf_headers(session)
    phone = "+919800000031"
    client.post("/api/contacts/consent", json={"phone": phone, "granted": True}, headers=h)
    client.put("/api/settings", json={"otp_cooldown_seconds": 30}, headers=h)
    client.post("/api/otp/send", json={"phone": phone}, headers=h)
    for _ in range(5):
        client.post("/api/otp/verify", json={"phone": phone, "code": "111111"}, headers=h)
    locked = client.post("/api/otp/verify", json={"phone": phone, "code": "111111"}, headers=h)
    assert locked.json()["reason"] == "too_many_attempts"


def test_settings_validation(client, session):
    h = csrf_headers(session)
    assert client.get("/api/settings").status_code == 200
    bad = client.put("/api/settings", json={"message_delay_seconds": 1}, headers=h)
    assert bad.status_code == 422
    unknown = client.put("/api/settings", json={"nope": 5}, headers=h)
    assert unknown.status_code == 422
    good = client.put("/api/settings", json={"message_delay_seconds": 10}, headers=h)
    assert good.status_code == 200 and good.json()["message_delay_seconds"] == 10


def test_api_key_authenticates_and_rotation_invalidates(client, session):
    h = csrf_headers(session)
    first = client.post("/api/security/rotate-api-key", headers=h).json()["api_key"]
    assert client.get("/api/status", headers={"Authorization": f"Bearer {first}"}).status_code == 200
    second = client.post("/api/security/rotate-api-key", headers=h).json()["api_key"]
    assert client.get("/api/status", headers={"Authorization": f"Bearer {first}"}).status_code == 401
    assert client.get("/api/status", headers={"Authorization": f"Bearer {second}"}).status_code == 200
    assert client.get("/api/status", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_api_key_cannot_reach_dashboard_only_endpoints(client, session):
    key = client.post("/api/security/rotate-api-key", headers=csrf_headers(session)).json()["api_key"]
    response = client.get("/api/logs", headers={"Authorization": f"Bearer {key}"})
    assert response.status_code == 403


def test_logs_and_connection_snapshot(client, session):
    connection = client.get("/api/connection").json()
    assert connection["browser_enabled"] is False
    assert connection["status"] == "disabled"
    assert connection["unofficial"] is True
    logs = client.get("/api/logs").json()
    assert "items" in logs


def test_websocket_requires_session(client):
    client.cookies.clear()
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/status") as ws:
            ws.receive_json()


def test_websocket_streams_status_with_session(client, session):
    with client.websocket_connect("/ws/status") as ws:
        payload = ws.receive_json()
    assert payload["connection"]["status"] == "disabled"
    assert "queued" in payload["queue"]


def test_change_pin_flow_signs_out_other_sessions(client, admin_pin, session):
    h = csrf_headers(session)
    wrong = client.post("/auth/change-pin", json={"current_pin": "wrongpin", "new_pin": "NewPin2026"}, headers=h)
    assert wrong.status_code == 401
    ok = client.post("/auth/change-pin", json={"current_pin": admin_pin, "new_pin": "NewPin2026"}, headers=h)
    assert ok.status_code == 200
    client.cookies.clear()
    assert client.post("/auth/login", json={"pin": admin_pin}).status_code == 401
    assert client.post("/auth/login", json={"pin": "NewPin2026"}).status_code == 200
    # restore the original PIN so later tests keep working
    back = client.post("/auth/change-pin", json={"current_pin": "NewPin2026", "new_pin": admin_pin},
                       headers={"X-CSRF-Token": client.get("/auth/me").json()["csrf_token"]})
    assert back.status_code == 200


class _FakeManager:
    """Stands in for WhatsAppManager so the queue can be exercised without a browser."""

    def __init__(self, result: SendResult, connected: bool = True):
        self.result = result
        self.connected = connected
        self.sent = []

    def is_connected(self):
        return self.connected

    async def send_text(self, phone, text):
        self.sent.append((phone, text))
        return self.result

    async def send_media(self, phone, path, kind, caption):
        self.sent.append((phone, f"{kind}:{caption}"))
        return self.result


def _drain_until(fake, msg_id):
    """Process the queue (oldest first) until the target message leaves 'queued'."""
    for _ in range(200):
        if not asyncio.run(queue_worker.process_next(fake)):
            break
        with SessionLocal() as db:
            if db.get(Message, msg_id).status != "queued":
                break


def test_queue_marks_sent_on_confirmed_result(client, session):
    h = csrf_headers(session)
    phone = "+919800000040"
    client.post("/api/contacts/consent", json={"phone": phone, "granted": True}, headers=h)
    msg = client.post("/api/message/send", json={"phone": phone, "message": "Queue test"}, headers=h).json()["message"]
    fake = _FakeManager(SendResult(True, status="sent"))
    _drain_until(fake, msg["id"])
    assert (phone.lstrip("+"), "Queue test") in fake.sent
    with SessionLocal() as db:
        row = db.get(Message, msg["id"])
        assert row.status == "sent" and row.sent_at is not None and row.payload is None


def test_queue_never_marks_unconfirmed_as_sent(client, session):
    h = csrf_headers(session)
    phone = "+919800000041"
    client.post("/api/contacts/consent", json={"phone": phone, "granted": True}, headers=h)
    msg = client.post("/api/message/send", json={"phone": phone, "message": "Unconfirmed"}, headers=h).json()["message"]
    fake = _FakeManager(SendResult(False, error="not confirmed", retryable=False))
    _drain_until(fake, msg["id"])
    with SessionLocal() as db:
        row = db.get(Message, msg["id"])
        assert row.status == "failed"
        assert row.sent_at is None


def test_queue_waits_while_disconnected(client, session):
    fake = _FakeManager(SendResult(True, status="sent"), connected=False)
    assert asyncio.run(queue_worker.process_next(fake)) is False
    assert fake.sent == []


def test_openapi_document_available(client):
    spec = client.get("/api/openapi.json").json()
    assert "/api/message/send" in spec["paths"]
    assert "/api/otp/verify" in spec["paths"]
