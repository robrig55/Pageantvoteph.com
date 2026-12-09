"""reCAPTCHA Enterprise (score-based, invisible).

The browser loads enterprise.js with the site key and, when a protected form is submitted, asks Google for a
token for that form's action (LOGIN, SIGNUP, PASSWORD_RESET, VOTE, CONTACT). The form posts the token as
`recaptcha_token` and the server checks it here with a createAssessment call:
    POST https://recaptchaenterprise.googleapis.com/v1/projects/<project>/assessments?key=<api key>

Off unless RECAPTCHA_SITE_KEY, RECAPTCHA_PROJECT_ID and RECAPTCHA_API_KEY are all set.
A missing, invalid or low-scoring token fails. If Google can't be reached, or rejects our own API key, the
check passes and the error is logged: an outage or a config mistake shouldn't lock every user out.
"""
from __future__ import annotations

import logging

import httpx
from fastapi import Request

from ..config import settings

log = logging.getLogger("pageantvote.captcha")

LOGIN, SIGNUP, PASSWORD_RESET, VOTE, CONTACT = "LOGIN", "SIGNUP", "PASSWORD_RESET", "VOTE", "CONTACT"
FIELD = "recaptcha_token"
FAILED_MESSAGE = "We couldn't verify you're not a robot. Please reload the page and try again."


def enabled() -> bool:
    return bool(settings.recaptcha_site_key and settings.recaptcha_project_id and settings.recaptcha_api_key)


async def assess(token: str, action: str, ip: str | None, user_agent: str | None) -> dict | None:
    """Google's assessment, or None if the call itself failed (network, bad API key, quota)."""
    url = (f"https://recaptchaenterprise.googleapis.com/v1/projects/{settings.recaptcha_project_id}"
           f"/assessments?key={settings.recaptcha_api_key}")
    event = {"token": token, "siteKey": settings.recaptcha_site_key, "expectedAction": action}
    if ip:
        event["userIpAddress"] = ip
    if user_agent:
        event["userAgent"] = user_agent
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(url, json={"event": event})
        if r.status_code != 200:
            log.error("reCAPTCHA assessment HTTP %s: %s", r.status_code, r.text[:300])
            return None
        return r.json()
    except (httpx.HTTPError, ValueError):
        log.exception("reCAPTCHA assessment failed")
        return None


async def verify(request: Request, action: str, token: str | None = None) -> bool:
    """True if the request may go ahead. Reads the token from the form unless one is passed."""
    if not enabled():
        return True
    if token is None:
        token = str((await request.form()).get(FIELD, ""))
    if not token:
        return False
    ip = request.client.host if request.client else None
    result = await assess(token, action, ip, request.headers.get("user-agent"))
    if result is None:
        return True  # Google unreachable or our key misconfigured: logged above, don't block users
    props = result.get("tokenProperties") or {}
    if not props.get("valid"):
        log.info("reCAPTCHA token invalid (%s) action=%s ip=%s", props.get("invalidReason"), action, ip)
        return False
    if props.get("action") != action:
        log.info("reCAPTCHA action mismatch: got %s, expected %s, ip=%s", props.get("action"), action, ip)
        return False
    score = float((result.get("riskAnalysis") or {}).get("score", 0.0))
    if score < settings.recaptcha_min_score:
        log.info("reCAPTCHA score %.1f below %.1f action=%s ip=%s", score, settings.recaptcha_min_score, action, ip)
        return False
    return True
