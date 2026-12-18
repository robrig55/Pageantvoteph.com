import os
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# settings load at import time: point at the test database first
os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL",
    f"postgresql+psycopg://postgres@/pageantvoteph_test?host={Path.home()}/.local/share/pageantvote-net/pg")
os.environ["GATEWAY_URL"] = ""
os.environ["GATEWAY_SECRET"] = "test-gateway-secret"
os.environ["RECAPTCHA_SITE_KEY"] = ""
os.environ["SMTP_HOST"] = ""
os.environ["ERROR_EMAIL"] = ""
os.environ["ERROR_DB"] = str(ROOT / "data" / "test_errors.db")
os.environ["EMAIL_LOGIN"] = "true"   # most tests sign in by email; test_ph_login_options covers the launch setting (off)
os.environ["FACEBOOK_CLIENT_ID"] = "fb-test-id"
os.environ["FACEBOOK_CLIENT_SECRET"] = "fb-test-secret"
os.environ["GOOGLE_CLIENT_ID"] = "g-test-id"
os.environ["GOOGLE_CLIENT_SECRET"] = "g-test-secret"
os.environ["MEDIA_DIR"] = str(ROOT / "data" / "test_media")
os.environ["RECEIPT_DIR"] = str(ROOT / "data" / "test_receipts")

from fastapi.testclient import TestClient  # noqa: E402

from app.db import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.services import mail, pv1  # noqa: E402

SENT: list[tuple[str, str, str]] = []


@pytest.fixture(autouse=True)
def fresh_db(monkeypatch):
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    sys.path.insert(0, str(ROOT / "tools"))
    import seed
    with SessionLocal() as db:
        seed.seed_reference(db)
    SENT.clear()
    for suffix in ("", "-wal", "-shm"):
        Path(os.environ["ERROR_DB"] + suffix).unlink(missing_ok=True)
    monkeypatch.setattr(mail, "send", lambda to, subject, body, **kw: SENT.append((to, subject, body)) or True)
    monkeypatch.setattr(pv1, "_fetch", lambda: {})  # never call pv1.live
    monkeypatch.setattr(pv1, "_links", None)
    monkeypatch.setattr(pv1, "_retry_at", 0.0)
    yield


@pytest.fixture
def db():
    with SessionLocal() as s:
        yield s


class Browser:
    """TestClient that keeps cookies and fills in the CSRF token like a real form post."""

    def __init__(self):
        self.c = TestClient(app, follow_redirects=False)

    def get(self, url, **kw):
        return self.c.get(url, **kw)

    def csrf(self) -> str:
        html = self.c.get("/forgot").text  # always renders a form, signed in or not
        return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)

    def post(self, url, data=None, files=None, **kw):
        data = dict(data or {})
        data.setdefault("csrf_token", self.csrf())
        return self.c.post(url, data=data, files=files, **kw)

    def login(self, email, password):
        r = self.post("/login", {"email": email, "password": password})
        assert r.status_code == 303, r.text[:500]
        return r


@pytest.fixture
def browser():
    return Browser()


def last_code() -> str:
    return re.search(r"\b(\d{6})\b", SENT[-1][2]).group(1)
