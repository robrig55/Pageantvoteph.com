"""Exchange rates for the Boost window's currency picker (same data and rule as vantle.com).

Rates are a dated snapshot in app/static/js/currency-data.js (units per 1 USD, highest and
lowest across three sources), copied from Vantle by tools/sync_currency_data.py. The browser
uses the same file to re-price the packages; the server repeats the sum and never trusts it.

Rule: price x (highest rate of the target / lowest rate of the base), rounded UP to the
target currency's smallest unit, so a voter is never under-charged by the conversion.
"""
from __future__ import annotations

import json
from decimal import ROUND_CEILING, Decimal
from functools import lru_cache
from pathlib import Path

DATA_FILE = Path(__file__).resolve().parent.parent / "static" / "js" / "currency-data.js"

# ISO 4217 currencies without minor units (the browser gets the same answer from Intl.NumberFormat).
NO_DECIMALS = {"BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF", "KRW", "PYG", "RWF", "UGX", "VND", "VUV",
               "XAF", "XOF", "XPF"}


@lru_cache(maxsize=1)
def data() -> dict:
    try:
        s = DATA_FILE.read_text(encoding="utf-8")
        return json.loads(s[s.index("{"):s.rindex("}") + 1])
    except (OSError, ValueError):
        return {"rates": {}, "countries": [], "defaults": {}}


def known(cur: str | None) -> bool:
    return bool(cur) and cur in data()["rates"]


def normalize(cur: str | None) -> str | None:
    """A currency code from the browser, or None if we have no rate for it."""
    cur = (cur or "").strip().upper()[:3]
    return cur if known(cur) else None


def quantum(cur: str) -> Decimal:
    return Decimal("1") if cur in NO_DECIMALS else Decimal("0.01")


def convert(amount: Decimal, base: str, cur: str) -> Decimal | None:
    if base == cur:
        return Decimal(amount)
    to, frm = data()["rates"].get(cur), data()["rates"].get(base)
    if not to or not frm:
        return None
    v = Decimal(amount) * Decimal(str(to["max"])) / Decimal(str(frm["min"]))
    return v.quantize(quantum(cur), rounding=ROUND_CEILING)


def as_of() -> str:
    return data().get("asOfLabel", "")
