"""Free votes, boost/premium checkout, direct deposit, gateway return + callback, dev simulator."""
from __future__ import annotations

import logging

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models import Contestant, GatewayEvent, Package, Transaction, TxStatus, User
from ..security import current_user, require_user
from ..services import captcha, fx, mail, payments
from ..services import deposits, store, voting
from ..web import flash, redirect, render
from .auth import _norm_email
from .public import get_visible_pageant

router = APIRouter()
log = logging.getLogger("pageantvote.payments")


def _ua(request: Request) -> tuple[str | None, str | None]:
    ua = request.headers.get("user-agent", "")
    platform = next((p for p in ("Android", "iPhone", "iPad", "Windows", "Macintosh", "Linux") if p in ua), "Other")
    browser = next((b for b in ("Edg", "OPR", "Chrome", "Firefox", "Safari") if b in ua), "Other")
    return platform, {"Edg": "Edge", "OPR": "Opera"}.get(browser, browser)


def _contestant_url(p_id: int, c_id: int | None, ref: str | None = None) -> str:
    base = f"/pageants/{p_id}/contestants/{c_id}" if c_id else f"/pageants/{p_id}"
    return f"{base}?tx={ref}" if ref else base


@router.post("/pageants/{pageant_id:int}/contestants/{contestant_id:int}/vote")
async def free_vote(pageant_id: int, contestant_id: int, request: Request, db: Session = Depends(get_db),
                    user: User = Depends(require_user)):
    p = get_visible_pageant(db, pageant_id, user)
    c = next((x for x in p.contestants if x.id == contestant_id and not x.deleted), None)
    if not c:
        raise HTTPException(404)
    ip = request.client.host if request.client else None
    # Every vote form carries a token, but Google is only asked (and billed) when this IP voted in the last 5 hours.
    captcha_ok = None
    if captcha.enabled() and voting.ip_recently_voted(db, ip):
        captcha_ok = await captcha.verify(request, captcha.VOTE)
    platform, browser = _ua(request)
    res = voting.cast_free_vote(db, user, c, ip, platform, browser, captcha_ok)
    url = _contestant_url(p.id, c.id) + ("?voted=true" if res.ok else "")
    if request.headers.get("hx-request"):
        # The Vote button (htmx) gets the updated page in this same response (it keeps only #vote-panel and the
        # flash). A redirect made the browser ask again, and every request to the Berlin server from far away costs
        # up to a second (2026-12-12). The page reads ?voted=true, so it is given that query string.
        from .public import contestant_show
        if res.message:
            flash(request, res.message, res.level)
        scope = dict(request.scope, query_string=b"voted=true" if res.ok else b"")
        return contestant_show(p.id, c.id, Request(scope, request.receive), db=db, user=user)
    return redirect(url, request, res.message, res.level) if res.message else redirect(url)


class _Stop(Exception):
    """Checkout can't go ahead: send the payer to `url` (with an optional flash message)."""
    def __init__(self, url: str, message: str | None = None):
        super().__init__(message or "")
        self.url, self.message = url, message


def _new_tx(form, request: Request, db: Session, user: User | None) -> tuple[Transaction, str]:
    """Validates the Boost/premium window and creates the pending transaction. Returns it and the page to go back to."""
    p = get_visible_pageant(db, int(form.get("pageant_id") or 0), user)
    cid = int(form.get("contestant_id") or 0) or None
    c = db.get(Contestant, cid) if cid else None
    if c and (c.pageant_id != p.id or c.deleted):
        raise HTTPException(404)
    pkg = db.scalar(select(Package).where(Package.code == str(form.get("package", ""))))
    method = str(form.get("method", ""))
    back_url = _contestant_url(p.id, c.id if c else None)
    if not pkg:
        raise _Stop(back_url, "Please choose a package.")
    if user and user.blocked:
        raise _Stop(back_url, "Your account has been blocked, so you can't vote.")
    if store.blocked_ip(db, request.client.host if request.client else None):
        raise _Stop(back_url)
    if pkg.is_premium and not user:
        raise _Stop(f"/login?next={back_url}", "You should login to avail premium membership!")
    # Only Tazapay asks for details up front (legal name + email). PayPal and Stripe collect the email on their
    # own page, and direct deposit asks for it on its form.
    email = user.email if user and user.email else None
    payer_name = None
    if method == "tazapay":
        payer_name = " ".join(str(form.get("payer_name", "")).split())[:120] or None
        email = email or _norm_email(str(form.get("email", "")))
        if not payer_name:
            raise _Stop(back_url, "Please enter your full name as written on your valid ID.")
        if not email:
            raise _Stop(back_url, "Please enter a valid email address.")
        if user and not user.email:
            user.email = email
    if method == "deposit":
        if not store.pageant_method_enabled(db, p, "deposit"):
            raise _Stop(back_url, "Direct deposit isn't available for this pageant.")
        q = f"package={pkg.code}&pageant_id={p.id}" + (f"&email={email}" if email else "") + (f"&contestant_id={c.id}" if c else "")
        raise _Stop(f"/payment/deposit?{q}")
    try:
        tx = payments.create_transaction(db, user=user, email=email, pageant=p, contestant=c, pkg=pkg, method=method,
                                         want=fx.normalize(str(form.get("currency", ""))), payer_name=payer_name)
    except payments.CheckoutError as e:
        db.rollback()
        raise _Stop(back_url, str(e)) from e
    return tx, back_url


@router.post("/checkout")
async def checkout(request: Request, db: Session = Depends(get_db), user: User | None = Depends(current_user)):
    form = await request.form()
    try:
        tx, back_url = _new_tx(form, request, db, user)
    except _Stop as s:
        return redirect(s.url, request, s.message, "alert") if s.message else redirect(s.url)
    try:
        url = payments.start_checkout(db, tx)
    except payments.CheckoutError as e:
        db.rollback()
        return redirect(back_url, request, str(e), "alert")
    return redirect(url)


@router.post("/checkout/paypal-order")
async def paypal_order(request: Request, db: Session = Depends(get_db), user: User | None = Depends(current_user)):
    """PayPal Smart Buttons' createOrder: same checks as /checkout, answers with the PayPal order id (JSON)."""
    form = await request.form()
    if str(form.get("method", "")) != "paypal":
        return JSONResponse({"error": "Choose PayPal to use these buttons."}, 400)
    try:
        tx, _ = _new_tx(form, request, db, user)
    except _Stop as s:
        login = s.url.startswith("/login")
        return JSONResponse({"error": s.message or "We couldn't start the payment.",
                             **({"redirect": s.url} if login else {})}, 400)
    try:
        order_id = payments.start_paypal_order(db, tx)
    except payments.CheckoutError as e:
        db.rollback()
        return JSONResponse({"error": str(e)}, 400)
    return {"order_id": order_id, "reference": tx.reference, "return_url": f"/payment/return/{tx.reference}"}


# ---------------------------------------------------------------- gateway round trip

def _tx(db: Session, ref: str) -> Transaction:
    tx = db.scalar(select(Transaction).where(Transaction.reference == ref))
    if not tx:
        raise HTTPException(404)
    return tx


@router.get("/payment/return/{ref}")
def payment_return(ref: str, request: Request, db: Session = Depends(get_db)):
    """The payer's browser coming back. Only a hint: we re-check with the gateway before trusting it."""
    tx = _tx(db, ref)
    payments.sync(db, tx)
    db.refresh(tx)
    return redirect(_contestant_url(tx.pageant_id, tx.contestant_id, tx.reference))


@router.get("/payment/cancel/{ref}")
def payment_cancel(ref: str, request: Request, db: Session = Depends(get_db)):
    tx = _tx(db, ref)
    payments.sync(db, tx)
    db.refresh(tx)
    if tx.status in (TxStatus.pending, TxStatus.processing):
        payments.mark_failed(db, tx, canceled=True)
    return redirect(_contestant_url(tx.pageant_id, tx.contestant_id), request, "Payment canceled.", "alert")


@router.get("/payment/status/{ref}")
def payment_status(ref: str, db: Session = Depends(get_db)):
    tx = _tx(db, ref)
    if tx.status in (TxStatus.pending, TxStatus.processing):
        payments.sync(db, tx)
        db.refresh(tx)
    return {"reference": tx.reference, "status": tx.status.value}


@router.post("/api/payments/callback")
async def gateway_callback(request: Request, db: Session = Depends(get_db)):
    raw = await request.body()
    event = payments.verify_callback(raw, request.headers.get("x-pv-signature", ""))
    if event is None:
        return JSONResponse({"error": "bad signature"}, status_code=400)
    try:
        db.add(GatewayEvent(id=event["id"], type=event.get("type", ""), payload=event))
        db.commit()
    except IntegrityError:
        db.rollback()
        return {"ok": True, "duplicate": True}
    data = event.get("data") or {}
    tx = db.scalar(select(Transaction).where(Transaction.reference == data.get("reference")))
    if not tx:
        log.warning("callback for unknown reference %s", data.get("reference"))
        return {"ok": True, "unknown": True}
    if not tx.gateway_payment_id:
        tx.gateway_payment_id = data.get("id")
    payments.apply_gateway_status(db, tx, data.get("status", ""), data)
    return {"ok": True}


# ---------------------------------------------------------------- dev payment simulator

@router.get("/payment/simulate/{ref}")
def simulate_page(ref: str, request: Request, db: Session = Depends(get_db), user=Depends(current_user)):
    if not settings.payments_simulated or settings.is_production:
        raise HTTPException(404)
    tx = _tx(db, ref)
    return render(request, "checkout/simulate.html", {"tx": tx, "description": payments.description(tx)})


@router.post("/payment/simulate/{ref}")
async def simulate_submit(ref: str, request: Request, db: Session = Depends(get_db)):
    if not settings.payments_simulated or settings.is_production:
        raise HTTPException(404)
    tx = _tx(db, ref)
    outcome = (await request.form()).get("outcome")
    if outcome == "pay":
        payments.fulfil(db, tx, f"SIM-{tx.reference}")
    else:
        payments.mark_failed(db, tx, canceled=outcome == "cancel")
    return redirect(_contestant_url(tx.pageant_id, tx.contestant_id, tx.reference))


# ---------------------------------------------------------------- direct deposit
# Same flow as Vantle.com (services/deposits.py): the voter sends the reference number, an email address
# (prefilled, still editable) and a receipt image; they get a "request received" email and the votes
# are added only once an admin approves it under Transactions > Vote Requests.

def _deposit_order(db: Session, user, pageant_id: int, package: str, contestant_id: int | None) -> deposits.Order:
    p = get_visible_pageant(db, pageant_id, user)
    pkg = db.scalar(select(Package).where(Package.code == package))
    c = db.get(Contestant, contestant_id) if contestant_id else None
    return deposits.check_order(db, p, c, pkg, user)


def _deposit_page(request: Request, db: Session, o: deposits.Order, status_code: int = 200, **ctx):
    return render(request, "checkout/deposit.html", {
        "p": o.pageant, "c": o.contestant, "pkg": o.package, "votes": o.votes, "hours": deposits.HOURS,
        "instructions": store.get(db, "deposit_instructions", ""), **ctx}, status=status_code)


@router.get("/payment/deposit")
def deposit_form(request: Request, package: str, pageant_id: int, email: str = "", contestant_id: int | None = None,
                 db: Session = Depends(get_db), user=Depends(current_user)):
    try:
        o = _deposit_order(db, user, pageant_id, package, contestant_id)
    except deposits.DepositError as e:
        if e.status == 404:
            raise HTTPException(404) from e
        return redirect(_contestant_url(pageant_id, contestant_id), request, str(e), "alert")
    return _deposit_page(request, db, o, email=(user.email if user and user.email else None) or email)


@router.post("/payment/deposit")
async def deposit_submit(request: Request, background: BackgroundTasks, db: Session = Depends(get_db),
                         user=Depends(current_user)):
    form = await request.form()
    try:
        o = _deposit_order(db, user, int(form.get("pageant_id") or 0), str(form.get("package", "")),
                           int(form.get("contestant_id") or 0) or None)
    except deposits.DepositError as e:
        if e.status == 404:
            raise HTTPException(404) from e
        return redirect(_contestant_url(int(form.get("pageant_id") or 0), int(form.get("contestant_id") or 0) or None),
                        request, str(e), "alert")
    ref_no, email = str(form.get("reference_no", "")), str(form.get("email", ""))
    upload = form.get("attachment")
    data = await upload.read(deposits.MAX_RECEIPT_BYTES + 1) if getattr(upload, "filename", "") else None
    try:
        r = deposits.create(db, o, reference=ref_no, email=email, receipt=data, user=user,
                            ip=request.client.host if request.client else None)
    except deposits.DepositError as e:
        db.rollback()
        return _deposit_page(request, db, o, e.status, error=str(e), email=email.strip(), reference_no=ref_no.strip())
    background.add_task(deposits.send_email, r.email, deposits.info(r), "received")
    background.add_task(mail.admin, "New direct deposit request",
                        f"{r.email} submitted a direct deposit for {o.package.description or o.package.name} ({o.pageant.name}). "
                        f"Reference: {r.reference_no}\nReview it at {settings.base_url}/vote-requests")
    return _deposit_page(request, db, o, sent=r)


@router.get("/payment/quote")
def quote_api(package: str, pageant_id: int, currency: str = "", db: Session = Depends(get_db), user=Depends(current_user)):
    """Live price per payment method for the checkout modal."""
    p = get_visible_pageant(db, pageant_id, user)
    pkg = db.scalar(select(Package).where(Package.code == package))
    if not pkg or pkg.currency != p.voting_currency:
        raise HTTPException(404)
    out = {}
    for m in payments.available_methods(db, p, pkg, fx.normalize(currency)):
        q = m["quote"]
        out[m["key"]] = {"enabled": m["enabled"], "amount": str(q.amount) if q else None,
                         "currency": q.currency if q else None, "fee": str(q.processing_fee) if q else None,
                         "note": q.note if q else ""}
    return out



@router.get("/payment/methods")
def methods_fragment(request: Request, package: str, pageant_id: int, uid: str = "checkout", currency: str = "",
                     db: Session = Depends(get_db), user=Depends(current_user)):
    """htmx: the payment-method list with prices for the package just picked in the checkout modal."""
    p = get_visible_pageant(db, pageant_id, user)
    pkg = db.scalar(select(Package).where(Package.code == package))
    if not pkg or pkg.currency != p.voting_currency:
        raise HTTPException(404)
    safe_uid = "".join(ch for ch in uid if ch.isalnum() or ch in "-_")[:40] or "checkout"
    return render(request, "_methods.html", {"methods": payments.available_methods(db, p, pkg, fx.normalize(currency)),
                                             "uid": safe_uid})
