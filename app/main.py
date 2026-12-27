"""PageantVote PH (new.pageantvoteph.com) — FastAPI application, forked from the PageantVote.net rebuild."""
from __future__ import annotations

import logging

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from starlette.middleware.sessions import SessionMiddleware

from .config import ROOT, settings
from .db import SessionLocal
from .models import Content
from .routers import account, admin, auth, commissions, errors, organizer, public, voting
from .security import AccountBlocked, LoginRequired, current_user, verify_csrf
from .services import errorlog
from .web import redirect, render, templates

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = FastAPI(title=settings.app_name, docs_url=None, redoc_url=None,
              dependencies=[Depends(verify_csrf), Depends(current_user)])
app.add_middleware(SessionMiddleware, secret_key=settings.secret_key, session_cookie=settings.session_cookie,
                   max_age=60 * 60 * 24 * 30, same_site="lax", https_only=settings.is_production)

settings.media_dir.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=ROOT / "app" / "static"), name="static")
app.mount("/media", StaticFiles(directory=settings.media_dir), name="media")
if settings.legacy_media_dir and settings.legacy_media_dir.is_dir():
    # old Paperclip uploads (pageant images, contestant photos, CMS images) keep their original /system/... URLs
    app.mount("/system", StaticFiles(directory=settings.legacy_media_dir), name="legacy_media")
elif settings.legacy_media_url:
    # no local copy: send old upload URLs to the old site, which still serves them (production nginx proxies
    # and caches /system instead, so this only runs in development)
    from fastapi.responses import RedirectResponse

    @app.get("/system/{path:path}", include_in_schema=False)
    def legacy_media_redirect(path: str):
        return RedirectResponse(f"{settings.legacy_media_url.rstrip('/')}/system/{path}", status_code=302)

# order matters where paths overlap: specific routes before catch-alls
for r in (auth.router, voting.router, commissions.router, errors.router, public.router, account.router, organizer.router, admin.router):
    app.include_router(r)


class SubdomainRouter:
    """ASGI: on `host` (commissions_host, errors_host), "/" is the page at `page`; /static and /health are served as
    usual; every other path redirects to the same path on the main site (base_url), so nothing else of the site
    (logins, forms) runs on the subdomain. Sets scope[flag] for the page."""

    def __init__(self, app, host: str, page: str, flag: str):
        self.app, self.host, self.page, self.flag = app, host.lower(), page, flag
        self.PASS = (page, "/static/", "/health")

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            host = dict(scope.get("headers") or []).get(b"host", b"").decode("latin-1").split(":")[0].lower()
            if host and host == self.host:
                path = scope["path"]
                if path == "/":
                    scope = dict(scope, path=self.page, raw_path=self.page.encode())
                elif not path.startswith(self.PASS):
                    from starlette.responses import RedirectResponse
                    qs = scope.get("query_string", b"").decode("latin-1")
                    url = settings.base_url.rstrip("/") + path + (f"?{qs}" if qs else "")
                    await RedirectResponse(url, 302)(scope, receive, send)
                    return
                scope = dict(scope, **{self.flag: True})
        await self.app(scope, receive, send)


app.add_middleware(SubdomainRouter, host=settings.commissions_host, page="/commissions", flag="commissions_host")
app.add_middleware(SubdomainRouter, host=settings.errors_host, page="/errors", flag="errors_host")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if not request.url.path.endswith("/infograph/render"):
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    return resp


errorlog.install_log_handler()
app.add_middleware(errorlog.ErrorLogMiddleware)  # added last = outermost: sees crashes anywhere below it


@app.exception_handler(LoginRequired)
async def _login_required(request: Request, exc: LoginRequired):
    nxt = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    if request.method != "GET":
        nxt = request.headers.get("referer", "/").split(str(request.base_url).rstrip("/"), 1)[-1] or "/"
    return redirect(f"/login?next={nxt}", request, "You need to sign in for access to this page.", "alert")


@app.exception_handler(AccountBlocked)
async def _account_blocked(request: Request, exc: AccountBlocked):
    return redirect("/", request, "Your account has been blocked.", "alert")


@app.exception_handler(HTTPException)
async def _http_error(request: Request, exc: HTTPException):
    if request.url.path.startswith("/api/"):
        from fastapi.responses import JSONResponse
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
    msg = {404: "Sorry, we couldn't find that page.", 403: "Sorry, you're not allowed to do that."}.get(
        exc.status_code, str(exc.detail))
    if exc.status_code == 404 and exc.detail not in ("Not Found", None):
        msg = str(exc.detail)
    return render(request, "error.html", {"code": exc.status_code, "message": msg}, exc.status_code)


@app.exception_handler(RequestValidationError)
async def _validation_error(request: Request, exc: RequestValidationError):
    return render(request, "error.html", {"code": 400, "message": "That request wasn't valid."}, 400)


def site_nav() -> dict:
    """Content-driven links for the header/footer (cached per process for 60s)."""
    import time
    cache = site_nav.__dict__
    if cache.get("exp", 0) > time.time():
        return cache["val"]
    with SessionLocal() as db:
        rows = db.scalars(select(Content).where(Content.enabled.is_(True)).order_by(Content.position)).all()
        from .constants import CONTENT_NO_PREVIEW
        val = {"setup": next((c for c in rows if c.area == "create-a-pageant"), None),
               "footer": [{"area": c.area, "title": c.title} for c in rows
                          if c.area not in CONTENT_NO_PREVIEW and c.area != "buy-a-vote"]}
        # staff-written HTML for the right-hand column of the pageant lists (legacy shared/_side_images)
        val["side_images"] = next((c.script for c in rows if c.area == "side-images" and c.script), None)
        if val["setup"]:
            val["setup"] = {"area": val["setup"].area, "title": val["setup"].title}
    cache.update(val=val, exp=time.time() + 60)
    return val


templates.env.globals["site_nav"] = site_nav


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/ads.txt", include_in_schema=False)
def ads_txt():
    """Google AdSense authorized-sellers file, served at the site root (pageantvoteph.com/ads.txt)."""
    from fastapi.responses import FileResponse
    return FileResponse(ROOT / "app" / "static" / "ads.txt", media_type="text/plain")
