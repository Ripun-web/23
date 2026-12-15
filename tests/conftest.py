import os
import tempfile

_TMP = tempfile.mkdtemp(prefix="rbwm-test-")
os.environ["RB_DATA_DIR"] = _TMP
os.environ["RB_WA_BROWSER"] = "0"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app.main as main_module  # noqa: E402
from app.bootstrap import reset_admin_pin  # noqa: E402
from app.security import api_limiter, login_limiter  # noqa: E402


@pytest.fixture(autouse=True)
def _clear_limiters():
    login_limiter._events.clear()
    api_limiter._events.clear()
    yield


@pytest.fixture(scope="session")
def client():
    with TestClient(main_module.app) as c:
        yield c


@pytest.fixture(scope="session")
def admin_pin(client):
    return reset_admin_pin()


@pytest.fixture()
def session(client, admin_pin):
    """Log in, clear any old cookie, and return the CSRF token for this session."""
    client.cookies.clear()
    response = client.post("/auth/login", json={"pin": admin_pin})
    assert response.status_code == 200, response.text
    me = client.get("/auth/me").json()
    return {"csrf": me["csrf_token"]}
