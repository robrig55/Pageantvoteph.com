"""errors.pageantvote.com: what gets recorded, what doesn't, and who can read it."""
import logging
import threading

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.models import Role, User
from app.security import hash_password
from app.services import errorlog, payments

HOST = {"Host": settings.errors_host}


def make_user(db, email="ana@example.com", role=Role.user):
    u = User(email=email, first_name="Ana", last_name="Cruz", password_hash=hash_password("secret-pass"), role=role,
             email_verified=True)
    db.add(u)
    db.commit()
    return u


@pytest.fixture
def crash(monkeypatch):
    from app.routers import public

    def boom(*a, **k):
        raise RuntimeError("kaboom [parameters: {'password_hash': 'abc'}]")
    monkeypatch.setattr(public, "get_visible_pageant", boom)


def test_crash_records_time_user_and_process(browser, db, crash):
    u = make_user(db)
    browser.login(u.email, "secret-pass")
    for _ in range(2):
        with pytest.raises(RuntimeError):  # still reaches the server's own handler
            browser.get("/pageants/7")
    rows, total, counts = errorlog.find()
    assert total == 1 and counts == {"crash": 1}
    r = rows[0]
    assert (r["user_id"], r["path"], r["status"], r["count"]) == (u.id, "/pageants/7", 500, 2)
    assert "pageant #7" in r["process"] and "kaboom" in r["message"] and "Traceback" in r["detail"]
    assert "password_hash" not in r["message"] + r["detail"]


def test_bots_are_ignored_and_visitors_are_not(browser, db):
    TestClient(app).get("/wp-login.php")
    TestClient(app).post("/reset")
    assert errorlog.find()[1] == 0
    browser.get("/login")
    browser.get("/typed-by-hand")
    assert errorlog.find()[1] == 0
    browser.get("/broken-link", headers={"Referer": "http://testserver/"})
    assert errorlog.find()[2] == {"missing": 1}


def test_failed_login_names_the_email(browser):
    browser.post("/login", {"email": "who@example.com", "password": "nope-nope"})
    r = errorlog.find()[0][0]
    assert (r["email"], r["process"], r["message"]) == ("who@example.com", "Logging in", "Incorrect email or password.")


def test_json_login_failure_and_normal_messages(browser):
    browser.post("/auth/email", {"email": "x@example.com", "password": ""}, headers={"Accept": "application/json"})
    browser.get("/pageants/new")  # "You need to sign in" is not an error
    rows, total, _ = errorlog.find()
    assert total == 1 and rows[0]["message"] == "Please enter your password." and rows[0]["email"] == "x@example.com"


def test_service_errors_are_recorded():
    logging.getLogger("pageantvote.mail").error("email to %s failed", "a@example.com")
    r = errorlog.find()[0][0]
    assert r["kind"] == "system" and r["process"] == "Background work" and "a@example.com" in r["message"]


def test_payment_that_cannot_start(browser, db, monkeypatch):
    from test_app import make_pageant
    p, (ana, *_r) = make_pageant(db, make_user(db, "org@example.com"))
    monkeypatch.setattr(settings, "gateway_url", "https://pay.test")
    monkeypatch.setattr(payments, "_client", lambda: httpx.Client(
        base_url="https://pay.test", transport=httpx.MockTransport(lambda r: httpx.Response(502, text="provider down"))))
    r = browser.post("/checkout", {"pageant_id": p.id, "contestant_id": ana.id, "package": "PV-USD-50", "method": "paypal"})
    assert r.status_code == 303
    rows, total, _ = errorlog.find()
    assert total == 1 and rows[0]["kind"] == "payment" and rows[0]["process"] == "Starting a payment"
    assert "provider down" in rows[0]["message"] and "paypal" in rows[0]["message"]


def test_bots_following_dead_contestant_links_are_ignored(db):
    from test_app import make_pageant
    p, _ = make_pageant(db, make_user(db, "org@example.com"))
    url = f"/pageants/{p.id}/contestants/99999"
    assert TestClient(app, follow_redirects=False).get(url).status_code == 303
    assert errorlog.find()[1] == 0
    visitor = TestClient(app, follow_redirects=False)
    visitor.get("/login")
    visitor.get(url)
    assert errorlog.find()[0][0]["message"] == "Contestant not found!"


@pytest.fixture
def alerts(monkeypatch):
    monkeypatch.setattr(settings, "error_email", "boss@example.com")
    monkeypatch.setattr(errorlog, "_wake_mailer", lambda: None)  # tests call send_alerts() themselves
    out, state = [], {"ok": True}

    def send(to, subject, body, **kw):
        out.append((to, subject, body, kw["html"]))
        return state["ok"]
    from app.services import mail
    monkeypatch.setattr(mail, "send", send)
    return out, state


def _mail_again():
    import sqlite3
    with sqlite3.connect(settings.error_db) as con:
        con.execute("UPDATE mail_state SET next_at = ''")


def test_error_emails_first_at_once_then_together(db, alerts):
    out, _ = alerts
    u = make_user(db)
    assert errorlog.send_alerts() is None
    errorlog.record(kind="crash", message="first <b>", process="Casting a free vote", user_id=u.id, path="/a", method="GET")
    errorlog.send_alerts()
    to, subject, body, html = out[0]
    assert to == "boss@example.com" and subject.endswith("Crash: Casting a free vote")
    assert "Ana Cruz (ana@example.com)" in body and "Manila" in body and "first &lt;b&gt;" in html
    errorlog.record(kind="crash", message="first <b>", process="Casting a free vote", user_id=u.id, path="/a", method="GET")
    errorlog.record(kind="refused", message="second", email="x@example.com")
    errorlog.record(kind="payment", message="third", ip="203.0.113.1")
    assert errorlog.send_alerts() > 200 and len(out) == 1  # waits its turn
    _mail_again()
    errorlog.send_alerts()
    assert len(out) == 2 and "2 new errors" in out[1][1] and "first" not in out[1][2]  # repeats aren't emailed again
    assert errorlog.send_alerts() is None


def test_failed_error_email_is_tried_again_without_a_loop(alerts, monkeypatch):
    out, state = alerts
    state["ok"] = False
    errorlog.record(kind="system", message="smtp down")
    errorlog.send_alerts()
    _mail_again()
    state["ok"] = True
    errorlog.send_alerts()
    assert len(out) == 2 and errorlog.send_alerts() is None
    monkeypatch.setattr(errorlog, "_mailer", threading.current_thread())
    logging.getLogger("pageantvote.mail").error("email failed")
    assert errorlog.find()[1] == 1


def test_mailer_thread_sends_and_stops(monkeypatch):
    from app.services import mail
    done = threading.Event()
    monkeypatch.setattr(settings, "error_email", "boss@example.com")
    monkeypatch.setattr(mail, "send", lambda *a, **k: done.set() or True)
    errorlog.record(kind="crash", message="x")
    thread = errorlog._mailer
    assert done.wait(5)
    if thread:
        thread.join(5)
    assert errorlog._mailer is None


def test_recording_never_raises(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "error_db", tmp_path / "file" / "x.db")
    (tmp_path / "file").write_text("not a folder")
    errorlog.record(kind="crash", message="x")


def test_only_staff_can_read(browser, db):
    assert browser.get("/errors").status_code == 303
    r = browser.get("/", headers=HOST)
    assert r.status_code == 303 and r.headers["location"].endswith("/errors/open")
    make_user(db)
    browser.login("ana@example.com", "secret-pass")
    assert browser.get("/errors").status_code == 403
    assert browser.get("/errors/open").status_code == 403


def test_staff_handover_to_the_subdomain(browser, db):
    admin = make_user(db, "boss@example.com", Role.admin)
    errorlog.record(kind="payment", message="<b>declined</b>", process="Starting a payment", user_id=admin.id)
    browser.login(admin.email, "secret-pass")
    url = browser.get("/errors/open").headers["location"]
    assert url.startswith(f"https://{settings.errors_host}/errors/enter?t=")
    path = url.split(settings.errors_host, 1)[1]
    assert browser.get(path).status_code == 404  # only on the subdomain
    other = TestClient(app, follow_redirects=False, base_url=f"http://{settings.errors_host}")
    assert other.get("/errors/enter?t=forged").headers["location"].endswith("/errors/open")
    assert other.get(path).headers["location"] == "/"
    html = other.get("/").text
    assert "Ana Cruz" in html and "boss@example.com" in html and "&lt;b&gt;declined" in html
    assert "No errors match" in other.get("/?q=zzz").text and "declined" in other.get("/?q=ana+cruz").text
    assert other.get("/manage/users").status_code == 302  # the rest of the site stays on the main host
    admin.role = Role.user
    db.merge(admin)
    db.commit()
    assert other.get("/").status_code == 403
