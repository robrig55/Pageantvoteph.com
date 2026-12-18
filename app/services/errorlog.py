"""Error log behind errors.pageantvote.com: when something went wrong, for whom, and what they were doing.

Rows live in their own SQLite file (settings.error_db), not in Postgres: the worst errors are the ones where
Postgres itself is out of connections. Nothing in here may ever break a request, so writes swallow every failure.

How rows get in:
- ErrorLogMiddleware sees every request: crashes (unhandled exceptions, 5xx) and 4xx answers given to real visitors.
- note() adds the story from inside a request: web.render/web.flash pass on the message the visitor saw, payments and
  the OAuth/email sign-in say what really failed.
- LogHandler copies log.error()/log.exception() calls of the "pageantvote.*" loggers (failed emails, reCAPTCHA).

New rows are emailed to settings.error_email: the first at once, later ones together, at most one email per MAIL_EVERY.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import random
import re
import sqlite3
import threading
import time
import traceback
from contextlib import closing
from datetime import datetime, timedelta, timezone
from html import escape
from zoneinfo import ZoneInfo

from starlette.requests import ClientDisconnect

from ..config import settings

log = logging.getLogger("errorlog")  # deliberately outside "pageantvote.*": LogHandler must not feed itself

KINDS = {"crash": "Crash", "payment": "Payment", "system": "Email / service", "refused": "Refused", "missing": "Page not found"}
KEEP_DAYS = 90
GROUP_WINDOW = timedelta(hours=1)  # the same error for the same visitor within this time is one row with a counter
MAIL_EVERY = timedelta(minutes=5)
MAIL_ROWS = 25  # errors written out in one email; the rest are counted and linked

# Alerts that are part of normal use, not errors.
NORMAL_MESSAGES = {"You need to sign in for access to this page.", "Payment canceled."}
NORMAL_ENDPOINTS = {"free_vote"}  # "you already voted today", "voting is not open": the voting rules at work

# endpoint function -> what the visitor was doing. Anything not listed shows its function name in words.
PROCESS = {
    "free_vote": "Casting a free vote", "checkout": "Starting a payment", "paypal_order": "Starting a PayPal payment",
    "payment_return": "Returning from payment", "payment_cancel": "Cancelling a payment",
    "payment_status": "Checking a payment's status", "gateway_callback": "Payment confirmation from the gateway",
    "deposit_form": "Opening the direct deposit form", "deposit_submit": "Sending a direct deposit",
    "quote_api": "Loading payment prices", "methods_fragment": "Loading payment methods",
    "login_page": "Opening the login page", "login_submit": "Logging in", "email_continue": "Logging in or signing up by email",
    "register": "Creating an account", "oauth_start": "Logging in with Google/Facebook",
    "oauth_callback": "Logging in with Google/Facebook", "verify_email_page": "Verifying their email",
    "verify_email_submit": "Verifying their email", "forgot_submit": "Requesting a password reset",
    "reset_submit": "Resetting their password", "do_logout": "Logging out",
}

_request: contextvars.ContextVar[dict | None] = contextvars.ContextVar("errorlog_request", default=None)


# ------------------------------------------------------------------ storage

_SCHEMA = """
CREATE TABLE IF NOT EXISTS errors (
  id INTEGER PRIMARY KEY, grp TEXT NOT NULL, first_at TEXT NOT NULL, last_at TEXT NOT NULL, count INTEGER NOT NULL DEFAULT 1,
  kind TEXT NOT NULL, status INTEGER, process TEXT NOT NULL, method TEXT, path TEXT, user_id INTEGER, acting_admin_id INTEGER,
  email TEXT, ip TEXT, device TEXT, message TEXT NOT NULL, detail TEXT);
CREATE INDEX IF NOT EXISTS errors_last ON errors (last_at);
CREATE INDEX IF NOT EXISTS errors_grp ON errors (grp, last_at);
CREATE TABLE IF NOT EXISTS to_mail (error_id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS mail_state (id INTEGER PRIMARY KEY CHECK (id = 1), next_at TEXT NOT NULL);
INSERT OR IGNORE INTO mail_state VALUES (1, '');
"""


def _connect() -> sqlite3.Connection:
    settings.error_db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(settings.error_db, timeout=2, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(_SCHEMA)
    return con


def _clean(text: str) -> str:
    """SQLAlchemy errors quote the statement's values, which can include emails and password hashes."""
    return re.sub(r"\[parameters: .*?\](?=\n|$)", "[parameters hidden]", text, flags=re.S)


def record(**row) -> None:
    """Writes one error. Never raises."""
    try:
        now = datetime.now(timezone.utc)
        row = {k: row.get(k) for k in ("kind", "status", "process", "method", "path", "user_id", "acting_admin_id",
                                       "email", "ip", "device", "message", "detail")}
        row["message"] = _clean(str(row["message"] or "Unknown error")).strip()[:600]
        row["detail"] = _clean(row["detail"])[-8000:] if row["detail"] else None
        row["process"] = row["process"] or "Background work"
        who = row["user_id"] or row["email"] or row["ip"]
        grp = hashlib.sha1(f"{row['kind']}|{who}|{row['method']}|{row['path']}|{row['message']}".encode()).hexdigest()
        with closing(_connect()) as con:
            con.execute("BEGIN IMMEDIATE")
            same = con.execute("SELECT id FROM errors WHERE grp = ? AND last_at > ? ORDER BY last_at DESC LIMIT 1",
                               (grp, (now - GROUP_WINDOW).isoformat())).fetchone()
            if same:
                con.execute("UPDATE errors SET count = count + 1, last_at = ? WHERE id = ?", (now.isoformat(), same["id"]))
            else:
                row.update(grp=grp, first_at=now.isoformat(), last_at=now.isoformat())
                new = con.execute(f"INSERT INTO errors ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))
                if settings.error_email:
                    con.execute("INSERT INTO to_mail VALUES (?)", (new.lastrowid,))
            if random.random() < 0.01:
                con.execute("DELETE FROM errors WHERE last_at < ?", ((now - timedelta(days=KEEP_DAYS)).isoformat(),))
            con.execute("COMMIT")
        if settings.error_email and not same:
            _wake_mailer()
    except Exception as e:  # noqa: BLE001 - logging an error must not cause another one
        log.warning("could not record an error: %s", e)


def find(kind: str = "", q: str = "", days: int = 7, page: int = 1, per_page: int = 50,
         user_ids: list[int] | None = None) -> tuple[list[dict], int, dict[str, int]]:
    """(rows of this page, number of rows, rows per kind), newest first. user_ids: users whose name matches q."""
    where, args = ["last_at > ?"], [(datetime.now(timezone.utc) - timedelta(days=days)).isoformat()]
    if q:
        like = "%" + re.sub(r"([%_\\])", r"\\\1", q) + "%"
        cols = ("process", "path", "email", "ip", "message")
        ids = [int(i) for i in user_ids or []]
        ors = [f"{c} LIKE ? ESCAPE '\\'" for c in cols] + ([f"user_id IN ({','.join('?' * len(ids))})"] if ids else [])
        where.append("(" + " OR ".join(ors) + ")")
        args += [like] * len(cols) + ids
    sql = " AND ".join(where)
    with closing(_connect()) as con:
        counts = {r["kind"]: r["n"] for r in con.execute(f"SELECT kind, COUNT(*) n FROM errors WHERE {sql} GROUP BY kind", args)}
        total = counts.get(kind, 0) if kind else sum(counts.values())
        if kind:
            sql, args = sql + " AND kind = ?", [*args, kind]
        rows = con.execute(f"SELECT * FROM errors WHERE {sql} ORDER BY last_at DESC, id DESC LIMIT ? OFFSET ?",
                           [*args, per_page, (page - 1) * per_page]).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["first_at"], d["last_at"] = datetime.fromisoformat(d["first_at"]), datetime.fromisoformat(d["last_at"])
        out.append(d)
    return out, total, counts


# ------------------------------------------------------------------ emails

_mailer: threading.Thread | None = None
_mailer_lock = threading.Lock()


def _wake_mailer() -> None:
    """One background thread per process while there is something to send. All processes share the queue in the file."""
    global _mailer
    with _mailer_lock:
        if _mailer is None or not _mailer.is_alive():
            _mailer = threading.Thread(target=_mail_loop, name="errorlog-mail", daemon=True)
            _mailer.start()


def _mail_loop() -> None:
    while True:
        try:
            wait = send_alerts()
        except Exception as e:  # noqa: BLE001
            log.warning("could not send error emails: %s", e)
            wait = MAIL_EVERY.total_seconds()
        if wait is None:
            with _mailer_lock:  # nothing left; a row added just now either sees this thread gone or is seen here
                with closing(_connect()) as con:
                    if not con.execute("SELECT 1 FROM to_mail LIMIT 1").fetchone():
                        global _mailer
                        _mailer = None
                        return
            wait = 1
        time.sleep(wait)


def send_alerts() -> float | None:
    """Emails the waiting errors if it's time. Returns seconds until the next try, or None when nothing is waiting."""
    from . import mail
    now = datetime.now(timezone.utc)
    with closing(_connect()) as con:
        con.execute("BEGIN IMMEDIATE")  # several processes: only one gets the batch
        ids = [r["error_id"] for r in con.execute("SELECT error_id FROM to_mail ORDER BY error_id")]
        next_at = con.execute("SELECT next_at FROM mail_state").fetchone()["next_at"]
        if not ids or next_at > now.isoformat():
            con.execute("COMMIT")
            return max(1.0, (datetime.fromisoformat(next_at) - now).total_seconds()) if ids else None
        con.execute("UPDATE mail_state SET next_at = ?", ((now + MAIL_EVERY).isoformat(),))
        con.execute("DELETE FROM to_mail WHERE error_id <= ?", (ids[-1],))
        con.execute("COMMIT")
        marks = ",".join("?" * len(ids[:MAIL_ROWS]))
        rows = [dict(r) for r in con.execute(f"SELECT * FROM errors WHERE id IN ({marks}) ORDER BY id", ids[:MAIL_ROWS])]
    if rows:
        subject, text, html = _alert(rows, len(ids))
        sent = [mail.send(to.strip(), subject, text, html=html) for to in settings.error_email.split(",") if to.strip()]
        if not any(sent):
            with closing(_connect()) as con:
                con.executemany("INSERT OR IGNORE INTO to_mail VALUES (?)", [(i,) for i in ids])
            return MAIL_EVERY.total_seconds()
    return 1.0  # look once more for rows that came in meanwhile


def _names(ids: set[int]) -> dict[int, str]:
    """Names for the email. The main database may be the thing that's down, so this can come back empty."""
    if not ids:
        return {}
    try:
        from sqlalchemy import select

        from ..db import SessionLocal
        from ..models import User
        with SessionLocal() as db:
            return {u.id: f"{u.name} ({u.email})" if u.email else u.name
                    for u in db.scalars(select(User).where(User.id.in_(ids)))}
    except Exception as e:  # noqa: BLE001
        log.warning("no user names for the error email: %s", e)
        return {}


def _alert(rows: list[dict], total: int) -> tuple[str, str, str]:
    from . import mail
    names = _names({r["user_id"] for r in rows if r["user_id"]})
    zone = ZoneInfo(settings.errors_timezone)
    city = settings.errors_timezone.split("/")[-1].replace("_", " ")
    site = settings.base_url.split("//")[-1].rstrip("/")
    text, cards = [], []
    for r in rows:
        when = datetime.fromisoformat(r["first_at"]).astimezone(zone).strftime("%b %d, %Y %I:%M:%S %p") + f" ({city})"
        who = (names.get(r["user_id"]) or f"User #{r['user_id']}") if r["user_id"] else r["email"] or ("Guest" if r["ip"] else "System")
        at = " ".join(x for x in (r["method"], r["path"]) if x)
        facts = [("When", when), ("User", who), ("Process", r["process"]), ("Page", at), ("Error", r["message"])]
        facts = [(k, v) for k, v in facts if v]
        text.append("\n".join([KINDS.get(r["kind"], r["kind"]).upper(), *(f"{k}: {v}" for k, v in facts)]))
        cards.append(
            '<div style="border:1px solid #ebe6dc;border-radius:12px;padding:14px 16px;margin:0 0 12px;font-size:14px;line-height:1.5;word-break:break-word">'
            f'<div style="font-weight:700;margin-bottom:4px">{escape(KINDS.get(r["kind"], r["kind"]))}</div>'
            + "".join(f'<div><span style="color:#6f685c">{k}:</span> {escape(str(v))}</div>' for k, v in facts) + "</div>")
    more = f"And {total - len(rows)} more." if total > len(rows) else ""
    url = f"https://{settings.errors_host}/"
    first = rows[0]
    subject = (f"[{site}] {KINDS.get(first['kind'], first['kind'])}: {first['process']}" if total == 1
               else f"[{site}] {total} new errors")
    button = (f'<p style="text-align:center;margin:18px 0 0"><a href="{url}" style="display:inline-block;background:#0c0b0a;'
              'color:#fff;text-decoration:none;border-radius:10px;padding:11px 20px;font-size:15px">Open the error log</a></p>')
    title = "New error" if total == 1 else f"{total} new errors"
    html = mail.layout(title, f"On {escape(site)}", "".join(cards) + (f"<p>{more}</p>" if more else "") + button)
    return " ".join(subject.split())[:150], "\n\n".join([*text, *([more] if more else []), f"Error log: {url}"]) + "\n", html


# ------------------------------------------------------------------ what happened in this request

def note(message: object, kind: str | None = None, email: object = None, detail: str | None = None) -> None:
    """Tell the log what went wrong in the current request. Without `kind` it follows from the response status."""
    ctx = _request.get()
    if ctx is not None and message:
        ctx["notes"].append({"message": str(message), "kind": kind, "email": str(email)[:254] if email else None,
                             "detail": detail})


class LogHandler(logging.Handler):
    """log.error()/log.exception() of the site's own loggers -> a "system" row."""

    def emit(self, rec: logging.LogRecord) -> None:
        if threading.current_thread() is _mailer:
            return  # the alert email itself failed: recording that would ask for another email
        try:
            msg = rec.getMessage()
            detail = "".join(traceback.format_exception(*rec.exc_info)) if rec.exc_info else None
            if rec.exc_info and rec.exc_info[1]:
                msg += f": {rec.exc_info[1]}"
            ctx = _request.get()
            if ctx is None or ctx["done"]:  # a background task: the request's own rows are already written
                record(**(_who_and_what(ctx["scope"]) if ctx else {}), kind="system", message=msg, detail=detail)
            else:
                note(msg, "system", detail=detail)
        except Exception as e:  # noqa: BLE001
            log.warning("could not record a log line: %s", e)


def install_log_handler() -> None:
    logger = logging.getLogger("pageantvote")
    if not any(isinstance(h, LogHandler) for h in logger.handlers):
        logger.addHandler(LogHandler(level=logging.ERROR))


def _header(scope, name: bytes) -> str:
    return next((v.decode("latin-1") for k, v in scope.get("headers") or [] if k == name), "")


def _device(ua: str) -> str | None:
    if not ua:
        return None
    platform = next((p for p in ("Android", "iPhone", "iPad", "Windows", "Macintosh", "Linux") if p in ua), "Other")
    browser = next((n for k, n in (("FBAN", "Facebook app"), ("FBAV", "Facebook app"), ("Instagram", "Instagram app"),
                                   ("Edg", "Edge"), ("OPR", "Opera"), ("Chrome", "Chrome"), ("CriOS", "Chrome"),
                                   ("Firefox", "Firefox"), ("Safari", "Safari")) if k in ua), "Other")
    return f"{platform.replace('Macintosh', 'Mac')}, {browser}"


def _process(scope) -> str:
    name = getattr(scope.get("endpoint"), "__name__", "")
    label = PROCESS.get(name) or (name.strip("_").replace("_", " ").capitalize() if name else "Opening a page")
    p = scope.get("path_params") or {}
    about = [f"{word} #{p[key]}" for key, word in (("pageant_id", "pageant"), ("contestant_id", "contestant")) if p.get(key)]
    if p.get("ref"):
        about.append(f"payment {p['ref']}")
    if p.get("action"):
        about.insert(0, str(p["action"]).replace("_", " "))
    return f"{label} ({', '.join(about)})" if about else label


def _who_and_what(scope) -> dict:
    session = scope.get("session") or {}
    uid, simulated = session.get("uid"), session.get("simulate")
    return {"process": _process(scope), "method": scope.get("method"), "path": scope.get("path", "")[:500],
            "user_id": simulated or uid, "acting_admin_id": uid if simulated else None,
            "ip": (scope.get("client") or [None])[0], "device": _device(_header(scope, b"user-agent"))}


def _real_visitor(scope, status: int) -> bool:
    """Bots cause thousands of 4xx a day. Visitors have our session cookie, and for a missing page to count they must
    be signed in or have followed a link on this site."""
    if scope.get("path") == "/api/payments/callback":
        return True
    if f"{settings.session_cookie}=" not in _header(scope, b"cookie"):
        return False
    if status not in (404, 405):
        return True
    host = _header(scope, b"host")
    return bool((scope.get("session") or {}).get("uid")) or (bool(host) and f"//{host}/" in _header(scope, b"referer"))


def _finish(ctx: dict, status: int | None, body: bytes, exc: Exception | None) -> None:
    scope, notes = ctx["scope"], ctx["notes"]
    ctx["done"] = True
    base = {**_who_and_what(scope), "status": status}
    if exc is not None:
        record(**{**base, "status": 500}, kind="crash", message=f"{type(exc).__name__}: {exc}",
               detail="".join(traceback.format_exception(exc)))
    status = status or 500
    endpoint = getattr(scope.get("endpoint"), "__name__", "")
    by_status = "crash" if status >= 500 else "missing" if status in (404, 405) else "refused"
    # what really failed (payment, email) beats the general message shown to the visitor
    causes = [n for n in notes if n["kind"] in ("payment", "system")]
    for n in causes:
        record(**{**base, "email": n["email"]}, kind=n["kind"], message=n["message"], detail=n["detail"])
    if causes or exc is not None:
        return
    shown = [n for n in notes if n["message"] not in NORMAL_MESSAGES]
    if status >= 500 or (status >= 400 and _real_visitor(scope, status)):
        n = shown[-1] if shown else {}
        message = n.get("message")
        if not message and body:
            try:
                message = json.loads(body).get("error")
            except (ValueError, AttributeError):
                pass
        record(**{**base, "email": n.get("email")}, kind=by_status, message=message or f"HTTP {status}")
    elif status < 400 and shown and endpoint not in NORMAL_ENDPOINTS and _real_visitor(scope, status):
        record(**{**base, "email": shown[-1]["email"]}, kind="refused", message=shown[-1]["message"])


class ErrorLogMiddleware:
    """ASGI, outermost: watches each request and writes down the ones that went wrong. Changes nothing about them."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"].startswith(("/static/", "/media/", "/system/")):
            return await self.app(scope, receive, send)
        ctx = {"notes": [], "scope": scope, "done": False}
        token = _request.set(ctx)
        status, body, json_answer = None, b"", False

        async def watch(message):
            nonlocal status, body, json_answer
            if message["type"] == "http.response.start":
                status = message["status"]
                json_answer = any(k.lower() == b"content-type" and b"json" in v for k, v in message.get("headers", []))
            elif message["type"] == "http.response.body":
                if json_answer and status >= 400 and len(body) < 4000:
                    body += message.get("body", b"")
                if not message.get("more_body") and not ctx["done"]:
                    self._safe_finish(ctx, status, body, None)  # before background tasks, which can take long
            await send(message)

        try:
            await self.app(scope, receive, watch)
        except ClientDisconnect:
            raise
        except Exception as e:
            self._safe_finish(ctx, status, body, e)
            raise
        finally:
            _request.reset(token)

    @staticmethod
    def _safe_finish(ctx, status, body, exc) -> None:
        try:
            _finish(ctx, status, body, exc)
        except Exception as e:  # noqa: BLE001
            log.warning("could not record an error: %s", e)
