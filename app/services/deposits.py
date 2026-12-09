"""Direct Deposit, the same flow as Vantle.com (vantle-api app.py, 2026-11-30 / 12-01).

The voter pays outside the site, then sends the reference number, an email address and an image of the
receipt. They get a "request received" email. An admin approves or rejects it under Transactions >
Vote Requests (or in the pending window on the pageant page):
  pending  -> approved   votes are added (a completed "deposit" transaction), voter emailed
  pending  -> rejected   nothing added, voter emailed
  approved -> rejected   the transaction is canceled and its votes removed, voter emailed ("reversed")
  rejected -> approved   the canceled transaction counts again (or a new one is made), voter emailed
Receipts are private: kept under settings.receipt_dir and shown to staff only.
"""
from __future__ import annotations

import io
import re
import uuid
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from html import escape
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import Contestant, DepositRequest, DepositStatus, Package, Pageant, Transaction, TxKind, TxStatus, User, Vote
from . import mail, payments, store, voting, wallet
from . import pageants as pg

HOURS = "6-8 hours"
REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._/#-]{2,59}$")
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
BRAND = "Pageant Vote PH"
MAX_RECEIPT_BYTES = 15 * 1024 * 1024
RECEIPT_SIDE = 2000
LIMIT_PER_HOUR = 10   # per IP and per email, as on Vantle
NOT_AVAILABLE = "Direct Deposit is not available for this pageant right now."


class DepositError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------- receipts

def save_receipt(data: bytes) -> str:
    """Validate with Pillow, scale to at most 2000px, save as JPEG. Returns the key 'receipt:<hex>'."""
    if len(data) > MAX_RECEIPT_BYTES:
        raise DepositError("That image is too large. Please choose one under 15 MB.")
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except (UnidentifiedImageError, OSError) as e:
        raise DepositError("Please upload an image of your receipt (PNG or JPG).") from e
    img = ImageOps.exif_transpose(img).convert("RGB")
    img.thumbnail((RECEIPT_SIDE, RECEIPT_SIDE), Image.Resampling.LANCZOS)
    name = uuid.uuid4().hex
    settings.receipt_dir.mkdir(parents=True, exist_ok=True)
    img.save(settings.receipt_dir / f"{name}.jpg", "JPEG", quality=88, optimize=True)
    return f"receipt:{name}"


def receipt_path(key: str | None) -> Path | None:
    """File for a private receipt key; None for older keys kept under /media or /system (see images.url)."""
    if not key or not key.startswith("receipt:"):
        return None
    name = key.split(":", 1)[1]
    return settings.receipt_dir / f"{name}.jpg" if re.fullmatch(r"[0-9a-f]{32}", name) else None


# ---------------------------------------------------------------- the voter's request

@dataclass
class Order:
    pageant: Pageant
    contestant: Contestant | None
    package: Package
    votes: int | None          # None for a premium membership
    promo_multiplier: str | None


def check_order(db: Session, p: Pageant, c: Contestant | None, pkg: Package | None, user: User | None) -> Order:
    """The same checks a card checkout makes, for the deposit method."""
    if not pkg or not store.pageant_method_enabled(db, p, "deposit") or pg.phase(p) != "ongoing":
        raise DepositError(NOT_AVAILABLE, 404)
    if c is not None and (c.pageant_id != p.id or c.deleted):
        raise DepositError(NOT_AVAILABLE, 404)
    if pkg.currency != p.voting_currency:
        raise DepositError("That package doesn't match this pageant's currency.")
    if pkg.is_boost:
        if not p.boost_votes or c is None:
            raise DepositError("Boost votes are not available for this pageant.")
        if pg.boost_cutoff_reached(p):
            raise DepositError("Boost voting has closed for this pageant.")
        promo = pg.active_promo(p)
        return Order(p, c, pkg, pkg.validity * (promo.multiplier_value if promo else 1), promo.multiplier if promo else None)
    if pkg.is_premium:
        if not p.allow_premium or user is None:
            raise DepositError("Premium membership is not available.")
        return Order(p, c, pkg, None, None)
    raise DepositError("Unknown package.")


def create(db: Session, order: Order, *, reference: str, email: str, receipt: bytes | None, user: User | None,
           ip: str | None) -> DepositRequest:
    reference = re.sub(r"\s+", " ", reference or "").strip()
    email = (email or "").strip().lower()[:254]
    if not REF_RE.match(reference):
        raise DepositError("Please enter the reference number of your deposit (3 to 60 letters or numbers).")
    if not EMAIL_RE.match(email):
        raise DepositError("Please enter a valid email address.")
    if not receipt:
        raise DepositError("Please upload an image of your receipt.")
    since = pg.now_utc() - timedelta(hours=1)

    def recent(cond) -> int:
        return db.scalar(select(func.count(DepositRequest.id)).where(DepositRequest.created_at >= since, cond)) or 0
    if (ip and recent(DepositRequest.ip == ip) >= LIMIT_PER_HOUR) or recent(DepositRequest.email == email) >= LIMIT_PER_HOUR:
        raise DepositError("Too many requests. Please try again later.", 429)
    key = save_receipt(receipt)
    r = DepositRequest(user_id=user.id if user else None, email=email, package_id=order.package.id,
                       pageant_id=order.pageant.id, contestant_id=order.contestant.id if order.contestant else None,
                       reference_no=reference, amount=order.package.price, currency=order.pageant.voting_currency,
                       attachment=key, votes=order.votes, promo_multiplier=order.promo_multiplier, ip=ip)
    db.add(r)
    db.flush()
    store.log(db, r.user_id, r)
    db.commit()
    return r


# ---------------------------------------------------------------- emails (Vantle's wording, PageantVote's look)

def info(r: DepositRequest) -> dict:
    return {"pageant": r.pageant.name, "contestant": r.contestant.name if r.contestant else "",
            "votes": r.vote_count, "package": r.package.description or r.package.name,
            "currency": r.currency, "amount": r.amount, "reference": r.reference_no}


def amount_text(currency: str, amount) -> str:
    return f"{currency} {Decimal(str(amount)):,.2f}"


def email_text(kind: str, d: dict) -> tuple[str, str, str, str, str]:
    """(subject, heading, intro text, intro html, footnote html) for kind received | approved | rejected | reversed
    (reversed = rejected after it had been approved, so its votes were taken off again)."""
    v = f"{d['votes']:,}" if d.get("votes") else None
    what, what_html = (f"{v} votes", f'<b style="color:#0c0b0a">{v} votes</b>') if v else \
        (d["package"], f'<b style="color:#0c0b0a">{escape(d["package"])}</b>')
    who = d["contestant"]
    if kind == "approved":
        if v and who:
            txt = f"Your Direct Deposit was approved and {what} were added to {who}."
            html = f"Your Direct Deposit was approved and {what_html} were added to {escape(who)}."
        else:
            txt = f"Your Direct Deposit was approved and {what} is now active."
            html = f"Your Direct Deposit was approved and {what_html} is now active."
        return ("Your Direct Deposit was approved", "Direct Deposit approved", txt, html,
                f"Thank you for voting on {BRAND}.")
    if kind in ("rejected", "reversed"):
        if kind == "reversed":
            txt = f"We could not verify your Direct Deposit. The {what} added earlier were removed."
            html = f"We could not verify your Direct Deposit. The {what_html} added earlier were removed."
        else:
            txt = html = "We could not verify your Direct Deposit, so no votes were added."
        return ("Your Direct Deposit was not approved", "Direct Deposit not approved", txt, html,
                f"If you think this is a mistake, contact {BRAND} with your reference number and receipt.")
    return ("We received your Direct Deposit request", "Direct Deposit request sent",
            f"You have sent a Direct Deposit request on {BRAND}. It will be processed within {HOURS}.",
            f'You have sent a Direct Deposit request. It will be processed within <b style="color:#0c0b0a">{HOURS}</b>.',
            "The votes are added once the deposit is approved.<br>All fees should be covered by the payee.")


def send_email(to: str, d: dict, kind: str = "received") -> bool:
    subject, heading, intro, intro_html, foot = email_text(kind, d)
    rows = [("Pageant", d["pageant"])]
    if d["contestant"]:
        rows.append(("Contestant", d["contestant"]))
    rows.append(("Votes", f"{d['votes']:,}") if d.get("votes") else ("Package", d["package"]))
    rows += [("Amount", amount_text(d["currency"], d["amount"])), ("Reference number", d["reference"])]
    text = f"Hi,\n\n{intro}\n\n" + "".join(f"{k}: {v}\n" for k, v in rows) + "\n" + foot.replace("<br>", " ") + "\n"
    trs = "".join(f'<tr><td style="padding:7px 0;color:#6f685c;font-size:14px">{escape(k)}</td>'
                  f'<td style="padding:7px 0;text-align:right;font-weight:700;font-size:14px;color:#0c0b0a">{escape(str(v))}</td></tr>'
                  for k, v in rows)
    table = f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-top:1px solid #ebe6dc;border-bottom:1px solid #ebe6dc">{trs}</table>'
    html = mail.layout(heading, intro_html, table, foot)
    return mail.send(to, subject, text, html=html)


# ---------------------------------------------------------------- admin decisions

def decide(db: Session, rid: int, action: str, admin: User) -> tuple[DepositRequest, str]:
    """Approve or reject. Returns (request, email kind). Raises DepositError (status 404/409) when it can't."""
    if action not in ("approve", "reject"):
        raise DepositError("Unknown action.", 404)
    r = db.scalar(select(DepositRequest).where(DepositRequest.id == rid).with_for_update())
    if not r:
        raise DepositError("Unknown request.", 404)
    before = r.status
    if (before.value, action) not in (("pending", "approve"), ("pending", "reject"),
                                      ("approved", "reject"), ("rejected", "approve")):
        db.rollback()
        raise DepositError(f"This request was already {before.value}.", 409)
    now = pg.now_utc()
    c = r.contestant
    if action == "reject":
        kind = "reversed" if before == DepositStatus.approved else "rejected"
        if kind == "reversed":
            tx = db.get(Transaction, r.transaction_id) if r.transaction_id else None
            if tx and tx.kind == TxKind.premium:
                db.rollback()
                raise DepositError("A premium membership that was already approved can't be undone here.", 409)
            if tx and tx.status == TxStatus.completed:
                vote = db.scalar(select(Vote).where(Vote.transaction_id == tx.id))
                if vote:
                    voting.remove_vote(db, vote)
                wallet.ledger_undo(db, tx)
                tx.status, tx.canceled_at = TxStatus.canceled, now
                store.log(db, admin.id, tx, "canceled")
            if c:
                store.log(db, admin.id, c, "deposit_reversed", old={"deposit_votes": r.vote_count}, new={"deposit_votes": 0})
        r.status, r.decided_by_id, r.decided_at = DepositStatus.rejected, admin.id, now
        store.log(db, admin.id, r, kind)
        db.commit()
        return r, kind

    pkg = r.package
    if pkg.is_premium and not r.user_id:
        db.rollback()
        raise DepositError("A premium deposit needs a signed-in buyer. Reject the request instead.", 409)
    if pkg.is_boost and (c is None or c.deleted):
        db.rollback()
        raise DepositError("That contestant was removed, so the votes can't be added. Reject the request instead.", 409)
    tx = db.get(Transaction, r.transaction_id) if r.transaction_id else None
    if tx and tx.status == TxStatus.canceled:      # re-approving an approval that was undone: count it again
        tx.status, tx.canceled_at = TxStatus.failed, None
    elif tx and tx.status != TxStatus.failed:      # anything else: start a fresh transaction
        tx = None
    if tx is None:
        tx = Transaction(
            reference=payments.new_reference(), kind=TxKind.premium if pkg.is_premium else TxKind.boost,
            status=TxStatus.pending, user_id=r.user_id, email=r.email, package_id=pkg.id, pageant_id=r.pageant_id,
            contestant_id=r.contestant_id, price=pkg.price, currency=r.currency,
            quantity=r.vote_count if pkg.is_boost else 1, promo_multiplier=r.promo_multiplier,
            payment_method="deposit", charge_amount=r.amount, charge_currency=r.currency, processing_fee=0)
        db.add(tx)
    db.flush()
    r.status, r.transaction_id, r.decided_by_id, r.decided_at = DepositStatus.approved, tx.id, admin.id, now
    reapproved = before == DepositStatus.rejected
    if c and pkg.is_boost:
        store.log(db, admin.id, c, "deposit_reapproved" if reapproved else "deposit_approved",
                  old={"deposit_votes": 0} if reapproved else None, new={"deposit_votes": r.vote_count})
    store.log(db, admin.id, r, "approved")
    db.flush()
    if not payments.fulfil(db, tx, r.reference_no):   # commits everything above, or rolls it all back
        raise DepositError("This request could not be approved. Please reload and try again.", 409)
    db.refresh(r)
    return r, "approved"


def pending_for(db: Session, pageant_id: int, limit: int = 50) -> tuple[list[DepositRequest], int]:
    q = select(DepositRequest).where(DepositRequest.pageant_id == pageant_id, DepositRequest.status == DepositStatus.pending)
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    return list(db.scalars(q.order_by(DepositRequest.id.desc()).limit(limit))), total
