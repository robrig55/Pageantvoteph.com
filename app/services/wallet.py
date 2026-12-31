"""Organizer earnings: per-pageant profit summary, bonuses, withdrawals, balance."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..constants import BOOST_COMMISSION
from ..models import (Bonus, Contestant, Pageant, PageantStatus, Transaction, UserPremium, Vote,
                      VotingCurrencyCommission, WalletLog, Withdrawal, WithdrawalStatus)

ZERO = Decimal("0")


def commission_for(db: Session, currency: str) -> VotingCurrencyCommission | None:
    return db.scalar(select(VotingCurrencyCommission).where(VotingCurrencyCommission.currency_code == currency))


def boost_share(p: Pageant) -> Decimal:
    """The organizer's cut of a boost purchase on this pageant, as a fraction (0.7 = 70%)."""
    pct = p.share_pct if p.share_pct is not None else BOOST_COMMISSION * 100
    return Decimal(pct) / 100


def pct_str(v: Decimal) -> str:
    """70.00 -> "70", 72.50 -> "72.5"."""
    v = Decimal(v)
    return f"{v.to_integral():f}" if v == v.to_integral() else f"{v:f}".rstrip("0")


def summary(db: Session, p: Pageant) -> dict:
    """Same breakdown as the legacy Pageant#summary. Votes for deleted contestants still count: the organizer
    earned them (user's rule 2026-12-08)."""
    live = select(Contestant.id).where(Contestant.pageant_id == p.id)
    reg_votes = db.scalar(select(func.coalesce(func.sum(Vote.quantity), 0))
                          .where(Vote.contestant_id.in_(live), Vote.bought.is_(False))) or 0
    boost_votes = db.scalar(select(func.coalesce(func.sum(Vote.quantity), 0))
                            .where(Vote.contestant_id.in_(live), Vote.bought.is_(True))) or 0
    boost_total = db.scalar(select(func.coalesce(func.sum(Transaction.price), 0)).join(Vote, Vote.transaction_id == Transaction.id)
                            .where(Vote.contestant_id.in_(live), Vote.bought.is_(True))) or ZERO
    reg_premium = db.scalar(select(func.count(UserPremium.id)).where(UserPremium.pageant_id == p.id,
                                                                    UserPremium.commission.is_(True))) or 0
    free_premium = db.scalar(select(func.count(UserPremium.id)).where(UserPremium.pageant_id == p.id,
                                                                     UserPremium.commission.is_(False))) or 0
    c = commission_for(db, p.voting_currency)
    free_rate = c.free_vote_commission if c else ZERO
    prem_rate = c.premium_commission if c else ZERO
    data = {
        "reg_votes": int(reg_votes),
        "reg_votes_profit": Decimal(reg_votes) * free_rate,
        "boost_votes": int(boost_votes),
        "boost_votes_total": Decimal(boost_total),
        "boost_votes_profit": Decimal(boost_total) * boost_share(p),
        "reg_premium": int(reg_premium),
        "reg_premium_profit": Decimal(reg_premium) * prem_rate,
        "free_premium": int(free_premium),
        "missing_commission": c is None,
        "share_pct": pct_str(boost_share(p) * 100),
    }
    data["total_profit"] = data["reg_votes_profit"] + data["boost_votes_profit"] + data["reg_premium_profit"]
    return data


def total_profit(db: Session, user_id: int) -> Decimal:
    pageants = db.scalars(select(Pageant).where(Pageant.user_id == user_id, Pageant.enabled_profit.is_(True),
                                                Pageant.status != PageantStatus.deleted)).all()
    return sum((summary(db, p)["total_profit"] for p in pageants), ZERO)


def add_sponsorship(db: Session, p: Pageant, amount: Decimal, by_user_id: int) -> Bonus:
    """Sponsorship money for the pageant's organizer, in the site's currency: a Bonus tied to the pageant, so it
    counts in the balance and is removed like any bonus. Kept out of summary()."""
    from . import store
    b = Bonus(user_id=p.user_id, pageant_id=p.id, amount=amount, notes=f"Sponsorship: {p.name}")
    db.add(b)
    db.flush()
    ledger_add(db, p.user_id, amount, b.notes, b)
    store.log(db, by_user_id, p, "sponsorship", new={"amount": str(amount)})
    return b


def sponsorships(db: Session, pageant_ids: list[int]) -> dict[int, Decimal]:
    """Sponsorship total per pageant."""
    return {pid: Decimal(total) for pid, total in db.execute(
        select(Bonus.pageant_id, func.sum(Bonus.amount)).where(Bonus.pageant_id.in_(pageant_ids)).group_by(Bonus.pageant_id))}


def remove_bonus(db: Session, b: Bonus, by_user_id: int | None) -> None:
    """Take back bonus credits: drop the Bonus and its wallet log, and record it as an Activity on the user."""
    from . import store
    from ..models import User
    store.log(db, by_user_id, db.get(User, b.user_id), "removed_bonus",
              old={"bonus_id": b.id, "amount": str(b.amount), "notes": b.notes, "given_at": b.created_at.isoformat()})
    if b.pageant_id:  # also in the history of the pageant's % popup
        store.log(db, by_user_id, db.get(Pageant, b.pageant_id), "removed_sponsorship", old={"amount": str(b.amount)})
    ledger_undo(db, b)
    db.delete(b)


def total_bonus(db: Session, user_id: int) -> Decimal:
    return Decimal(db.scalar(select(func.coalesce(func.sum(Bonus.amount), 0)).where(Bonus.user_id == user_id)) or 0)


def total_withdrawn(db: Session, user_id: int) -> Decimal:
    return Decimal(db.scalar(select(func.coalesce(func.sum(Withdrawal.amount), 0)).where(
        Withdrawal.user_id == user_id, Withdrawal.status == WithdrawalStatus.completed)) or 0)


def balance(db: Session, user_id: int) -> Decimal:
    return (total_profit(db, user_id) + total_bonus(db, user_id) - total_withdrawn(db, user_id)).quantize(Decimal("0.01"))


def ledger_add(db: Session, user_id: int, amount: Decimal, note: str | None, resource=None) -> WalletLog:
    row = WalletLog(user_id=user_id, amount=amount, note=note,
                    resource_type=type(resource).__name__ if resource is not None else None,
                    resource_id=getattr(resource, "id", None))
    db.add(row)
    return row


def ledger_undo(db: Session, resource) -> None:
    for row in db.scalars(select(WalletLog).where(WalletLog.resource_type == type(resource).__name__,
                                                  WalletLog.resource_id == resource.id)).all():
        db.delete(row)


def wallet_amount(db: Session, user_id: int) -> Decimal:
    return Decimal(db.scalar(select(func.coalesce(func.sum(WalletLog.amount), 0)).where(WalletLog.user_id == user_id)) or 0)
