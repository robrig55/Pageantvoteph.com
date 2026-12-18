"""errors.pageantvote.com: the error log (services/errorlog.py), staff only.

The subdomain has its own cookies, so staff are handed over from the main site, where every login method works:
errors host "/" -> main site /errors/open (normal login, staff check) -> errors host /errors/enter?t=<60 s token>.
The staff check runs again on every page view."""
from __future__ import annotations

from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models import User
from ..security import LoginRequired, current_user, require_staff
from ..services import errorlog
from ..web import render

router = APIRouter(include_in_schema=False)
_tokens = URLSafeTimedSerializer(settings.secret_key, salt="errors-host-login")
PER_PAGE = 50
RANGES = {1: "24 hours", 7: "7 days", 30: "30 days", 90: "90 days"}


def _private(resp):
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


@router.get("/errors/open")
def errors_open(user: User = Depends(require_staff)):
    return _private(RedirectResponse(f"https://{settings.errors_host}/errors/enter?t={_tokens.dumps(user.id)}", 303))


@router.get("/errors/enter")
def errors_enter(request: Request, t: str = ""):
    if not request.scope.get("errors_host"):
        raise HTTPException(404)
    try:
        uid = _tokens.loads(t, max_age=60)
    except BadSignature:
        return _private(RedirectResponse(settings.base_url.rstrip("/") + "/errors/open", 303))
    request.session.clear()
    request.session["uid"] = uid
    return _private(RedirectResponse("/", 303))


@router.get("/errors")
def errors_page(request: Request, kind: str = "", q: str = "", days: int = 7, page: int = 1,
                db: Session = Depends(get_db), user: User | None = Depends(current_user)):
    on_host = bool(request.scope.get("errors_host"))
    if on_host and not user:
        return _private(RedirectResponse(settings.base_url.rstrip("/") + "/errors/open", 303))
    if not user:
        raise LoginRequired()
    require_staff(user)
    kind, q = kind if kind in errorlog.KINDS else "", q.strip()[:100]
    days, page = days if days in RANGES else 7, min(max(1, page), 100_000)
    ids = []
    if q:
        name = func.concat(User.first_name, " ", User.last_name)
        ids = list(db.scalars(select(User.id).where(or_(name.icontains(q, autoescape=True),
                                                        User.email.icontains(q, autoescape=True))).limit(300)))
    rows, total, counts = errorlog.find(kind, q, days, page, PER_PAGE, ids)
    wanted = {r[k] for r in rows for k in ("user_id", "acting_admin_id") if r[k]}
    users = {u.id: u for u in db.scalars(select(User).where(User.id.in_(wanted)))} if wanted else {}
    base = "/" if on_host else "/errors"

    def link(**kw) -> str:
        params = {"kind": kind, "q": q, "days": days, **kw}
        return f"{base}?{urlencode({k: v for k, v in params.items() if v})}"

    zone = ZoneInfo(settings.errors_timezone)
    return _private(render(request, "errors.html", {
        "rows": rows, "total": total, "counts": counts, "users": users, "kinds": errorlog.KINDS, "ranges": RANGES,
        "kind": kind, "q": q, "days": days, "page": page, "pages": max(1, -(-total // PER_PAGE)), "link": link,
        "base": base, "site": settings.base_url.rstrip("/"), "keep_days": errorlog.KEEP_DAYS,
        "when": lambda d: d.astimezone(zone), "zone": settings.errors_timezone.split("/")[-1].replace("_", " ")}))

