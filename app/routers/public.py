"""Public pages: home, pageant lists, pageant & contestant pages, rankings, clocks, info pages."""
from __future__ import annotations

import random
import time
import re
from urllib.parse import quote

import pycountry
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from ..config import settings
from ..constants import CONTENT_NO_PREVIEW, PAYMENT_METHODS, PREMIUM_CODE
from ..db import get_db
from ..models import (Category, Contestant, Content, Gender, HomeCard, HomeCarouselItem, Package, Pageant, PageantStatus,
                      Transaction, TxKind, TxStatus, User, Vote)
from ..security import current_user
from ..services import pageants as pg
from ..services import captcha, legal, mail, payments, places, store, terms, voting
from ..web import Page, redirect, render

router = APIRouter()


def get_visible_pageant(db: Session, pageant_id: int, user: User | None) -> Pageant:
    p = db.scalar(select(Pageant).where(Pageant.id == pageant_id)
                  .options(selectinload(Pageant.contestants).selectinload(Contestant.photos),
                           selectinload(Pageant.promos), selectinload(Pageant.user)))
    if not p or not pg.visible_to(p, user):
        raise HTTPException(404, "Pageant not found!")
    return p


_STATS_CACHE: dict = {"at": 0.0, "data": None}
STATS_TTL = 300  # seconds: the counts scan millions of user/vote rows, so compute them at most every 5 minutes


def home_stats(db: Session) -> dict:
    if _STATS_CACHE["data"] is not None and time.monotonic() - _STATS_CACHE["at"] < STATS_TTL:
        return _STATS_CACHE["data"]
    _STATS_CACHE["data"], _STATS_CACHE["at"] = _home_stats(db), time.monotonic()
    return _STATS_CACHE["data"]


def _home_stats(db: Session) -> dict:
    return {
        # PH: provinces/regions instead of countries (nearly every pageant is in the Philippines)
        "provinces": db.scalar(select(func.count(func.distinct(func.lower(Pageant.state)))).where(Pageant.state.is_not(None), Pageant.state != "")) or 0,
        "pageants": db.scalar(select(func.count(Pageant.id)).where(Pageant.status.not_in([PageantStatus.draft, PageantStatus.deleted]))) or 0,
        "users": db.scalar(select(func.count(User.id))) or 0,
        "votes": db.scalar(select(func.coalesce(func.sum(Vote.quantity), 0))) or 0,
    }


def _home(request: Request, db: Session, which: str):
    now = pg.now_utc()
    published = select(Pageant).where(Pageant.status == PageantStatus.published)
    current = db.scalars(published.where(Pageant.voting_end > now).order_by(Pageant.voting_start)).all()
    if which == "classic":
        past = db.scalars(published.where(Pageant.voting_end <= now).order_by(Pageant.name).limit(19)).all()
        return render(request, "home_classic.html", {"current": sorted(current, key=lambda p: p.name)[:19], "past": past})
    past = db.scalars(published.where(Pageant.voting_end <= now).order_by(func.random()).limit(20)).all()
    rows = []
    if past:
        for i in range(3):
            k = (i * 7) % len(past)
            rotated = past[k:] + past[:k]
            rows.append({"direction": "right" if i % 2 == 0 else "left", "pageants": (rotated * 16)[:16]})
    return render(request, "home_modern.html", {
        "carousel": db.scalars(select(HomeCarouselItem).where(HomeCarouselItem.published.is_(True))
                               .order_by(HomeCarouselItem.position, HomeCarouselItem.id)).all(),
        "cards": db.scalars(select(HomeCard).where(HomeCard.published.is_(True)).order_by(HomeCard.position, HomeCard.id)).all(),
        "current": current, "past_rows": rows, "stats": home_stats(db),
    })


@router.get("/")
def home(request: Request, db: Session = Depends(get_db), user=Depends(current_user)):
    return _home(request, db, store.homepage(db))


@router.get("/home/{which}")
def home_preview(which: str, request: Request, db: Session = Depends(get_db), user=Depends(current_user)):
    if which not in ("classic", "modern") or not (user and user.is_staff):
        return redirect("/")
    return _home(request, db, which)


def _list(request: Request, db: Session, stmt, title: str, page: int, q: str):
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Pageant.name.ilike(like), Pageant.description.ilike(like), Pageant.country.ilike(like),
                              Pageant.city.ilike(like)))
    return render(request, "pageants/list.html", {"page": Page(db, stmt, page, 25), "title": title, "q": q,
                                                  "path": request.url.path})


@router.get("/current")
def current_list(request: Request, page: int = 1, q: str = "", db: Session = Depends(get_db), user=Depends(current_user)):
    stmt = select(Pageant).where(Pageant.status == PageantStatus.published, Pageant.voting_end > pg.now_utc()).order_by(Pageant.voting_start)
    return _list(request, db, stmt, "Current Pageants", page, q)


@router.get("/past")
def past_list(request: Request, page: int = 1, q: str = "", db: Session = Depends(get_db), user=Depends(current_user)):
    stmt = select(Pageant).where(Pageant.status == PageantStatus.published, Pageant.voting_end <= pg.now_utc()).order_by(Pageant.voting_end.desc())
    return _list(request, db, stmt, "Past Pageants", page, q)


@router.get("/all")
def all_list(request: Request, page: int = 1, q: str = "", db: Session = Depends(get_db), user=Depends(current_user)):
    stmt = select(Pageant).where(Pageant.status == PageantStatus.published).order_by(Pageant.voting_start)
    return _list(request, db, stmt, "All Pageants", page, q)


@router.get("/pageants/current")
@router.get("/pageants/past")
@router.get("/pageants/all")
def old_list_urls(request: Request):
    return redirect("/" + request.url.path.rsplit("/", 1)[-1])


def _tx_banner(db: Session, ref: str | None) -> Transaction | None:
    if not ref:
        return None
    tx = db.scalar(select(Transaction).where(Transaction.reference == ref))
    if tx and tx.status in (TxStatus.pending, TxStatus.processing):
        payments.sync(db, tx)
    return tx


@router.get("/pageants/{pageant_id:int}")
def pageant_show(pageant_id: int, request: Request, tx: str | None = None, db: Session = Depends(get_db),
                 user=Depends(current_user)):
    p = get_visible_pageant(db, pageant_id, user)
    premium_pkg = pg.premium_package(db, p)
    # Staff see a window of this pageant's pending Direct Deposits on arrival, as on Vantle.
    from ..services import deposits
    pending, pending_total = deposits.pending_for(db, p.id) if user and user.is_staff else ([], 0)
    return render(request, "pageants/show.html", {
        "p": p, "contestants": pg.active_contestants(p), "tx": _tx_banner(db, tx),
        "is_premium": voting.premium_in(db, user, p.id),
        "premium_pkg": premium_pkg,
        "premium_methods": payments.available_methods(db, p, premium_pkg) if premium_pkg else [],
        "pending_deposits": pending, "pending_deposits_total": pending_total,
    })


@router.get("/pageants/{pageant_id:int}/rankings")
def rankings(pageant_id: int, request: Request, gender: str | None = None, db: Session = Depends(get_db),
             user=Depends(current_user)):
    p = get_visible_pageant(db, pageant_id, user)
    if not (p.show_rankings or pg.is_owner_or_staff(p, user)):
        return redirect(f"/pageants/{p.id}")
    groups = []
    if p.category == Category.male_and_female:
        if gender in (None, "", "male"):
            groups.append(("Male", pg.rank_groups(pg.top(p, 999, Gender.male))))
        if gender in (None, "", "female"):
            groups.append(("Female", pg.rank_groups(pg.top(p, 999, Gender.female))))
    else:
        groups.append(("", pg.rank_groups(pg.top(p, 999))))
    return render(request, "pageants/rankings.html", {"p": p, "groups": groups, "gender": gender})


@router.get("/pageants/{pageant_id:int}/results")
def results(pageant_id: int, request: Request, db: Session = Depends(get_db), user=Depends(current_user)):
    return rankings(pageant_id, request, None, db, user)


@router.get("/pageants/{pageant_id:int}/clock")
def pageant_clock(pageant_id: int, request: Request, db: Session = Depends(get_db), user=Depends(current_user)):
    p = get_visible_pageant(db, pageant_id, user)
    return render(request, "clock.html", {"p": p, "zone": pg.zone(p).key, "label": pg.tz_label(p)})


@router.get("/clock")
def clock(request: Request, user=Depends(current_user)):
    return render(request, "clock.html", {"p": None, "zone": pg.zone(None).key, "label": pg.tz_label(None)})


@router.get("/pageants/{pageant_id:int}/contestants/{contestant_id:int}")
def contestant_show(pageant_id: int, contestant_id: int, request: Request, tx: str | None = None,
                    period: str | None = None, tpage: int = 1, db: Session = Depends(get_db),
                    user=Depends(current_user)):
    p = get_visible_pageant(db, pageant_id, user)
    c = next((x for x in p.contestants if x.id == contestant_id and not x.deleted), None)
    if not c:
        return redirect(f"/pageants/{p.id}", request, "Contestant not found!", "alert")
    ip = request.client.host if request.client else None
    remaining = voting.remaining_votes(db, user, p, c) if user else 0
    history = None
    if p.show_transaction_history or pg.is_owner_or_staff(p, user):
        stmt = select(Transaction).where(Transaction.contestant_id == c.id, Transaction.status == TxStatus.completed,
                                         Transaction.kind == TxKind.boost)
        if period in ("7", "30"):
            from datetime import timedelta
            stmt = stmt.where(Transaction.completed_at >= pg.now_utc() - timedelta(days=int(period)))
        history = Page(db, stmt.order_by(Transaction.completed_at.desc(), Transaction.id.desc()), tpage, 10)
    packages = pg.boost_packages(db, p) if p.boost_votes else []
    premium_pkg = pg.premium_package(db, p) if p.allow_premium else None
    return render(request, "contestants/show.html", {
        "p": p, "c": c, "tx": _tx_banner(db, tx), "remaining": remaining,
        "blacklisted": bool(user and store.blacklisted_email(db, user.email)),
        "shadow_blocked": bool(user and user.blocked) or store.blocked_ip(db, ip),
        "is_premium": voting.premium_in(db, user, p.id),
        "packages": packages, "methods": payments.available_methods(db, p, packages[-1] if packages else None),
        "premium_pkg": premium_pkg,
        "premium_methods": payments.available_methods(db, p, premium_pkg) if premium_pkg else [],
        "promo": pg.active_promo(p), "history": history, "period": period,
        "top": pg.top(p, 999, c.gender if p.category == Category.male_and_female else None),  # top 3 shown, rest behind "Show all"
    })


@router.get("/info/{area}")
def info_page(area: str, request: Request, db: Session = Depends(get_db), user=Depends(current_user)):
    content = db.scalar(select(Content).where(Content.area == area))
    if content is None and area.isdigit():
        content = db.get(Content, int(area))
    if not content or (not content.enabled and not (user and user.is_staff)):
        return redirect("/", request, "Sorry, that page isn't available.", "alert")
    if content.area == "create-a-pageant":  # old explainer page; Set Up Voting goes straight to the form now
        return redirect("/pageants" if user and user.blocked else "/pageants/new")
    if content.area == "contact-us":
        return render(request, "contact.html", {"content": content, "f": {}, "errors": []})
    if content.area == "faq":
        return render(request, "faq.html", {"content": content})
    if content.area == "how-to-vote":
        return render(request, "how_to_vote.html", {"content": content, "methods": PAYMENT_METHODS})
    if content.area == "data-deletion":
        return render(request, "data_deletion.html", {"content": content})
    if content.area == "privacy-policy":
        intro, sections = legal.split_sections(content.script)
        return render(request, "privacy.html", {"content": content, "intro": intro, "sections": sections})
    if content.area == "terms-and-conditions":
        return render(request, "terms.html", {"content": content, "t": terms.split_sections(content.script)})
    if content.area == "premium-membership":
        return _premium_page(request, db, user, content)
    return render(request, "info.html", {"content": content})


def _premium_page(request: Request, db: Session, user, content: Content):
    """/info/premium-membership (premium.html): a pageant picker, the picked pageant's premium price, and a button
    that opens the premium checkout (or the login window, or says the voter is already premium). Like the other info
    pages, the text lives in the template; only the title and enabled flag come from the content row."""
    pageants = [p for p in db.scalars(select(Pageant).where(
        Pageant.status == PageantStatus.published, Pageant.allow_premium.is_(True),
        Pageant.voting_end > pg.now_utc()).order_by(Pageant.name)).all()
        if pg.active_contestants(p) and pg.premium_package(db, p)]
    raw_id = request.query_params.get("pageant_id", "")
    p = next((x for x in pageants if raw_id.isdigit() and x.id == int(raw_id)), None)
    ctx = {"content": content, "pageants": pageants, "p": p, "state": "pick",
           "default_pkg": db.scalar(select(Package).where(Package.code == f"{PREMIUM_CODE}PHP"))}
    if p:
        pkg = pg.premium_package(db, p)
        ctx["pkg"] = pkg
        if voting.premium_in(db, user, p.id):
            ctx["state"] = "member"
        elif not user:
            ctx.update(state="login", login_next=quote(f"/info/premium-membership?pageant_id={p.id}", safe=""))
        else:
            ctx.update(state="buy", premium_pkg=pkg, premium_methods=payments.available_methods(db, p, pkg))
    return render(request, "premium.html", ctx)


EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


@router.post("/info/contact-us")
async def contact_send(request: Request, db: Session = Depends(get_db), user=Depends(current_user)):
    """Contact Us form: emails the message to settings.contact_email. The 'website' field is a honeypot."""
    form = await request.form()
    f = {k: str(form.get(k, "")).strip() for k in ("name", "email", "message", "website")}
    if f["website"]:  # bots fill every field; pretend it worked
        return redirect("/info/contact-us", request, "Thank you! Your message has been sent.")
    captcha_ok = await captcha.verify(request, captcha.CONTACT, str(form.get(captcha.FIELD, "")))
    f["name"], f["email"], f["message"] = " ".join(f["name"].split())[:120], f["email"][:200], f["message"][:5000]
    errors = [n for n, ok in (("name", f["name"]), ("email", EMAIL_RE.match(f["email"])),
                              ("message", len(f["message"]) >= 2)) if not ok]
    if not errors and not captcha_ok:
        errors = ["captcha"]
    sent = not errors and mail.send(
        settings.contact_email, f"Website inquiry from {f['name']}",
        f"{f['message']}\n\n{f['name']} <{f['email']}>" + (f"\nUser #{user.id}" if user else ""), reply_to=f["email"])
    if sent:
        return redirect("/info/contact-us", request, f"Thank you! Your message has been sent. We'll reply to {f['email']} soon.")
    content = db.scalar(select(Content).where(Content.area == "contact-us"))
    if not content:
        return redirect("/", request, "Sorry, that page isn't available.", "alert")
    return render(request, "contact.html", {"content": content, "f": f, "errors": errors or ["send"]}, status=422)


@router.get("/api/regions")
def regions(country: str = ""):
    c = pycountry.countries.get(name=country) or pycountry.countries.get(alpha_2=country.upper()[:2]) if country else None
    if not c:
        return JSONResponse([])
    return JSONResponse(sorted({s.name for s in pycountry.subdivisions.get(country_code=c.alpha_2) or []}))


@router.get("/api/places")
def place_suggestions(q: str = ""):
    """Location box suggestions: cities, states/provinces and countries matching what was typed."""
    return JSONResponse(places.search(q[:80]), headers={"Cache-Control": "public, max-age=86400"})

@router.get("/api/geo/{name}.json")
def geo_list(name: str):
    """Lists for the Country / State / City boxes (as on Vantle): countries.json, or <ISO2>.json for one
    country's states and cities."""
    if name != "countries" and not re.fullmatch(r"[A-Z]{2}", name):
        raise HTTPException(404)
    path = places.GEO_DIR / f"{name}.json"
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type="application/json", headers={"Cache-Control": "public, max-age=86400"})


def countries() -> list[str]:
    return sorted(c.name for c in pycountry.countries)


def footer_pages(db: Session) -> list[Content]:
    return [c for c in db.scalars(select(Content).where(Content.enabled.is_(True)).order_by(Content.position)).all()
            if c.area not in CONTENT_NO_PREVIEW and c.area != "buy-a-vote"]


def shuffled(items: list) -> list:
    items = list(items)
    random.shuffle(items)
    return items


# ---------------------------------------------------------------- how-to-vote sheet (A4, downloadable JPG)

PV1_DOMAIN = "pv1.live"
_PV1_CACHE: dict[str, tuple[float, bool]] = {}


def pv1_vote_host(p: Pageant) -> str | None:
    """The pageant's <Title>.pv1.live voting link, if it's live. Named the way pv1.live/subdomains names it by
    default (accents, spaces and symbols dropped, capitals kept); checked over HTTP because pv1.live only serves
    the pageants an admin added there. Cached per worker: live hosts for a day, missing ones for 10 minutes."""
    import unicodedata

    import httpx
    from ..services import pv1
    if known := pv1.link(p):  # PH's own pv1.live lookup (same one the Share Link button uses)
        return re.sub(r"^https?://", "", known).rstrip("/")
    name = re.sub(r"[^A-Za-z0-9]", "", unicodedata.normalize("NFKD", p.name or "").encode("ascii", "ignore").decode())
    if not name:
        return None
    host = f"{name}.{PV1_DOMAIN}"
    hit = _PV1_CACHE.get(host)
    if hit and time.time() - hit[0] < (86400 if hit[1] else 600):
        return host if hit[1] else None
    try:
        ok = httpx.get(f"https://{host}/", timeout=4, follow_redirects=True).status_code == 200
    except httpx.HTTPError:
        ok = False
    _PV1_CACHE[host] = (time.time(), ok)
    return host if ok else None


def _howtovote_ctx(db: Session, p: Pageant) -> dict:
    label = pg.tz_label(p)
    m = re.fullmatch(r"(?:[A-Za-z_-]+/)+([A-Za-z_-]+) \((UTC[^)]*)\)", label)
    packages = pg.boost_packages(db, p) if p.boost_votes else []
    premium = pg.premium_package(db, p) if p.allow_premium else None
    site = re.sub(r"^https?://", "", settings.base_url).rstrip("/")
    vote_host = pv1_vote_host(p) or f"{site}/pageants/{p.id}"
    return {
        "p": p, "end": pg.local(p.voting_end, p), "tz_label": label,
        "tz_short": f"{m.group(1).replace('_', ' ')} time ({m.group(2)})" if m else label,
        "count": len(pg.active_contestants(p)), "packages": packages[:8], "premium": premium,
        "methods": [x for x in payments.available_methods(db, p, None) if x["enabled"]] if (packages or premium) else [],
        "vote_host": vote_host, "vote_qr": vote_qr(f"https://{vote_host}"), "site": site,
    }


def vote_qr(url: str) -> str:
    """QR code for the voting link as a PNG data URI, drawn inline so html2canvas copies it into the JPG without
    a cross-origin fetch. Scale 10 keeps it sharp at the 2x download size."""
    import segno
    return segno.make(url, error="m").png_data_uri(scale=10, border=0, dark="#0c0b0a")


@router.get("/pageants/{pageant_id:int}/howtovote")
def how_to_vote_sheet(pageant_id: int, request: Request, db: Session = Depends(get_db), user=Depends(current_user)):
    p = get_visible_pageant(db, pageant_id, user)
    return render(request, "pageants/howtovote.html", {"p": p})


@router.get("/pageants/{pageant_id:int}/howtovote/render")
def how_to_vote_render(pageant_id: int, request: Request, db: Session = Depends(get_db), user=Depends(current_user)):
    p = get_visible_pageant(db, pageant_id, user)
    return render(request, "pageants/howtovote_render.html", _howtovote_ctx(db, p))
