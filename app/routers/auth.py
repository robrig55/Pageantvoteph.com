"""Sign in / sign up (email + password, Google, Facebook), email verification, password reset."""
from __future__ import annotations

from authlib.integrations.starlette_client import OAuth, OAuthError
from email_validator import EmailNotValidError, validate_email
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models import BlockedEntry, OAuthAccount, User
from ..security import check_code, check_password, current_user, hash_password, issue_code, login, logout, require_user
from ..services import captcha, errorlog, mail, store
from ..web import login_providers, redirect, render, safe_next

router = APIRouter()

oauth = OAuth()
if settings.google_client_id:
    oauth.register("google", client_id=settings.google_client_id, client_secret=settings.google_client_secret,
                   server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
                   client_kwargs={"scope": "openid email profile"})
if settings.facebook_client_id:
    oauth.register("facebook", client_id=settings.facebook_client_id, client_secret=settings.facebook_client_secret,
                   access_token_url="https://graph.facebook.com/v18.0/oauth/access_token",
                   authorize_url="https://www.facebook.com/v18.0/dialog/oauth",
                   api_base_url="https://graph.facebook.com/v18.0/", client_kwargs={"scope": "email public_profile"})


providers = login_providers


def _norm_email(email: str) -> str | None:
    try:
        return validate_email(email.strip(), check_deliverability=False,
                              test_environment=not settings.is_production).normalized.lower()
    except EmailNotValidError:
        return None


def _find_by_email(db: Session, email: str) -> User | None:
    return db.scalar(select(User).where(func.lower(User.email) == email.lower(), User.disabled.is_(False),
                                        User.removed.is_(False)).order_by(User.id))


def apply_block_list(db: Session, user: User, fb_uid: str | None = None) -> None:
    """Users on an uploaded block list are blocked as soon as they sign in."""
    q = select(BlockedEntry).where(BlockedEntry.active.is_(True))
    hits = []
    if fb_uid:
        hits = db.scalars(q.where(BlockedEntry.fb_uid == fb_uid)).all()
    if not hits and user.email:
        hits = db.scalars(q.where(func.lower(BlockedEntry.email) == user.email.lower())).all()
    if hits and not user.blocked:
        user.blocked = True
        for h in hits:
            h.user_id = user.id
        store.log(db, user.id, user, "blocked")


def _finish_login(request: Request, db: Session, user: User, message: str | None = None,
                  method: str = "email"):
    nxt = safe_next(request.session.get("next"))
    login(request, user, method)
    db.commit()
    return redirect(nxt, request, message or f"Welcome {user.name}!")


@router.get("/login")
def login_page(request: Request, next: str | None = None, user=Depends(current_user)):
    if user:
        return redirect(safe_next(next))
    if next:
        request.session["next"] = safe_next(next)
    return render(request, "auth/login.html", {"next": safe_next(next or request.session.get("next")),
                                               "staff": request.query_params.get("staff") == "1"})


@router.post("/login")
async def login_submit(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    if not await captcha.verify(request, captcha.LOGIN, str(form.get(captcha.FIELD, ""))):
        return render(request, "auth/login.html", {"next": safe_next(request.session.get("next")), "email": form.get("email"),
                                                   "error": captcha.FAILED_MESSAGE}, 400)
    email = _norm_email(str(form.get("email", "")))
    user = _find_by_email(db, email) if email else None
    if not user or not check_password(str(form.get("password", "")), user.password_hash) \
            or (not settings.email_login and not user.is_staff):
        return render(request, "auth/login.html", {"next": safe_next(request.session.get("next")), "email": form.get("email"),
                                                   "error": "Incorrect email or password."}, 400)
    return _finish_login(request, db, user)


@router.post("/auth/email")
async def email_continue(request: Request, db: Session = Depends(get_db)):
    """vantle.com-style "Continue with email": signs in, or creates the account when the email is new.
    The login window posts here over fetch (Accept: application/json); without JS it's a normal form post."""
    form = await request.form()
    wants_json = "application/json" in request.headers.get("accept", "")
    raw_email, pw = str(form.get("email", "")).strip(), str(form.get("password", ""))
    nxt = safe_next(str(form.get("next", "")) or request.session.get("next"))

    def fail(msg: str):
        if wants_json:
            errorlog.note(msg, email=raw_email)
            return JSONResponse({"error": msg}, 400)
        return render(request, "auth/login.html", {"next": nxt, "email": raw_email, "error": msg}, 400)

    def ok(user: User, to: str, message: str):
        request.session["next"] = to
        resp = _finish_login(request, db, user, message)
        return JSONResponse({"ok": True, "next": to}) if wants_json else resp

    email = _norm_email(raw_email)
    if not email:
        return fail("Please enter a valid email address.")
    if not pw:
        return fail("Please enter your password.")
    if not await captcha.verify(request, captcha.LOGIN, str(form.get(captcha.FIELD, ""))):
        return fail(captcha.FAILED_MESSAGE)
    user = _find_by_email(db, email)
    if not settings.email_login:
        # greyed out for the public; only staff may sign in with a password (from /login?staff=1)
        if user and user.is_staff and check_password(pw, user.password_hash):
            return ok(user, nxt, f"Welcome {user.name}!")
        return fail("Email sign-in is coming soon. Please continue with Facebook." if form.get("staff") != "1" else "Incorrect email or password.")
    if user:
        if check_password(pw, user.password_hash):
            return ok(user, nxt, f"Welcome {user.name}!")
        if not user.password_hash:
            return fail("This account signs in with Gmail or Facebook. Use that button, or set a password with "
                        "Forgot password.")
        return fail("Incorrect password. Try again, or use Forgot password.")
    if len(pw) < 8:
        return fail("New accounts need a password of at least 8 characters.")
    user = User(email=email, password_hash=hash_password(pw))
    db.add(user)
    db.flush()
    store.log(db, user.id, user, "created")
    apply_block_list(db, user)
    code = issue_code(user, "verify", email)
    mail.send_code(email, "verify", code)
    return ok(user, f"/verify-email?e={email}", "Account created. We sent a 6-digit code to your email.")


@router.post("/register")
async def register(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    f = {k: str(form.get(k, "")).strip() for k in ("first_name", "last_name", "email", "country", "password", "password_confirmation")}
    email = _norm_email(f["email"])
    error = None
    if not settings.email_login:
        error = "Email sign-in is coming soon. Please continue with Facebook."
    elif not await captcha.verify(request, captcha.SIGNUP, str(form.get(captcha.FIELD, ""))):
        error = captcha.FAILED_MESSAGE
    elif len(f["first_name"]) < 2 or len(f["last_name"]) < 2:
        error = "First and last name must be at least 2 characters."
    elif not email:
        error = "Enter a valid email address."
    elif _find_by_email(db, email):
        error = "Email address is already registered."
    elif len(f["password"]) < 8:
        error = "Password is too short (minimum is 8 characters)."
    elif f["password"] != f["password_confirmation"]:
        error = "Password confirmation does not match."
    if error:
        return render(request, "auth/login.html", {"next": "/", "email": f["email"], "error": error}, 400)
    user = User(first_name=f["first_name"], last_name=f["last_name"], email=email, country=f["country"] or None,
                password_hash=hash_password(f["password"]))
    db.add(user)
    db.flush()
    store.log(db, user.id, user, "created")
    apply_block_list(db, user)
    code = issue_code(user, "verify", email)
    mail.send_code(email, "verify", code)
    request.session["next"] = f"/verify-email?e={email}"
    return _finish_login(request, db, user, "Account created. We sent a 6-digit code to your email.")


@router.post("/logout")
@router.get("/signout")
def do_logout(request: Request):
    logout(request)
    return redirect("/", request, "You have successfully logged out!")


# ---------------------------------------------------------------- social login

@router.get("/auth/{provider}")
async def oauth_start(provider: str, request: Request, next: str | None = None):
    if provider not in providers():
        return redirect("/login", request, "That sign-in method isn't available.", "alert")
    if next:
        request.session["next"] = safe_next(next)
    client = oauth.create_client(provider)
    return await client.authorize_redirect(request, f"{settings.base_url}/auth/{provider}/callback")


@router.get("/auth/{provider}/callback")
async def oauth_callback(provider: str, request: Request, db: Session = Depends(get_db)):
    if provider not in providers():
        return redirect("/login")
    client = oauth.create_client(provider)
    try:
        token = await client.authorize_access_token(request)
        if provider == "google":
            info = token.get("userinfo") or await client.userinfo(token=token)
            uid, email = info["sub"], info.get("email")
            first, last, avatar = info.get("given_name", ""), info.get("family_name", ""), info.get("picture")
            verified, link = bool(info.get("email_verified")), None
        else:
            r = await client.get("me?fields=id,name,email,first_name,last_name,picture.type(large),link", token=token)
            info = r.json()
            uid, email = info["id"], info.get("email")
            first, last = info.get("first_name", ""), info.get("last_name", "")
            avatar = (info.get("picture") or {}).get("data", {}).get("url")
            verified, link = bool(email), info.get("link")
    except (OAuthError, KeyError, ValueError) as e:
        errorlog.note(f"{provider.capitalize()} login failed: {type(e).__name__}: {e}", "system")
        return redirect("/login", request, "Login failed! Please try again.", "alert")

    acct = db.scalar(select(OAuthAccount).where(OAuthAccount.provider == provider, OAuthAccount.uid == str(uid)))
    user = acct.user if acct else None
    if user is None and email:
        user = _find_by_email(db, email)
    if user is None:
        user = User(email=email)
        db.add(user)
        db.flush()
        store.log(db, user.id, user, "created")
    if acct is None:
        db.add(OAuthAccount(user_id=user.id, provider=provider, uid=str(uid)))
    if user.disabled or user.removed:
        return redirect("/", request, "Login failed! Please try again.", "alert")
    user.first_name = first or user.first_name
    user.last_name = last or user.last_name
    user.avatar_url = avatar or user.avatar_url
    user.profile_url = link or user.profile_url
    if email and verified:
        user.email = email
        user.email_verified = True
    apply_block_list(db, user, fb_uid=str(uid) if provider == "facebook" else None)
    return _finish_login(request, db, user, method=provider)


# ---------------------------------------------------------------- email verification

@router.get("/verify-email")
def verify_email_page(request: Request, e: str | None = None, resend: int = 0, db: Session = Depends(get_db),
                      user: User = Depends(require_user)):
    if user.email_verified and (not e or e.lower() == (user.email or "").lower()):
        return redirect("/", request, "Your email address is already verified.")
    email = _norm_email(e or user.email or "")
    if not email:
        return render(request, "auth/verify_email.html", {"email": "", "need_email": True})
    other = _find_by_email(db, email)
    if other and other.id != user.id:
        return redirect("/", request, "The email address you specified is already in use. Please try again.", "alert")
    if resend or user.code_purpose != "verify" or (user.code_email or "").lower() != email:
        code = issue_code(user, "verify", email)
        db.commit()
        mail.send_code(email, "verify", code)
    if request.headers.get("referer") and "/verify-email" not in request.headers["referer"]:
        request.session["next"] = safe_next(request.headers["referer"].split(str(request.base_url).rstrip("/"), 1)[-1])
    return render(request, "auth/verify_email.html", {"email": email})


@router.post("/verify-email")
async def verify_email_submit(request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)):
    form = await request.form()
    email = user.code_email
    if not check_code(user, "verify", str(form.get("code", ""))):
        db.commit()
        return render(request, "auth/verify_email.html", {"email": email, "error": "Incorrect or expired code."}, 400)
    other = _find_by_email(db, email) if email else None
    if other and other.id != user.id:
        db.commit()
        return redirect("/", request, "The email address you specified is already in use.", "alert")
    user.email, user.email_verified = email, True
    store.log(db, user.id, user, "email_verified")
    db.commit()
    return redirect(safe_next(request.session.pop("next", None)), request,
                    "You have successfully verified your email address.")


# ---------------------------------------------------------------- password reset

@router.get("/forgot")
def forgot_page(request: Request):
    return render(request, "auth/forgot.html", {})


@router.post("/forgot")
async def forgot_submit(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    if not settings.email_login:
        return render(request, "auth/forgot.html", {"error": "Email sign-in is coming soon. Please continue with Facebook.", "email": form.get("email")}, 400)
    if not await captcha.verify(request, captcha.PASSWORD_RESET, str(form.get(captcha.FIELD, ""))):
        return render(request, "auth/forgot.html", {"error": captcha.FAILED_MESSAGE, "email": form.get("email")}, 400)
    email = _norm_email(str(form.get("email", "")))
    user = _find_by_email(db, email) if email else None
    if user:
        code = issue_code(user, "reset", email)
        db.commit()
        mail.send_code(email, "reset", code)
    # same answer either way, so this can't be used to discover accounts
    return render(request, "auth/reset.html", {"email": email or ""})


@router.post("/reset")
async def reset_submit(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    email = _norm_email(str(form.get("email", ""))) or ""
    pw, pw2 = str(form.get("password", "")), str(form.get("password_confirmation", ""))
    user = _find_by_email(db, email) if email else None
    error = None
    if len(pw) < 8:
        error = "Password is too short (minimum is 8 characters)."
    elif pw != pw2:
        error = "Password confirmation does not match."
    elif not user or not check_code(user, "reset", str(form.get("code", ""))):
        error = "Invalid or expired reset code, please try again."
    if error:
        db.commit()
        return render(request, "auth/reset.html", {"email": email, "error": error}, 400)
    user.password_hash = hash_password(pw)
    db.commit()
    return redirect("/login", request, "You have successfully changed your password. You may now login.")
