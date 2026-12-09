"""Organizer commission rate card (commissions.pageantvote.com).

Read straight from the live tables, so it always matches what the wallet credits:
  free vote        VotingCurrencyCommission.free_vote_commission, per vote   (wallet.summary)
  premium upgrade  VotingCurrencyCommission.premium_commission, per paid member (payments.fulfil)
  boost            BOOST_COMMISSION (70%) of each PV-<CUR>-<N> pack's price   (payments.fulfil)
Staff change the first two under Manage > Settings > Pricing.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..constants import BOOST_CODE, BOOST_COMMISSION, CURRENCY_SYMBOLS
from ..models import Package, VotingCurrencyCommission
from .payments import money

DEFAULT_CURRENCY = "USD"
SELLABLE_BOOST = re.compile(rf"{BOOST_CODE}[A-Z]{{3}}-\d+")

# Names as on the rate sheet (Commissions.png).
CURRENCY_NAMES = {
    "USD": "US Dollar", "AUD": "Australian Dollar", "CAD": "Canadian Dollar", "EUR": "European Euro",
    "GBP": "Great Britain Pound", "SGD": "Singapore Dollar", "PHP": "Philippine Peso", "ZAR": "South African Rand",
    "KES": "Kenyan Shilling", "UGX": "Ugandan Shilling", "TZS": "Tanzanian Shilling", "BRL": "Brazilian Real",
    "MYR": "Malaysian Ringgit", "THB": "Thai Baht", "VND": "Vietnamese Dong", "IDR": "Indonesian Rupiah",
    "BWP": "Botswana Pula", "NAD": "Namibian Dollar", "ZIG": "Zimbabwe Gold", "ZMW": "Zambian Kwacha",
}

@dataclass
class BoostRate:
    votes: int
    price: Decimal
    commission: Decimal


@dataclass
class CurrencyRates:
    currency: str
    free_vote: Decimal | None = None
    premium_price: Decimal | None = None
    premium_commission: Decimal | None = None
    boosts: list[BoostRate] = field(default_factory=list)

    @property
    def name(self) -> str:
        return CURRENCY_NAMES.get(self.currency, self.currency)

    @property
    def symbol(self) -> str:
        return CURRENCY_SYMBOLS.get(self.currency, self.currency)


def rate_card(db: Session) -> dict[str, CurrencyRates]:
    """Every voting currency that has a commission rate or boost packs, in rate-sheet order (the order the
    rates were added: USD first). Currencies with boost packs but no rate come last."""
    out: dict[str, CurrencyRates] = {}
    for c in db.scalars(select(VotingCurrencyCommission).order_by(VotingCurrencyCommission.id)).all():
        out[c.currency_code] = CurrencyRates(c.currency_code, c.free_vote_commission, c.premium_price,
                                             c.premium_commission)
    for pkg in db.scalars(select(Package).where(Package.code.like(f"{BOOST_CODE}%"))).all():
        # only packs a pageant can sell (PV-<CUR>-<N>, see pageants.boost_packages); skips the legacy PV-BOOST100 etc.
        if not pkg.is_boost or not SELLABLE_BOOST.fullmatch(pkg.code):
            continue
        cur = pkg.currency
        r = out.setdefault(cur, CurrencyRates(cur))
        r.boosts.append(BoostRate(pkg.validity, pkg.price, money(pkg.price * BOOST_COMMISSION, cur)))
    for r in out.values():
        r.boosts.sort(key=lambda b: b.votes)
    return out


def boost_share_percent() -> int:
    return int(BOOST_COMMISSION * 100)


def fmt_amount(v: Decimal | None) -> str:
    """Money as on the rate sheet: 11,672.41."""
    return "—" if v is None else f"{Decimal(v):,.2f}"


def fmt_rate(v: Decimal | None) -> str:
    """Per-vote rates as on the rate sheet: 0.0008, 0.001, 0.1, 3.12, 20.75 (no trailing zeros)."""
    if v is None:
        return "—"
    return f"{Decimal(v).normalize():,f}"


def with_symbol(formatted: str, symbol: str) -> str:
    """Prefix a formatted amount with its currency symbol; leaves the "—" placeholder alone."""
    if formatted == "—":
        return formatted
    return f"{symbol} {formatted}" if symbol[-1:].isalpha() else f"{symbol}{formatted}"
