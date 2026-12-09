"""Outgoing email. Without SMTP settings, messages go to data/outbox/*.eml and the log (dev)."""
from __future__ import annotations

import logging
import smtplib
from email.message import EmailMessage
from html import escape
from pathlib import Path

from ..config import ROOT, settings
from ..db import utcnow

log = logging.getLogger("pageantvote.mail")
OUTBOX = ROOT / "data" / "outbox"
BRAND = "Pageant Vote PH"


def layout(heading: str, intro_html: str, body_html: str = "", foot_html: str = "") -> str:
    """Branded HTML email: gold bar, PageantVote logo, white card on cream. Inline styles only (email clients)."""
    site = settings.base_url.rstrip("/")
    foot = f'<p style="margin:18px 0 0;font-size:12px;color:#9a9284;line-height:1.5;text-align:center">{foot_html}</p>' \
        if foot_html else ""
    return f"""<!doctype html><html><head><meta name="color-scheme" content="light only"></head>
<body style="margin:0;background:#f7f3ea;font-family:Arial,Helvetica,sans-serif;color:#2a2724">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="#f7f3ea"><tr><td align="center" style="padding:32px 12px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="#ffffff" style="max-width:460px;background:#fff;border-radius:20px;overflow:hidden;box-shadow:0 12px 32px rgba(12,11,10,.10)">
<tr><td bgcolor="#b88d34" style="height:6px;line-height:6px;font-size:0;background:#b88d34;background:linear-gradient(90deg,#ddbd6e,#957028)">&nbsp;</td></tr>
<tr><td align="center" style="padding:28px 32px 0">
<a href="{site}/" style="text-decoration:none"><img src="{site}/static/img/pvlogo-optim.png" width="220" height="28" alt="{BRAND}" style="display:block;border:0;width:220px;height:28px"></a>
</td></tr>
<tr><td align="center" style="padding:18px 32px 0"><div style="height:1px;line-height:1px;font-size:0;background:#ebe6dc">&nbsp;</div></td></tr>
<tr><td style="padding:22px 32px 30px">
<h1 style="margin:0 0 8px;font-size:22px;font-weight:700;color:#0c0b0a;text-align:center">{heading}</h1>
<p style="margin:0 0 18px;font-size:15px;line-height:1.5;color:#6f685c;text-align:center">{intro_html}</p>
{body_html}{foot}
</td></tr></table>
<p style="margin:18px 0 0;font-size:12px;color:#9a9284">&copy; {BRAND} &middot; <a href="{site}/" style="color:#957028;text-decoration:none">{escape(site.split("//")[-1])}</a></p>
</td></tr></table></body></html>"""


CODE_EMAILS = {  # purpose -> (subject, heading, intro)
    "verify": ("your verification code", "Verify your email",
               "Enter this code on {brand} to confirm your email address."),
    "reset": ("reset your password", "Reset your password",
              "Enter this code on {brand} to choose a new password."),
}


def send_code(to: str | None, purpose: str, code: str, minutes: int = 15) -> bool:
    """6-digit code email (verify | reset), branded HTML with a plain-text fallback."""
    subject, heading, intro = CODE_EMAILS[purpose]
    intro = intro.format(brand=BRAND)
    what = "verification" if purpose == "verify" else "password reset"
    text = (f"Hi,\n\n{intro}\n\nYour {BRAND} {what} code is {code}. It expires in {minutes} minutes.\n\n"
            f"If you didn't request this, you can ignore this email.\n")
    box = (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center" '
           f'bgcolor="#fbf6ea" style="background:#fbf6ea;border:1px solid #ecdcb4;border-radius:14px;padding:18px 12px">'
           f'<div style="font-family:\'Courier New\',Courier,monospace;font-size:36px;line-height:40px;font-weight:700;'
           f'letter-spacing:6px;color:#0c0b0a">{escape(code)}</div>'
           f'<div style="margin-top:6px;font-size:13px;color:#957028">Expires in {minutes} minutes</div>'
           f'</td></tr></table>')
    foot = "If you didn't request this, you can ignore this email.<br>Never share this code with anyone."
    return send(to, f"{settings.app_name}: {subject}", text, html=layout(heading, escape(intro), box, foot))


def send(to: str | None, subject: str, body: str, reply_to: str | None = None, html: str | None = None) -> bool:
    """Plain-text email; with html, multipart/alternative with an HTML part as well."""
    if not to:
        return False
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = settings.mail_from, to, subject
    if reply_to:
        msg["Reply-To"] = reply_to
    msg.set_content(body)
    if html:
        msg.add_alternative(html, subtype="html")
    if not settings.smtp_host:
        OUTBOX.mkdir(parents=True, exist_ok=True)
        path = OUTBOX / f"{utcnow():%Y%m%d-%H%M%S-%f}.eml"
        path.write_bytes(bytes(msg))
        log.warning("email (not sent, no SMTP) to=%s subject=%s -> %s\n%s", to, subject, path.name, body)
        return True
    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as s:
            s.starttls()
            if settings.smtp_user:
                s.login(settings.smtp_user, settings.smtp_password)
            s.send_message(msg)
        return True
    except (OSError, smtplib.SMTPException):
        log.exception("email to %s failed", to)
        return False


def admin(subject: str, body: str) -> None:
    send(settings.admin_email, subject, body)


def outbox() -> list[Path]:
    return sorted(OUTBOX.glob("*.eml"), reverse=True) if OUTBOX.exists() else []
