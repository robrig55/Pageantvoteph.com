"""Database schema (SQLAlchemy 2.0). Money is Numeric(14,2); timestamps are timezone-aware UTC."""
from __future__ import annotations

import enum
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (JSON, Boolean, Date, DateTime, Enum, ForeignKey, Index, Integer, Numeric, String, Text,
                        UniqueConstraint, func)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base

Money = Numeric(14, 2)


def _enum(e):
    return Enum(e, native_enum=False, length=20, validate_strings=True)


class Role(str, enum.Enum):
    user = "user"
    admin = "admin"
    superadmin = "superadmin"


class PageantStatus(str, enum.Enum):
    draft = "draft"
    published = "published"
    unpublished = "unpublished"
    deleted = "deleted"


class Category(str, enum.Enum):
    male_and_female = "male_and_female"
    male_only = "male_only"
    female_only = "female_only"
    other = "other"


class Gender(str, enum.Enum):
    female = "female"
    male = "male"


class TxStatus(str, enum.Enum):
    pending = "pending"
    processing = "processing"
    completed = "completed"
    failed = "failed"
    canceled = "canceled"


class TxKind(str, enum.Enum):
    boost = "boost"
    premium = "premium"


class WithdrawalStatus(str, enum.Enum):
    pending = "pending"
    approved = "approved"
    completed = "completed"
    rejected = "rejected"


class DepositStatus(str, enum.Enum):
    pending = "pending"
    approved = "approved"
    rejected = "rejected"


class Timestamps:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now())


# ---------------------------------------------------------------- users

class User(Timestamps, Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str | None] = mapped_column(String(254), index=True)
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    first_name: Mapped[str] = mapped_column(String(80), default="")
    last_name: Mapped[str] = mapped_column(String(80), default="")
    password_hash: Mapped[str | None] = mapped_column(String(100))
    role: Mapped[Role] = mapped_column(_enum(Role), default=Role.user)
    gender: Mapped[Gender | None] = mapped_column(_enum(Gender))
    birth_date: Mapped[date | None] = mapped_column(Date)
    country: Mapped[str | None] = mapped_column(String(80))
    location: Mapped[str | None] = mapped_column(String(160))
    mobile_no: Mapped[str | None] = mapped_column(String(40))
    avatar_url: Mapped[str | None] = mapped_column(Text)
    profile_url: Mapped[str | None] = mapped_column(Text)
    paypal_email: Mapped[str | None] = mapped_column(String(254))

    blocked: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    auto_block: Mapped[bool] = mapped_column(Boolean, default=False)
    disabled: Mapped[bool] = mapped_column(Boolean, default=False)
    removed: Mapped[bool] = mapped_column(Boolean, default=False)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    removed_info: Mapped[dict | None] = mapped_column(JSON)
    merged: Mapped[bool] = mapped_column(Boolean, default=False)
    merged_to_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    merged_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    # one-time codes (email verification / password reset), stored hashed
    code_hash: Mapped[str | None] = mapped_column(String(100))
    code_purpose: Mapped[str | None] = mapped_column(String(20))
    code_email: Mapped[str | None] = mapped_column(String(254))
    code_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    code_attempts: Mapped[int] = mapped_column(Integer, default=0)

    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    votes_count: Mapped[int] = mapped_column(Integer, default=0)
    pageants_count: Mapped[int] = mapped_column(Integer, default=0)
    info: Mapped[dict | None] = mapped_column(JSON)

    oauth_accounts: Mapped[list[OAuthAccount]] = relationship(back_populates="user", cascade="all, delete-orphan")
    pageants: Mapped[list[Pageant]] = relationship(back_populates="user", foreign_keys="Pageant.user_id")
    premiums: Mapped[list[UserPremium]] = relationship(back_populates="user", foreign_keys="UserPremium.user_id")

    @property
    def name(self) -> str:
        full = f"{self.first_name or ''} {self.last_name or ''}".strip()
        if full:
            return full
        if self.email:
            return self.email.split("@")[0]
        return f"User#{self.id}"

    @property
    def is_staff(self) -> bool:
        """Admins and superadmins share the back-office powers."""
        return self.role in (Role.admin, Role.superadmin)

    @property
    def is_superadmin(self) -> bool:
        return self.role == Role.superadmin

    def can_manage(self, other: "User") -> bool:
        """Staff can edit and act on any account, except that only a superadmin can touch a superadmin."""
        return self.is_staff and (self.is_superadmin or not other.is_superadmin)

    @property
    def grantable_roles(self) -> list[Role]:
        """Roles this person can give to someone else."""
        if self.is_superadmin:
            return [Role.user, Role.admin, Role.superadmin]
        return [Role.user, Role.admin] if self.is_staff else []

    @property
    def login_methods(self) -> list[str]:
        """How this user signs in ("google", "facebook", "twitter", "email"), the one used last first. Shown to staff.

        info["login"] is the method of the last login, recorded since 2026-12-31. Before that we only know the
        linked accounts. A password alone doesn't mean "email" when an account is linked: every legacy user has one."""
        last = (self.info or {}).get("login")
        found = sorted({a.provider for a in self.oauth_accounts})
        if last == "email" or (not found and self.password_hash):
            found.append("email")
        return sorted(found, key=lambda m: m != last)

    def age(self) -> int | None:
        if not self.birth_date:
            return None
        t = date.today()
        b = self.birth_date
        return t.year - b.year - ((t.month, t.day) < (b.month, b.day))


class OAuthAccount(Timestamps, Base):
    __tablename__ = "oauth_accounts"
    __table_args__ = (UniqueConstraint("provider", "uid"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(String(20))
    uid: Mapped[str] = mapped_column(String(120), index=True)
    user: Mapped[User] = relationship(back_populates="oauth_accounts")


# ---------------------------------------------------------------- pageants

class Pageant(Timestamps, Base):
    __tablename__ = "pageants"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    voting_currency: Mapped[str] = mapped_column(String(3), default="USD")
    timezone: Mapped[str] = mapped_column(String(40), default="usa_nye_est")
    category: Mapped[Category] = mapped_column(_enum(Category), default=Category.male_and_female)
    category_other: Mapped[str | None] = mapped_column(String(80))
    voting_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    voting_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    country: Mapped[str | None] = mapped_column(String(80))
    state: Mapped[str | None] = mapped_column(String(80))
    city: Mapped[str | None] = mapped_column(String(80))
    status: Mapped[PageantStatus] = mapped_column(_enum(PageantStatus), default=PageantStatus.draft, index=True)

    show_votes: Mapped[bool] = mapped_column(Boolean, default=True)
    show_rankings: Mapped[bool] = mapped_column(Boolean, default=True)
    show_transaction_history: Mapped[bool] = mapped_column(Boolean, default=False)
    allow_free_votes: Mapped[bool] = mapped_column(Boolean, default=True)
    allow_premium: Mapped[bool] = mapped_column(Boolean, default=True)
    boost_votes: Mapped[bool] = mapped_column(Boolean, default=True)
    enabled_profit: Mapped[bool] = mapped_column(Boolean, default=True)
    # Organizer's share of boost earnings, in percent (default 70 = BOOST_COMMISSION). Staff change it on the
    # Account tab; every change is an Activity (action "share_pct") listed in the % popup's history.
    share_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal("70"), server_default="70")
    payment_methods: Mapped[dict[str, bool]] = mapped_column(JSON, default=dict)

    fb_button: Mapped[str | None] = mapped_column(Text)
    join_url: Mapped[str | None] = mapped_column(Text)
    header_image: Mapped[str | None] = mapped_column(String(200))
    banner_image: Mapped[str | None] = mapped_column(String(200))
    thumb_image: Mapped[str | None] = mapped_column(String(200))
    # Optional transparent PNG logo (100x100) shown next to the PageantVote logo on the Top 9 infograph.
    logo_image: Mapped[str | None] = mapped_column(String(200))
    votes_count: Mapped[int] = mapped_column(Integer, default=0)

    user: Mapped[User] = relationship(back_populates="pageants", foreign_keys=[user_id])
    contestants: Mapped[list[Contestant]] = relationship(back_populates="pageant", order_by="Contestant.number")
    promos: Mapped[list[PromoVoting]] = relationship(back_populates="pageant", cascade="all, delete-orphan",
                                                     order_by="PromoVoting.promo_start.desc()")


class Contestant(Timestamps, Base):
    __tablename__ = "contestants"
    id: Mapped[int] = mapped_column(primary_key=True)
    pageant_id: Mapped[int] = mapped_column(ForeignKey("pageants.id"), index=True)
    number: Mapped[int | None] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(160))
    description: Mapped[str | None] = mapped_column(Text)
    gender: Mapped[Gender] = mapped_column(_enum(Gender), default=Gender.female)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    votes_count: Mapped[int] = mapped_column(Integer, default=0)
    custom_votes_count: Mapped[int | None] = mapped_column(Integer)

    pageant: Mapped[Pageant] = relationship(back_populates="contestants")
    photos: Mapped[list[Photo]] = relationship(back_populates="contestant", cascade="all, delete-orphan",
                                               order_by="Photo.id")

    @property
    def votes_value(self) -> int:
        return self.custom_votes_count if self.custom_votes_count is not None else self.votes_count

    @property
    def sname(self) -> str:
        return f"{self.name} - {self.description}" if self.description else self.name


class Photo(Timestamps, Base):
    __tablename__ = "photos"
    id: Mapped[int] = mapped_column(primary_key=True)
    contestant_id: Mapped[int] = mapped_column(ForeignKey("contestants.id", ondelete="CASCADE"), index=True)
    image: Mapped[str] = mapped_column(String(200))
    contestant: Mapped[Contestant] = relationship(back_populates="photos")


class PromoVoting(Timestamps, Base):
    __tablename__ = "promo_votings"
    id: Mapped[int] = mapped_column(primary_key=True)
    pageant_id: Mapped[int] = mapped_column(ForeignKey("pageants.id", ondelete="CASCADE"), index=True)
    promo_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    promo_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    multiplier: Mapped[str] = mapped_column(String(4), default="x2")
    pageant: Mapped[Pageant] = relationship(back_populates="promos")

    @property
    def multiplier_value(self) -> int:
        return int(self.multiplier.lstrip("x"))


class Vote(Base):
    __tablename__ = "votes"
    __table_args__ = (
        Index("ix_votes_user_contestant_created", "user_id", "contestant_id", "created_at"),
        Index("ix_votes_ip_created", "ip_address", "created_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    contestant_id: Mapped[int] = mapped_column(ForeignKey("contestants.id"), index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    transaction_id: Mapped[int | None] = mapped_column(ForeignKey("transactions.id"), unique=True)
    bought: Mapped[bool] = mapped_column(Boolean, default=False)
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    added_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))  # admin "Add Votes"
    ip_address: Mapped[str | None] = mapped_column(String(64))
    platform: Mapped[str | None] = mapped_column(String(60))
    browser: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    contestant: Mapped[Contestant] = relationship()
    user: Mapped[User | None] = relationship(foreign_keys=[user_id])
    transaction: Mapped[Transaction | None] = relationship()


# ---------------------------------------------------------------- money

class Package(Timestamps, Base):
    """premium_denominations: PV-<CUR>-<N> boost packs and PR-<CUR> premium memberships."""
    __tablename__ = "packages"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(160))
    description: Mapped[str | None] = mapped_column(Text)
    price: Mapped[Decimal] = mapped_column(Money)
    validity: Mapped[int] = mapped_column(Integer, default=0)  # votes in a boost pack, days for premium
    paypal_charge_as: Mapped[str | None] = mapped_column(String(3))
    stripe_charge_as: Mapped[str | None] = mapped_column(String(3))
    tazapay_charge_as: Mapped[str | None] = mapped_column(String(3))
    paymongo_charge_as: Mapped[str | None] = mapped_column(String(3))
    # PageantVote PH: the fixed total each method charges (package price + that method's fee), as the
    # legacy premium_denominations.<method>_price columns. Blank/0 = the percentage fee in PROCESSING_FEE.
    paypal_price: Mapped[Decimal | None] = mapped_column(Money)
    stripe_price: Mapped[Decimal | None] = mapped_column(Money)
    tazapay_price: Mapped[Decimal | None] = mapped_column(Money)
    paymongo_price: Mapped[Decimal | None] = mapped_column(Money)

    def method_price(self, method: str) -> Decimal | None:
        v = getattr(self, f"{method}_price", None) if method in ("paypal", "stripe", "tazapay", "paymongo") else None
        return v if v and v > 0 else None

    @property
    def currency(self) -> str:
        parts = self.code.split("-")
        return parts[1] if len(parts) > 1 else "USD"

    @property
    def is_premium(self) -> bool:
        return self.code.startswith("PR-") or self.code.startswith("PVP-30D")

    @property
    def is_boost(self) -> bool:
        return self.code.startswith("PV-") and not self.is_premium


class Transaction(Timestamps, Base):
    """premium_transactions: one paid boost or premium purchase."""
    __tablename__ = "transactions"
    id: Mapped[int] = mapped_column(primary_key=True)
    reference: Mapped[str] = mapped_column(String(60), unique=True)
    kind: Mapped[TxKind] = mapped_column(_enum(TxKind))
    status: Mapped[TxStatus] = mapped_column(_enum(TxStatus), default=TxStatus.pending, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    email: Mapped[str | None] = mapped_column(String(254))
    package_id: Mapped[int] = mapped_column(ForeignKey("packages.id"))
    pageant_id: Mapped[int] = mapped_column(ForeignKey("pageants.id"), index=True)
    contestant_id: Mapped[int | None] = mapped_column(ForeignKey("contestants.id"), index=True)
    price: Mapped[Decimal] = mapped_column(Money)          # package price, pageant currency
    currency: Mapped[str] = mapped_column(String(3))
    quantity: Mapped[int] = mapped_column(Integer, default=1)  # votes (after promo multiplier)
    promo_multiplier: Mapped[str | None] = mapped_column(String(4))
    payment_method: Mapped[str] = mapped_column(String(20))
    charge_amount: Mapped[Decimal] = mapped_column(Money)  # what the payer is charged, incl. fees
    charge_currency: Mapped[str] = mapped_column(String(3))
    processing_fee: Mapped[Decimal] = mapped_column(Money, default=0)
    service_fee: Mapped[Decimal] = mapped_column(Money, default=0)
    gateway_payment_id: Mapped[str | None] = mapped_column(String(80), index=True)
    checkout_url: Mapped[str | None] = mapped_column(Text)
    txn_id: Mapped[str | None] = mapped_column(String(120), index=True)
    info: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    canceled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    user: Mapped[User | None] = relationship()
    package: Mapped[Package] = relationship()
    pageant: Mapped[Pageant] = relationship()
    contestant: Mapped[Contestant | None] = relationship()


class GatewayEvent(Base):
    """Callback events already processed (the gateway may deliver one more than once)."""
    __tablename__ = "gateway_events"
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    type: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict] = mapped_column(JSON)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DepositRequest(Timestamps, Base):
    """packaged_votes: a direct-deposit purchase waiting for an admin to check the proof."""
    __tablename__ = "deposit_requests"
    id: Mapped[int] = mapped_column(primary_key=True)
    status: Mapped[DepositStatus] = mapped_column(_enum(DepositStatus), default=DepositStatus.pending, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    email: Mapped[str] = mapped_column(String(254))
    package_id: Mapped[int] = mapped_column(ForeignKey("packages.id"))
    pageant_id: Mapped[int] = mapped_column(ForeignKey("pageants.id"))
    contestant_id: Mapped[int | None] = mapped_column(ForeignKey("contestants.id"))
    reference_no: Mapped[str] = mapped_column(String(120))
    amount: Mapped[Decimal] = mapped_column(Money)
    currency: Mapped[str] = mapped_column(String(3))
    attachment: Mapped[str | None] = mapped_column(String(200))
    notes: Mapped[str | None] = mapped_column(Text)
    transaction_id: Mapped[int | None] = mapped_column(ForeignKey("transactions.id"))
    # Same flow as Vantle (2026-12-02): votes fixed at request time (promo included), who decided and when,
    # and the voter's IP for the 10-an-hour limit. Imported legacy rows leave these blank.
    votes: Mapped[int | None] = mapped_column(Integer)
    promo_multiplier: Mapped[str | None] = mapped_column(String(4))
    decided_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ip: Mapped[str | None] = mapped_column(String(64), index=True)

    user: Mapped[User | None] = relationship(foreign_keys=[user_id])
    decided_by: Mapped[User | None] = relationship(foreign_keys=[decided_by_id])
    package: Mapped[Package] = relationship()
    pageant: Mapped[Pageant] = relationship()
    contestant: Mapped[Contestant | None] = relationship()

    @property
    def vote_count(self) -> int | None:
        """Votes this request adds (boost packs only); legacy rows fall back to the pack size."""
        if self.votes is not None:
            return self.votes
        return self.package.validity if self.package and self.package.is_boost else None


class UserPremium(Timestamps, Base):
    __tablename__ = "user_premiums"
    __table_args__ = (UniqueConstraint("user_id", "pageant_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    pageant_id: Mapped[int] = mapped_column(ForeignKey("pageants.id"), index=True)
    transaction_id: Mapped[int | None] = mapped_column(ForeignKey("transactions.id"))
    assigned_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    txn_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    commission: Mapped[bool] = mapped_column(Boolean, default=False)  # counts toward organizer profit
    valid_until: Mapped[date] = mapped_column(Date)

    user: Mapped[User] = relationship(back_populates="premiums", foreign_keys=[user_id])
    pageant: Mapped[Pageant] = relationship()
    assigned_by: Mapped[User | None] = relationship(foreign_keys=[assigned_by_id])
    transaction: Mapped[Transaction | None] = relationship()


class VotingCurrencyCommission(Timestamps, Base):
    __tablename__ = "voting_currency_commissions"
    id: Mapped[int] = mapped_column(primary_key=True)
    currency_code: Mapped[str] = mapped_column(String(3), unique=True)
    free_vote_commission: Mapped[Decimal] = mapped_column(Numeric(14, 4))
    premium_price: Mapped[Decimal] = mapped_column(Money)
    premium_commission: Mapped[Decimal] = mapped_column(Money)


class WalletLog(Timestamps, Base):
    """Ledger of credits to an organizer: commissions, bonuses, withdrawals (negative)."""
    __tablename__ = "wallet_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    amount: Mapped[Decimal] = mapped_column(Money)
    note: Mapped[str | None] = mapped_column(Text)
    resource_type: Mapped[str | None] = mapped_column(String(40))
    resource_id: Mapped[int | None] = mapped_column(Integer)


class Bonus(Timestamps, Base):
    __tablename__ = "bonuses"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    amount: Mapped[Decimal] = mapped_column(Money)
    notes: Mapped[str | None] = mapped_column(Text)
    # Set = sponsorship money for that pageant (added in the Account tab's % popup); empty = a plain bonus.
    pageant_id: Mapped[int | None] = mapped_column(ForeignKey("pageants.id"), index=True)
    pageant: Mapped[Pageant | None] = relationship()


class Withdrawal(Timestamps, Base):
    __tablename__ = "withdrawals"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    amount: Mapped[Decimal] = mapped_column(Money)
    status: Mapped[WithdrawalStatus] = mapped_column(_enum(WithdrawalStatus), default=WithdrawalStatus.pending)
    txn_id: Mapped[str | None] = mapped_column(String(120))
    notes: Mapped[str | None] = mapped_column(Text)
    user: Mapped[User] = relationship()


# ---------------------------------------------------------------- audit, notes

class Activity(Base):
    __tablename__ = "activities"
    __table_args__ = (Index("ix_activities_resource", "resource_type", "resource_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    resource_type: Mapped[str] = mapped_column(String(40))
    resource_id: Mapped[int] = mapped_column(Integer)
    action: Mapped[str | None] = mapped_column(String(40))
    old_val: Mapped[dict | None] = mapped_column(JSON)
    new_val: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    user: Mapped[User | None] = relationship()


class Note(Timestamps, Base):
    """Admin notes on a pageant, contestant or user."""
    __tablename__ = "notes"
    __table_args__ = (Index("ix_notes_resource", "resource_type", "resource_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    resource_type: Mapped[str] = mapped_column(String(40))
    resource_id: Mapped[int] = mapped_column(Integer)
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    title: Mapped[str | None] = mapped_column(String(200))
    content: Mapped[str | None] = mapped_column(Text)
    author: Mapped[User | None] = relationship()


# ---------------------------------------------------------------- site content & settings

class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[str | None] = mapped_column(Text)


class Content(Timestamps, Base):
    __tablename__ = "contents"
    id: Mapped[int] = mapped_column(primary_key=True)
    area: Mapped[str] = mapped_column(String(80), unique=True)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    script: Mapped[str | None] = mapped_column(Text)  # HTML body
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    image: Mapped[str | None] = mapped_column(String(200))


class HomeCarouselItem(Timestamps, Base):
    __tablename__ = "home_carousel_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str | None] = mapped_column(String(200))
    image: Mapped[str] = mapped_column(String(200))
    position: Mapped[int] = mapped_column(Integer, default=0)
    published: Mapped[bool] = mapped_column(Boolean, default=False)


class HomeCard(Timestamps, Base):
    __tablename__ = "home_cards"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str | None] = mapped_column(String(200))
    link_url: Mapped[str | None] = mapped_column(Text)
    image: Mapped[str] = mapped_column(String(200))
    position: Mapped[int] = mapped_column(Integer, default=0)
    published: Mapped[bool] = mapped_column(Boolean, default=False)


class BlockList(Timestamps, Base):
    """block_user_requests: an uploaded CSV of people to block (fb uid, name, email)."""
    __tablename__ = "block_lists"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    filename: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), default="processed")
    entries: Mapped[list[BlockedEntry]] = relationship(back_populates="block_list")
    user: Mapped[User | None] = relationship()


class BlockedEntry(Timestamps, Base):
    __tablename__ = "blocked_entries"
    id: Mapped[int] = mapped_column(primary_key=True)
    block_list_id: Mapped[int | None] = mapped_column(ForeignKey("block_lists.id"), index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    fb_uid: Mapped[str | None] = mapped_column(String(120), index=True)
    name: Mapped[str | None] = mapped_column(String(200))
    email: Mapped[str | None] = mapped_column(String(254), index=True)
    block_list: Mapped[BlockList | None] = relationship(back_populates="entries")
