"""Passwords, one-time codes, sessions, CSRF and access control."""
from __future__ import annotations

import hmac
import secrets
from datetime import timedelta

import bcrypt
from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from .db import get_db, utcnow
from .models import User
from .services.pageants import aware

CODE_TTL = timedelta(minutes=15)
CODE_MAX_ATTEMPTS = 5


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode()[:72], bcrypt.gensalt()).decode()


def check_password(pw: str, hashed: str | None) -> bool:
    if not hashed:
        return False
    try:
        return bcrypt.checkpw(pw.encode()[:72], hashed.encode())
    except ValueError:
        return False


def issue_code(user: User, purpose: str, email: str | None = None) -> str:
    """6-digit code for email verification / password reset; only its hash is stored."""
    code = f"{secrets.randbelow(900000) + 100000}"
    user.code_hash = bcrypt.hashpw(code.encode(), bcrypt.gensalt(rounds=6)).decode()
    user.code_purpose, user.code_email = purpose, email
    user.code_expires_at = utcnow() + CODE_TTL
    user.code_attempts = 0
    return code


def check_code(user: User, purpose: str, code: str) -> bool:
    code = (code or "").replace(" ", "")
    if (user.code_purpose != purpose or not user.code_hash or not user.code_expires_at
            or aware(user.code_expires_at) < utcnow() or user.code_attempts >= CODE_MAX_ATTEMPTS):
        return False
    user.code_attempts += 1
    if bcrypt.checkpw(code.encode(), user.code_hash.encode()):
        user.code_hash = user.code_purpose = None
        user.code_expires_at = None
        return True
    return False


# ---------------------------------------------------------------- sessions

def login(request: Request, user: User, method: str = "email") -> None:
    """method: "email", "google" or "facebook"; staff see it next to the user's name."""
    request.session.clear()
    request.session["uid"] = user.id
    request.session["csrf"] = secrets.token_urlsafe(24)
    user.last_login_at = utcnow()
    user.info = {**(user.info or {}), "login": method}


def logout(request: Request) -> None:
    request.session.clear()


def current_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    cached = getattr(request.state, "user", False)
    if cached is not False:
        return cached
    uid, sim = request.session.get("uid"), request.session.get("simulate")
    user = db.get(User, uid) if uid else None
    if sim:
        target = db.get(User, sim)
        if user and target and user.can_manage(target):
            user = target
        else:  # demoted, or the account became a superadmin meanwhile: back to their own account
            request.session.pop("simulate", None)
    if user and (user.disabled or user.removed):
        user = None
    request.state.user = user
    return user


def real_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    """The signed-in admin, even while they are simulating another user."""
    uid = request.session.get("uid")
    return db.get(User, uid) if uid else None


class LoginRequired(Exception):
    pass


class AccountBlocked(Exception):
    """A blocked user opened one of their account pages (user, 2026-12-27: blocked users can't see their account)."""


def require_user(user: User | None = Depends(current_user)) -> User:
    if not user:
        raise LoginRequired()
    return user


def require_staff(user: User = Depends(require_user)) -> User:
    if not user.is_staff:
        raise HTTPException(403, "Not allowed")
    return user


# ---------------------------------------------------------------- CSRF

def csrf_token(request: Request) -> str:
    tok = request.session.get("csrf")
    if not tok:
        tok = request.session["csrf"] = secrets.token_urlsafe(24)
    return tok


CSRF_EXEMPT = ("/api/payments/callback",)


async def verify_csrf(request: Request) -> None:
    if request.method in ("GET", "HEAD", "OPTIONS") or request.url.path in CSRF_EXEMPT:
        return
    expected = request.session.get("csrf")
    if not expected:
        raise HTTPException(400, "Your session expired. Please go back, reload the page and try again.")
    # htmx sends the token as a header; it can be stale right after login/logout (the token rotates but the
    # page's <body> attributes aren't swapped), so a matching token in the submitted form also counts.
    header = request.headers.get("x-csrf-token")
    if header and hmac.compare_digest(header, expected):
        return
    form = await request.form()  # cached by Starlette; endpoints can read it again
    sent = form.get("csrf_token")
    if not sent or not hmac.compare_digest(str(sent), expected):
        raise HTTPException(400, "Your session expired. Please go back, reload the page and try again.")
