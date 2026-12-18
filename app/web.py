"""Template rendering, flash messages, redirects, pagination."""
from __future__ import annotations

import math
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse

from fastapi import Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import ROOT, settings
from .constants import CURRENCY_SYMBOL, TIMEZONES
from .security import csrf_token
from .services import errorlog, fx, images, pv1
from .services import pageants as pg

templates = Jinja2Templates(directory=str(ROOT / "app" / "templates"))


def flash(request: Request, message: str, level: str = "notice") -> None:
    request.session.setdefault("_flash", []).append([level, message])
    if level == "alert":
        errorlog.note(message)


def pop_flashes(request: Request) -> list[list[str]]:
    return request.session.pop("_flash", [])


def render(request: Request, name: str, ctx: dict[str, Any] | None = None, status: int = 200):
    from .security import current_user  # noqa: F401  (current user is cached on request.state)
    base = {"request": request, "user": getattr(request.state, "user", None), "settings": settings,
            "simulating": bool(request.session.get("simulate"))}
    if status >= 400 and ctx:
        errorlog.note(ctx.get("error") or ctx.get("message"), email=ctx.get("email"))
    return templates.TemplateResponse(request, name, {**base, **(ctx or {})}, status_code=status)


def redirect(url: str, request: Request | None = None, message: str | None = None, level: str = "notice"):
    if request is not None and message:
        flash(request, message, level)
    return RedirectResponse(url, status_code=303)


def back(request: Request, fallback: str = "/") -> str:
    ref = request.headers.get("referer")
    if ref and urlparse(ref).netloc == request.url.netloc:
        return ref
    return fallback


def safe_next(url: str | None, fallback: str = "/") -> str:
    """Only allow same-site relative redirects."""
    if url and url.startswith("/") and not url.startswith("//") and "\\" not in url:
        return url
    return fallback


class Page:
    def __init__(self, db: Session, stmt, page: int, per_page: int):
        self.page = max(1, page)
        self.per_page = per_page
        self.total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
        self.pages = max(1, math.ceil(self.total / per_page))
        self.items = db.scalars(stmt.limit(per_page).offset((self.page - 1) * per_page)).all()

    def url(self, request: Request, page: int) -> str:
        params = dict(request.query_params)
        params["page"] = str(page)
        return f"{request.url.path}?{urlencode(params)}"

    @property
    def window(self) -> list[int]:
        lo, hi = max(1, self.page - 3), min(self.pages, self.page + 3)
        return list(range(lo, hi + 1))


# ---------------------------------------------------------------- template filters

def fmt_money(v: Any, currency: str | None = None, symbol: bool = False) -> str:
    if v is None:
        v = 0
    d = Decimal(str(v))
    s = f"{d:,.2f}"
    if symbol:
        return f"{CURRENCY_SYMBOL}{s}"
    return f"{currency} {s}" if currency else s


def fmt_price(v: Any) -> str:
    """Package prices: drop trailing .00 like the old site."""
    d = Decimal(str(v))
    return f"{d:,.0f}" if d == d.to_integral() else f"{d:,.2f}"


def fmt_dt(dt: datetime | None, p=None, fmt: str = "%b %d, %Y %I:%M %p") -> str:
    if not dt:
        return ""
    d = pg.local(dt, p) if p is not None else pg.aware(dt).astimezone(pg.zone(None))
    return d.strftime(fmt)


def fmt_int(v: Any) -> str:
    return f"{int(v or 0):,}"


def plural(n: int, word: str, suffix: str = "s") -> str:
    return f"{n:,} {word}{'' if n == 1 else suffix}"


templates.env.globals.update(
    csrf_token=csrf_token,
    img=images.url,
    pg=pg,
    TIMEZONES=TIMEZONES,
    pop_flashes=pop_flashes,
    now=pg.now_utc,
    pv1_link=pv1.link,     # pageant's <Title>.pv1.live link, or None (Share Link button)
    pv1_contestant_link=pv1.contestant_link,   # candidate's <Title>.pv1.live/<slug> link, or None
    fx_known=fx.known,     # Boost window: show the currency picker only when we have a rate
)
# note: `int` stays Jinja's built-in (templates do math with it); use `num` for "1,234" display
templates.env.filters.update(money=fmt_money, price=fmt_price, dt=fmt_dt, num=fmt_int)
templates.env.globals["plural"] = plural


def csrf_field(request: Request) -> Markup:
    return Markup(f'<input type="hidden" name="csrf_token" value="{csrf_token(request)}">')


templates.env.globals["csrf_field"] = csrf_field


def login_providers() -> list[str]:
    """Social sign-in options whose keys are set (the others show "not available yet")."""
    return [p for p in ("google", "facebook") if getattr(settings, f"{p}_client_id")
            and (p != "google" or settings.google_login)]


templates.env.globals["login_providers"] = login_providers
templates.env.globals["settings"] = settings

_STATIC_DIR = Path(__file__).resolve().parent / "static"


def static(path: str) -> str:
    """'/static/<path>?v=<mtime>' so browsers fetch a fresh copy whenever the file changes (no stale CSS/JS)."""
    try:
        v = int((_STATIC_DIR / path).stat().st_mtime)
    except OSError:
        return f"/static/{path}"
    return f"/static/{path}?v={v}"


templates.env.globals["static"] = static


def pending_counts() -> dict[str, int]:
    """Pending withdrawals and direct deposits, shown on the money tabs like legacy "Withdrawals (1)"."""
    from .db import SessionLocal
    from .models import DepositRequest, DepositStatus, Withdrawal, WithdrawalStatus
    with SessionLocal() as db:
        return {"/withdrawals": db.scalar(select(func.count()).where(Withdrawal.status == WithdrawalStatus.pending)) or 0,
                "/vote-requests": db.scalar(select(func.count()).where(DepositRequest.status == DepositStatus.pending)) or 0}


templates.env.globals["pending_counts"] = pending_counts


def paypal_client_id() -> str | None:
    """Client id for PayPal's Smart Buttons in the Boost window (None: use the redirect checkout)."""
    from .services import payments
    return payments.paypal_client_id()


templates.env.globals["paypal_client_id"] = paypal_client_id
