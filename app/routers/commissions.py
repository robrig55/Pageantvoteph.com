"""Public organizer commission rates. Served at /commissions, and at the root of
settings.commissions_host (commissions.pageantvote.com) via CommissionsHostRouter in main.py."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..services import commissions as cm
from ..web import render

router = APIRouter()


@router.get("/commissions")
def commissions(request: Request, currency: str = "", db: Session = Depends(get_db)):
    card = cm.rate_card(db)
    cur = currency.strip().upper()
    if cur not in card:
        cur = cm.DEFAULT_CURRENCY if cm.DEFAULT_CURRENCY in card else next(iter(card), "")
    on_host = bool(request.scope.get("commissions_host"))
    return render(request, "commissions.html", {
        "card": card, "selected": card.get(cur), "boost_pct": cm.boost_share_percent(),
        "amount": cm.fmt_amount, "rate": cm.fmt_rate, "sym": cm.with_symbol,
        # on commissions.pageantvote.com the page lives at "/"; links to the rest of the site go to base_url
        "page_path": "/" if on_host else "/commissions",
        "site": settings.base_url.rstrip("/") if on_host else "",
    })
