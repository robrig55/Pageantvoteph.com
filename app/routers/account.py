"""User profile tabs (me or, for staff, anyone): activity, pageants, premium, account/earnings, history, edit."""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from ..config import settings
from ..constants import SITE_CURRENCY, WITHDRAWAL_MINIMUM
from ..db import get_db
from ..models import (Activity, Bonus, Contestant, Gender, Note, Pageant, PageantStatus, Role, Transaction, User,
                      UserPremium, Vote, Withdrawal, WithdrawalStatus)
from ..security import AccountBlocked, require_user
from ..services import mail, store, wallet
from ..services import pageants as pg
from ..web import Page, back, fmt_money, redirect, render
from .auth import _find_by_email, _norm_email
from .public import countries

router = APIRouter()

SUPERADMIN_ONLY = "Only a superadmin can make changes to a superadmin's account."
HIDDEN_ACTIONS = ("blocked", "unblocked", "disabled_auto_block", "enabled_auto_block", "triggered_auto_block")


def target_user(db: Session, user_ref: str, me: User) -> User:
    if me.blocked and not me.is_staff:
        raise AccountBlocked()
    if user_ref == "me":
        return me
    if not user_ref.isdigit():
        raise HTTPException(404)
    if not me.is_staff and int(user_ref) != me.id:
        raise HTTPException(404)
    u = db.get(User, int(user_ref))
    if not u:
        raise HTTPException(404)
    return u


def _ctx(request: Request, db: Session, u: User, me: User, tab: str) -> dict:
    notes = db.scalars(select(Note).where(Note.resource_type == "User", Note.resource_id == u.id)
                       .order_by(Note.id.desc())).all() if me.is_staff else []
    return {"u": u, "me": me, "tab": tab, "ref": "me" if u.id == me.id and request.url.path.startswith("/users/me") else str(u.id),
            "as_": request.query_params.get("as", ""), "notes": notes,
            "merged_to": db.get(User, u.merged_to_id) if u.merged_to_id else None,
            "staff_pageants": db.scalars(select(Pageant).where(Pageant.status != PageantStatus.deleted)
                                         .order_by(Pageant.voting_end.desc()).limit(300)).all() if me.is_staff else []}


@router.get("/users/{user_ref}")
def profile(user_ref: str, request: Request, page: int = 1, db: Session = Depends(get_db), me: User = Depends(require_user)):
    u = target_user(db, user_ref, me)
    stmt = select(Activity).where(Activity.user_id == u.id,
                                  or_(Activity.action.is_(None), Activity.action.not_in(HIDDEN_ACTIONS)))
    acts = Page(db, stmt.order_by(Activity.created_at.desc()), page, 50)
    # Legacy wording "Casted a vote for <contestant> in <pageant> pageant." needs each Vote row's contestant/pageant.
    vote_ids = [a.resource_id for a in acts.items if a.resource_type == "Vote"]
    votes = {v.id: v for v in db.scalars(
        select(Vote).where(Vote.id.in_(vote_ids))
        .options(selectinload(Vote.contestant).selectinload(Contestant.pageant), selectinload(Vote.user)))} if vote_ids else {}
    return render(request, "users/profile.html", {**_ctx(request, db, u, me, "profile"), "page": acts, "votes": votes,
                                                  "txs": _tx_lines(db, acts.items)})


TX_VERBS = {"completed": "Completed", "failed": "Failed", "canceled": "Canceled"}


def _tx_lines(db: Session, acts: list[Activity]) -> dict[int, tuple[Transaction, str]]:
    """Payment rows read "Initiated/Completed 10 votes for <contestant> in <pageant>." (user, 2026-12-09).
    Keyed by activity id. A checkout's first row (action None) reads "Initiated" when a later completed/canceled row
    exists for it; otherwise (legacy imports only have that one row) it follows the transaction's current status."""
    ids = {a.resource_id for a in acts if a.resource_type == "Transaction"}
    if not ids:
        return {}
    txs = {t.id: t for t in db.scalars(select(Transaction).where(Transaction.id.in_(ids)).options(
        selectinload(Transaction.package), selectinload(Transaction.pageant), selectinload(Transaction.contestant)))}
    settled = set(db.scalars(select(Activity.resource_id).where(
        Activity.resource_type == "Transaction", Activity.resource_id.in_(ids),
        Activity.action.in_(list(TX_VERBS)))))
    out = {}
    for a in acts:
        t = txs.get(a.resource_id) if a.resource_type == "Transaction" else None
        if not t or not t.pageant:
            continue
        if a.action:
            verb = TX_VERBS.get(a.action, a.action.capitalize())
        elif t.id in settled:
            verb = "Initiated"
        else:
            verb = TX_VERBS.get(t.status.value, "Initiated")
        out[a.id] = (t, verb)
    return out


@router.get("/users/{user_ref}/pageants")
def user_pageants(user_ref: str, request: Request, db: Session = Depends(get_db), me: User = Depends(require_user)):
    u = target_user(db, user_ref, me)
    rows = db.scalars(select(Pageant).where(Pageant.user_id == u.id).order_by(Pageant.voting_start.desc())).all()
    return render(request, "users/profile.html", {**_ctx(request, db, u, me, "pageants"), "pageants": rows})


@router.get("/users/{user_ref}/premium")
def user_premium(user_ref: str, request: Request, q: str = "", db: Session = Depends(get_db), me: User = Depends(require_user)):
    u = target_user(db, user_ref, me)
    stmt = select(UserPremium).where(UserPremium.user_id == u.id).options(selectinload(UserPremium.pageant))
    if q:
        stmt = stmt.join(Pageant).where(Pageant.name.ilike(f"%{q}%"))
    rows = db.scalars(stmt.order_by(UserPremium.valid_until.desc())).all()
    return render(request, "users/profile.html", {**_ctx(request, db, u, me, "premium"), "premiums": rows, "q": q,
                                                  "today": date.today()})


@router.get("/users/{user_ref}/account")
def user_account(user_ref: str, request: Request, page: int = 1, q: str = "", db: Session = Depends(get_db),
                 me: User = Depends(require_user)):
    u = target_user(db, user_ref, me)
    stmt = select(Pageant).where(Pageant.user_id == u.id)
    if not me.is_staff:
        stmt = stmt.where(Pageant.enabled_profit.is_(True))
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Pageant.name.ilike(like), Pageant.description.ilike(like), Pageant.country.ilike(like),
                              Pageant.city.ilike(like)))
    pages = Page(db, stmt.order_by(Pageant.enabled_profit.desc(), Pageant.voting_start.desc()), page, 15)  # greyed (excluded) last
    rows = [(p, wallet.summary(db, p)) for p in pages.items]
    return render(request, "users/profile.html", {
        **_ctx(request, db, u, me, "account"), "page": pages, "rows": rows, "q": q,
        "total_pageants": db.scalar(select(func.count(Pageant.id)).where(Pageant.user_id == u.id)) or 0,
        "sponsorships": wallet.sponsorships(db, [p.id for p in pages.items]),
        "bonuses": db.scalars(select(Bonus).where(Bonus.user_id == u.id).order_by(Bonus.created_at)).all(),
        "withdrawals": db.scalars(select(Withdrawal).where(Withdrawal.user_id == u.id).order_by(Withdrawal.created_at)).all(),
        "total_bonus": wallet.total_bonus(db, u.id), "total_withdrawn": wallet.total_withdrawn(db, u.id),
        "balance": wallet.balance(db, u.id),
        "can_withdraw": not db.scalar(select(func.count(Withdrawal.id)).where(
            Withdrawal.user_id == u.id, Withdrawal.status.in_([WithdrawalStatus.pending, WithdrawalStatus.approved]))),
    })


DETAIL_KINDS = ("votes", "boosts", "premium", "free-premium")


@router.get("/users/{user_ref}/account/{pageant_id:int}/{kind}")
def account_detail(user_ref: str, pageant_id: int, kind: str, request: Request, db: Session = Depends(get_db),
                   me: User = Depends(require_user)):
    """Popup behind the clickable counts in the Account tab: vote breakdown, boost purchases, premium users."""
    if kind == "share":  # this route is registered first and would otherwise swallow /share
        return share_popup(user_ref, pageant_id, request, db, me)
    if kind not in DETAIL_KINDS:
        raise HTTPException(404)
    u = target_user(db, user_ref, me)
    p = db.get(Pageant, pageant_id)
    if not p or p.user_id != u.id or (not me.is_staff and (not p.enabled_profit or p.status == PageantStatus.deleted)):
        raise HTTPException(404)
    # Deleted contestants stay in: their votes and boosts still earn the organizer money (see wallet.summary).
    live = select(Contestant.id).where(Contestant.pageant_id == p.id)
    ctx: dict = {"p": p, "kind": kind}
    if kind == "votes":
        sums = {(cid, bought): int(q) for cid, bought, q in db.execute(
            select(Vote.contestant_id, Vote.bought, func.coalesce(func.sum(Vote.quantity), 0))
            .where(Vote.contestant_id.in_(live)).group_by(Vote.contestant_id, Vote.bought))}
        voted = {cid for cid, _ in sums}
        gone = sorted((c for c in p.contestants if c.deleted and c.id in voted), key=lambda c: c.id)
        rows = [{"c": c, "regular": sums.get((c.id, False), 0), "boost": sums.get((c.id, True), 0)}
                for c in [*pg.active_contestants(p), *gone]]
        # Male candidates first, then female, each with its own subtotal (only split when both are present).
        groups = [(label, [r for r in rows if r["c"].gender == g]) for label, g in
                  (("Male candidates", Gender.male), ("Female candidates", Gender.female))]
        groups = [(label, rs, sum(r["regular"] for r in rs), sum(r["boost"] for r in rs)) for label, rs in groups if rs]
        if len(groups) < 2:
            groups = [(None, rows, 0, 0)]
        ctx.update(rows=rows, groups=groups, regular=sum(r["regular"] for r in rows), boost=sum(r["boost"] for r in rows))
    elif kind == "boosts":
        votes = db.scalars(select(Vote).where(Vote.contestant_id.in_(live), Vote.bought.is_(True))
                           .options(selectinload(Vote.contestant), selectinload(Vote.transaction))
                           .order_by(Vote.created_at.desc())).all()
        ctx.update(votes=votes, total_votes=sum(v.quantity for v in votes),
                   total_paid=sum((v.transaction.price for v in votes if v.transaction), Decimal("0")))
    else:
        prems = db.scalars(select(UserPremium).where(UserPremium.pageant_id == p.id,
                                                     UserPremium.commission.is_(kind == "premium"))
                           .options(selectinload(UserPremium.user), selectinload(UserPremium.transaction))
                           .order_by(UserPremium.created_at.desc())).all()
        ctx.update(premiums=prems, today=date.today())
    return render(request, "users/_account_detail.html", ctx)


# Account % column (same as Vantle): staff set the organizer's share of a pageant's boost earnings; every
# change (and the Exclude/Include toggle) is an Activity on the pageant, listed newest first in the popup.
SHARE_ACTIONS = ("share_pct", "sponsorship", "removed_sponsorship", "disable_profit", "enable_profit")
PCT_RE = re.compile(r"\d{1,3}(\.\d{1,2})?")
AMOUNT_RE = re.compile(r"\d{1,10}(\.\d{1,2})?")


def _staff_pageant(db: Session, user_ref: str, pageant_id: int, me: User) -> tuple[User, Pageant]:
    if not me.is_staff:
        raise HTTPException(404)
    u = target_user(db, user_ref, me)
    p = db.get(Pageant, pageant_id)
    if not p or p.user_id != u.id:
        raise HTTPException(404)
    return u, p


@router.get("/users/{user_ref}/account/{pageant_id:int}/share")
def share_popup(user_ref: str, pageant_id: int, request: Request, db: Session = Depends(get_db),
                me: User = Depends(require_user)):
    u, p = _staff_pageant(db, user_ref, pageant_id, me)
    history = db.scalars(select(Activity).where(Activity.resource_type == "Pageant", Activity.resource_id == p.id,
                                                Activity.action.in_(SHARE_ACTIONS))
                         .options(selectinload(Activity.user)).order_by(Activity.id.desc()).limit(500)).all()
    ref = "me" if u.id == me.id else str(u.id)
    return render(request, "users/_account_detail.html", {"p": p, "kind": "share", "history": history,
                                                         "pct": wallet.pct_str(p.share_pct),
                                                         "currency": SITE_CURRENCY,
                                                         "sponsorships": db.scalars(select(Bonus).where(
                                                             Bonus.pageant_id == p.id).order_by(Bonus.id)).all(),
                                                         "action": f"/users/{ref}/account/{p.id}/share"})


@router.post("/users/{user_ref}/account/{pageant_id:int}/share")
async def set_share(user_ref: str, pageant_id: int, request: Request, db: Session = Depends(get_db),
                    me: User = Depends(require_user)):
    u, p = _staff_pageant(db, user_ref, pageant_id, me)
    url = back(request, f"/users/{'me' if u.id == me.id else u.id}/account")
    raw = str((await request.form()).get("pct", "")).strip().rstrip("%").strip()
    if not PCT_RE.fullmatch(raw) or not 0 <= Decimal(raw) <= 100:
        return redirect(url, request, "Enter a percentage from 0 to 100 (up to 2 decimals).", "alert")
    old, new = wallet.pct_str(p.share_pct), wallet.pct_str(Decimal(raw))
    if new != old:
        p.share_pct = Decimal(raw)
        store.log(db, me.id, p, "share_pct", {"share_pct": f"{old}%"}, {"share_pct": f"{new}%"})
        db.commit()
    return redirect(url, request, f'Organizer share for "{p.name}" is now {new}%.')


@router.post("/users/{user_ref}/account/{pageant_id:int}/sponsorship")
async def add_sponsorship(user_ref: str, pageant_id: int, request: Request, db: Session = Depends(get_db),
                          me: User = Depends(require_user)):
    """Staff give the organizer sponsorship money for this pageant, in the site's currency (the % popup's second form)."""
    u, p = _staff_pageant(db, user_ref, pageant_id, me)
    url = back(request, f"/users/{'me' if u.id == me.id else u.id}/account")
    if not me.can_manage(u):
        return redirect(url, request, SUPERADMIN_ONLY, "alert")
    raw = str((await request.form()).get("amount", "")).replace(",", "").strip()
    if not AMOUNT_RE.fullmatch(raw) or Decimal(raw) <= 0:
        return redirect(url, request, "Enter a sponsorship amount above 0 (up to 2 decimals).", "alert")
    b = wallet.add_sponsorship(db, p, Decimal(raw), me.id)
    db.commit()
    return redirect(url, request, f'You have added {fmt_money(b.amount, symbol=True)} of sponsorship for "{p.name}" to {u.name}.')


@router.get("/users/{user_ref}/history")
def user_history(user_ref: str, request: Request, page: int = 1, db: Session = Depends(get_db), me: User = Depends(require_user)):
    if not me.is_staff:
        return redirect("/")
    u = target_user(db, user_ref, me)
    stmt = select(Activity).where(Activity.user_id == u.id,
                                  Activity.resource_type.not_in(["Vote", "Transaction"]),
                                  or_(Activity.action.is_(None), Activity.action.not_in(HIDDEN_ACTIONS[2:])))
    return render(request, "users/profile.html", {**_ctx(request, db, u, me, "history"),
                                                  "page": Page(db, stmt.order_by(Activity.created_at.desc()), page, 50)})


@router.get("/users/{user_ref}/edit")
def edit_user(user_ref: str, request: Request, db: Session = Depends(get_db), me: User = Depends(require_user)):
    u = target_user(db, user_ref, me)
    if u.id != me.id and not me.can_manage(u):
        return redirect(f"/users/{u.id}", request, SUPERADMIN_ONLY, "alert")
    return render(request, "users/edit.html", {"u": u, "me": me, "ref": user_ref, "countries": countries(), "f": {}})


@router.post("/users/{user_ref}/edit")
async def update_user(user_ref: str, request: Request, db: Session = Depends(get_db), me: User = Depends(require_user)):
    u = target_user(db, user_ref, me)
    if u.id != me.id and not me.can_manage(u):
        return redirect(f"/users/{u.id}", request, SUPERADMIN_ONLY, "alert")
    form = await request.form()
    f = {k: str(form.get(k, "")).strip() for k in ("first_name", "last_name", "gender", "birth_date", "country",
                                                    "location", "paypal_email", "email", "role")}
    errors = []
    if len(f["first_name"]) < 2 or len(f["last_name"]) < 2:
        errors.append("First and last name must be at least 2 characters.")
    paypal = _norm_email(f["paypal_email"]) if f["paypal_email"] else None
    if f["paypal_email"] and not paypal:
        errors.append("Enter a valid PayPal email.")
    try:
        bd = date.fromisoformat(f["birth_date"]) if f["birth_date"] else None
    except ValueError:
        bd, _ = None, errors.append("Birth date is invalid.")
    fields = {"first_name": f["first_name"], "last_name": f["last_name"], "birth_date": bd,
              "gender": Gender(f["gender"]) if f["gender"] in ("male", "female") else None,
              "country": f["country"] or None, "location": f["location"] or None, "paypal_email": paypal}
    if me.is_staff and me.id != u.id:
        new_email = _norm_email(f["email"]) if f["email"] else None
        if f["email"] and not new_email:
            errors.append("Enter a valid email.")
        elif new_email and new_email != (u.email or "").lower():
            other = _find_by_email(db, new_email)
            if other and other.id != u.id:
                errors.append(f"The email address {new_email} is already in use.")
            fields["email"] = new_email
            fields["email_verified"] = form.get("email_verified") == "1"
        else:
            fields["email_verified"] = form.get("email_verified") == "1"
        if f["role"] in [r.value for r in me.grantable_roles]:
            fields["role"] = Role(f["role"])
        elif f["role"]:
            errors.append("You can't give that role.")
    if errors:
        return render(request, "users/edit.html", {"u": u, "me": me, "ref": user_ref, "countries": countries(),
                                                   "f": f, "errors": errors}, 400)
    old, new = store.diff(u, fields)
    store.log(db, me.id, u, "updated", old, new)
    db.commit()
    dest = f"/users/{user_ref}/account" if form.get("from") == "account" else f"/users/{user_ref}"
    return redirect(dest, request, "You have saved your changes.")


@router.post("/users/{user_ref}/withdraw")
async def withdraw(user_ref: str, request: Request, db: Session = Depends(get_db), me: User = Depends(require_user)):
    u = target_user(db, user_ref, me)
    if u.id != me.id and not me.can_manage(u):
        return redirect(f"/users/{u.id}", request, SUPERADMIN_ONLY, "alert")
    form = await request.form()
    url = f"/users/{user_ref}/account"
    raw = str(form.get("amount", "")).strip()
    try:
        amount = Decimal(raw).quantize(Decimal("0.01"))
    except InvalidOperation:
        amount = None
    bal = wallet.balance(db, u.id)
    pending = db.scalar(select(func.count(Withdrawal.id)).where(
        Withdrawal.user_id == u.id, Withdrawal.status.in_([WithdrawalStatus.pending, WithdrawalStatus.approved])))
    if not u.paypal_email:
        msg = "Sorry, you need to set up your Payment Settings to request a withdrawal."
    elif amount is None or amount <= 0:
        msg = f'Sorry, "{raw}" is an invalid withdrawal amount. Please try again.'
    elif amount > bal:
        msg = (f"Sorry, insufficient funds. You cannot withdraw {fmt_money(amount, symbol=True)} because you only have "
               f"{fmt_money(bal, symbol=True)} in your account.")
    elif amount < WITHDRAWAL_MINIMUM:
        msg = f"You cannot withdraw lower than {fmt_money(WITHDRAWAL_MINIMUM, symbol=True)}, please try again later."
    elif pending:
        msg = "You currently have a pending withdrawal request. Please wait until we process your request. Thank you!"
    else:
        w = Withdrawal(user_id=u.id, amount=amount)
        db.add(w)
        db.commit()
        mail.admin("New withdrawal request", f"{u.name} ({u.email}) requested {fmt_money(amount, symbol=True)}.\n"
                                             f"{settings.base_url}/withdrawals")
        return redirect(url, request, f"You have submitted your request to withdraw {fmt_money(amount, symbol=True)} from your account.")
    return redirect(url, request, msg, "alert")


@router.post("/users/{user_ref}/notes")
async def user_note(user_ref: str, request: Request, db: Session = Depends(get_db), me: User = Depends(require_user)):
    if not me.is_staff:
        raise HTTPException(403)
    u = target_user(db, user_ref, me)
    form = await request.form()
    db.add(Note(resource_type="User", resource_id=u.id, author_id=me.id,
                title=str(form.get("title", "")).strip() or None, content=str(form.get("content", "")).strip() or None))
    db.commit()
    return redirect(back(request, f"/users/{u.id}"), request, "You have added new note.")
