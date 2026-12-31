import pytest
import hashlib
import hmac
import json
import time
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select

from app.config import settings
from app.db import utcnow
from app.models import (OAuthAccount, Contestant, DepositRequest, Package, Pageant, PageantStatus, PromoVoting, Role, Transaction,
                        TxStatus, User, UserPremium, Vote, WalletLog, Withdrawal, WithdrawalStatus, Category, Gender)
from app.security import hash_password
from app.services import fx, payments, wallet
from conftest import SENT, last_code


def make_user(db, email, role=Role.user, verified=True, **kw):
    u = User(email=email, first_name="Test", last_name=email.split("@")[0].title(), email_verified=verified,
             password_hash=hash_password("password123"), role=role, **kw)
    db.add(u)
    db.commit()
    return u


def make_pageant(db, owner, currency="USD", category=Category.male_and_female, started=True, **kw):
    now = utcnow()
    p = Pageant(user_id=owner.id, name="Test Pageant", voting_currency=currency, timezone="tanzania_gmt_plus_8",
                category=category, voting_start=now - timedelta(days=1) if started else now + timedelta(days=1),
                voting_end=now + timedelta(days=5), status=PageantStatus.published, payment_methods={}, **kw)
    db.add(p)
    db.flush()
    cs = [Contestant(pageant_id=p.id, number=1, name="Ana", gender=Gender.female),
          Contestant(pageant_id=p.id, number=2, name="Bea", gender=Gender.female),
          Contestant(pageant_id=p.id, number=1, name="Carl", gender=Gender.male)]
    db.add_all(cs)
    db.commit()
    return p, cs


# ------------------------------------------------------------------ accounts

def test_register_verify_and_login(browser):
    r = browser.post("/register", {"first_name": "Ana", "last_name": "Cruz", "email": "Ana@Example.com",
                                   "password": "password123", "password_confirmation": "password123"})
    assert r.status_code == 303
    assert "verification code" in SENT[-1][1]
    r = browser.post("/verify-email", {"code": "000000"})
    assert r.status_code == 400
    r = browser.post("/verify-email", {"code": last_code()})
    assert r.status_code == 303
    browser.post("/logout")
    browser.login("ana@example.com", "password123")
    assert browser.get("/users/me").status_code == 200


def test_continue_with_email_creates_then_signs_in(browser):
    """vantle.com-style login window: one email + password form that creates or signs in."""
    js = {"Accept": "application/json"}
    r = browser.post("/auth/email", {"email": "Neo@Example.com", "password": "short", "next": "/current"}, headers=js)
    assert r.status_code == 400 and "at least 8" in r.json()["error"]
    r = browser.post("/auth/email", {"email": "Neo@Example.com", "password": "password123", "next": "/current"}, headers=js)
    assert r.status_code == 200 and r.json() == {"ok": True, "next": "/verify-email?e=neo@example.com"}
    assert "verification code" in SENT[-1][1]
    assert browser.get("/users/me").status_code == 200
    browser.post("/logout")
    r = browser.post("/auth/email", {"email": "neo@example.com", "password": "wrongpass1"}, headers=js)
    assert r.status_code == 400 and "Incorrect password" in r.json()["error"]
    r = browser.post("/auth/email", {"email": "neo@example.com", "password": "password123", "next": "/current"}, headers=js)
    assert r.json() == {"ok": True, "next": "/current"}
    # no JS: plain form post redirects; bad input re-renders the login page
    browser.post("/logout")
    r = browser.post("/auth/email", {"email": "neo@example.com", "password": "password123", "next": "//evil.com"})
    assert r.status_code == 303 and r.headers["location"] == "/"
    browser.post("/logout")
    r = browser.post("/auth/email", {"email": "not-an-email", "password": "x"})
    assert r.status_code == 400 and "valid email" in r.text


def test_login_window_on_pages_and_login_page(browser):
    html = browser.get("/").text
    assert 'id="login-modal"' in html and "Continue with Gmail" in html and "Continue with X" in html
    assert "Continue with email" in browser.get("/login?next=/current").text


def test_duplicate_email_and_short_password_rejected(browser, db):
    make_user(db, "taken@example.com")
    r = browser.post("/register", {"first_name": "Ana", "last_name": "Cruz", "email": "taken@example.com",
                                   "password": "password123", "password_confirmation": "password123"})
    assert r.status_code == 400 and "already registered" in r.text
    r = browser.post("/register", {"first_name": "Ana", "last_name": "Cruz", "email": "new@example.com",
                                   "password": "short", "password_confirmation": "short"})
    assert r.status_code == 400


def test_password_reset(browser, db):
    make_user(db, "r@example.com")
    browser.post("/forgot", {"email": "r@example.com"})
    r = browser.post("/reset", {"email": "r@example.com", "code": last_code(), "password": "newpassword1",
                                "password_confirmation": "newpassword1"})
    assert r.status_code == 303
    browser.login("r@example.com", "newpassword1")


def test_csrf_required(browser, db):
    make_user(db, "x@example.com")
    r = browser.c.post("/login", data={"email": "x@example.com", "password": "password123"})
    assert r.status_code == 400


def test_login_required_redirects(browser):
    r = browser.get("/pageants/new")
    assert r.status_code == 303 and r.headers["location"].startswith("/login?next=/pageants/new")


# ------------------------------------------------------------------ free votes

def test_htmx_vote_answers_with_the_page_not_a_redirect(browser, db):
    # The Vote button (htmx) gets the updated page straight away: one request instead of two (2026-12-12).
    org = make_user(db, "hxorg@example.com")
    make_user(db, "hx@example.com")
    p, (ana, bea, _) = make_pageant(db, org)
    browser.login("hx@example.com", "password123")
    hx = {"HX-Request": "true"}
    r = browser.post(f"/pageants/{p.id}/contestants/{ana.id}/vote", headers=hx)
    assert r.status_code == 200 and 'id="vote-panel"' in r.text
    assert "Thank you for casting your vote" in r.text            # the flash comes in the same response
    assert "cast today&#39;s free vote" in r.text or "cast today's free vote" in r.text
    r = browser.post(f"/pageants/{p.id}/contestants/{bea.id}/vote", headers=hx)   # same group, already used
    assert r.status_code == 200 and "Thank you for casting" not in r.text
    db.expire_all()
    assert db.get(Contestant, ana.id).votes_count == 1 and db.get(Contestant, bea.id).votes_count == 0


def test_free_vote_daily_limit_and_gender_groups(browser, db):
    org = make_user(db, "org@example.com")
    voter = make_user(db, "v@example.com")
    p, (ana, bea, carl) = make_pageant(db, org)
    browser.login("v@example.com", "password123")
    r = browser.post(f"/pageants/{p.id}/contestants/{ana.id}/vote")
    assert r.status_code == 303 and "voted=true" in r.headers["location"]
    # women's allowance is spent; Bea (same group) is refused, Carl (other group) is fine
    browser.post(f"/pageants/{p.id}/contestants/{bea.id}/vote")
    browser.post(f"/pageants/{p.id}/contestants/{carl.id}/vote")
    db.expire_all()
    votes = db.scalars(select(Vote).where(Vote.user_id == voter.id)).all()
    assert sorted(v.contestant_id for v in votes) == sorted([ana.id, carl.id])
    assert db.get(Contestant, ana.id).votes_count == 1
    assert db.get(Pageant, p.id).votes_count == 2


def test_unverified_blocked_and_auto_block(browser, db):
    org = make_user(db, "org@example.com")
    make_user(db, "unv@example.com", verified=False)
    shadow = make_user(db, "blk@example.com", blocked=True)
    auto = make_user(db, "auto@example.com", auto_block=True)
    p, (ana, *_rest) = make_pageant(db, org)
    for email in ("unv@example.com", "blk@example.com", "auto@example.com"):
        browser.post("/logout")
        browser.login(email, "password123")
        browser.post(f"/pageants/{p.id}/contestants/{ana.id}/vote")
    db.expire_all()
    voters = {v.user_id for v in db.scalars(select(Vote)).all()}
    assert voters == {auto.id}
    assert db.get(User, auto.id).blocked is True and shadow.id not in voters


def test_blocked_user_cannot_vote_set_up_or_open_account(browser, db):
    """User, 2026-12-27: a blocked user can't use Set Up Voting, see their account or cast a vote."""
    org = make_user(db, "org@example.com")
    blk = make_user(db, "blk@example.com", blocked=True)
    p, (ana, *_rest) = make_pageant(db, org)
    browser.login("blk@example.com", "password123")
    browser.get("/current")  # shows (and clears) the welcome message
    for path in ("/users/me", f"/users/{blk.id}", f"/users/{blk.id}/account", "/users/me/edit"):
        r = browser.get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/", path
    assert "Your account has been blocked." in browser.get("/current").text
    home = browser.get("/current").text
    assert 'href="/users/me"' not in home and 'href="/pageants/new"' not in home
    assert browser.get("/pageants/new", follow_redirects=False).headers["location"] == "/pageants"
    page = browser.get(f"/pageants/{p.id}/contestants/{ana.id}").text
    panel = page.split('id="vote-panel"')[1][:3000]
    assert "so you can't vote" in panel and "Cast" not in panel and ">Vote<" not in panel
    browser.post(f"/pageants/{p.id}/contestants/{ana.id}/vote")
    assert browser.get(f"/pageants/{p.id}/contestants/{ana.id}").text.count("so you can&#39;t vote") == 1  # toast (the panel says it too)
    assert db.scalar(select(Vote)) is None
    # staff can still open a blocked user's profile
    browser.post("/logout")
    make_user(db, "admin@example.com", role=Role.admin)
    browser.login("admin@example.com", "password123")
    assert browser.get(f"/users/{blk.id}", follow_redirects=False).status_code == 200


def test_voting_closed_before_start(browser, db):
    org = make_user(db, "org@example.com")
    make_user(db, "v@example.com")
    p, (ana, *_r) = make_pageant(db, org, started=False)
    browser.login("v@example.com", "password123")
    browser.post(f"/pageants/{p.id}/contestants/{ana.id}/vote")
    assert db.scalar(select(Vote)) is None


# ------------------------------------------------------------------ pricing

def _gross(base, pct, fixed=0):
    """What the voter pays so that `base` is left after the provider's fee (rounded up to the cent)."""
    from decimal import ROUND_CEILING
    return ((Decimal(base) + Decimal(fixed)) / (1 - Decimal(pct))).quantize(Decimal("0.01"), rounding=ROUND_CEILING)


def test_quotes(db):
    kes = db.scalar(select(Package).where(Package.code == "PV-KES-10"))
    q = payments.quote(db, kes, "paypal")  # KES is charged in USD by PayPal
    assert q.currency == "USD" and q.amount == Decimal("2.41")  # ($2 + $0.30) / (1 - 4.4%)
    usd = db.scalar(select(Package).where(Package.code == "PV-USD-10"))
    q = payments.quote(db, usd, "paymongo")  # converted to PHP at 63, then the GCash 2.5%
    assert q.currency == "PHP" and q.amount == Decimal("129.24")
    assert payments.quote(db, kes, "paymongo") is None
    php = db.scalar(select(Package).where(Package.code == "PV-PHP-50"))
    q = payments.quote(db, php, "paymongo")
    assert (q.amount, q.processing_fee) == (Decimal("512.83"), Decimal("12.83"))   # ₱500 / 0.975
    # Stripe: always HK$, at the snapshot's highest rate rounded up, then 3.9% + HK$2.35 added
    hkd = fx.convert(Decimal("2"), "USD", "HKD")
    q = payments.quote(db, usd, "stripe")
    assert (q.currency, q.base, q.amount) == ("HKD", hkd, _gross(hkd, "0.039", "2.35"))
    assert payments.quote(db, kes, "stripe").currency == "HKD"
    assert payments.quote(db, kes, "tazapay").amount == Decimal("270.00")


def test_quotes_in_picked_currency(db):
    """Boost window currency picker: PayPal charges in the picked currency when it can, at the snapshot's
    highest rate rounded up; other methods keep their currency and show an estimate."""
    usd = db.scalar(select(Package).where(Package.code == "PV-USD-10"))
    kes = db.scalar(select(Package).where(Package.code == "PV-KES-10"))
    eur = fx.convert(Decimal("2"), "USD", "EUR")
    exact = Decimal(2) * Decimal(str(fx.data()["rates"]["EUR"]["max"]))
    assert eur >= exact and eur - exact < Decimal("0.01")              # rounded up, to the cent
    q = payments.quote(db, usd, "paypal", "EUR")
    assert (q.currency, q.base) == ("EUR", eur) and q.amount == _gross(eur, "0.044", "0.35")
    assert fx.convert(Decimal("2"), "USD", "JPY") % 1 == 0               # no decimals for yen
    assert payments.quote(db, kes, "paypal", "EUR").currency == "EUR"   # KES pageant -> EUR via the rates
    # PayPal can't take KES/BRL: falls back to the usual USD price
    assert payments.quote(db, usd, "paypal", "KES").amount == Decimal("2.41")
    assert payments.quote(db, usd, "paypal", "BRL").currency == "USD"
    # USD on a KES pageant: the same-size USD package, as before
    assert payments.quote(db, kes, "paypal", "USD").amount == Decimal("2.41")
    # other methods are unchanged
    assert payments.quote(db, usd, "stripe", "EUR").currency == "HKD"
    assert payments.quote(db, kes, "tazapay", "KES").amount == Decimal("270.00")
    q = payments.quote(db, kes, "tazapay", "THB")                     # Tazapay: picked currency, no fee
    assert (q.currency, q.amount, q.processing_fee) == ("THB", fx.convert(Decimal("270"), "KES", "THB"), 0)
    assert payments.quote(db, kes, "tazapay", "ZMW").currency == "KES"  # not on the list: as before
    assert fx.normalize("eur") == "EUR" and fx.normalize("XXX") is None and fx.normalize("<script>") is None


def test_ph_fees_added_on_top_and_paypal_minimum(browser, db):
    """PH (2026-12-04): PayMongo (GCash), PayPal and Stripe add the provider's fee so we receive the package
    price, ignoring the old stored totals; only PayPal needs a package worth US$2+; Tazapay keeps its stored total."""
    php100 = db.scalar(select(Package).where(Package.code == "PV-PHP-10"))
    php200 = db.scalar(select(Package).where(Package.code == "PV-PHP-20"))
    php100.paymongo_price, php100.paypal_price, php100.stripe_price = Decimal("103.00"), Decimal("104.40"), Decimal("105")
    db.commit()
    q = payments.quote(db, php100, "paymongo")                                  # ₱100 / (1 - 2.5%)
    assert (q.amount, q.currency, q.base, q.processing_fee) == (Decimal("102.57"), "PHP", Decimal("100.00"), Decimal("2.57"))
    assert payments.below_minimum(db, php100, "paypal") and payments.quote(db, php100, "paypal") is None
    assert not payments.below_minimum(db, php100, "paymongo") and not payments.below_minimum(db, php100, "stripe")
    q = payments.quote(db, php200, "paypal")                                    # (₱200 + ₱15) / (1 - 4.4%)
    assert (q.amount, q.currency, q.processing_fee) == (Decimal("224.90"), "PHP", Decimal("24.90"))
    assert q.amount * (1 - Decimal("0.044")) - 15 >= 200                       # we keep at least ₱200
    q = payments.quote(db, php100, "stripe")                                    # HK$, not the stored ₱105
    hkd = fx.convert(Decimal("100"), "PHP", "HKD")
    assert (q.currency, q.base, q.amount) == ("HKD", hkd, _gross(hkd, "0.039", "2.35"))
    assert q.amount * (1 - Decimal("0.039")) - Decimal("2.35") >= hkd
    assert payments.quote(db, php100, "tazapay").amount == Decimal("100.00")   # no stored price: no fee
    org = make_user(db, "org@example.com")
    p, (ana, *_r) = make_pageant(db, org, currency="PHP")
    r = browser.get(f"/payment/methods?pageant_id={p.id}&package=PV-PHP-10&uid=boost-modal")
    assert "Minimum US$2" in r.text and "102.57" not in r.text and "(HK$)" in r.text   # no prices on the methods
    order = [m for m in ("paymongo", "paypal", "stripe", "tazapay", "deposit") if f'value="{m}"' in r.text]
    assert order == sorted(order, key=r.text.index) == ["paymongo", "paypal", "stripe", "tazapay", "deposit"]
    r = _checkout(browser, p, ana, "PV-PHP-10", email="g@example.com")         # PayPal refused server-side too
    db.expire_all()
    assert not db.scalar(select(Transaction).where(Transaction.payment_method == "paypal"))


def test_zimbabwe_charged_in_usd_only(db):
    zig = db.scalar(select(Package).where(Package.code == "PV-ZIG-10"))       # same size as PV-USD-10 (US$2)
    assert payments.quote(db, zig, "paypal", "EUR").amount == Decimal("2.41")
    assert payments.quote(db, zig, "tazapay", "EUR").amount == Decimal("2.00")
    assert payments.quote(db, zig, "tazapay").currency == "USD"
    q = payments.quote(db, zig, "stripe")
    assert q.currency == "HKD" and q.base == fx.convert(Decimal("2"), "USD", "HKD")
    assert payments.quote(db, zig, "deposit").currency == "ZIG"


def test_methods_fragment_and_checkout_in_picked_currency(browser, db):
    org = make_user(db, "org@example.com")
    p, (ana, *_r) = make_pageant(db, org)
    r = browser.get(f"/pageants/{p.id}/contestants/{ana.id}")
    assert "data-cur-picker" in r.text and 'name="currency"' in r.text and "data-price=" in r.text
    r = browser.get(f"/payment/methods?pageant_id={p.id}&package=PV-USD-50&uid=boost-modal&currency=EUR")
    assert r.status_code == 200 and "≈ EUR" not in r.text and "incl." not in r.text   # methods show no prices
    j = browser.get(f"/payment/quote?pageant_id={p.id}&package=PV-USD-50&currency=GBP").json()
    assert j["paypal"]["currency"] == "GBP" and j["tazapay"]["currency"] == "GBP" and j["stripe"]["currency"] == "HKD"
    _checkout(browser, p, ana, "PV-USD-50", email="g@example.com", currency="EUR")
    tx = db.scalar(select(Transaction).order_by(Transaction.id.desc()))
    assert tx.charge_currency == "EUR" and tx.charge_amount > 0
    assert (tx.price, tx.currency) == (Decimal("10.00"), "USD")         # organizer share stays in the pageant currency
    _checkout(browser, p, ana, "PV-USD-50", email="g@example.com", currency="bogus")
    db.expire_all()
    tx = db.scalar(select(Transaction).order_by(Transaction.id.desc()))
    assert (tx.charge_currency, tx.charge_amount) == ("USD", Decimal("10.78"))   # ($10 + $0.30) / 0.956


# ------------------------------------------------------------------ boost & premium (simulator)

def _checkout(browser, p, c, code, method="paypal", **extra):
    data = {"pageant_id": p.id, "package": code, "method": method, **extra}
    if c:
        data["contestant_id"] = c.id
    return browser.post("/checkout", data)


def test_boost_purchase_with_promo_and_commission(browser, db):
    org = make_user(db, "org@example.com")
    make_user(db, "v@example.com")
    p, (ana, *_r) = make_pageant(db, org)
    db.add(PromoVoting(pageant_id=p.id, promo_start=utcnow() - timedelta(hours=1), promo_end=utcnow() + timedelta(hours=1), multiplier="x2"))
    db.commit()
    browser.login("v@example.com", "password123")
    r = _checkout(browser, p, ana, "PV-USD-50")
    assert r.status_code == 303 and r.headers["location"].startswith("/payment/simulate/")
    ref = r.headers["location"].rsplit("/", 1)[-1]
    r = browser.post(f"/payment/simulate/{ref}", {"outcome": "pay"})
    assert r.headers["location"].endswith(f"?tx={ref}")
    db.expire_all()
    tx = db.scalar(select(Transaction).where(Transaction.reference == ref))
    assert tx.status == TxStatus.completed and tx.quantity == 100  # 50 votes x2 promo
    assert db.get(Contestant, ana.id).votes_count == 100
    assert wallet.wallet_amount(db, org.id) == Decimal("7.00")  # 70% of $10
    # second fulfilment (duplicate callback) does nothing
    assert payments.fulfil(db, tx, "again") is False
    db.expire_all()
    assert db.get(Contestant, ana.id).votes_count == 100
    s = wallet.summary(db, db.get(Pageant, p.id))
    assert s["boost_votes"] == 100 and s["boost_votes_profit"] == Decimal("7.000")


def test_guest_boost_email_only_for_tazapay_and_failed_payment(browser, db):
    org = make_user(db, "org@example.com")
    p, (ana, *_r) = make_pageant(db, org)
    r = _checkout(browser, p, ana, "PV-USD-10")                      # PayPal: no email asked
    assert "/payment/simulate/" in r.headers["location"]
    tx = db.scalar(select(Transaction).where(Transaction.reference == r.headers["location"].rsplit("/", 1)[-1]))
    assert tx.email is None
    r = _checkout(browser, p, ana, "PV-USD-10", method="tazapay", email="guest@example.com")  # Tazapay needs a name
    assert "/payment/simulate/" not in r.headers["location"]
    r = _checkout(browser, p, ana, "PV-USD-10", method="tazapay", payer_name="Ana  Cruz")      # ...and an email
    assert "/payment/simulate/" not in r.headers["location"]
    r = _checkout(browser, p, ana, "PV-USD-10", method="tazapay", payer_name=" Ana  Cruz ", email="guest@example.com")
    ref = r.headers["location"].rsplit("/", 1)[-1]
    db.expire_all()
    assert db.scalar(select(Transaction).where(Transaction.reference == ref)).info == {"payer_name": "Ana Cruz"}
    browser.post(f"/payment/simulate/{ref}", {"outcome": "fail"})
    db.expire_all()
    tx = db.scalar(select(Transaction).where(Transaction.reference == ref))
    assert tx.status == TxStatus.failed and tx.email == "guest@example.com"
    assert db.get(Contestant, ana.id).votes_count == 0


def test_boost_closed_near_end_and_wrong_currency(browser, db):
    org = make_user(db, "org@example.com")
    p, (ana, *_r) = make_pageant(db, org)
    _checkout(browser, p, ana, "PV-PHP-10", email="g@example.com")  # PHP package on a USD pageant
    p.voting_end = utcnow() + timedelta(minutes=2)
    db.commit()
    _checkout(browser, p, ana, "PV-USD-10", email="g@example.com")
    assert db.scalar(select(Transaction)) is None


def test_premium_gives_five_votes(browser, db):
    org = make_user(db, "org@example.com")
    voter = make_user(db, "v@example.com")
    p, (ana, *_r) = make_pageant(db, org, category=Category.female_only)
    browser.login("v@example.com", "password123")
    r = _checkout(browser, p, None, "PR-USD", method="stripe")
    ref = r.headers["location"].rsplit("/", 1)[-1]
    browser.post(f"/payment/simulate/{ref}", {"outcome": "pay"})
    db.expire_all()
    prem = db.scalar(select(UserPremium).where(UserPremium.user_id == voter.id))
    assert prem and prem.commission
    browser.post(f"/pageants/{p.id}/contestants/{ana.id}/vote")
    db.expire_all()
    assert db.get(Contestant, ana.id).votes_count == 5
    assert wallet.summary(db, db.get(Pageant, p.id))["reg_premium"] == 1


def test_go_premium_opens_checkout_on_contestant_page(browser, db):
    """After the free vote, "Go premium" opens the premium checkout right there (it used to link to the pageant page)."""
    org = make_user(db, "org@example.com")
    make_user(db, "v@example.com")
    p, (ana, *_r) = make_pageant(db, org, category=Category.female_only)
    browser.login("v@example.com", "password123")
    browser.post(f"/pageants/{p.id}/contestants/{ana.id}/vote")
    html = browser.get(f"/pageants/{p.id}/contestants/{ana.id}").text
    assert 'data-open="#premium-modal">Go premium</button>' in html and '<dialog id="premium-modal"' in html


def test_premium_membership_page_button(browser, db):
    """premium.html: pick a pageant, then the button logs in, opens the premium checkout, or says you're already premium."""
    from app.models import Content
    org = make_user(db, "org@example.com")
    make_user(db, "v@example.com")
    p, _ = make_pageant(db, org, category=Category.female_only)
    page = db.scalar(select(Content).where(Content.area == "premium-membership"))
    if not page:
        page = Content(area="premium-membership", title="Premium Membership")
        db.add(page)
    page.enabled = True
    page.script = "<p>PAGEANT_SELECT</p>"  # legacy staff HTML is no longer shown
    db.commit()
    html = browser.get("/info/premium-membership").text           # nothing picked: a picker, the button points at it
    assert "PAGEANT_SELECT" not in html and "Group Promo" in html
    assert f'<option value="{p.id}">' in html and 'href="#premium-pageant"' in html
    html = browser.get(f"/info/premium-membership?pageant_id={p.id}").text   # guest: log in, then come back here
    assert f'href="/login?next=%2Finfo%2Fpremium-membership%3Fpageant_id%3D{p.id}" data-login' in html
    browser.login("v@example.com", "password123")
    html = browser.get(f"/info/premium-membership?pageant_id={p.id}").text   # member: opens the premium checkout
    assert 'data-open="#premium-modal"' in html and '<dialog id="premium-modal"' in html and 'value="PR-USD"' in html
    r = _checkout(browser, p, None, "PR-USD", method="stripe")
    browser.post(f"/payment/simulate/{r.headers['location'].rsplit('/', 1)[-1]}", {"outcome": "pay"})
    html = browser.get(f"/info/premium-membership?pageant_id={p.id}").text   # already premium
    assert "already a premium member" in html and 'id="premium-modal"' not in html


# ------------------------------------------------------------------ gateway callback

def _signed(body: dict, secret="test-gateway-secret"):
    raw = json.dumps(body).encode()
    t = str(int(time.time()))
    sig = hmac.new(secret.encode(), f"{t}.".encode() + raw, hashlib.sha256).hexdigest()
    return raw, {"X-PV-Signature": f"t={t},v1={sig}", "Content-Type": "application/json"}


def test_gateway_callback(browser, db):
    org = make_user(db, "org@example.com")
    p, (ana, *_r) = make_pageant(db, org)
    pkg = db.scalar(select(Package).where(Package.code == "PV-USD-10"))
    tx = payments.create_transaction(db, user=None, email="g@example.com", pageant=p, contestant=ana, pkg=pkg, method="paypal")
    db.commit()
    event = {"id": "evt_1", "type": "payment.succeeded",
             "data": {"id": "pay_1", "reference": tx.reference, "status": "succeeded", "amount": "2.41", "currency": "USD"}}
    raw, headers = _signed(event, "wrong")
    assert browser.c.post("/api/payments/callback", content=raw, headers=headers).status_code == 400
    raw, headers = _signed({**event, "data": {**event["data"], "amount": "0.01"}} | {"id": "evt_0"})
    browser.c.post("/api/payments/callback", content=raw, headers=headers)
    db.expire_all()
    assert db.get(Transaction, tx.id).status == TxStatus.pending  # amount mismatch is not fulfilled
    raw, headers = _signed(event)
    assert browser.c.post("/api/payments/callback", content=raw, headers=headers).status_code == 200
    assert browser.c.post("/api/payments/callback", content=raw, headers=headers).json()["duplicate"] is True
    db.expire_all()
    assert db.get(Transaction, tx.id).status == TxStatus.completed
    assert db.get(Contestant, ana.id).votes_count == 10


# ------------------------------------------------------------------ organizer

def test_organizer_creates_pageant_and_contestant(browser, db):
    make_user(db, "org@example.com")
    make_user(db, "other@example.com")
    browser.login("org@example.com", "password123")
    r = browser.post("/pageants/new", {"name": "My Pageant", "voting_currency": "PHP", "timezone": "tanzania_gmt_plus_8",
                                       "category": "female_only", "voting_start": "2026-12-01T08:00",
                                       "voting_end": "2026-12-31T20:00", "show_votes": "1", "allow_free_votes": "1",
                                       "boost_votes": "1", "method_paypal": "1"})
    assert r.status_code == 303
    p = db.scalar(select(Pageant).where(Pageant.name == "My Pageant"))
    assert p.status == PageantStatus.draft and p.payment_methods["paypal"] is True and p.payment_methods["stripe"] is False
    from app.services import pageants as pg
    from datetime import timezone as _tz
    assert pg.aware(p.voting_start).astimezone(_tz.utc).hour == 0 and pg.local(p.voting_start, p).hour == 8  # typed in Manila time
    r = browser.post(f"/pageants/{p.id}/contestants/new", {"number": "1", "name": "Ana"})
    assert r.status_code == 303
    r = browser.post(f"/pageants/{p.id}/contestants/new", {"number": "1", "name": "Dup"})
    assert r.status_code == 400  # number taken
    assert browser.post(f"/pageants/{p.id}/publish").status_code == 303
    assert browser.get(f"/pageants/{p.id}/votes-inventory.csv").status_code == 200
    assert browser.get(f"/pageants/{p.id}/infograph/render?category=top_contestants").status_code == 200
    page = browser.get(f"/pageants/{p.id}/infograph").text
    assert "Top 10 Contestants" not in page and "Top 9 Contestants" in page  # tab removed 2026-12-27 (user)
    for cat, label in (("top10_a", "Top 10 - A"), ("top10_b", "Top 10 - B"), ("top5_a", "Top 5 - A"), ("top5_b", "Top 5 - B")):
        assert label in page
        r = browser.get(f"/pageants/{p.id}/infograph/render?category={cat}&title=Custom+Title")
        assert r.status_code == 200 and "Custom Title" in r.text and 'id="board"' in r.text
    browser.post("/logout")
    browser.login("other@example.com", "password123")
    assert browser.get(f"/pageants/{p.id}/edit").status_code == 404


def test_pageant_php_manila_and_location(browser, db):
    """PH pageants are always PHP and Philippine time; the place search fills the location."""
    make_user(db, "tz@example.com")
    browser.login("tz@example.com", "password123")
    page = browser.get("/pageants/new").text
    assert 'name="timezone" value="Asia/Manila"' in page and "Philippine time (GMT+8)" in page and "data-tz-auto" not in page
    assert "Where the pageant will happen" in page
    r = browser.post("/pageants/new", {"name": "Manila Pageant", "voting_currency": "USD", "timezone": "",
                                       "category": "female_only", "voting_start": "2026-12-01T09:00",
                                       "voting_end": "2026-12-31T20:00", "country": "Philippines", "state": "Metro Manila", "city": "Quezon City"})
    assert r.status_code == 303
    p = db.scalar(select(Pageant).where(Pageant.name == "Manila Pageant"))
    from app.services import pageants as pg
    from datetime import timezone as _tz
    assert p.voting_currency == "PHP" and p.timezone == "Asia/Manila"
    assert pg.local(p.voting_start, p).hour == 9 and pg.aware(p.voting_start).astimezone(_tz.utc).hour == 1
    assert (p.country, p.state, p.city) == ("Philippines", "Metro Manila", "Quezon City")
    assert browser.post("/pageants/new", {"name": "Bad", "timezone": "Mars/Base",
                                          "category": "female_only", "voting_start": "2026-12-01T09:00",
                                          "voting_end": "2026-12-31T20:00"}).status_code == 400
    places = browser.get("/api/places?q=manila").json()
    assert places[0]["city"] == "Manila" and places[0]["country"] == "Philippines"
    assert browser.get("/api/places?q=x").json() == []
    browser.post("/logout")

def test_legacy_timezone_keys_still_work():
    from app.services import pageants as pg
    assert pg.iana("tanzania_gmt_plus_8") == "Asia/Manila" and pg.valid_tz("usa_nye_est") and not pg.valid_tz("Mars/Base")


def test_draft_hidden_from_public(browser, db):
    org = make_user(db, "org@example.com")
    p, _ = make_pageant(db, org)
    p.status = PageantStatus.draft
    db.commit()
    assert browser.get(f"/pageants/{p.id}").status_code == 404


# ------------------------------------------------------------------ money admin

def test_withdrawal_flow(browser, db):
    admin = make_user(db, "admin@example.com", role=Role.admin)
    org = make_user(db, "org@example.com", paypal_email="org@paypal.test")
    from app.models import Bonus
    db.add(Bonus(user_id=org.id, amount=Decimal("500")))
    db.commit()
    browser.login("org@example.com", "password123")
    browser.post("/users/me/withdraw", {"amount": "50"})   # below the ₱100 minimum
    browser.post("/users/me/withdraw", {"amount": "600"})  # more than balance
    browser.post("/users/me/withdraw", {"amount": "200"})
    w = db.scalar(select(Withdrawal))
    assert w and w.amount == Decimal("200.00") and db.scalar(select(Withdrawal).where(Withdrawal.id != w.id)) is None
    browser.post("/logout")
    browser.login("admin@example.com", "password123")
    browser.post(f"/withdrawals/{w.id}/approve")
    browser.post(f"/withdrawals/{w.id}/complete", {"txn_id": "PP-123"})
    db.expire_all()
    assert db.get(Withdrawal, w.id).status == WithdrawalStatus.completed
    assert wallet.balance(db, org.id) == Decimal("300.00")
    assert admin.is_staff


# ------------------------------------------------------------------ direct deposit (same flow as Vantle.com)

def _png():
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), "red").save(buf, "PNG")
    return buf.getvalue()


def _deposit(browser, p, c, ref="BANK-1", email="payer@example.com", package="PV-USD-20", receipt=True):
    return browser.post("/payment/deposit", {"pageant_id": p.id, "package": package, "contestant_id": c.id,
                                             "reference_no": ref, "email": email},
                        files={"attachment": ("proof.png", _png(), "image/png")} if receipt else None)


def _mails(to):
    return [s for s in SENT if s[0] == to]


def test_deposit_request_received_email_and_private_receipt(browser, db):
    from app.services import deposits
    admin = make_user(db, "admin@example.com", role=Role.admin)
    org = make_user(db, "org@example.com")
    p, (ana, *_r) = make_pageant(db, org)
    r = _deposit(browser, p, ana, ref="  BANK   123 ")
    assert r.status_code == 200 and "Request sent!" in r.text and "6-8 hours" in r.text and "payer@example.com" in r.text
    req = db.scalar(select(DepositRequest))
    assert req.reference_no == "BANK 123" and req.votes == 20 and req.status.value == "pending"
    assert req.attachment.startswith("receipt:") and deposits.receipt_path(req.attachment).is_file()
    (to, subject, body), = _mails("payer@example.com")
    assert subject == "We received your Direct Deposit request"
    assert "processed within 6-8 hours" in body and "Reference number: BANK 123" in body and "Votes: 20" in body
    # receipts are staff-only, not under /media
    assert browser.get(f"/vote-requests/{req.id}/receipt").status_code != 200
    browser.login("admin@example.com", "password123")
    rr = browser.get(f"/vote-requests/{req.id}/receipt")
    assert rr.status_code == 200 and rr.headers["content-type"] == "image/jpeg"
    assert admin.is_staff
    # the request alone adds no votes
    db.expire_all()
    assert db.get(Contestant, ana.id).votes_count == 0


def test_deposit_validation_and_rate_limit(browser, db):
    org = make_user(db, "org@example.com")
    p, (ana, *_r) = make_pageant(db, org)
    r = _deposit(browser, p, ana, ref="x")
    assert r.status_code == 400 and "3 to 60 letters or numbers" in r.text
    r = _deposit(browser, p, ana, email="not-an-email")
    assert r.status_code == 400 and "valid email address" in r.text
    r = _deposit(browser, p, ana, receipt=False)
    assert r.status_code == 400 and "upload an image of your receipt" in r.text
    assert db.scalar(select(DepositRequest)) is None
    for i in range(10):
        assert _deposit(browser, p, ana, ref=f"REF-{i:03d}").status_code == 200
    r = _deposit(browser, p, ana, ref="REF-999")
    assert r.status_code == 429 and "Too many requests" in r.text
    # switched off for the pageant: not available
    p.payment_methods = {"deposit": False}
    db.commit()
    assert _deposit(browser, p, ana, ref="REF-OFF", email="other@example.com").status_code == 404


def test_deposit_email_is_prefilled_but_editable(browser, db):
    make_user(db, "voter@example.com")
    org = make_user(db, "org@example.com")
    p, (ana, *_r) = make_pageant(db, org)
    browser.login("voter@example.com", "password123")
    page = browser.get(f"/payment/deposit?package=PV-USD-20&pageant_id={p.id}&contestant_id={ana.id}")
    assert page.status_code == 200 and 'value="voter@example.com"' in page.text and "readonly" not in page.text
    assert _deposit(browser, p, ana, email="Someone.Else@Example.com").status_code == 200
    req = db.scalar(select(DepositRequest))
    assert req.email == "someone.else@example.com" and req.user_id is not None


def test_deposit_approve_reject_reapprove_and_emails(browser, db):
    make_user(db, "admin@example.com", role=Role.admin)
    org = make_user(db, "org@example.com")
    p, (ana, *_r) = make_pageant(db, org)
    _deposit(browser, p, ana)
    req = db.scalar(select(DepositRequest))
    browser.login("admin@example.com", "password123")

    browser.post(f"/vote-requests/{req.id}/approve")
    db.expire_all()
    req = db.get(DepositRequest, req.id)
    assert req.status.value == "approved" and req.decided_by_id and req.decided_at
    assert db.get(Contestant, ana.id).votes_count == 20
    tx = db.get(Transaction, req.transaction_id)
    assert tx.status == TxStatus.completed and tx.payment_method == "deposit" and tx.quantity == 20
    to, subject, body = _mails("payer@example.com")[-1]
    assert subject == "Your Direct Deposit was approved" and "20 votes were added to Ana" in body

    # approving twice is refused and adds nothing
    r = browser.post(f"/vote-requests/{req.id}/approve")
    assert r.status_code == 303
    db.expire_all()
    assert db.get(Contestant, ana.id).votes_count == 20

    # approved -> rejected: votes removed, voter told
    browser.post(f"/vote-requests/{req.id}/reject")
    db.expire_all()
    assert db.get(DepositRequest, req.id).status.value == "rejected"
    assert db.get(Contestant, ana.id).votes_count == 0
    assert db.get(Transaction, tx.id).status == TxStatus.canceled
    to, subject, body = _mails("payer@example.com")[-1]
    assert subject == "Your Direct Deposit was not approved" and "The 20 votes added earlier were removed" in body

    # rejected -> approved again: the same transaction counts again
    browser.post(f"/vote-requests/{req.id}/approve")
    db.expire_all()
    req = db.get(DepositRequest, req.id)
    assert req.status.value == "approved" and req.transaction_id == tx.id
    assert db.get(Transaction, tx.id).status == TxStatus.completed
    assert db.get(Contestant, ana.id).votes_count == 20
    assert _mails("payer@example.com")[-1][1] == "Your Direct Deposit was approved"
    assert len(_mails("payer@example.com")) == 4   # received, approved, reversed, approved


def test_deposit_reject_pending_and_admin_pages(browser, db):
    make_user(db, "admin@example.com", role=Role.admin)
    org = make_user(db, "org@example.com")
    p, (ana, *_r) = make_pageant(db, org)
    _deposit(browser, p, ana, ref="BANK-777")
    req = db.scalar(select(DepositRequest))
    browser.login("admin@example.com", "password123")
    page = browser.get(f"/pageants/{p.id}")
    assert "Pending Direct Deposits" in page.text and "BANK-777" in page.text
    lst = browser.get(f"/vote-requests?q={req.amount}")
    assert lst.status_code == 200 and "BANK-777" in lst.text and "An email about this will be sent to payer@example.com" in lst.text
    assert "BANK-777" not in browser.get("/vote-requests?q=nomatch").text
    browser.post(f"/vote-requests/{req.id}/reject")
    db.expire_all()
    assert db.get(DepositRequest, req.id).status.value == "rejected"
    assert db.get(Contestant, ana.id).votes_count == 0
    to, subject, body = _mails("payer@example.com")[-1]
    assert subject == "Your Direct Deposit was not approved" and "so no votes were added" in body
    assert "Pending Direct Deposits" not in browser.get(f"/pageants/{p.id}").text


def test_admin_cancel_boost_removes_votes(browser, db):
    make_user(db, "admin@example.com", role=Role.admin)
    org = make_user(db, "org@example.com")
    p, (ana, *_r) = make_pageant(db, org)
    pkg = db.scalar(select(Package).where(Package.code == "PV-USD-10"))
    tx = payments.create_transaction(db, user=None, email="g@example.com", pageant=p, contestant=ana, pkg=pkg, method="paypal")
    payments.fulfil(db, tx, "X")
    browser.login("admin@example.com", "password123")
    browser.post(f"/transactions/{tx.id}/cancel")
    db.expire_all()
    assert db.get(Transaction, tx.id).status == TxStatus.canceled
    assert db.get(Contestant, ana.id).votes_count == 0
    assert db.scalar(select(WalletLog)) is None


def test_staff_pages_render(browser, db):
    make_user(db, "admin@example.com", role=Role.admin)
    org = make_user(db, "org@example.com")
    p, (ana, *_r) = make_pageant(db, org)
    browser.login("admin@example.com", "password123")
    for url in ["/manage/users", "/manage/users?q=premium", "/manage/users?sort=-premium", "/manage/users?sort=name&q=org",
                "/manage/organizers?sort=-votes", "/manage/organizers", "/manage/pageants", "/manage/contents",
                "/manage/settings", "/manage/settings?tab=payment_gateways", "/manage/settings?tab=pricing",
                "/manage/settings?tab=system_toggles", "/manage/home-banners", "/manage/home-cards", "/withdrawals",
                "/vote-requests", "/transactions", "/premiums", "/free-premiums", f"/users/{org.id}",
                f"/users/{org.id}/account", f"/users/{org.id}/premium", f"/users/{org.id}/pageants", f"/users/{org.id}/history",
                f"/users/{org.id}/edit", f"/pageants/{p.id}/summary", f"/pageants/{p.id}/history",
                f"/pageants/{p.id}/contestants/{ana.id}/votes", f"/pageants/{p.id}/contestants/{ana.id}/history",
                f"/pageants/{p.id}/promos", f"/pageants/{p.id}/infograph", f"/pageants/{p.id}/votes-inventory?filter=bought",
                "/manage/contents/1", "/home/classic", "/home/modern", "/manage/blocked-users.csv"]:
        r = browser.get(url)
        assert r.status_code == 200, url
    # non-staff are refused
    browser.post("/logout")
    browser.login("org@example.com", "password123")
    assert browser.get("/manage/users").status_code == 403


def test_staff_see_how_users_log_in(browser, db):
    make_user(db, "admin@example.com", role=Role.admin)
    fb, both = make_user(db, "fb@example.com"), make_user(db, "both@example.com")
    db.add_all([OAuthAccount(user_id=fb.id, provider="facebook", uid="1"),
                OAuthAccount(user_id=both.id, provider="facebook", uid="2"),
                OAuthAccount(user_id=both.id, provider="google", uid="3")])
    both.info = {"vote_details_at": "x", "login": "google"}
    tw = make_user(db, "tw@example.com")
    db.add(OAuthAccount(user_id=tw.id, provider="twitter", uid="4"))
    db.commit()
    assert fb.login_methods == ["facebook"]                # has a password too, like every legacy user
    assert both.login_methods == ["google", "facebook"]    # last used first
    browser.login("fb@example.com", "password123")
    assert "Last logged in with" not in browser.get(f"/users/{fb.id}").text    # staff only
    db.expire_all()
    assert fb.login_methods == ["email", "facebook"]
    browser.post("/logout")
    browser.login("admin@example.com", "password123")
    page = browser.get("/manage/users").text
    assert "Last logged in with Gmail" in page and "Logs in with Facebook" in page and "Last logged in with email" in page
    assert "Logs in with Twitter" in page and "social/twitter.svg" in page
    assert "Last logged in with Gmail" in browser.get(f"/users/{both.id}").text


def test_simulate_and_merge(browser, db):
    make_user(db, "admin@example.com", role=Role.admin)
    a = make_user(db, "a@example.com")
    b = make_user(db, "b@example.com")
    browser.login("admin@example.com", "password123")
    browser.post(f"/users/{a.id}/merge", {"user_url": f"http://localhost/users/{b.id}"})
    db.expire_all()
    assert db.get(User, b.id).merged_to_id == a.id
    browser.post(f"/users/{a.id}/simulate")
    assert "Switch back to your admin account" in browser.get("/").text
    browser.get("/exit-simulate")
    assert "Switch back to your admin account" not in browser.get("/").text


def test_block_list_upload_blocks_and_premium_exempt(browser, db):
    make_user(db, "admin@example.com", role=Role.admin)
    bad = make_user(db, "bad@example.com")
    browser.login("admin@example.com", "password123")
    csv_bytes = b",Bad Person,bad@example.com\n,Nobody,nobody@example.com\n"
    browser.post("/manage/block-lists", files={"list": ("list.csv", csv_bytes, "text/csv")})
    db.expire_all()
    assert db.get(User, bad.id).blocked
    # a later sign-up with a listed email is blocked on creation
    browser.post("/logout")
    browser.post("/register", {"first_name": "No", "last_name": "Body", "email": "nobody@example.com",
                               "password": "password123", "password_confirmation": "password123"})
    db.expire_all()
    assert db.scalar(select(User).where(User.email == "nobody@example.com")).blocked


def test_privacy_policy_splits_into_numbered_sections(browser):
    r = browser.get("/info/privacy-policy")
    assert r.status_code == 200 and r.text.count('class="pvl-card"') == 15
    assert 'href="#account-deletion"' in r.text and 'id="contact-information"' in r.text
    assert "<h3>Cookies offer you many conveniences:</h3>" in r.text  # sub-heading stays inside section 07
    assert 'href="mailto:sales@pageantvote.com"' in r.text and 'style="font-size' not in r.text


def test_legal_split_sections_edge_cases():
    from app.services.legal import split_sections
    intro, sections = split_sections('<p>Hi</p><h2>A &amp; B</h2><p>x@y.co</p><h2>A &amp; B</h2><h2> </h2><p>z</p>')
    assert intro == "<p>Hi</p>" and [s["id"] for s in sections] == ["a-b", "a-b-2"]
    assert sections[0]["title"] == "A & B" and sections[0]["html"] == '<p><a href="mailto:x@y.co">x@y.co</a></p>'
    assert split_sections(None) == ("", [])


def test_contact_us_page_and_form(browser):
    r = browser.get("/info/contact-us")
    assert r.status_code == 200 and "We’re here to help" in r.text and "Send us a message" in r.text
    r = browser.post("/info/contact-us", {"name": "Ana", "email": "bad", "message": "Hi"})
    assert r.status_code == 422 and "pvc-invalid" in r.text and not SENT
    r = browser.post("/info/contact-us", {"name": "Bot", "email": "a@b.co", "message": "spam", "website": "x"})
    assert r.status_code == 303 and not SENT  # honeypot
    r = browser.post("/info/contact-us", {"name": "Ana\nCruz", "email": "ana@example.com", "message": "How do I vote?"})
    assert r.status_code == 303 and SENT[-1][1] == "Website inquiry from Ana Cruz" and "ana@example.com" in SENT[-1][2]


def test_faq_page(browser):
    r = browser.get("/info/faq")
    assert r.status_code == 200 and 'class="pvf-toc"' in r.text and r.text.count("<details>") >= 15
    assert "buy.stripe.com" not in r.text  # old manual-boost links are gone


def test_commissions_page_matches_rate_sheet(browser):
    r = browser.get("/commissions")
    assert r.status_code == 200
    html = r.text
    # rows in rate-sheet order (Commissions.png), USD first
    order = [html.index(f'<td class="font-semibold">{c}</td>') for c in ("USD", "AUD", "SGD", "PHP", "VND", "ZMW")]
    assert order == sorted(order)
    assert "Philippine Peso" in html and "0.0008" in html and "0.001<" in html and "0.05<" in html
    assert "11,672.41" in html and "3,903.82" in html and "25,988.50" in html
    assert "70%</a>" in html
    assert "USD 1.40" in html and "USD 140.00" in html  # 70% of the $2 and $200 USD boost packs
    r = browser.get("/commissions?currency=php")
    assert "PHP 700.00" in r.text and "PHP 7,000.00" in r.text  # 70% of PHP 1,000 and 10,000
    assert browser.get("/commissions?currency=XXX").status_code == 200  # unknown -> USD


def test_commissions_rates_follow_admin_edits(browser, db):
    from app.models import VotingCurrencyCommission
    c = db.scalar(select(VotingCurrencyCommission).where(VotingCurrencyCommission.currency_code == "USD"))
    c.premium_commission = Decimal("1.25")
    db.commit()
    assert "1.25" in browser.get("/commissions").text


def test_no_commissions_subdomain(browser):
    """PH has no public commissions host: any Host gets the normal site."""
    r = browser.get("/", headers={"Host": "commissions.pageantvote.com"})
    assert r.status_code == 200 and "Commission per currency" not in r.text

def test_commissions_skip_unsellable_boost_packs(browser, db):
    db.add(Package(code="PV-BOOST100", name="Boost Votes - Bronze", price=Decimal("20"), validity=100))
    db.commit()
    assert "BOOST100" not in browser.get("/commissions").text


# ---------------------------------------------------------------- reCAPTCHA Enterprise

@pytest.fixture
def recaptcha_on(monkeypatch):
    """Turns reCAPTCHA on and answers assessments from a table: token -> (valid, action, score), or None = Google down."""
    from app.config import settings
    from app.services import captcha
    monkeypatch.setattr(settings, "recaptcha_site_key", "site-key")
    monkeypatch.setattr(settings, "recaptcha_project_id", "proj")
    monkeypatch.setattr(settings, "recaptcha_api_key", "api-key")
    answers = {"good": (True, "LOGIN", 0.9), "bot": (True, "LOGIN", 0.1), "reset": (True, "PASSWORD_RESET", 0.9),
               "wrong-action": (True, "VOTE", 0.9), "expired": (False, "", 0.0), "google-down": None}
    calls = []

    async def fake_assess(token, action, ip, ua):
        calls.append((token, action))
        a = answers.get(token, (False, "", 0.0))
        if a is None:
            return None
        valid, act, score = a
        return {"tokenProperties": {"valid": valid, "action": act, "invalidReason": "" if valid else "EXPIRED"},
                "riskAnalysis": {"score": score}}

    monkeypatch.setattr(captcha, "assess", fake_assess)
    return calls


def test_recaptcha_script_and_form_markers(browser, recaptcha_on):
    html = browser.get("/login").text
    assert "recaptcha/enterprise.js?render=site-key" in html and 'data-recaptcha="LOGIN"' in html
    assert 'data-recaptcha="PASSWORD_RESET"' in browser.get("/forgot").text


def test_recaptcha_guards_login(browser, db, recaptcha_on):
    make_user(db, "cap@example.com")
    creds = {"email": "cap@example.com", "password": "password123"}
    for token in ("", "bot", "wrong-action", "expired"):
        r = browser.post("/auth/email", {**creds, "recaptcha_token": token}, headers={"Accept": "application/json"})
        assert r.status_code == 400 and "robot" in r.json()["error"], token
    assert ("good", "LOGIN") not in recaptcha_on
    r = browser.post("/auth/email", {**creds, "recaptcha_token": "good"}, headers={"Accept": "application/json"})
    assert r.status_code == 200 and r.json()["ok"]
    # if Google can't be reached, people can still log in
    r = browser.post("/login", {**creds, "recaptcha_token": "google-down"})
    assert r.status_code == 303


def test_recaptcha_guards_signup_and_reset(browser, db, recaptcha_on):
    r = browser.post("/register", {"first_name": "Ana", "last_name": "Cruz", "email": "bot@example.com",
                                   "password": "password123", "password_confirmation": "password123",
                                   "recaptcha_token": "bot"})
    assert r.status_code == 400 and "robot" in r.text
    make_user(db, "r2@example.com")
    r = browser.post("/forgot", {"email": "r2@example.com", "recaptcha_token": "good"})  # LOGIN token: wrong action
    assert r.status_code == 400 and not SENT
    browser.post("/forgot", {"email": "r2@example.com", "recaptcha_token": "reset"})
    assert SENT and SENT[-1][0] == "r2@example.com"


def test_account_tab_detail_popups(browser, db):
    """Account tab: vote counts and premium user counts open detail popups."""
    from app.models import TxKind
    org = make_user(db, "org@example.com")
    fan = make_user(db, "fan@example.com")
    make_user(db, "stranger@example.com")
    p, (ana, bea, gone) = make_pageant(db, org)
    gone.deleted = True   # deleted contestant: still listed and still earns the organizer
    bea.gender = Gender.male   # popup lists male candidates (with subtotal) before female
    pkg = db.scalar(select(Package).where(Package.code.like("PV-USD-%")))
    tx = Transaction(reference="ref-1", kind=TxKind.boost, status=TxStatus.completed, user_id=fan.id, package_id=pkg.id,
                     pageant_id=p.id, contestant_id=ana.id, price=Decimal("5"), currency="USD", quantity=10,
                     payment_method="paypal", charge_amount=Decimal("5.50"), charge_currency="USD", txn_id="PAYID-123",
                     completed_at=utcnow())
    db.add(tx)
    db.flush()
    db.add_all([Vote(contestant_id=ana.id, user_id=fan.id, bought=True, quantity=10, transaction_id=tx.id),
                Vote(contestant_id=ana.id, user_id=fan.id, quantity=3), Vote(contestant_id=bea.id, user_id=fan.id, quantity=2),
                Vote(contestant_id=gone.id, user_id=fan.id, quantity=4),
                UserPremium(user_id=fan.id, pageant_id=p.id, commission=True, txn_ids=["PREM-9"],
                            valid_until=utcnow().date() + timedelta(days=30))])
    db.commit()
    browser.login("org@example.com", "password123")
    page = browser.get(f"/users/{org.id}/account").text
    assert ">Account</a>" in page and ">Earnings</a>" not in page
    assert "acct-wide" in page and 'class="acct-name' in page   # Account tab: wider page, one-line pageant names
    assert f'hx-get="/users/{org.id}/account/{p.id}/boosts"' in page
    r = browser.get(f"/users/{org.id}/account/{p.id}/votes")
    assert r.status_code == 200 and "Regular votes" in r.text and ">9<" in r.text and ">10<" in r.text and ">19<" in r.text
    assert f'href="/pageants/{p.id}/contestants/{ana.id}"' in r.text
    t = r.text
    assert t.index("Male candidates") < t.index(f"contestants/{bea.id}") < t.index("Male total") \
        < t.index("Female candidates") < t.index(f"contestants/{ana.id}") < t.index("Female total")
    assert f"Candidate #{gone.id}" in r.text and f'contestants/{gone.id}"' not in r.text   # organizer: no link
    assert wallet.summary(db, p)["reg_votes"] == 9
    r = browser.get(f"/users/{org.id}/account/{p.id}/boosts").text
    assert "PAYID-123" in r and "Ana" in r and "Total payments" in r and "USD 5.00" in r
    r = browser.get(f"/users/{org.id}/account/{p.id}/premium").text
    assert fan.name in r and "PREM-9" in r and "Active" in r
    assert "No free premium users" in browser.get(f"/users/{org.id}/account/{p.id}/free-premium").text
    assert browser.get(f"/users/{org.id}/account/{p.id}/nope").status_code == 404
    browser.post("/logout")
    browser.login("stranger@example.com", "password123")
    assert browser.get(f"/users/{org.id}/account/{p.id}/boosts").status_code == 404


def test_staff_remove_bonus(browser, db):
    """Staff can take back bonus credits; the balance drops, the wallet log goes, and it is logged on the user."""
    from app.models import Activity, Bonus, WalletLog
    org = make_user(db, "org@example.com")
    make_user(db, "boss@example.com", role=Role.admin)
    b = Bonus(user_id=org.id, amount=Decimal("212.17"), notes="Adjustment")
    db.add(b)
    db.flush()
    wallet.ledger_add(db, org.id, b.amount, b.notes, b)
    db.commit()
    bid = b.id
    assert wallet.balance(db, org.id) == Decimal("212.17")
    browser.login("org@example.com", "password123")
    assert "/bonuses/" not in browser.get(f"/users/{org.id}/account").text            # organizer: no Remove button
    assert browser.post(f"/users/{org.id}/bonuses/{bid}/remove").status_code in (403, 404)
    browser.post("/logout")
    browser.login("boss@example.com", "password123")
    assert f"/users/{org.id}/bonuses/{bid}/remove" in browser.get(f"/users/{org.id}/account").text
    assert browser.post(f"/users/{org.id + 999}/bonuses/{bid}/remove").status_code == 404   # wrong user
    r = browser.post(f"/users/{org.id}/bonuses/{bid}/remove")
    assert r.status_code == 303
    db.expire_all()
    assert db.get(Bonus, bid) is None and wallet.balance(db, org.id) == 0
    assert not db.scalars(select(WalletLog).where(WalletLog.resource_type == "Bonus")).all()
    a = db.scalar(select(Activity).where(Activity.action == "removed_bonus"))
    assert a.resource_id == org.id and a.old_val["amount"] == "212.17"


def test_account_share_pct_staff_only_with_history(browser, db):
    """Account % column (Vantle parity): staff change a pageant's organizer share; profit follows it, every change
    is logged and listed in the popup; organizers see the % but can't open or change it."""
    from app.models import Activity, TxKind
    org = make_user(db, "org@example.com")
    staff = make_user(db, "boss@example.com", role=Role.admin)
    fan = make_user(db, "fan@example.com")
    p, (ana, _, _) = make_pageant(db, org)
    pkg = db.scalar(select(Package).where(Package.code.like("PV-USD-%")))
    tx = Transaction(reference="ref-s", kind=TxKind.boost, status=TxStatus.completed, user_id=fan.id, package_id=pkg.id,
                     pageant_id=p.id, contestant_id=ana.id, price=Decimal("10"), currency="USD", quantity=10,
                     payment_method="paypal", charge_amount=Decimal("10"), charge_currency="USD", completed_at=utcnow())
    db.add(tx)
    db.flush()
    db.add(Vote(contestant_id=ana.id, user_id=fan.id, bought=True, quantity=10, transaction_id=tx.id))
    db.commit()
    assert wallet.summary(db, p)["boost_votes_profit"] == Decimal("7")   # default 70%

    browser.login("org@example.com", "password123")
    page = browser.get(f"/users/{org.id}/account").text
    assert ">70%<" in page and f"/account/{p.id}/share" not in page
    assert browser.get(f"/users/{org.id}/account/{p.id}/share").status_code == 404
    assert browser.post(f"/users/{org.id}/account/{p.id}/share", {"pct": "100"}).status_code == 404
    browser.post("/logout")

    browser.login("boss@example.com", "password123")
    assert f'hx-get="/users/{org.id}/account/{p.id}/share"' in browser.get(f"/users/{org.id}/account").text
    assert "No changes yet" in browser.get(f"/users/{org.id}/account/{p.id}/share").text
    for bad in ("101", "abc", "-5", "50.123", ""):
        browser.post(f"/users/{org.id}/account/{p.id}/share", {"pct": bad})
    db.expire_all()
    assert db.get(Pageant, p.id).share_pct == Decimal("70")
    r = browser.post(f"/users/{org.id}/account/{p.id}/share", {"pct": "62.5%"})
    assert r.status_code == 303
    browser.post(f"/users/{org.id}/account/{p.id}/share", {"pct": "62.50"})   # same value: not logged again
    browser.post(f"/pageants/{p.id}/disable-profit")
    db.expire_all()
    p = db.get(Pageant, p.id)
    assert p.share_pct == Decimal("62.5") and wallet.summary(db, p)["boost_votes_profit"] == Decimal("6.25")
    logs = db.scalars(select(Activity).where(Activity.resource_type == "Pageant", Activity.resource_id == p.id,
                                             Activity.action == "share_pct")).all()
    assert len(logs) == 1 and logs[0].user_id == staff.id and logs[0].new_val == {"share_pct": "62.5%"}
    h = browser.get(f"/users/{org.id}/account/{p.id}/share").text
    assert "70% → 62.5%" in h and "Excluded from calculations" in h and staff.name in h
    assert 'value="62.5"' in h
    assert ">62.5%<" in browser.get(f"/users/{org.id}/account").text


def test_account_sponsorship(browser, db):
    """Staff add sponsorship money in the % popup: it goes to the organizer's balance, never into the pageant's
    boost profit, and can be removed; organizers see it but can't add it."""
    from app.constants import CURRENCY_SYMBOL, SITE_CURRENCY
    from app.models import Activity, Bonus
    org = make_user(db, "org@example.com")
    make_user(db, "boss@example.com", role=Role.admin)
    p, _ = make_pageant(db, org, currency=SITE_CURRENCY)
    url = f"/users/{org.id}/account/{p.id}/sponsorship"

    browser.login("org@example.com", "password123")
    assert browser.post(url, {"amount": "100"}).status_code == 404
    browser.post("/logout")

    browser.login("boss@example.com", "password123")
    popup = browser.get(f"/users/{org.id}/account/{p.id}/share").text
    assert f'action="{url}"' in popup and f"Amount ({SITE_CURRENCY})" in popup
    for amount in ("", "0", "-5", "abc", "1.234", "NaN"):
        browser.post(url, {"amount": amount})
    db.expire_all()
    assert not db.scalars(select(Bonus)).all()

    assert browser.post(url, {"amount": "5,000.50"}).status_code == 303
    browser.post(url, {"amount": "100"})
    db.expire_all()
    p = db.get(Pageant, p.id)
    assert wallet.balance(db, org.id) == wallet.wallet_amount(db, org.id) == Decimal("5100.50")
    assert wallet.summary(db, p)["total_profit"] == 0
    popup = browser.get(f"/users/{org.id}/account/{p.id}/share").text
    assert "Sponsorship added" in popup and f"{CURRENCY_SYMBOL}5,000.50" in popup

    browser.post("/logout")
    browser.login("org@example.com", "password123")
    page = browser.get(f"/users/{org.id}/account").text
    assert f"+ {SITE_CURRENCY} 5,100.50 sponsorship" in page and "/bonuses/" not in page
    browser.post("/logout")

    browser.login("boss@example.com", "password123")
    b = db.scalar(select(Bonus).where(Bonus.amount == 100))
    browser.post(f"/users/{org.id}/bonuses/{b.id}/remove")
    db.expire_all()
    assert wallet.balance(db, org.id) == Decimal("5000.50")
    assert db.scalar(select(Activity).where(Activity.action == "removed_sponsorship")).resource_id == p.id
    assert "Sponsorship removed" in browser.get(f"/users/{org.id}/account/{p.id}/share").text


# ------------------------------------------------------------------ Facebook page link + like prompt

def test_facebook_page_url_normalizes_pasted_links():
    from app.services.pageants import facebook_page_url as fb
    assert fb("") is None and fb("   ") is None
    assert fb("https://www.facebook.com/MissPH") == "https://www.facebook.com/MissPH"
    assert fb("facebook.com/MissPH/posts/123?ref=share#x") == "https://www.facebook.com/MissPH"
    assert fb("https://m.facebook.com/profile.php?id=100090&mibextid=abc") == "https://www.facebook.com/profile.php?id=100090"
    assert fb("fb.com/MissPH") == "https://www.facebook.com/MissPH"
    assert fb("@MissPH") == fb("MissPH") == "https://www.facebook.com/MissPH"
    for bad in ("https://instagram.com/MissPH", "https://www.facebook.com/", "facebook.com/sharer/sharer.php?u=x",
                "https://www.facebook.com/profile.php", "javascript:alert(1)"):
        try:
            fb(bad)
        except ValueError:
            continue
        raise AssertionError(bad)


def test_pageant_facebook_link_saved_and_vote_prompt_shown(browser, db):
    make_user(db, "fborg@example.com")
    browser.login("fborg@example.com", "password123")
    base = {"name": "FB Pageant", "voting_currency": "PHP", "timezone": "tanzania_gmt_plus_8", "category": "female_only",
            "voting_start": "2020-01-01T08:00", "voting_end": "2099-12-31T20:00", "allow_free_votes": "1"}
    r = browser.post("/pageants/new", {**base, "fb_button": "https://instagram.com/nope"})
    assert r.status_code == 400 and "Facebook page URL" in r.text
    r = browser.post("/pageants/new", {**base, "fb_button": "m.facebook.com/FBPageant/?ref=bookmarks"})
    assert r.status_code == 303
    p = db.scalar(select(Pageant).where(Pageant.name == "FB Pageant"))
    assert p.fb_button == "https://www.facebook.com/FBPageant"
    assert browser.post(f"/pageants/{p.id}/contestants/new", {"number": "1", "name": "Bea"}).status_code == 303
    assert browser.post(f"/pageants/{p.id}/publish").status_code == 303
    c = db.scalar(select(Contestant).where(Contestant.pageant_id == p.id))
    r = browser.get(f"/pageants/{p.id}/contestants/{c.id}")
    assert 'id="fb-like-modal"' in r.text and "&tabs=&" in r.text and "timeline" not in r.text
    assert 'href="https://www.facebook.com/FBPageant"' in r.text
    assert "data-fb-thanks" not in r.text                     # not before voting...
    r = browser.get(f"/pageants/{p.id}/contestants/{c.id}?voted=true")
    assert 'data-fb-thanks="#fb-like-modal"' in r.text        # ...but right after a vote is counted
    browser.post("/logout")


# ------------------------------------------------------------------ PayPal Smart Buttons (gateway mocked)

@pytest.fixture
def fake_gateway(monkeypatch):
    """Stands in for pay.pageantvote.com: records requests, answers like the gateway's README."""
    import httpx
    calls = []

    def handler(req: httpx.Request):
        body = json.loads(req.content) if req.content else None
        calls.append((req.method, req.url.path, body))
        if req.url.path == "/v1/providers/paypal/sdk":
            return httpx.Response(200, json={"provider": "paypal", "client_id": "sb-client-id"})
        if req.url.path == "/v1/payments" and req.method == "POST":
            return httpx.Response(201, json={"id": "pay_123", "status": "created", "checkout_url": "https://pay.test/pay/pay_123"})
        if req.url.path == "/v1/payments/pay_123/sdk-order":
            return httpx.Response(200, json={"id": "pay_123", "status": "pending", "order_id": "5O190127TN364715T",
                                             "checkout_url": "https://pay.test/pay/pay_123"})
        return httpx.Response(404)

    monkeypatch.setattr(settings, "gateway_url", "https://pay.test")
    monkeypatch.setattr(payments, "_client", lambda: httpx.Client(base_url="https://pay.test", transport=httpx.MockTransport(handler)))
    monkeypatch.setitem(payments._paypal_sdk, "at", -1e9)
    return calls


def test_paypal_smart_buttons(browser, db, fake_gateway):
    org = make_user(db, "org@example.com")
    p, (ana, *_r) = make_pageant(db, org)
    r = browser.get(f"/payment/methods?pageant_id={p.id}&package=PV-USD-50&uid=boost-modal&currency=EUR")
    assert 'data-paypal-slot data-client-id="sb-client-id" data-currency="EUR"' in r.text

    r = browser.post("/checkout/paypal-order", {"pageant_id": p.id, "contestant_id": ana.id, "package": "PV-USD-50",
                                                "method": "paypal", "currency": "EUR"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["order_id"] == "5O190127TN364715T" and j["return_url"] == f"/payment/return/{j['reference']}"
    tx = db.scalar(select(Transaction).where(Transaction.reference == j["reference"]))
    assert tx.gateway_payment_id == "pay_123" and tx.payment_method == "paypal" and tx.charge_currency == "EUR"
    created = next(b for m, path, b in fake_gateway if path == "/v1/payments")
    assert created["provider"] is None and created["currency"] == "EUR"   # no redirect order: the buttons make their own
    # The gateway ledger's Org %: price before fees and the pageant's share (default 70%)
    assert created["metadata"]["org_pct"] == "70"
    assert created["metadata"]["list_price"] == str(tx.charge_amount - tx.processing_fee)
    assert ("POST", "/v1/payments/pay_123/sdk-order", {"provider": "paypal"}) in fake_gateway

    # Same checks as /checkout: other methods and premium-without-login are refused as JSON.
    r = browser.post("/checkout/paypal-order", {"pageant_id": p.id, "contestant_id": ana.id, "package": "PV-USD-50", "method": "stripe"})
    assert r.status_code == 400 and "PayPal" in r.json()["error"]
    r = browser.post("/checkout/paypal-order", {"pageant_id": p.id, "package": "PR-USD", "method": "paypal"})
    assert r.status_code == 400 and r.json()["redirect"].startswith("/login")


def test_paypal_buttons_hidden_without_gateway(browser, db):
    org = make_user(db, "org@example.com")
    p, (ana, *_r) = make_pageant(db, org)
    r = browser.get(f"/payment/methods?pageant_id={p.id}&package=PV-USD-50&uid=boost-modal")
    assert "data-paypal-slot" not in r.text                  # simulator: plain "Continue to payment" only
    r = browser.post("/checkout/paypal-order", {"pageant_id": p.id, "contestant_id": ana.id, "package": "PV-USD-50", "method": "paypal"})
    assert r.status_code == 400


def test_ph_login_options(browser, db, monkeypatch):
    """PH launch: Facebook works; Gmail and email are shown greyed out and refused by the server.
    Staff can still sign in with a password at /login?staff=1."""
    from app.config import settings
    monkeypatch.setattr(settings, "email_login", False)
    monkeypatch.setattr(settings, "google_login", False)
    make_user(db, "voter@example.com")
    make_user(db, "boss@example.com", role=Role.admin)
    page = browser.get("/login").text
    assert 'href="/auth/facebook' in page and 'href="/auth/google' not in page
    assert page.count("Coming soon</small>") == 2 * page.count("pv-login-title\"") and 'action="/auth/email"' not in page and "Forgot password" not in page
    r = browser.get("/auth/google", follow_redirects=False)
    assert r.status_code in (303, 404) and "google.com" not in r.headers.get("location", "")
    r = browser.post("/auth/email", {"email": "voter@example.com", "password": "password123"}, headers={"accept": "application/json"})
    assert r.status_code == 400 and "coming soon" in r.json()["error"]
    r = browser.post("/auth/email", {"email": "new@example.com", "password": "password123"}, headers={"accept": "application/json"})
    assert r.status_code == 400 and db.scalar(select(User).where(User.email == "new@example.com")) is None
    assert browser.post("/login", {"email": "voter@example.com", "password": "password123"}).status_code == 400
    assert "coming soon" in browser.post("/register", {"email": "x@example.com"}).text
    assert "coming soon" in browser.post("/forgot", {"email": "voter@example.com"}).text
    staff_page = browser.get("/login?staff=1").text
    assert 'action="/auth/email"' in staff_page and "Staff sign-in" in staff_page
    browser.login("boss@example.com", "password123")


def test_site_health_admins_only(browser, db, monkeypatch):
    from app.services import health
    monkeypatch.setattr(health, "outside", lambda: [{"name": "new.pageantvoteph.com", "ok": True, "code": 200, "ms": 12}])
    health._cache.clear()
    make_user(db, "member@example.com")
    make_user(db, "admin@example.com", role=Role.admin)
    browser.login("member@example.com", "password123")
    assert "Site Health" not in browser.get("/manage/users").text
    assert browser.get("/manage/health").status_code == 403
    assert browser.get("/manage/health.json").status_code == 403
    browser.post("/logout")
    browser.login("admin@example.com", "password123")
    assert "/manage/health" in browser.get("/manage/users").text
    r = browser.get("/manage/health")
    assert r.status_code == 200 and "Site Health" in r.text
    d = browser.get("/manage/health.json").json()
    assert d["server"]["database_ok"] is True and d["server"]["records"]["users"] == 2
    assert d["disk"]["total"] > 0 and d["services"][0]["ok"] is True
    # PH: the old photos server is one of the checked services
    assert any(name.startswith("Old photos server") for _f, name, *_ in health._targets())


def test_tazapay_needs_name_and_email_when_logged_out(browser, db):
    """Tazapay (on for PH since 2026-12-04): a logged-out voter must give a name and email, as on pageantvote.com.
    The fields sit in the Boost window, hidden until Tazapay is picked."""
    org = make_user(db, "org@example.com")
    p, (ana, *_r) = make_pageant(db, org, currency="PHP")
    r = browser.get(f"/pageants/{p.id}/contestants/{ana.id}")
    assert "data-tazapay-fields hidden" in r.text and 'name="payer_name"' in r.text and 'name="email"' in r.text
    for extra in ({}, {"payer_name": "Juan Dela Cruz"}, {"email": "juan@example.com"}):
        _checkout(browser, p, ana, "PV-PHP-20", method="tazapay", **extra)
        assert not db.scalar(select(Transaction).where(Transaction.payment_method == "tazapay"))
    _checkout(browser, p, ana, "PV-PHP-20", method="tazapay", payer_name="Juan Dela Cruz", email="juan@example.com")
    tx = db.scalar(select(Transaction).where(Transaction.payment_method == "tazapay"))
    assert tx.email == "juan@example.com" and tx.info["payer_name"] == "Juan Dela Cruz"


def test_congratulations_winner_infograph(browser, db):
    """winner_new follows the organizer's sample: stacked pageant name, winner photo in the frame, name and votes."""
    from app.services.infograph_title import winner_title_lines
    tl = winner_title_lines("Miss Glamour Queen SA 2026")
    assert (tl["first"], tl["big"], tl["last"]) == ("Miss", ["Glamour Queen SA"], "2026")
    assert len(winner_title_lines("Mr and Miss Supreme International Ambassador of Culture and Tourism 2026")["big"]) == 2
    org = make_user(db, "org@example.com")
    p, (ana, *_rest) = make_pageant(db, org, category=Category.female_only)
    ana.votes_count = 1868
    db.commit()
    browser.login("org@example.com", "password123")
    r = browser.get(f"/pageants/{p.id}/infograph/render?category=winner_new")
    assert r.status_code == 200 and 'class="wn"' in r.text and "1,868 votes" in r.text and ana.name in r.text
    page = browser.get(f"/pageants/{p.id}/infograph?category=winner_new").text
    assert "WINNER OF ONLINE VOTING" not in page and 'name="timestamp_color"' not in page
    page = browser.get(f"/pageants/{p.id}/infograph?category=winner_new&background=9").text
    assert "title_color=%231f1a12" in page       # light background: dark text
    assert page.count('type="radio" name="background"') == 10 and 'value="9" aria-label="Background 9" checked' in page


def test_infograph_video_votes_and_photo_options(browser, db):
    """Image/Video, hide votes, photo zoom and position work on every design and survive bad values."""
    org = make_user(db, "org@example.com")
    p, (ana, *_rest) = make_pageant(db, org, category=Category.female_only)
    ana.votes_count = 1868
    db.commit()
    browser.login("org@example.com", "password123")
    url = f"/pageants/{p.id}/infograph"
    for cat in ("top_contestants", "top_cat_new", "winner", "winner_new", "top10_a", "top10_b", "top5_a", "top5_b"):
        shown = browser.get(f"{url}/render?category={cat}").text
        assert ("1,868" in shown or "1868" in shown) and "igPhotos(100, 0)" in shown and "igMotion.start" not in shown, cat
        r = browser.get(f"{url}/render?category={cat}&votes=0&zoom=130&shift=-10&format=mp4").text
        assert "1,868" not in r and "1868" not in r and "igPhotos(130, -10)" in r and "igMotion.start" in r, cat
        r = browser.get(f"{url}/render?category={cat}&zoom=abc&shift=999")
        assert r.status_code == 200 and "igPhotos(100, 60)" in r.text, cat
    page = browser.get(f"{url}?category=top5_b&format=mp4&votes=0&zoom=45").text
    assert "Download MP4" in page and 'name="zoom" id="ig-zoom" min="45"' in page and "votes=0&amp;zoom=45" in page
    p.show_votes = False  # hidden from the public: the image hides them too unless the organizer says otherwise
    db.commit()
    assert "1,868" not in browser.get(f"{url}/render?category=top5_a").text
    assert "1,868" in browser.get(f"{url}/render?category=top5_a&votes=1").text


def test_top5_male_female_infograph_follows_design(browser, db):
    """Two men and two women on top (2-1-1-2), ranks 3-5 in the bars, as in "Top 5 Male & Female Contestants.jpg"."""
    org = make_user(db, "org@example.com")
    p, cs = make_pageant(db, org, category=Category.male_and_female)
    for i, c in enumerate(cs):
        c.votes_count = 1000 + i
    db.commit()
    browser.login("org@example.com", "password123")
    page = browser.get(f"/pageants/{p.id}/infograph?category=top_all_new").text
    assert 'value="2" aria-label="Background 2" checked' in page and "thumbs/top5/2.jpg" in page
    r = browser.get(f"/pageants/{p.id}/infograph/render?category=top_all_new&background=2").text
    assert 'class="t9 t5"' in r and "infograph/top5/2.jpg" in r and "RANK 1" in r and "VOTING UPDATE" in r
    assert all(f"1,00{i}" in r for i in range(len(cs)))
    hidden = browser.get(f"/pageants/{p.id}/infograph/render?category=top_all_new&background=1&votes=0").text
    assert "1,000" not in hidden and "infograph/blank/1.jpg" in hidden
