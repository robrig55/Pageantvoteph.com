"""Organizer tools: pageants, contestants, photos, promos, vote inventory, infographics, history."""
from __future__ import annotations

import csv
import io
import re

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, selectinload

from ..constants import SITE_CURRENCY, TIMEZONE_DEFAULT, TIMEZONES, currency_label, INFOGRAPH_CATEGORIES, INFOGRAPH_MODERN, PAYMENT_METHODS, PHOTO_LIMIT, PROMO_MULTIPLIERS
from ..db import get_db
from ..models import (Activity, Category, Contestant, Gender, Note, Pageant, PageantStatus, Photo, PromoVoting,
                      Transaction, TxKind, TxStatus, User, Vote)
from ..security import require_staff, require_user
from ..services import images
from ..services import pageants as pg
from ..services import store, voting, wallet
from ..services.infograph_title import fit_arial, title_lines, winner_title_lines
from ..web import Page, back, redirect, render

router = APIRouter()


def owned_pageant(db: Session, pageant_id: int, user: User) -> Pageant:
    p = db.scalar(select(Pageant).where(Pageant.id == pageant_id)
                  .options(selectinload(Pageant.contestants).selectinload(Contestant.photos), selectinload(Pageant.promos)))
    if not p or (not user.is_staff and (p.user_id != user.id or p.status == PageantStatus.deleted)):
        raise HTTPException(404, "Pageant not found!")
    return p


def owned_contestant(p: Pageant, contestant_id: int) -> Contestant:
    c = next((x for x in p.contestants if x.id == contestant_id and not x.deleted), None)
    if not c:
        raise HTTPException(404, "Contestant not found!")
    return c


# ---------------------------------------------------------------- pageants

@router.get("/pageants")
def my_pageants(request: Request, page: int = 1, q: str = "", db: Session = Depends(get_db), user: User = Depends(require_user)):
    stmt = select(Pageant).where(Pageant.user_id == user.id, Pageant.status != PageantStatus.deleted)
    if q:
        stmt = stmt.where(Pageant.name.ilike(f"%{q}%"))
    return render(request, "pageants/list.html", {"page": Page(db, stmt.order_by(Pageant.voting_start.desc()), page, 24),
                                                  "title": "My Pageants", "q": q, "path": "/pageants", "mine": True})


# Every pageant on this site is in this country (None: organizers choose). The form shows it
# read-only and saving always stores it.
SITE_COUNTRY: str | None = 'Philippines'


def _form_ctx(db: Session, p: Pageant | None, user: User, errors: list[str] | None = None, f: dict | None = None) -> dict:
    return {"p": p, "errors": errors or [], "f": f or {}, "currencies": [(SITE_CURRENCY, currency_label(SITE_CURRENCY))],
            "timezones": [(z, pg.offset_label(z, p.voting_start if p else None)) for z in pg.zone_names()],
            "methods": [(k, v["name"], store.method_enabled(db, k)) for k, v in PAYMENT_METHODS.items()],
            "categories": [c.value for c in Category], "site_country": SITE_COUNTRY}


@router.get("/pageants/new")
def new_pageant(request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)):
    if user.blocked:
        return redirect("/pageants")
    return render(request, "pageants/form.html", _form_ctx(db, None, user))


async def _apply_pageant_form(request: Request, db: Session, p: Pageant) -> tuple[list[str], dict, dict]:
    form = await request.form()
    f = {k: str(form.get(k, "")).strip() for k in ("name", "description", "voting_currency", "timezone", "category",
                                                    "category_other", "voting_start", "voting_end", "country", "state",
                                                    "city", "fb_button", "join_url")}
    # PH: one currency and Philippine time for every pageant (the form shows them, it doesn't ask).
    f["voting_currency"] = SITE_CURRENCY
    f["timezone"] = f["timezone"] or TIMEZONES[TIMEZONE_DEFAULT][1]
    errors = []
    if not f["name"]:
        errors.append("Name can't be blank.")
    if not pg.valid_tz(f["timezone"]):
        errors.append("Choose a timezone.")
    try:
        cat = Category(f["category"])
    except ValueError:
        cat, _ = Category.male_and_female, errors.append("Choose a category.")
    if cat == Category.other and not f["category_other"]:
        errors.append("Name the category.")
    try:
        start = pg.from_local_input(f["voting_start"], f["timezone"])
        end = pg.from_local_input(f["voting_end"], f["timezone"])
    except ValueError:
        start = end = None
    if not start or not end:
        errors.append("Voting start and end are required.")
    elif start > end:
        errors.append("Voting end should be greater than or equal to start date.")
    try:
        fb_page = pg.facebook_page_url(f["fb_button"])
    except ValueError:
        fb_page = None
        errors.append("Facebook page URL should be your page's link, like https://www.facebook.com/yourpage.")
    if errors:
        return errors, f, {}
    fields = {
        "name": f["name"], "description": f["description"] or None, "voting_currency": f["voting_currency"],
        "timezone": pg.iana(f["timezone"]), "category": cat, "category_other": f["category_other"] or None,
        "voting_start": start, "voting_end": end, "country": SITE_COUNTRY or f["country"] or None, "state": f["state"] or None,
        "city": f["city"] or None, "fb_button": fb_page, "join_url": f["join_url"] or None,
    }
    for flag in ("show_votes", "show_rankings", "show_transaction_history", "allow_free_votes", "allow_premium", "boost_votes"):
        fields[flag] = form.get(flag) == "1"
    methods = dict(p.payment_methods or {})
    for m in PAYMENT_METHODS:
        if store.method_enabled(db, m):
            methods[m] = form.get(f"method_{m}") == "1"
    fields["payment_methods"] = methods
    try:
        # Thumbnail as header: the square thumbnail is the only pageant image (lists + pageant page header).
        # The old header_image column is kept for existing data but no longer uploaded or shown.
        for field, kind in (("thumb", "pageant_thumb"), ("logo", "pageant_logo")):
            key = await images.save(form.get(field), kind)
            if key:
                images.delete(getattr(p, f"{field}_image"))
                fields[f"{field}_image"] = key
            elif form.get(f"remove_{field}") == "1":
                images.delete(getattr(p, f"{field}_image"))
                fields[f"{field}_image"] = None
    except images.ImageError as e:
        return [str(e)], f, {}
    return [], f, fields


@router.post("/pageants/new")
async def create_pageant(request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)):
    if user.blocked:
        return redirect("/pageants")
    p = Pageant(user_id=user.id, payment_methods={})
    errors, f, fields = await _apply_pageant_form(request, db, p)
    if errors:
        return render(request, "pageants/form.html", _form_ctx(db, None, user, errors, f), 400)
    for k, v in fields.items():
        setattr(p, k, v)
    db.add(p)
    user.pageants_count += 1
    db.flush()
    store.log(db, user.id, p, "created")
    db.commit()
    return redirect(f"/pageants/{p.id}", request, "You have created new pageant.")


@router.get("/pageants/{pageant_id:int}/edit")
def edit_pageant(pageant_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)):
    p = owned_pageant(db, pageant_id, user)
    return render(request, "pageants/form.html", _form_ctx(db, p, user))


@router.post("/pageants/{pageant_id:int}/edit")
async def update_pageant(pageant_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)):
    p = owned_pageant(db, pageant_id, user)
    errors, f, fields = await _apply_pageant_form(request, db, p)
    if errors:
        return render(request, "pageants/form.html", _form_ctx(db, p, user, errors, f), 400)
    old, new = store.diff(p, fields)
    store.log(db, user.id, p, "updated", old, new)
    db.commit()
    return redirect(f"/pageants/{p.id}", request, "You have saved your changes.")


# ---------------------------------------------------------------- promos

@router.get("/pageants/{pageant_id:int}/promos")
def promos(pageant_id: int, request: Request, edit: int | None = None, db: Session = Depends(get_db),
           user: User = Depends(require_user)):
    p = owned_pageant(db, pageant_id, user)
    if not pg.is_owner_or_staff(p, user):
        raise HTTPException(404)
    promo = next((x for x in p.promos if x.id == edit), None) if edit else None
    return render(request, "pageants/promos.html", {"p": p, "promo": promo, "multipliers": PROMO_MULTIPLIERS})


@router.post("/pageants/{pageant_id:int}/promos")
async def save_promo(pageant_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)):
    p = owned_pageant(db, pageant_id, user)
    form = await request.form()
    promo_id = int(form.get("id") or 0)
    if form.get("delete") == "1" and promo_id:
        promo = next((x for x in p.promos if x.id == promo_id), None)
        if promo:
            db.delete(promo)
            db.commit()
        return redirect(f"/pageants/{p.id}/promos", request, "Promo has been deleted.")
    try:
        start = pg.from_local_input(str(form.get("promo_start", "")), p.timezone)
        end = pg.from_local_input(str(form.get("promo_end", "")), p.timezone)
    except ValueError:
        start = end = None
    mult = str(form.get("multiplier", ""))
    if not start or not end or mult not in PROMO_MULTIPLIERS:
        return redirect(f"/pageants/{p.id}/promos", request, "Start, end and multiplier are required.", "alert")
    if start >= end:
        return redirect(f"/pageants/{p.id}/promos", request, "Promo end should be greater than start date.", "alert")
    promo = next((x for x in p.promos if x.id == promo_id), None) if promo_id else None
    if promo:
        promo.promo_start, promo.promo_end, promo.multiplier = start, end, mult
        msg = "Promo has been updated."
    else:
        db.add(PromoVoting(pageant_id=p.id, promo_start=start, promo_end=end, multiplier=mult))
        msg = "Promo has been added."
    db.commit()
    return redirect(f"/pageants/{p.id}/promos", request, msg)


# ---------------------------------------------------------------- contestants

@router.get("/pageants/{pageant_id:int}/contestants/new")
def new_contestant(pageant_id: int, request: Request, gender: str | None = None, db: Session = Depends(get_db),
                   user: User = Depends(require_user)):
    p = owned_pageant(db, pageant_id, user)
    nxt = len(pg.active_contestants(p)) + 1
    return render(request, "contestants/form.html", {"p": p, "c": None, "f": {"number": nxt, "gender": gender or "female"}})


async def _contestant_fields(request: Request, p: Pageant, c: Contestant | None, user: User) -> tuple[list[str], dict, dict]:
    form = await request.form()
    f = {k: str(form.get(k, "")).strip() for k in ("number", "name", "description", "gender", "custom_votes_count")}
    errors = []
    if not f["name"]:
        errors.append("Name can't be blank.")
    if not f["number"].isdigit():
        errors.append("Number must be a whole number.")
    gender = pg.default_gender(p) or (Gender(f["gender"]) if f["gender"] in ("male", "female") else Gender.female)
    if f["number"].isdigit() and any(x.number == int(f["number"]) and x.gender == gender and not x.deleted
                                     and (c is None or x.id != c.id) for x in p.contestants):
        errors.append("Number has already been taken.")
    custom = None
    if pg.is_owner_or_staff(p, user) and f["custom_votes_count"]:
        if not re.fullmatch(r"\d+", f["custom_votes_count"]):
            errors.append("Custom vote count must be a whole number.")
        else:
            custom = int(f["custom_votes_count"])
    fields = {"name": f["name"], "description": f["description"] or None, "gender": gender,
              "number": int(f["number"]) if f["number"].isdigit() else None, "custom_votes_count": custom}
    return errors, f, fields


@router.post("/pageants/{pageant_id:int}/contestants/new")
async def create_contestant(pageant_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)):
    p = owned_pageant(db, pageant_id, user)
    errors, f, fields = await _contestant_fields(request, p, None, user)
    if errors:
        return render(request, "contestants/form.html", {"p": p, "c": None, "f": f, "errors": errors}, 400)
    c = Contestant(pageant_id=p.id, **fields)
    db.add(c)
    db.flush()
    form = await request.form()
    for up in form.getlist("photos")[:PHOTO_LIMIT]:
        try:
            key = await images.save(up, "photo")
        except images.ImageError:
            continue
        if key:
            db.add(Photo(contestant_id=c.id, image=key))
    store.log(db, p.user_id, c, "created")
    db.commit()
    return redirect(f"/pageants/{p.id}/contestants/{c.id}", request, "You have added new contestant.")


@router.get("/pageants/{pageant_id:int}/contestants/{contestant_id:int}/edit")
def edit_contestant(pageant_id: int, contestant_id: int, request: Request, db: Session = Depends(get_db),
                    user: User = Depends(require_user)):
    p = owned_pageant(db, pageant_id, user)
    c = owned_contestant(p, contestant_id)
    f = {"number": c.number, "name": c.name, "description": c.description or "", "gender": c.gender.value,
         "custom_votes_count": c.custom_votes_count if c.custom_votes_count is not None else ""}
    return render(request, "contestants/form.html", {"p": p, "c": c, "f": f})


@router.post("/pageants/{pageant_id:int}/contestants/{contestant_id:int}/edit")
async def update_contestant(pageant_id: int, contestant_id: int, request: Request, db: Session = Depends(get_db),
                            user: User = Depends(require_user)):
    p = owned_pageant(db, pageant_id, user)
    c = owned_contestant(p, contestant_id)
    errors, f, fields = await _contestant_fields(request, p, c, user)
    if errors:
        return render(request, "contestants/form.html", {"p": p, "c": c, "f": f, "errors": errors}, 400)
    old, new = store.diff(c, fields)
    store.log(db, user.id, c, "updated", old, new)
    db.commit()
    return redirect(f"/pageants/{p.id}/contestants/{c.id}", request, "You have saved your changes.")


@router.post("/pageants/{pageant_id:int}/contestants/{contestant_id:int}/{action}")
async def contestant_action(pageant_id: int, contestant_id: int, action: str, request: Request,
                            db: Session = Depends(get_db), user: User = Depends(require_user)):
    p = owned_pageant(db, pageant_id, user)
    c = owned_contestant(p, contestant_id)
    url = f"/pageants/{p.id}/contestants/{c.id}"
    form = await request.form()
    if action == "delete":
        c.deleted, c.number = True, None
        store.log(db, user.id, c, "deleted")
        db.commit()
        return redirect(f"/pageants/{p.id}", request, "You have deleted a contestant.")
    if action == "photos":
        added = 0
        for up in form.getlist("photos"):
            if len(c.photos) + added >= PHOTO_LIMIT:
                break
            try:
                key = await images.save(up, "photo")
            except images.ImageError as e:
                db.commit()
                return redirect(url, request, str(e), "alert")
            if key:
                db.add(Photo(contestant_id=c.id, image=key))
                added += 1
        db.commit()
        return redirect(url, request, f"You have uploaded {added} new photo{'s' if added != 1 else ''}." if added
                        else "No photo uploaded (maximum is 5).", "notice" if added else "alert")
    if action == "delete-photo":
        photo = next((x for x in c.photos if x.id == int(form.get("photo_id") or 0)), None)
        if photo:
            images.delete(photo.image)
            db.delete(photo)
            db.commit()
        return redirect(url, request, "You have deleted a photo.")
    if not user.is_staff:
        raise HTTPException(403)
    if action == "add-votes":
        qty = int(form.get("quantity") or 0)
        if qty <= 0:
            return redirect(url, request, "Process failed! Please try again.", "alert")
        voting.add_manual_votes(db, user, c, qty, request.client.host if request.client else None)
        db.commit()
        return redirect(url, request, f"{qty} votes have been added to {c.name}.")
    if action == "remove-vote":
        vote = db.get(Vote, int(form.get("vote_id") or 0))
        if not vote or vote.contestant_id != c.id:
            return redirect(f"{url}/votes", request, "Process failed! Please try again.", "alert")
        qty = vote.quantity
        if vote.transaction_id:
            tx = db.get(Transaction, vote.transaction_id)
            wallet.ledger_undo(db, tx)
        voting.remove_vote(db, vote)
        store.log(db, user.id, c, "removed_votes", new={"quantity": qty})
        db.commit()
        return redirect(f"{url}/votes", request, f"{qty} votes have been removed from {c.name}.")
    if action == "block-voters":
        n = voting.block_voters(db, user, [c.id], c)
        return redirect(url, request, f"You have blocked {n} non-premium voters of this contestant.")
    if action == "notes":
        db.add(Note(resource_type="Contestant", resource_id=c.id, author_id=user.id,
                    title=str(form.get("title", "")).strip() or None, content=str(form.get("content", "")).strip() or None))
        db.commit()
        return redirect(back(request, url), request, "You have added new note.")
    raise HTTPException(404)


@router.get("/pageants/{pageant_id:int}/contestants/{contestant_id:int}/votes")
def contestant_votes(pageant_id: int, contestant_id: int, request: Request, page: int = 1, q: str = "",
                     db: Session = Depends(get_db), user: User = Depends(require_staff)):
    p = owned_pageant(db, pageant_id, user)
    c = owned_contestant(p, contestant_id)
    stmt = select(Vote).where(Vote.contestant_id == c.id).options(selectinload(Vote.user), selectinload(Vote.transaction))
    if q:
        stmt = stmt.outerjoin(User, User.id == Vote.user_id).where(or_(
            User.first_name.ilike(f"%{q}%"), User.last_name.ilike(f"%{q}%"), User.email.ilike(f"%{q}%"),
            Vote.ip_address.ilike(f"%{q}%")))
    return render(request, "contestants/votes.html", {"p": p, "c": c, "q": q,
                                                      "page": Page(db, stmt.order_by(Vote.created_at.desc()), page, 100)})


# ---------------------------------------------------------------- inventory, summary, history

def _inventory(db: Session, p: Pageant, bought: bool):
    if bought:
        txs = db.scalars(select(Transaction).where(Transaction.pageant_id == p.id, Transaction.kind == TxKind.boost,
                                                   Transaction.status == TxStatus.completed)
                         .options(selectinload(Transaction.user), selectinload(Transaction.contestant))
                         .order_by(Transaction.completed_at.desc())).all()
        return {"transactions": txs}
    rows = []
    for c in pg.active_contestants(p):
        reg = sum(v.quantity for v in db.scalars(select(Vote).where(Vote.contestant_id == c.id, Vote.bought.is_(False))))
        bst = sum(v.quantity for v in db.scalars(select(Vote).where(Vote.contestant_id == c.id, Vote.bought.is_(True))))
        rows.append({"c": c, "regular": reg, "boost": bst, "total": reg + bst})
    return {"rows": rows}


@router.get("/pageants/{pageant_id:int}/votes-inventory")
def votes_inventory(pageant_id: int, request: Request, filter: str = "free", db: Session = Depends(get_db),
                    user: User = Depends(require_user)):
    p = owned_pageant(db, pageant_id, user)
    return render(request, "pageants/inventory.html", {"p": p, "bought": filter == "bought", **_inventory(db, p, filter == "bought")})


@router.get("/pageants/{pageant_id:int}/votes-inventory.csv")
def votes_inventory_csv(pageant_id: int, filter: str = "free", db: Session = Depends(get_db), user: User = Depends(require_user)):
    p = owned_pageant(db, pageant_id, user)
    data = _inventory(db, p, filter == "bought")
    buf = io.StringIO()
    w = csv.writer(buf)
    if filter == "bought":
        w.writerow(["User", "Transaction ID", "Contestant", "Quantity", "Price", "Date"])
        tv = tp = 0
        for t in data["transactions"]:
            w.writerow([t.user.name if t.user else (t.email or ""), t.txn_id, t.contestant.sname if t.contestant else "",
                        t.quantity, t.price, pg.local(t.completed_at, p).strftime("%Y-%m-%d %H:%M") if t.completed_at else ""])
            tv, tp = tv + t.quantity, tp + t.price
        w.writerow(["", "", "TOTAL VOTES:", tv, tp, ""])
        name = "BOOST-VOTES-SUMMARY"
    else:
        w.writerow(["Contestants", "Total Tally", "Regular Votes", "Boost Votes"])
        t = [0, 0, 0]
        for r in data["rows"]:
            w.writerow([r["c"].sname, r["total"], r["regular"], r["boost"]])
            t = [t[0] + r["total"], t[1] + r["regular"], t[2] + r["boost"]]
        w.writerow(["TOTAL:", *t])
        name = "ALL-VOTES-SUMMARY"
    slug = re.sub(r"[^a-z0-9]+", "-", p.name.lower()).strip("-")
    fname = f"{name}-{slug}-{int(pg.now_utc().timestamp())}.csv"
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@router.get("/pageants/{pageant_id:int}/summary")
def pageant_summary(pageant_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(require_staff)):
    p = owned_pageant(db, pageant_id, user)
    groups = [(g.value.title(), pg.active_contestants(p, g)) for g in (Gender.male, Gender.female)] \
        if p.category == Category.male_and_female else [("", pg.active_contestants(p))]
    return render(request, "pageants/summary.html", {"p": p, "s": wallet.summary(db, p), "groups": groups})


def activity_page(db: Session, stmt, page: int) -> Page:
    return Page(db, stmt.options(selectinload(Activity.user)).order_by(Activity.created_at.desc()), page, 50)


@router.get("/pageants/{pageant_id:int}/history")
def pageant_history(pageant_id: int, request: Request, page: int = 1, db: Session = Depends(get_db),
                    user: User = Depends(require_staff)):
    p = owned_pageant(db, pageant_id, user)
    ids = [c.id for c in p.contestants]
    stmt = select(Activity).where(or_(and_(Activity.resource_type == "Pageant", Activity.resource_id == p.id),
                                      and_(Activity.resource_type == "Contestant", Activity.resource_id.in_(ids or [0]))))
    notes = db.scalars(select(Note).where(Note.resource_type == "Pageant", Note.resource_id == p.id).order_by(Note.id.desc())).all()
    return render(request, "history.html", {"title": f"History: {p.name}", "page": activity_page(db, stmt, page),
                                            "back_url": f"/pageants/{p.id}", "notes": notes,
                                            "note_url": f"/pageants/{p.id}/notes"})


@router.get("/pageants/{pageant_id:int}/contestants/{contestant_id:int}/history")
def contestant_history(pageant_id: int, contestant_id: int, request: Request, page: int = 1,
                       db: Session = Depends(get_db), user: User = Depends(require_staff)):
    p = owned_pageant(db, pageant_id, user)
    c = owned_contestant(p, contestant_id)
    stmt = select(Activity).where(Activity.resource_type == "Contestant", Activity.resource_id == c.id)
    notes = db.scalars(select(Note).where(Note.resource_type == "Contestant", Note.resource_id == c.id).order_by(Note.id.desc())).all()
    return render(request, "history.html", {"title": f"History: {c.name}", "page": activity_page(db, stmt, page),
                                            "back_url": f"/pageants/{p.id}/contestants/{c.id}", "notes": notes,
                                            "note_url": f"/pageants/{p.id}/contestants/{c.id}/notes"})


# ---------------------------------------------------------------- infographics

@router.get("/pageants/{pageant_id:int}/infograph")
def infograph(pageant_id: int, request: Request, category: str = "", db: Session = Depends(get_db),
              user: User = Depends(require_user)):
    p = owned_pageant(db, pageant_id, user)
    if category not in INFOGRAPH_CATEGORIES or category == "top_contestants":  # that tab was removed (2026-12-27)
        category = next(k for k in _available_infographs(p) if "winner" not in k)  # the first results tab
    is_winner = "winner" in category
    g = Gender.male if category in ("m_winner", "winner_new_m") else Gender.female if category in ("f_winner", "winner_new_f") else None
    default_title = {Gender.male: "MALE - WINNER OF ONLINE VOTING", Gender.female: "FEMALE - WINNER OF ONLINE VOTING"}.get(g, "WINNER OF ONLINE VOTING")
    defaults = {
        "background": "1", "header": "Congratulations!", "header_color": "#debc4e",
        "title": default_title if is_winner else p.name, "title_color": "#debc4e",
        "subtitle": p.name if is_winner else (_modern_footer(p, category) if category in INFOGRAPH_MODERN
                                              else pg.info_subtitle(p, category)), "subtitle_color": "#ffffff",
        "name_color": "#ffffff", "desc_color": "#ffffff", "votes_color": "#ffffff", "label_color": "#ffffff",
        "timestamp_color": "#debc4e",
    }
    opt = _infograph_options(p, category, request.query_params)
    defaults |= {"format": "mp4" if opt["video"] else "jpg", "votes": "1" if opt["votes"] else "0",
                 "zoom": str(opt["zoom"]), "shift": str(opt["shift"])}
    if category.startswith("top_cat"):  # Top 9 follows the organizer's Canva design: white timestamp, end-date line
        defaults["timestamp_color"] = "#ffffff"
        if pg.phase(p) == "ongoing":
            defaults["subtitle"] = _top9_subtitle(p)
    if category == "top_all_new":  # follows the organizer's "Top 5 Male & Female Contestants.jpg": purple, white timestamp
        defaults["background"], defaults["timestamp_color"] = "2", "#ffffff"
        if pg.phase(p) == "ongoing":
            end = pg.local(p.voting_end, p)
            defaults["subtitle"] = f"Support your favourite candidate by voting daily. Voting ends on {end:%B %-d, %Y} | {end:%-I:%M %p}"
    if category.startswith("winner_new"):  # Congratulations follows the organizer's sample: pageant name in white
        defaults["title"], defaults["title_color"] = p.name, "#ffffff"
    details = {k: v if k in ("format", "votes", "zoom", "shift") else request.query_params.get(k, v) for k, v in defaults.items()}
    light = WINNER_NEW_LIGHT_BGS if category.startswith("winner_new") else {"6", "7", "9"} if category == "top_all_new" else ()
    if details["background"] in light:
        details.update({k: "#1f1a12" for k, v in details.items() if k.endswith("_color") and v == "#ffffff"})
    return render(request, "pageants/infograph.html", {"p": p, "category": category, "d": details,
                                                       "categories": _available_infographs(p), "is_winner": is_winner, "opt": opt,
                                                       "uses_bg": "_new" in category, "modern": category in INFOGRAPH_MODERN})


def _infograph_options(p: Pageant, category: str, q) -> dict:
    """Image or video, votes shown or hidden, photo zoom (%) and photo position. Anything missing or invalid gets its default.
    The A/B designs crop photos closely, so they can also zoom out; in the others a photo already just fills its frame."""
    def number(name, default, low, high):
        try:
            return max(low, min(high, int(q.get(name, default))))
        except ValueError:
            return default
    low, high = (45, 160) if category in INFOGRAPH_MODERN else (100, 250)
    return {"video": q.get("format") == "mp4", "votes": (q.get("votes") or ("1" if p.show_votes else "0")) == "1",
            "zoom": number("zoom", 100, low, high), "zoom_min": low, "zoom_max": high, "shift": number("shift", 0, -40, 60)}


# Congratulations backgrounds that are too light for the default white text.
WINNER_NEW_LIGHT_BGS = {"5", "6", "7", "9", "10"}


def _top9_subtitle(p: Pageant) -> str:
    end = pg.local(p.voting_end, p)
    at = "12 noon" if (end.hour, end.minute) == (12, 0) else end.strftime("%-I%p" if end.minute == 0 else "%-I:%M%p").lower()
    return f"Support your favourite candidate by voting daily. Voting ends on {end:%b %-d, %Y} | {at}"


def _available_infographs(p: Pageant) -> dict[str, str]:
    mf = p.category == Category.male_and_female
    keys = ["top_all_new", "top_cat_new_m", "top_cat_new_f", "top_m_contestants", "top_f_contestants"] if mf \
        else ["top_cat_new", *INFOGRAPH_MODERN]
    if pg.phase(p) == "done":
        keys = (["winner_new_m", "winner_new_f", "m_winner", "f_winner"] if mf else ["winner_new", "winner"]) + keys
    return {k: INFOGRAPH_CATEGORIES[k] for k in keys}


@router.get("/pageants/{pageant_id:int}/infograph/render")
def infograph_render(pageant_id: int, request: Request, category: str = "top_contestants", db: Session = Depends(get_db),
                     user: User = Depends(require_user)):
    p = owned_pageant(db, pageant_id, user)
    d = {k: v for k, v in request.query_params.items()
         if not k.endswith("_color") or re.fullmatch(r"#[0-9a-fA-F]{6}", v)}
    g = (Gender.male if category.endswith("_m") or category.startswith(("m_", "top_m")) else
         Gender.female if category.endswith("_f") or category.startswith(("f_", "top_f")) else None)
    opt = _infograph_options(p, category, request.query_params)
    if category in INFOGRAPH_MODERN:
        return render(request, "pageants/infograph_modern.html", _modern_context(p, category, d) | {"opt": opt})
    ctx = {"p": p, "category": category, "d": d, "opt": opt, "now_local": pg.local(pg.now_utc(), p)}
    if "winner" in category:
        ctx["winner"] = w = (pg.top(p, 1, g) or [None])[0]
        if category.startswith("winner_new"):
            ctx["tl"] = winner_title_lines(d.get("title") or p.name)
            ctx["name_size"] = fit_arial(w.name, 45, 940) if w else 45
    elif category == "top_all_new":
        ctx["ranking_m"], ctx["ranking_f"] = pg.top(p, 5, Gender.male), pg.top(p, 5, Gender.female)
        ctx["tl"] = title_lines(d.get("title") or p.name, 985)
    else:
        ctx["ranking"] = pg.top(p, 9 if category.startswith("top_cat") else 10, g)
        ctx["tl"] = title_lines(d.get("title") or p.name)
    return render(request, "pageants/infograph_render.html", ctx)


def _modern_footer(p: Pageant, category: str) -> str:
    """Default footer text for the Top 10/Top 5 - A/B designs (organizers can edit it)."""
    if INFOGRAPH_MODERN[category][1] == "a":
        return "Congratulations to the winners!" if pg.phase(p) == "done" else "Every vote counts.\nWho will take the crown?"
    first = re.split(r"(?<=[.!?])\s", (p.description or "").strip())[0].strip()
    return first if first and len(first) <= 60 else "Support your favourite candidate by voting daily."


def _nice_name(name: str) -> str:
    """'PRINCESS KEABETSWE OFOMA' / 'Koketso MOLEFE' -> capitalised words; names typed normally are left alone."""
    return " ".join(w.capitalize() if w.isupper() and len(w) > 1 else w for w in (name or "").split())


def _modern_context(p: Pageant, category: str, d: dict) -> dict:
    from ..config import settings
    from .public import pv1_vote_host
    n, style = INFOGRAPH_MODERN[category]
    t = pg.top(p, n)
    ended = pg.phase(p) == "done"
    now = pg.local(pg.now_utc(), p)
    end = pg.local(p.voting_end, p)
    abbr = end.tzname() or ""
    if not abbr or abbr[0] in "+-":  # zones without a letter abbreviation, e.g. "+08"
        off = int(end.utcoffset().total_seconds() // 60)
        abbr = f"UTC{'+' if off >= 0 else '−'}{abs(off) // 60}" + (f":{abs(off) % 60:02d}" if abs(off) % 60 else "")
    when = f"As of <b>{now:%-d %b %Y}</b> &nbsp;·&nbsp; {'Voting closed' if ended else 'Voting closes'} <b>{end:%-d %b, %H:%M} {abbr}</b>"
    share = pv1_vote_host(p) or f"{settings.base_url.split('//')[-1].rstrip('/')}/pageants/{p.id}"
    a, b = (t + [None, None])[:2]
    gap = (a.votes_value - b.votes_value) if a and b else 0
    ph = pg.iana(pg.tz_key(p)) == "Asia/Manila" or (p.country or "").strip().lower() in ("philippines", "ph")
    return {
        "p": p, "category": category, "n": n, "style": style, "ranking": t, "ended": ended, "nm": _nice_name,
        "title": d.get("title") or p.name, "footer": d.get("subtitle") or _modern_footer(p, category),
        "kicker": f"{'Final results' if ended else 'Live standings'} · Top {n}", "when": when,
        "cta": share if ended else (f"Vote now · {share}" if style == "a" else f"Vote now at {share}"),
        "gap": gap, "close": bool(b) and gap <= max(100, b.votes_value * 0.1),
        "pa": a.votes_value / max(1, a.votes_value + b.votes_value) * 100 if a and b else 100,
        "stripe": "linear-gradient(90deg,#0038a8 0 40%,#fcd116 40% 46%,#fff 46% 54%,#fcd116 54% 60%,#ce1126 60%)" if ph else "linear-gradient(90deg,#725522,#ddbd6e,#cfa64a,#ddbd6e,#725522)",
    }


# registered last so the specific /pageants/{id}/... routes above win
@router.post("/pageants/{pageant_id:int}/{action}")
async def pageant_action(pageant_id: int, action: str, request: Request, db: Session = Depends(get_db),
                   user: User = Depends(require_user)):
    p = owned_pageant(db, pageant_id, user)
    url = f"/pageants/{p.id}"
    if action == "publish":
        p.status = PageantStatus.published
        msg = "You have published this pageant."
    elif action == "unpublish":
        p.status = PageantStatus.unpublished
        msg = "You have unpublished this pageant."
    elif action == "delete":
        p.status, url, msg = PageantStatus.deleted, "/pageants", "You have deleted a pageant."
    elif action in ("disable-profit", "enable-profit") and user.is_staff:
        p.enabled_profit = action == "enable-profit"
        url = back(request, url)
        msg = f'You have {"included" if p.enabled_profit else "excluded"} pageant "{p.name}" {"in" if p.enabled_profit else "from"} calculations.'
        action = action.replace("-", "_")
    elif action == "block-voters" and user.is_staff:
        n = voting.block_voters(db, user, [c.id for c in p.contestants], p)
        return redirect(url, request, f"You have blocked {n} non-premium voters of all contestants.")
    elif action == "notes" and user.is_staff:
        form = await request.form()
        db.add(Note(resource_type="Pageant", resource_id=p.id, author_id=user.id,
                    title=str(form.get("title", "")).strip() or None, content=str(form.get("content", "")).strip() or None))
        db.commit()
        return redirect(back(request, url), request, "You have added new note.")
    else:
        raise HTTPException(404)
    store.log(db, user.id, p, action.replace("-", "_"))
    db.commit()
    return redirect(url, request, msg)
