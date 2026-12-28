"""Boost-vote and premium purchases.

Card/e-wallet payments go through the shared gateway (pay.pageantvote.com, see its README).
The gateway confirms each payment with the provider and tells us via a signed callback; this
module only prices the order, starts the checkout, and fulfils it exactly once.
With GATEWAY_URL blank (local dev) a built-in simulator stands in for the gateway.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal

import httpx
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..config import settings
from ..constants import (GROSS_UP_FEES, PAYMONGO_CONVERSION, PAYMENT_METHODS, PAYPAL_FIXED_FEE,
                         PROCESSING_FEE)
from ..models import (Contestant, Package, Pageant, Transaction, TxKind, TxStatus, User, UserPremium)
from . import pageants as pg
from . import errorlog, fx, store, voting, wallet

ZERO_DECIMAL = {"UGX", "VND", "KRW", "JPY", "CLP", "XAF", "XOF", "RWF", "PYG"}

# Currencies PayPal can charge in when a voter picks one in the Boost window (vantle.com does the
# same). Left out: BRL, MYR and CNY (PayPal takes them only from in-country accounts) and HUF and
# TWD (PayPal rejects decimals there, while the gateway sends ISO 4217 two-decimal amounts).
PAYPAL_LOCAL = {"AUD", "CAD", "CHF", "CZK", "DKK", "EUR", "GBP", "HKD", "ILS", "JPY", "MXN", "NOK", "NZD",
                "PHP", "PLN", "SEK", "SGD", "THB", "USD"}
# Tazapay (through the gateway) charges in the picked currency too, for the same list vantle.com
# allows (PayPal's full list; the PayPal-only limits above don't apply to Tazapay).
TAZAPAY_LOCAL = PAYPAL_LOCAL | {"BRL", "CNY", "HUF", "MYR", "TWD"}
LOCAL_CURRENCIES = {"paypal": PAYPAL_LOCAL, "tazapay": TAZAPAY_LOCAL}

# Stripe only ever charges in HK$ (user's rule, 2026-12-02): the package price is converted at the
# highest rate of the snapshot (app/services/fx.py), rounded up, and the gateway passes HKD straight on.
STRIPE_CURRENCY = "HKD"
# PageantVote PH: only PayPal needs a package worth at least US$2 (package price before fees, at the
# snapshot rate); below that it's greyed out (user's rule, 2026-12-04). ₱100 packs still sell through PayMongo.
MIN_USD = Decimal("2")
MIN_USD_METHODS: tuple[str, ...] = ("paypal",)
# Pageants in these currencies are charged only in US$ (user's rule, 2026-12-02, Zimbabwe): every gateway
# method uses the same-size US$ package (PV-ZIG-10 -> PV-USD-10), and Stripe converts that to HK$.
USD_ONLY = {"ZIG"}


def usd_package(db: Session, pkg: Package) -> Package | None:
    parts = pkg.code.split("-")
    parts[1] = "USD"
    return db.scalar(select(Package).where(Package.code == "-".join(parts)))


def priced_package(db: Session, pkg: Package, method: str) -> Package | None:
    """The package whose price a gateway method charges: the US$ one for USD_ONLY pageants."""
    if pkg.currency in USD_ONLY and method != "deposit":
        return usd_package(db, pkg)
    return pkg


def money(amount: Decimal, currency: str) -> Decimal:
    q = Decimal("1") if currency in ZERO_DECIMAL else Decimal("0.01")
    return Decimal(amount).quantize(q, rounding=ROUND_HALF_UP)


# ------------------------------------------------------------------ pricing

def charge_as(db: Session, pkg: Package, method: str) -> Package:
    """Some currencies are charged in USD by PayPal/Stripe: use the same-size USD package."""
    target = getattr(pkg, f"{method}_charge_as", None) if method in ("paypal", "stripe", "tazapay", "paymongo") else None
    if not target or target == pkg.currency:
        return pkg
    parts = pkg.code.split("-")
    parts[1] = target
    return db.scalar(select(Package).where(Package.code == "-".join(parts))) or pkg


@dataclass
class Quote:
    method: str
    amount: Decimal          # total charged
    currency: str
    base: Decimal            # package price in the charged currency
    processing_fee: Decimal
    note: str = ""


def below_minimum(db: Session, pkg: Package, method: str) -> bool:
    """True when this method needs at least US$2 and the package (price before fees) is worth less, at
    the snapshot rate. A currency with no rate is let through."""
    if method not in MIN_USD_METHODS:
        return False
    pkg = priced_package(db, pkg, method)
    if pkg is None:
        return False
    usd = fx.convert(pkg.price, pkg.currency, "USD")
    return usd is not None and usd < MIN_USD


def gross_up(base: Decimal, method: str, cur: str) -> tuple[Decimal, Decimal] | None:
    """(total, fee) so that `base` is left after the provider takes its fee (GROSS_UP_FEES). None = no rate
    to convert the fixed fee."""
    pct, fixed, fixed_cur = GROSS_UP_FEES[method]
    if method == "paypal" and cur in PAYPAL_FIXED_FEE:
        fixed = PAYPAL_FIXED_FEE[cur]
    elif fixed and fixed_cur != cur:
        fixed = fx.convert(fixed, fixed_cur, cur)
        if fixed is None:
            return None
    total = ((Decimal(base) + fixed) / (1 - pct)).quantize(fx.quantum(cur), rounding=ROUND_CEILING)
    return total, total - Decimal(base)


def _priced(method: str, base: Decimal, cur: str, note: str = "") -> Quote | None:
    if method in GROSS_UP_FEES:
        g = gross_up(base, method, cur)
        return Quote(method, g[0], cur, base, g[1], note) if g else None
    fee = money(base * PROCESSING_FEE[method], cur)
    return Quote(method, money(base + fee, cur), cur, base, fee, note)


def quote(db: Session, pkg: Package, method: str, want: str | None = None) -> Quote | None:
    """Price of a package for a payment method. `want` is the currency the voter picked in the
    Boost window: PayPal and Tazapay charge in it when they can; Stripe is always HK$, PayMongo PHP
    and direct deposit the pageant's currency. None = the method can't take this package.
    PayMongo, PayPal and Stripe add their provider's fee on top (GROSS_UP_FEES)."""
    if below_minimum(db, pkg, method):
        return None
    fixed = pkg.method_price(method) if method not in GROSS_UP_FEES else None
    if fixed is not None and (not want or want == pkg.currency):
        # PH legacy pricing (Tazapay): a stored total in the package's currency.
        return Quote(method, money(fixed, pkg.currency), pkg.currency, pkg.price, money(fixed - pkg.price, pkg.currency))
    if pkg.currency in USD_ONLY and method != "deposit":
        pkg, want = priced_package(db, pkg, method), None
        if pkg is None:
            return None
    if method == "stripe":
        # Converted to HK$ first (highest rate, rounded up), then the HK$ fee is added.
        base = fx.convert(pkg.price, pkg.currency, STRIPE_CURRENCY)
        return _priced(method, base, STRIPE_CURRENCY) if base is not None else None
    if want and want in LOCAL_CURRENCIES.get(method, ()) and want != charge_as(db, pkg, method).currency:
        price = fx.convert(pkg.price, pkg.currency, want)
        if price is not None:
            return _priced(method, price, want)
    if method == "paymongo":
        if pkg.currency == "PHP":
            return _priced(method, pkg.price, "PHP")
        rate = PAYMONGO_CONVERSION.get(pkg.currency)
        if rate is None:
            return None
        return _priced(method, money(pkg.price * rate, "PHP"), "PHP", f"Converted at ₱{rate} per {pkg.currency}")
    cp = charge_as(db, pkg, method)
    if method == "paypal":
        return _priced(method, cp.price, cp.currency)
    return Quote(method, money(cp.price, cp.currency), cp.currency, cp.price, Decimal("0"))


def available_methods(db: Session, p: Pageant, pkg: Package | None, want: str | None = None) -> list[dict]:
    """`approx` is the method's total in the voter's picked currency when it charges in another one."""
    out = []
    for key in store.ordered_methods(db):
        meta = PAYMENT_METHODS[key]
        q = quote(db, pkg, key, want) if pkg else None
        enabled = store.pageant_method_enabled(db, p, key) and (pkg is None or q is not None)
        q = q if enabled else None
        approx = fx.convert(q.amount, q.currency, want) if (q and want and q.currency != want) else None
        reason = (f"Minimum US${MIN_USD:,.0f}" if pkg is not None and store.pageant_method_enabled(db, p, key)
                  and below_minimum(db, pkg, key) else None)
        out.append({"key": key, "name": meta["name"], "suffix": "(HK$)" if key == "stripe" else "",
                    "info": meta["info"], "enabled": enabled, "quote": q, "reason": reason,
                    "usd": bool(q and q.currency != pkg.currency), "approx": (want, approx) if approx is not None else None})
    return out


# ------------------------------------------------------------------ orders

def new_reference() -> str:
    return "PVPH-" + secrets.token_hex(6).upper()


class CheckoutError(Exception):
    pass


def create_transaction(db: Session, *, user: User | None, email: str | None, pageant: Pageant,
                       contestant: Contestant | None, pkg: Package, method: str, want: str | None = None,
                       payer_name: str | None = None) -> Transaction:
    if method not in PAYMENT_METHODS or not store.pageant_method_enabled(db, pageant, method):
        raise CheckoutError("That payment method isn't available for this pageant.")
    if pg.phase(pageant) != "ongoing":
        raise CheckoutError("Voting is not open for this pageant.")
    if pkg.is_boost:
        if not pageant.boost_votes or contestant is None:
            raise CheckoutError("Boost votes are not available for this pageant.")
        if pg.boost_cutoff_reached(pageant):
            raise CheckoutError("Boost voting has closed for this pageant.")
        kind, promo = TxKind.boost, pg.active_promo(pageant)
        quantity = pkg.validity * (promo.multiplier_value if promo else 1)
    elif pkg.is_premium:
        if not pageant.allow_premium or user is None:
            raise CheckoutError("Premium membership is not available.")
        kind, promo, quantity = TxKind.premium, None, 1
    else:
        raise CheckoutError("Unknown package.")
    if pkg.currency != pageant.voting_currency:
        raise CheckoutError("That package doesn't match this pageant's currency.")
    if below_minimum(db, pkg, method):
        raise CheckoutError(f"{PAYMENT_METHODS[method]['name']} needs a package of at least US${MIN_USD:,.0f}. "
                            "Please choose a bigger package or another payment method.")
    q = quote(db, pkg, method, want)
    if q is None:
        raise CheckoutError("That payment method can't take this currency.")
    tx = Transaction(reference=new_reference(), kind=kind, status=TxStatus.pending,
                     user_id=user.id if user else None, email=email or (user.email if user else None),
                     package_id=pkg.id, pageant_id=pageant.id, contestant_id=contestant.id if contestant else None,
                     price=pkg.price, currency=pkg.currency, quantity=quantity,
                     promo_multiplier=promo.multiplier if promo else None, payment_method=method,
                     charge_amount=q.amount, charge_currency=q.currency, processing_fee=q.processing_fee,
                     info={"payer_name": payer_name} if payer_name else None)
    db.add(tx)
    db.flush()
    store.log(db, tx.user_id, tx)
    return tx


def description(tx: Transaction) -> str:
    if tx.kind == TxKind.premium:
        return f"Premium membership ({tx.package.validity} days) - {tx.pageant.name}"
    return f"{tx.quantity} votes for {tx.contestant.name} in {tx.pageant.name}"


def org_pct(tx: Transaction) -> Decimal:
    """The organizer's % of the price before fees, sent to the gateway for its ledger's Org % column.
    Boost: the pageant's share (set by an admin). Premium: the fixed commission as a % of the package price."""
    if tx.kind == TxKind.boost:
        return wallet.boost_share(tx.pageant) * 100
    db = Session.object_session(tx)
    c = wallet.commission_for(db, tx.pageant.voting_currency) if db else None
    if not c or not tx.price:
        return Decimal(0)
    return (Decimal(c.premium_commission) / Decimal(tx.price) * 100).quantize(Decimal("0.0001"))


def _gateway_body(tx: Transaction) -> dict:
    return {
        "reference": tx.reference,
        "amount": str(tx.charge_amount),
        "currency": tx.charge_currency,
        "description": description(tx)[:255],
        "provider": tx.payment_method,
        "return_url": f"{settings.base_url}/payment/return/{tx.reference}",
        "cancel_url": f"{settings.base_url}/payment/cancel/{tx.reference}",
        "customer": {k: v for k, v in {"name": (tx.info or {}).get("payer_name") or (tx.user.name if tx.user else None),
                                       "email": tx.email}.items() if v},
        "metadata": {"kind": tx.kind.value, "pageant_id": tx.pageant_id, "contestant_id": tx.contestant_id,
                     "quantity": tx.quantity, "package": tx.package.code,
                     # price before fees, in the charged currency, and the organizer's % of it
                     "list_price": str(tx.charge_amount - (tx.processing_fee or 0)),
                     "org_pct": wallet.pct_str(org_pct(tx))},
    }


def _label(tx: Transaction) -> str:
    return f"{tx.reference} ({tx.payment_method}, {tx.charge_currency} {tx.charge_amount}, pageant #{tx.pageant_id})"


def _gateway_failed(db: Session, tx: Transaction, e: Exception) -> CheckoutError:
    answer = getattr(getattr(e, "response", None), "text", "")[:500]
    errorlog.note(f"{_label(tx)}: couldn't start the payment. {type(e).__name__}: {e} {answer}", "payment", email=tx.email)
    tx.status = TxStatus.failed
    tx.info = {**(tx.info or {}), "error": str(e)[:500]}
    db.commit()
    return CheckoutError("We couldn't start the payment. Please try again later.")


def start_checkout(db: Session, tx: Transaction) -> str:
    """Returns the URL to send the payer to."""
    if settings.payments_simulated:
        if settings.is_production:
            raise CheckoutError("Payments are not configured.")
        tx.checkout_url = f"/payment/simulate/{tx.reference}"
        db.commit()
        return tx.checkout_url
    try:
        r = _client().post("/v1/payments", json=_gateway_body(tx))
        r.raise_for_status()
        data = r.json()
    except (httpx.HTTPError, ValueError) as e:
        raise _gateway_failed(db, tx, e) from e
    tx.gateway_payment_id = data.get("id")
    tx.checkout_url = data.get("checkout_url")
    db.commit()
    return tx.checkout_url


# PayPal Smart Buttons (the yellow PayPal and black Debit or Credit Card buttons) in the Boost window.
# The gateway hands out PayPal's public client id and makes the orders; after the payer approves one in
# the PayPal pop-up, the browser comes to /payment/return/<ref>, whose sync makes the gateway confirm
# and capture it with PayPal. Without a client id (simulator, gateway down) the window falls back to
# "Continue to payment", which redirects to PayPal's own page.
_paypal_sdk: dict = {"at": -1e9, "client_id": None}


def paypal_client_id() -> str | None:
    if settings.payments_simulated:
        return None
    now = time.monotonic()
    if now - _paypal_sdk["at"] < (600 if _paypal_sdk["client_id"] else 60):
        return _paypal_sdk["client_id"]
    try:
        r = _client().get("/v1/providers/paypal/sdk", timeout=5)
        cid = r.json().get("client_id") if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError, AttributeError):
        cid = None
    _paypal_sdk.update(at=now, client_id=cid)
    return cid


def start_paypal_order(db: Session, tx: Transaction) -> str:
    """Creates the gateway payment and a PayPal order for the Smart Buttons; returns the PayPal order id."""
    if settings.payments_simulated:
        raise CheckoutError("PayPal buttons are not available. Please use Continue to payment.")
    body = {**_gateway_body(tx), "provider": None}
    try:
        r = _client().post("/v1/payments", json=body)
        r.raise_for_status()
        tx.gateway_payment_id = r.json()["id"]
        r = _client().post(f"/v1/payments/{tx.gateway_payment_id}/sdk-order", json={"provider": "paypal"})
        r.raise_for_status()
        data = r.json()
        order_id = data["order_id"]
    except (httpx.HTTPError, ValueError, KeyError) as e:
        raise _gateway_failed(db, tx, e) from e
    tx.checkout_url = data.get("checkout_url")
    db.commit()
    return order_id


def _client() -> httpx.Client:
    return httpx.Client(base_url=settings.gateway_url.rstrip("/"), timeout=20,
                        headers={"Authorization": f"Bearer {settings.gateway_secret}"})


# ------------------------------------------------------------------ results

def fulfil(db: Session, tx: Transaction, txn_id: str | None, info: dict | None = None) -> bool:
    """Mark paid and deliver votes/premium. Safe to call many times; only the first one acts.
    Late payments count too, so a failed/expired order can still become completed."""
    res = db.execute(update(Transaction).where(Transaction.id == tx.id,
                                               Transaction.status.in_([TxStatus.pending, TxStatus.processing, TxStatus.failed]))
                     .values(status=TxStatus.completed, completed_at=pg.now_utc(), txn_id=txn_id or tx.txn_id,
                             info={**(tx.info or {}), **info} if info else tx.info))
    if res.rowcount != 1:
        db.rollback()
        return False
    db.refresh(tx)
    owner_id = tx.pageant.user_id
    if tx.kind == TxKind.boost:
        voting.add_bought_votes(db, tx.contestant, tx.user_id, tx.quantity, tx.id)
        wallet.ledger_add(db, owner_id, money(tx.price * wallet.boost_share(tx.pageant), tx.currency), "Boost vote share", tx)
    else:
        grant_premium(db, tx.user_id, tx.pageant, tx.package.validity, transaction=tx, txn_id=tx.txn_id, commission=True)
    store.log(db, tx.user_id, tx, "completed")
    db.commit()
    return True


def grant_premium(db: Session, user_id: int, pageant: Pageant, days: int, *, transaction: Transaction | None = None,
                  txn_id: str | None = None, commission: bool, assigned_by: User | None = None) -> UserPremium:
    """Renewals stack: new days start when the current premium ends."""
    row = db.scalar(select(UserPremium).where(UserPremium.user_id == user_id, UserPremium.pageant_id == pageant.id))
    today = date.today()
    if row:
        row.valid_until = max(row.valid_until, today) + timedelta(days=days)
        row.txn_ids = [*(row.txn_ids or []), *([txn_id] if txn_id else [])]
        if transaction:
            row.transaction_id = transaction.id
            row.commission = True
    else:
        row = UserPremium(user_id=user_id, pageant_id=pageant.id, valid_until=today + timedelta(days=days),
                          transaction_id=transaction.id if transaction else None,
                          assigned_by_id=assigned_by.id if assigned_by else None,
                          txn_ids=[txn_id] if txn_id else [], commission=commission)
        db.add(row)
    db.flush()
    if commission:
        c = wallet.commission_for(db, pageant.voting_currency)
        if c:
            wallet.ledger_add(db, pageant.user_id, c.premium_commission, f"Premium for {pageant.name} pageant.", row)
    return row


def mark_failed(db: Session, tx: Transaction, canceled: bool = False) -> None:
    db.execute(update(Transaction).where(Transaction.id == tx.id,
                                         Transaction.status.in_([TxStatus.pending, TxStatus.processing]))
               .values(status=TxStatus.failed, canceled_at=pg.now_utc() if canceled else None))
    db.commit()
    db.refresh(tx)


def apply_gateway_status(db: Session, tx: Transaction, status: str, data: dict) -> None:
    if status == "succeeded":
        if _matches(tx, data):
            fulfil(db, tx, data.get("provider_payment_id") or data.get("provider_reference") or data.get("id"), {"gateway": _trim(data)})
        else:
            errorlog.note(f"{_label(tx)}: paid, but the amount doesn't match the order, so nothing was delivered. "
                          f"Received {data.get('currency')} {data.get('amount')}.", "payment", email=tx.email)
            tx.info = {"amount_mismatch": _trim(data)}
            db.commit()
    elif status in ("failed", "expired", "canceled"):
        if status == "failed" and tx.status in (TxStatus.pending, TxStatus.processing):
            errorlog.note(f"{_label(tx)}: the payment failed at the provider.", "payment", email=tx.email)
        mark_failed(db, tx, canceled=status == "canceled")
    elif tx.status == TxStatus.pending:
        tx.status = TxStatus.processing
        db.commit()


def _matches(tx: Transaction, data: dict) -> bool:
    try:
        return (Decimal(str(data.get("amount"))) == Decimal(tx.charge_amount)
                and str(data.get("currency", "")).upper() == tx.charge_currency)
    except Exception:
        return False


def _trim(data: dict) -> dict:
    return {k: data.get(k) for k in ("id", "status", "amount", "currency", "provider", "provider_reference", "provider_payment_id") if k in data}


def sync(db: Session, tx: Transaction) -> None:
    """Ask the gateway (which asks the provider) for the current status."""
    if settings.payments_simulated or not tx.gateway_payment_id or tx.status == TxStatus.completed:
        return
    try:
        r = _client().get(f"/v1/payments/{tx.gateway_payment_id}", params={"refresh": "true"})
        r.raise_for_status()
        data = r.json()
    except (httpx.HTTPError, ValueError) as e:
        errorlog.note(f"{_label(tx)}: couldn't check the payment. {type(e).__name__}: {e}", "payment", email=tx.email)
        return
    apply_gateway_status(db, tx, data.get("status", ""), data)


# ------------------------------------------------------------------ signatures (gateway README §2, §3)

def _hmac(msg: str) -> str:
    return hmac.new(settings.gateway_secret.encode(), msg.encode(), hashlib.sha256).hexdigest()


def verify_return(payment_id: str, reference: str, status: str, t: str, sig: str) -> bool:
    if not settings.gateway_secret or not sig:
        return False
    return hmac.compare_digest(_hmac(f"{payment_id}.{reference}.{status}.{t}"), sig)


def verify_callback(raw: bytes, header: str, tolerance: int = 300) -> dict | None:
    if not settings.gateway_secret:
        return None
    parts = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
    t, v1 = parts.get("t", ""), parts.get("v1", "")
    if not t.isdigit() or abs(time.time() - int(t)) > tolerance:
        return None
    expected = hmac.new(settings.gateway_secret.encode(), f"{t}.".encode() + raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, v1):
        return None
    return json.loads(raw)
