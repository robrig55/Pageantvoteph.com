"""Back office (staff only): users, organizers, pageants, content, settings, homepage, money queues."""
from __future__ import annotations

import csv
import io
from datetime import date
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from sqlalchemy import String, cast, func, or_, select, update
from sqlalchemy.orm import Session, selectinload

from ..config import settings
from ..constants import CURRENCIES, PAYMENT_METHODS
from ..db import get_db, utcnow
from ..models import (Activity, BlockedEntry, BlockList, Bonus, Content, Contestant, DepositRequest, DepositStatus, HomeCard,
                      HomeCarouselItem, Note, OAuthAccount, Package, Pageant, PageantStatus, Role, Transaction, TxKind,
                      TxStatus, User, UserPremium, Vote, VotingCurrencyCommission, WalletLog, Withdrawal,
                      WithdrawalStatus)
from ..security import real_user, require_staff, require_user
from ..services import deposits, health, images, mail, payments, store, voting, wallet
from ..web import Page, back, fmt_money, redirect, render

router = APIRouter()


def _search_users(stmt, q: str):
    like = f"%{q}%"
    return stmt.where(or_(User.first_name.ilike(like), User.last_name.ilike(like), User.email.ilike(like),
                          User.location.ilike(like), User.mobile_no.ilike(like)))


def _keyword_filter(stmt, q: str):
    """Legacy shortcuts: typing superadmin/admin/user/premium/email/votes/pageants filters instead of searching."""
    k = q.lower().strip()
    if k == "admin":
        return stmt.where(User.role == Role.admin), True
    if k == "superadmin":
        return stmt.where(User.role == Role.superadmin), True
    if k == "user":
        return stmt.where(User.role == Role.user), True
    if k == "premium":
        return stmt.where(User.id.in_(select(UserPremium.user_id).where(UserPremium.valid_until >= date.today()))), True
    if k == "email":
        return stmt.where(User.email.is_not(None)), True
    if k == "votes":
        return stmt.where(User.votes_count > 0), True
    if k == "pageants":
        return stmt.where(User.pageants_count > 0), True
    if k == "blocked":
        return stmt.where(User.blocked.is_(True)), True
    return stmt, False


def _premiums_count():
    """Legacy users.premiums_count (a counter cache of user_premiums rows), computed instead of stored."""
    return (select(func.count(UserPremium.id)).where(UserPremium.user_id == User.id)
            .correlate(User).scalar_subquery())


# Sortable columns on the users list, like the legacy sort_links. ?sort=votes ascending, ?sort=-votes descending.
USER_SORTS = {
    "name": lambda: (func.lower(func.coalesce(User.first_name, "")), func.lower(func.coalesce(User.last_name, ""))),
    "email": lambda: (func.lower(User.email),),
    "votes": lambda: (User.votes_count,),
    "pageants": lambda: (User.pageants_count,),
    "premium": lambda: (_premiums_count(),),
    "created": lambda: (User.created_at,),
}


@router.get("/manage/users")
@router.get("/manage/organizers")
def manage_users(request: Request, page: int = 1, q: str = "", sort: str = "", db: Session = Depends(get_db),
                 me: User = Depends(require_staff)):
    organizers = request.url.path.endswith("organizers")
    stmt = select(User).where(User.removed.is_(False)).options(selectinload(User.oauth_accounts))
    if organizers:
        stmt = stmt.where(User.pageants_count > 0)
    if q:
        stmt, used = _keyword_filter(stmt, q)
        if not used:
            stmt = _search_users(stmt, q)
    key, desc = sort.lstrip("-"), sort.startswith("-")
    if key in USER_SORTS:
        cols = [c.desc().nulls_last() if desc else c.asc().nulls_last() for c in USER_SORTS[key]()]
        stmt = stmt.order_by(*cols, User.id.desc())
    else:
        sort = ""
        stmt = stmt.order_by(User.id.desc())
    pg_ = Page(db, stmt, page, 100)
    ids = [u.id for u in pg_.items]
    premiums = dict(db.execute(select(UserPremium.user_id, func.count(UserPremium.id))
                               .where(UserPremium.user_id.in_(ids or [0])).group_by(UserPremium.user_id)).all())
    merged_to = {m.id: m for m in db.scalars(select(User).where(
        User.id.in_([u.merged_to_id for u in pg_.items if u.merged_to_id] or [0])))}
    balances = {u.id: wallet.balance(db, u.id) for u in pg_.items} if organizers else {}
    return render(request, "admin/users.html", {"page": pg_, "q": q, "sort": sort, "organizers": organizers,
                                                "balances": balances, "premiums": premiums, "merged_to": merged_to})


@router.post("/manage/users/bulk-block")
async def bulk_block(request: Request, db: Session = Depends(get_db), me: User = Depends(require_staff)):
    form = await request.form()
    ids = [int(x) for x in form.getlist("ids") if str(x).isdigit()]
    for u in db.scalars(select(User).where(User.id.in_(ids or [0]), User.role == Role.user)).all():
        u.blocked = True
        store.log(db, me.id, u, "blocked")
    db.commit()
    return redirect(back(request, "/manage/users"), request, f"Blocked {len(ids)} users.")


@router.get("/manage/pageants")
def manage_pageants(request: Request, page: int = 1, q: str = "", db: Session = Depends(get_db), me: User = Depends(require_staff)):
    stmt = select(Pageant).options(selectinload(Pageant.user))
    k = q.lower().strip()
    if k in ("draft", "published", "unpublished", "deleted"):
        stmt = stmt.where(Pageant.status == PageantStatus(k))
    elif q:
        stmt = stmt.where(or_(Pageant.name.ilike(f"%{q}%"), Pageant.description.ilike(f"%{q}%")))
    return render(request, "admin/pageants.html", {"page": Page(db, stmt.order_by(Pageant.id.desc()), page, 50), "q": q})


# ---------------------------------------------------------------- user actions

USER_ACTIONS = {"block", "unblock", "enable-auto-block", "disable-auto-block", "remove", "disable", "bonus", "merge",
                "give-premium", "simulate"}
SUPERADMIN_ONLY = "Only a superadmin can make changes to a superadmin's account."


@router.post("/users/{user_id:int}/bonuses/{bonus_id:int}/remove")
def remove_bonus(user_id: int, bonus_id: int, request: Request, db: Session = Depends(get_db),
                 me: User = Depends(require_staff)):
    """Staff take back bonus credits given by mistake (the balance drops by that amount)."""
    b = db.get(Bonus, bonus_id)
    if not b or b.user_id != user_id:
        raise HTTPException(404)
    if not me.can_manage(db.get(User, user_id)):
        return redirect(back(request, f"/users/{user_id}/account"), request, SUPERADMIN_ONLY, "alert")
    amount, what = b.amount, "sponsorship" if b.pageant_id else "bonus credits"
    wallet.remove_bonus(db, b, me.id)
    db.commit()
    return redirect(back(request, f"/users/{user_id}/account"), request,
                    f"You have removed {fmt_money(amount, symbol=True)} of {what}.")


@router.post("/users/{user_id:int}/{action}")
async def user_action(user_id: int, action: str, request: Request, db: Session = Depends(get_db),
                      me: User = Depends(require_staff)):
    if action not in USER_ACTIONS:
        raise HTTPException(404)
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404)
    form = await request.form()
    url = back(request, f"/users/{u.id}")
    if not me.can_manage(u):
        return redirect(url, request, SUPERADMIN_ONLY, "alert")
    if action == "block":
        u.blocked, u.auto_block = True, False
        store.log(db, me.id, u, "blocked")
        msg = f"You have blocked {u.name}."
    elif action == "unblock":
        u.blocked, u.auto_block = False, False
        db.execute(update(BlockedEntry).where(or_(BlockedEntry.user_id == u.id,
                                                  func.lower(BlockedEntry.email) == (u.email or "").lower()))
                   .values(active=False))
        store.log(db, me.id, u, "unblocked")
        msg = f"You have unblocked {u.name}."
    elif action in ("enable-auto-block", "disable-auto-block"):
        u.auto_block, u.blocked = action == "enable-auto-block", False
        store.log(db, me.id, u, "enabled_auto_block" if u.auto_block else "disabled_auto_block")
        msg = f"You have {'enabled' if u.auto_block else 'disabled'} auto-block for {u.name}."
    elif action == "remove":
        if u.is_staff:
            return redirect(url, request, "You cannot delete an admin account. Change the role to User first.", "alert")
        name = u.name
        u.removed_info = {"email": u.email, "name": name, "first_name": u.first_name, "last_name": u.last_name,
                          "auths": [{"provider": a.provider, "uid": a.uid} for a in u.oauth_accounts]}
        u.removed, u.removed_at = True, utcnow()
        u.email = f"unknown+{int(utcnow().timestamp())}@removed.user"
        u.first_name, u.last_name, u.password_hash, u.avatar_url, u.mobile_no = "Unknown", "User", None, None, None
        for a in list(u.oauth_accounts):
            db.delete(a)
        store.log(db, me.id, u, "removed")
        msg = f"You have deleted {name}'s account."
    elif action == "disable":
        u.disabled = True
        store.log(db, me.id, u, "disabled")
        msg = f"You have disabled {u.name}."
    elif action == "bonus":
        try:
            amount = Decimal(str(form.get("amount", ""))).quantize(Decimal("0.01"))
        except InvalidOperation:
            return redirect(url, request, "Failed to give bonus credits. Please try again.", "alert")
        b = Bonus(user_id=u.id, amount=amount, notes=str(form.get("notes", "")).strip() or None)
        db.add(b)
        db.flush()
        wallet.ledger_add(db, u.id, amount, b.notes, b)
        msg = f"You have added {fmt_money(amount, symbol=True)} worth of bonus credits to {u.name}"
    elif action == "merge":
        return _merge(request, db, me, u, str(form.get("user_url", "")))
    elif action == "give-premium":
        days, pid = str(form.get("premium_days", "")), int(form.get("pageant_id") or 0)
        p = db.get(Pageant, pid) if pid else None
        if not p:
            return redirect(url, request, "No pageant selected, please try again.", "alert")
        if not days.isdigit() or int(days) <= 0:
            return redirect(url, request, "Invalid premium validity, please try again.", "alert")
        payments.grant_premium(db, u.id, p, int(days), txn_id=str(form.get("txn_id", "")).strip() or None,
                               commission=form.get("commission") == "1", assigned_by=me)
        store.log(db, me.id, u, "given_premium", new={"pageant": p.name, "days": int(days)})
        msg = "You have successfully assigned a premium."
    else:  # simulate
        request.session["simulate"] = u.id
        store.log(db, me.id, u, "simulated")
        db.commit()
        return redirect("/", request, f"You are now using {u.name}'s account. Use the banner to switch back.")
    db.commit()
    return redirect(url, request, msg)


def _merge(request: Request, db: Session, me: User, u: User, user_url: str):
    """Move everything from another account (given by its profile URL) into this one."""
    url = back(request, f"/users/{u.id}")
    ref = user_url.rstrip("/").split("users/")[-1].split("/")[0]
    other = db.get(User, int(ref)) if ref.isdigit() else None
    if not other or other.id == u.id:
        return redirect(url, request, f"Failed to merge users. Invalid User URL: {user_url}", "alert")
    if not me.can_manage(other):  # merging moves their sign-ins to this account
        return redirect(url, request, SUPERADMIN_ONLY, "alert")
    if other.merged and other.merged_to_id and other.merged_to_id != u.id:
        return redirect(url, request, "Failed to merge users. The selected user is already merged to another user.", "alert")
    moves = [(Pageant, Pageant.user_id), (Vote, Vote.user_id), (Transaction, Transaction.user_id),
             (Activity, Activity.user_id), (Withdrawal, Withdrawal.user_id), (Bonus, Bonus.user_id),
             (WalletLog, WalletLog.user_id), (DepositRequest, DepositRequest.user_id)]
    for model, col in moves:
        db.execute(update(model).where(col == other.id).values({col.key: u.id}))
    db.execute(update(Activity).where(Activity.resource_type == "User", Activity.resource_id == other.id).values(resource_id=u.id))
    db.execute(update(Note).where(Note.resource_type == "User", Note.resource_id == other.id).values(resource_id=u.id))
    for prem in db.scalars(select(UserPremium).where(UserPremium.user_id == other.id)).all():
        mine = db.scalar(select(UserPremium).where(UserPremium.user_id == u.id, UserPremium.pageant_id == prem.pageant_id))
        if mine:
            mine.valid_until = max(mine.valid_until, prem.valid_until)
            mine.txn_ids = [*(mine.txn_ids or []), *(prem.txn_ids or [])]
            db.delete(prem)
        else:
            prem.user_id = u.id
    for acct in db.scalars(select(OAuthAccount).where(OAuthAccount.user_id == other.id)).all():
        acct.user_id = u.id
    u.votes_count += other.votes_count
    u.pageants_count += other.pageants_count
    other.votes_count = other.pageants_count = 0
    other.merged, other.merged_to_id, other.merged_by_id = True, u.id, me.id
    store.log(db, me.id, u, "merged", new={"from_user": other.id})
    db.commit()
    return redirect(url, request, "Merging process is now completed!")


@router.get("/exit-simulate")
def exit_simulate(request: Request, admin: User | None = Depends(real_user)):
    uid = request.session.pop("simulate", None)
    if not admin:
        return redirect("/")
    return redirect(f"/users/{uid}" if uid else "/", request, "You are now signed in as your own admin account!")


# ---------------------------------------------------------------- money queues

@router.get("/withdrawals")
def withdrawals(request: Request, page: int = 1, q: str = "", db: Session = Depends(get_db), me: User = Depends(require_staff)):
    stmt = select(Withdrawal).options(selectinload(Withdrawal.user))
    if q:
        stmt = stmt.join(User).where(or_(User.first_name.ilike(f"%{q}%"), User.last_name.ilike(f"%{q}%"),
                                         User.email.ilike(f"%{q}%"), Withdrawal.txn_id.ilike(f"%{q}%")))
    pg_ = Page(db, stmt.order_by(Withdrawal.created_at.desc()), page, 50)
    return render(request, "admin/withdrawals.html", {"page": pg_, "q": q,
                                                      "balances": {w.user_id: wallet.balance(db, w.user_id) for w in pg_.items}})


@router.post("/withdrawals/{wid:int}/{action}")
async def withdrawal_action(wid: int, action: str, request: Request, db: Session = Depends(get_db),
                            me: User = Depends(require_staff)):
    w = db.get(Withdrawal, wid)
    if not w:
        raise HTTPException(404)
    form = await request.form()
    url = back(request, "/withdrawals")
    if action == "approve" and w.status == WithdrawalStatus.pending:
        w.status = WithdrawalStatus.approved
        msg = "You have approved a requested withdrawal, please transfer the amount immediately."
    elif action == "reject" and w.status in (WithdrawalStatus.pending, WithdrawalStatus.approved):
        w.status = WithdrawalStatus.rejected
        w.notes = str(form.get("notes", "")).strip() or "The administrator cannot accept your request. Please try again."
        msg = "You have rejected a requested withdrawal."
    elif action == "complete" and w.status == WithdrawalStatus.approved:
        txn = str(form.get("txn_id", "")).strip()
        if not txn:
            return redirect(url, request, "You need to enter the PayPal transaction ID to complete the withdrawal.", "alert")
        if w.amount > wallet.balance(db, w.user_id):
            w.status, w.notes = WithdrawalStatus.rejected, "You cannot withdraw an amount greater than your current balance."
            db.commit()
            return redirect(url, request, "The user cannot withdraw more than their current balance. "
                                          "The request has been rejected automatically.", "alert")
        w.txn_id = txn
        w.notes = str(form.get("notes", "")).strip() or "The administrator completed your request."
        w.status = WithdrawalStatus.completed
        wallet.ledger_add(db, w.user_id, -w.amount, w.notes, w)
        msg = "You have successfully completed a withdrawal request."
    else:
        return redirect(url)
    store.log(db, me.id, w, action)
    db.commit()
    return redirect(url, request, msg)


@router.get("/vote-requests")
def vote_requests(request: Request, page: int = 1, q: str = "", status: str = "", db: Session = Depends(get_db),
                  me: User = Depends(require_staff)):
    """Transactions > Vote Requests, as on Vantle: every Direct Deposit request, newest first, 25 a page.
    Search matches email, reference number or amount; ?status=pending|approved|rejected filters."""
    stmt = select(DepositRequest).options(selectinload(DepositRequest.pageant), selectinload(DepositRequest.contestant),
                                          selectinload(DepositRequest.package), selectinload(DepositRequest.user),
                                          selectinload(DepositRequest.decided_by))
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(DepositRequest.email.ilike(like), DepositRequest.reference_no.ilike(like),
                              cast(DepositRequest.amount, String).ilike(like)))
    if status in ("pending", "approved", "rejected"):
        stmt = stmt.where(DepositRequest.status == DepositStatus(status))
    return render(request, "admin/vote_requests.html", {
        "page": Page(db, stmt.order_by(DepositRequest.created_at.desc(), DepositRequest.id.desc()), page, 25),
        "q": q, "status": status})


@router.get("/vote-requests/{rid:int}/receipt")
def vote_request_receipt(rid: int, db: Session = Depends(get_db), me: User = Depends(require_staff)):
    """The receipt image, staff only (receipts hold bank details, so they are not under /media)."""
    r = db.get(DepositRequest, rid)
    if not r or not r.attachment:
        raise HTTPException(404)
    path = deposits.receipt_path(r.attachment)
    if path is None:   # requests from before receipts went private keep their old /media or /system file
        return RedirectResponse(images.url(r.attachment), 302)
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type="image/jpeg",
                        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.post("/vote-requests/{rid:int}/{action}")
def vote_request_action(rid: int, action: str, request: Request, background: BackgroundTasks,
                        db: Session = Depends(get_db), me: User = Depends(require_staff)):
    """approve: adds the votes. reject: none. An approved request can still be rejected (its votes are
    removed) and a rejected one approved again, as on Vantle. The voter is emailed after the commit."""
    url = back(request, "/vote-requests")
    try:
        r, kind = deposits.decide(db, rid, action, me)
    except deposits.DepositError as e:
        db.rollback()
        if e.status == 404 and str(e) == "Unknown action.":
            raise HTTPException(404) from e
        return redirect(url, request, str(e), "alert")
    background.add_task(deposits.send_email, r.email, deposits.info(r), kind)
    what = f"{r.vote_count:,} votes" if r.vote_count else (r.package.description or r.package.name)
    msg = {"approved": f"You have approved the request. {what} were added." if r.vote_count
           else f"You have approved the request. {what} is now active.",
           "rejected": "You have rejected the request. No votes were added.",
           "reversed": f"You have rejected the request. {what} were removed."}[kind]
    return redirect(url, request, msg)


# Sortable columns on /transactions, same set as legacy /boost_votes. Voter sorts by account name, then guest email.
TX_SORTS = {"method": Transaction.payment_method, "txn": Transaction.txn_id, "pageant": Pageant.name,
            "contestant": Contestant.name, "votes": Transaction.quantity, "x": Transaction.promo_multiplier,
            "price": Transaction.price, "status": Transaction.status, "date": Transaction.created_at}


@router.get("/transactions")
def transactions(request: Request, page: int = 1, q: str = "", kind: str = "boost", sort: str = "date", dir: str = "desc",
                 db: Session = Depends(get_db), me: User = Depends(require_staff)):
    stmt = (select(Transaction).where(Transaction.status != TxStatus.pending)
            .outerjoin(User, User.id == Transaction.user_id).join(Pageant, Pageant.id == Transaction.pageant_id)
            .outerjoin(Contestant, Contestant.id == Transaction.contestant_id)
            .options(selectinload(Transaction.user), selectinload(Transaction.pageant), selectinload(Transaction.contestant)))
    if kind in ("boost", "premium"):
        stmt = stmt.where(Transaction.kind == TxKind(kind))
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(
            User.first_name.ilike(like), User.last_name.ilike(like), Transaction.email.ilike(like), Pageant.name.ilike(like),
            Contestant.name.ilike(like), Transaction.txn_id.ilike(like), Transaction.reference.ilike(like),
            Transaction.gateway_payment_id.ilike(like), Transaction.payment_method.ilike(like)))
    if sort not in TX_SORTS and sort != "voter":
        sort = "date"
    dir = "asc" if dir == "asc" else "desc"
    cols = [User.first_name, User.last_name, Transaction.email] if sort == "voter" else [TX_SORTS[sort]]
    order = [c.asc().nulls_last() if dir == "asc" else c.desc().nulls_last() for c in cols]
    stmt = stmt.order_by(*order, Transaction.id.desc())
    return render(request, "admin/transactions.html", {"page": Page(db, stmt, page, 100), "q": q, "kind": kind,
                                                       "sort": sort, "dir": dir})


@router.post("/transactions/{tid:int}/{action}")
def transaction_action(tid: int, action: str, request: Request, db: Session = Depends(get_db), me: User = Depends(require_staff)):
    tx = db.get(Transaction, tid)
    if not tx:
        raise HTTPException(404)
    url = back(request, "/transactions")
    if action == "cancel" and tx.status == TxStatus.completed and tx.kind == TxKind.boost:
        vote = db.scalar(select(Vote).where(Vote.transaction_id == tx.id))
        if vote:
            voting.remove_vote(db, vote)
        wallet.ledger_undo(db, tx)
        tx.status, tx.canceled_at = TxStatus.canceled, utcnow()
        store.log(db, me.id, tx, "canceled")
        db.commit()
        return redirect(url, request, f"You have successfully canceled transaction {tx.txn_id or tx.reference}.")
    if action == "complete" and tx.status in (TxStatus.failed, TxStatus.processing, TxStatus.canceled):
        if tx.status == TxStatus.canceled:
            tx.status = TxStatus.failed
            db.flush()
        payments.fulfil(db, tx, tx.txn_id or f"MANUAL-{tx.reference}")
        store.log(db, me.id, tx, "completed")
        db.commit()
        return redirect(url, request, f"You have successfully completed transaction {tx.txn_id or tx.reference}.")
    return redirect(url)


@router.get("/premiums")
@router.get("/free-premiums")
def premiums(request: Request, page: int = 1, q: str = "", db: Session = Depends(get_db), me: User = Depends(require_staff)):
    free = request.url.path.startswith("/free")
    stmt = select(UserPremium).options(selectinload(UserPremium.user), selectinload(UserPremium.pageant),
                                       selectinload(UserPremium.assigned_by), selectinload(UserPremium.transaction))
    stmt = stmt.where(UserPremium.transaction_id.is_(None) if free else UserPremium.transaction_id.is_not(None))
    if q:
        like = f"%{q.strip()}%"
        stmt = (stmt.join(User, User.id == UserPremium.user_id).join(Pageant, Pageant.id == UserPremium.pageant_id)
                .outerjoin(Transaction, Transaction.id == UserPremium.transaction_id)
                .where(or_(User.first_name.ilike(like), User.last_name.ilike(like), User.email.ilike(like),
                           Pageant.name.ilike(like), Transaction.reference.ilike(like), Transaction.txn_id.ilike(like),
                           Transaction.gateway_payment_id.ilike(like), cast(UserPremium.txn_ids, String).ilike(like))))
    return render(request, "admin/premiums.html", {"page": Page(db, stmt.order_by(UserPremium.created_at.desc()), page, 50),
                                                   "q": q, "free": free, "today": date.today()})


# ---------------------------------------------------------------- content pages

@router.get("/manage/contents")
def contents(request: Request, db: Session = Depends(get_db), me: User = Depends(require_staff)):
    return render(request, "admin/contents.html", {"rows": db.scalars(select(Content).order_by(Content.position, Content.id)).all()})


@router.get("/manage/contents/{item_id:int}")
def content_edit(item_id: int, request: Request, db: Session = Depends(get_db), me: User = Depends(require_staff)):
    c = db.get(Content, item_id)
    if not c:
        raise HTTPException(404)
    return render(request, "admin/content_edit.html", {"c": c})


@router.post("/manage/contents/{item_id:int}")
async def content_save(item_id: int, request: Request, db: Session = Depends(get_db), me: User = Depends(require_staff)):
    c = db.get(Content, item_id)
    if not c:
        raise HTTPException(404)
    form = await request.form()
    c.title = str(form.get("title", "")).strip() or c.title
    c.description = str(form.get("description", "")).strip() or None
    c.script = str(form.get("script", ""))
    c.enabled = form.get("enabled") == "1"
    try:
        key = await images.save(form.get("image"), "content")
    except images.ImageError as e:
        return redirect(f"/manage/contents/{c.id}", request, str(e), "alert")
    if key:
        images.delete(c.image)
        c.image = key
    db.commit()
    return redirect("/manage/contents", request, "You have saved your changes.")


@router.post("/manage/contents/upload-image")
async def content_upload_image(request: Request, me: User = Depends(require_staff)):
    form = await request.form()
    try:
        key = await images.save(form.get("image"), "upload")
    except images.ImageError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return {"link": images.url(key)}


# ---------------------------------------------------------------- settings

@router.get("/manage/settings")
def settings_page(request: Request, tab: str = "blocking_users", db: Session = Depends(get_db), me: User = Depends(require_staff)):
    tab = tab if tab in ("blocking_users", "payment_gateways", "system_toggles", "pricing") else "blocking_users"
    return render(request, "admin/settings.html", {
        "tab": tab, "blocked_ips": store.get(db, "blocked_ips", ""), "blocked_domains": store.get(db, "blocked_email_domains", ""),
        "lists": db.scalars(select(BlockList).where(BlockList.status != "deleted").order_by(BlockList.id.desc())).all(),
        "list_counts": dict(db.execute(select(BlockedEntry.block_list_id, func.count(BlockedEntry.id))
                                       .group_by(BlockedEntry.block_list_id)).all()),
        "methods": [(k, PAYMENT_METHODS[k], store.method_enabled(db, k)) for k in store.ordered_methods(db)],
        "homepage": store.homepage(db), "deposit_instructions": store.get(db, "deposit_instructions", ""),
        "commissions": db.scalars(select(VotingCurrencyCommission).order_by(VotingCurrencyCommission.currency_code)).all(),
        "currencies": CURRENCIES,
    })


@router.post("/manage/settings")
async def settings_save(request: Request, db: Session = Depends(get_db), me: User = Depends(require_staff)):
    form = await request.form()
    tab = str(form.get("tab", "blocking_users"))
    if tab == "blocking_users":
        for key in ("blocked_ips", "blocked_email_domains"):
            items = [x.strip() for x in str(form.get(key, "")).replace("\n", ",").split(",") if x.strip()]
            store.put(db, key, ", ".join(dict.fromkeys(items)))
    elif tab == "payment_gateways":
        order = sorted(PAYMENT_METHODS, key=lambda m: int(form.get(f"order_{m}") or 99))
        store.put(db, "payment_method_order", ",".join(order))
        for m in PAYMENT_METHODS:
            store.put(db, f"payment_method_{m}", "1" if form.get(f"enabled_{m}") == "1" else "0")
        store.put(db, "deposit_instructions", str(form.get("deposit_instructions", "")).strip())
    elif tab == "system_toggles":
        if form.get("homepage") in ("classic", "modern"):
            store.put(db, "homepage", str(form.get("homepage")))
    elif tab == "pricing":
        for c in db.scalars(select(VotingCurrencyCommission)).all():
            try:
                fv = Decimal(str(form.get(f"free_{c.currency_code}")))
                pp = Decimal(str(form.get(f"price_{c.currency_code}")))
                pc = Decimal(str(form.get(f"comm_{c.currency_code}")))
            except InvalidOperation:
                continue
            if min(fv, pp, pc) < 0:
                continue
            c.free_vote_commission, c.premium_commission = fv, pc
            if pp != c.premium_price:
                c.premium_price = pp
                pkg = db.scalar(select(Package).where(Package.code == f"PR-{c.currency_code}"))
                if pkg:
                    pkg.price = pp
                    pkg.description = f"Premium Membership for {c.currency_code} {pp:,.2f}".replace(".00", "")
    db.commit()
    return redirect(f"/manage/settings?tab={tab}", request, "You have saved the changes.")


@router.post("/manage/block-lists")
async def upload_block_list(request: Request, db: Session = Depends(get_db), me: User = Depends(require_staff)):
    form = await request.form()
    up = form.get("list")
    if not up or not getattr(up, "filename", ""):
        return redirect("/manage/settings", request, "Choose a CSV file.", "alert")
    text = (await up.read()).decode("utf-8-sig", errors="replace")
    bl = BlockList(user_id=me.id, filename=up.filename)
    db.add(bl)
    db.flush()
    n = 0
    for row in csv.reader(io.StringIO(text)):
        if not row or not any(x.strip() for x in row):
            continue
        fb, name, email = (row + ["", "", ""])[:3]
        db.add(BlockedEntry(block_list_id=bl.id, fb_uid=fb.strip() or None, name=name.strip() or None,
                            email=email.strip().lower() or None))
        n += 1
    db.flush()
    blocked = _apply_block_list(db, bl)
    store.log(db, me.id, bl, "uploaded_blocked_users", new={"entries": n, "blocked": blocked})
    db.commit()
    return redirect("/manage/settings", request, f"The blocked list is now uploaded ({n} entries, {blocked} users blocked).")


def _apply_block_list(db: Session, bl: BlockList) -> int:
    count = 0
    for e in bl.entries:
        user = None
        if e.fb_uid:
            acct = db.scalar(select(OAuthAccount).where(OAuthAccount.provider == "facebook", OAuthAccount.uid == e.fb_uid))
            user = acct.user if acct else None
        if not user and e.email:
            user = db.scalar(select(User).where(func.lower(User.email) == e.email))
        if not user:
            continue
        e.user_id = user.id
        if user.blocked or user.role != Role.user or voting.premium_anywhere(db, user):
            continue
        user.blocked = True
        store.log(db, user.id, user, "blocked")
        count += 1
    return count


@router.post("/manage/block-lists/{item_id:int}/delete")
def delete_block_list(item_id: int, request: Request, db: Session = Depends(get_db), me: User = Depends(require_staff)):
    bl = db.get(BlockList, item_id)
    if bl:
        db.execute(update(BlockedEntry).where(BlockedEntry.block_list_id == bl.id).values(active=False))
        bl.status = "deleted"
        db.commit()
    return redirect("/manage/settings", request, "The selected blocked list is now deleted.")


@router.get("/manage/blocked-users.csv")
def export_blocked(db: Session = Depends(get_db), me: User = Depends(require_staff)):
    buf = io.StringIO()
    w = csv.writer(buf)
    for u in db.scalars(select(User).where(User.blocked.is_(True)).options(selectinload(User.oauth_accounts))).all():
        fb = next((a.uid for a in u.oauth_accounts if a.provider == "facebook"), "")
        w.writerow([fb, u.name, u.email or ""])
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="blocked-users-{int(utcnow().timestamp())}.csv"'})


# ---------------------------------------------------------------- homepage banners & cards

HOME_MODELS = {"home-banners": (HomeCarouselItem, "banner", "Homepage Banners"), "home-cards": (HomeCard, "card", "Homepage Cards")}


# ---------------------------------------------------------------- site health (admins only, same page as pageantvote.com/manage/health)
# Registered before /manage/{section}, which would otherwise catch /manage/health.

@router.get("/manage/health")
def site_health(request: Request, me: User = Depends(require_staff)):
    return render(request, "admin/health.html")


@router.get("/manage/health.json")
def site_health_json(db: Session = Depends(get_db), me: User = Depends(require_staff)):
    return JSONResponse(health.snapshot(db), headers={"Cache-Control": "no-store"})


@router.get("/manage/{section}")
def home_items(section: str, request: Request, db: Session = Depends(get_db), me: User = Depends(require_staff)):
    if section not in HOME_MODELS:
        raise HTTPException(404)
    model, _, title = HOME_MODELS[section]
    rows = db.scalars(select(model).order_by(model.position, model.id)).all()
    return render(request, "admin/home_items.html", {"rows": rows, "section": section, "title": title,
                                                     "has_link": model is HomeCard})


@router.post("/manage/{section}")
async def home_item_save(section: str, request: Request, db: Session = Depends(get_db), me: User = Depends(require_staff)):
    if section not in HOME_MODELS:
        raise HTTPException(404)
    model, kind, _ = HOME_MODELS[section]
    form = await request.form()
    url = f"/manage/{section}"
    op = str(form.get("op", ""))
    item = db.get(model, int(form.get("id") or 0)) if form.get("id") else None
    if op == "save":
        try:
            key = await images.save(form.get("image"), kind)
        except images.ImageError as e:
            return redirect(url, request, str(e), "alert")
        link = str(form.get("link_url", "")).strip() or None
        if link and not link.startswith(("http://", "https://", "/")):
            return redirect(url, request, "Link must start with http(s):// or /", "alert")
        if item is None:
            if not key:
                return redirect(url, request, "An image is required.", "alert")
            item = model(image=key, position=(db.scalar(select(func.max(model.position))) or -1) + 1)
            db.add(item)
        elif key:
            images.delete(item.image)
            item.image = key
        item.title = str(form.get("title", "")).strip() or None
        if model is HomeCard:
            item.link_url = link
        msg = "Saved."
    elif item and op in ("publish", "unpublish"):
        item.published, msg = op == "publish", ("Published." if op == "publish" else "Unpublished.")
    elif item and op == "delete":
        images.delete(item.image)
        db.delete(item)
        msg = "Deleted."
    elif op == "sort":
        for i, x in enumerate(str(form.get("order", "")).split(",")):
            if x.isdigit() and (row := db.get(model, int(x))):
                row.position = i
        msg = "Order saved."
    else:
        return redirect(url)
    db.commit()
    return redirect(url, request, msg)


# ---------------------------------------------------------------- dev mailbox

@router.get("/dev/outbox")
def outbox(request: Request, me: User = Depends(require_user)):
    if settings.is_production or settings.smtp_host:
        raise HTTPException(404)
    from email import policy
    from email.parser import BytesParser
    msgs = []
    for p in mail.outbox()[:50]:
        m = BytesParser(policy=policy.default).parsebytes(p.read_bytes())
        if me.is_staff or (m["To"] or "").lower() == (me.email or "").lower() or (me.email and me.email in (m["To"] or "")):
            msgs.append({"to": m["To"], "subject": m["Subject"], "body": m.get_content(), "file": p.name})
    return render(request, "admin/outbox.html", {"msgs": msgs})
