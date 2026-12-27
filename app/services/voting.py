"""Free daily votes, admin vote adjustments and voter blocking."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..constants import IP_REVOTE_SECONDS
from ..models import Category, Contestant, Pageant, Role, User, UserPremium, Vote
from . import pageants as pg
from . import store


def premium_in(db: Session, user: User | None, pageant_id: int) -> bool:
    if not user:
        return False
    row = db.scalar(select(UserPremium).where(UserPremium.user_id == user.id, UserPremium.pageant_id == pageant_id))
    return bool(row and row.valid_until >= date.today())


def premium_anywhere(db: Session, user: User) -> bool:
    return bool(db.scalar(select(func.count(UserPremium.id)).where(UserPremium.user_id == user.id,
                                                                   UserPremium.valid_until >= date.today())))


def votes_per_day(db: Session, user: User, pageant_id: int) -> int:
    return 5 if premium_in(db, user, pageant_id) else 1


def _group_ids(p: Pageant, c: Contestant | None) -> list[int]:
    """In a male & female pageant, men and women each have their own daily allowance."""
    if p.category == Category.male_and_female and c is not None:
        return [x.id for x in p.contestants if x.gender == c.gender]
    return [x.id for x in p.contestants]


def remaining_votes(db: Session, user: User, p: Pageant, c: Contestant | None) -> int | None:
    """None = free voting is off for this user (pageant has free votes disabled and they aren't premium)."""
    if not p.allow_free_votes and not premium_in(db, user, p.id):
        return None
    start, end = pg.local_day_bounds(p)
    spent = db.scalar(select(func.coalesce(func.sum(Vote.quantity), 0)).where(
        Vote.user_id == user.id, Vote.bought.is_(False), Vote.added_by_id.is_(None),
        Vote.contestant_id.in_(_group_ids(p, c)), Vote.created_at >= start, Vote.created_at < end)) or 0
    return max(0, votes_per_day(db, user, p.id) - int(spent))


def ip_recently_voted(db: Session, ip: str | None) -> bool:
    if not ip:
        return False
    since = pg.now_utc() - timedelta(seconds=IP_REVOTE_SECONDS)
    return bool(db.scalar(select(func.count(Vote.id)).where(Vote.ip_address == ip, Vote.quantity == 1,
                                                            Vote.created_at >= since)))


def vote_warning(db: Session, user: User, c: Contestant) -> str:
    p = c.pageant
    if premium_in(db, user, p.id):
        msg = (f"You have already cast all your 5 votes for {c.gender.value} contestants."
               if p.category == Category.male_and_female else "You have already cast all your 5 votes.")
    else:
        msg = "You have already cast your 1 vote."
    if p.allow_premium:
        msg += " You can vote again in this pageant tomorrow."
    return msg


@dataclass
class VoteResult:
    ok: bool
    message: str | None = None
    level: str = "notice"


def _bump_counts(db: Session, c: Contestant, user_id: int | None, qty: int) -> None:
    db.execute(update(Contestant).where(Contestant.id == c.id).values(votes_count=Contestant.votes_count + qty))
    db.execute(update(Pageant).where(Pageant.id == c.pageant_id).values(votes_count=Pageant.votes_count + qty))
    if user_id:
        db.execute(update(User).where(User.id == user_id).values(votes_count=User.votes_count + qty))


def cast_free_vote(db: Session, user: User, c: Contestant, ip: str | None, platform: str | None,
                   browser: str | None, captcha_ok: bool | None) -> VoteResult:
    """The legacy contestants#vote action: casts all of today's remaining votes at once."""
    p = c.pageant
    # serialize this user's votes so a double-click can't spend the allowance twice
    db.execute(select(User.id).where(User.id == user.id).with_for_update())
    if pg.phase(p) != "ongoing":
        return VoteResult(False, "Voting is not open for this pageant.", "alert")
    if not user.email_verified:
        return VoteResult(False, "Verify your email address to use Free Vote.", "alert")
    remaining = remaining_votes(db, user, p, c)
    if not remaining:
        return VoteResult(False, vote_warning(db, user, c), "alert")
    if store.blacklisted_email(db, user.email):
        return VoteResult(False)
    if captcha_ok is False:
        return VoteResult(False, "Verification failed. Please try again.", "alert")
    if user.blocked:  # user, 2026-12-27: say so instead of a silent block
        return VoteResult(False, "Your account has been blocked, so you can't vote.", "alert")
    if store.blocked_ip(db, ip):
        return VoteResult(False)  # shadow block, same as before: no message

    vote = Vote(contestant_id=c.id, user_id=user.id, bought=False, quantity=remaining,
                ip_address=ip, platform=platform, browser=browser)
    db.add(vote)
    db.flush()
    _bump_counts(db, c, user.id, remaining)
    store.log(db, user.id, vote)
    if user.auto_block:
        user.blocked, user.auto_block = True, False
        store.log(db, user.id, user, "triggered_auto_block")
    db.commit()
    if remaining > 1:
        return VoteResult(True, f"Thank you for casting {remaining} votes for {c.name}.")
    return VoteResult(True, f"Thank you for casting your vote for {c.name}.")


def add_manual_votes(db: Session, admin: User, c: Contestant, qty: int, ip: str | None) -> Vote:
    vote = Vote(contestant_id=c.id, user_id=admin.id, added_by_id=admin.id, bought=False, quantity=qty,
                ip_address=ip, platform="Admin")
    db.add(vote)
    db.flush()
    _bump_counts(db, c, None, qty)
    store.log(db, admin.id, c, "added_votes", new={"quantity": qty})
    return vote


def add_bought_votes(db: Session, c: Contestant, user_id: int | None, qty: int, transaction_id: int,
                     ip: str | None = None) -> Vote | None:
    """Idempotent: one vote row per transaction (unique constraint)."""
    if db.scalar(select(Vote).where(Vote.transaction_id == transaction_id)):
        return None
    vote = Vote(contestant_id=c.id, user_id=user_id, bought=True, quantity=qty, transaction_id=transaction_id,
                ip_address=ip or "0.0.0.0", platform="Payment")
    db.add(vote)
    db.flush()
    _bump_counts(db, c, user_id, qty)
    return vote


def remove_vote(db: Session, vote: Vote) -> None:
    c = vote.contestant
    db.execute(update(Contestant).where(Contestant.id == c.id).values(votes_count=Contestant.votes_count - vote.quantity))
    db.execute(update(Pageant).where(Pageant.id == c.pageant_id).values(votes_count=Pageant.votes_count - vote.quantity))
    if vote.user_id and not vote.added_by_id:
        db.execute(update(User).where(User.id == vote.user_id).values(votes_count=User.votes_count - vote.quantity))
    db.delete(vote)


def block_voters(db: Session, by: User, contestant_ids: list[int], resource) -> int:
    """Block every non-premium, non-staff user who voted for these contestants."""
    voter_ids = db.scalars(select(Vote.user_id).where(Vote.contestant_id.in_(contestant_ids),
                                                      Vote.user_id.is_not(None), Vote.added_by_id.is_(None)).distinct()).all()
    count = 0
    for u in db.scalars(select(User).where(User.id.in_(voter_ids), User.blocked.is_(False))).all():
        if u.role in (Role.admin, Role.vip) or premium_anywhere(db, u):
            continue
        u.blocked = True
        store.log(db, u.id, u, "blocked")
        count += 1
    store.log(db, by.id, resource, "block_voters", new={"blocked": count})
    db.commit()
    return count
