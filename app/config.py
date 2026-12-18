"""Settings, read once from the environment / .env."""
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    app_env: str = "development"
    app_name: str = "Pageant Vote PH"
    base_url: str = "http://localhost:8010"
    secret_key: str = "dev-only-change-me"
    database_url: str = "sqlite:///" + str(ROOT / "data" / "pageantvoteph.db")
    media_dir: Path = ROOT / "media"
    # Direct Deposit receipts: private (bank details), served to staff only, never under /media.
    receipt_dir: Path = ROOT / "data" / "receipts"
    # Uploads copied from the old site (its public/system folder), served at /system. Blank = not mounted.
    legacy_media_dir: Path | None = None
    # Fallback when legacy_media_dir is blank: /system/... redirects here (the old site, e.g. https://pageantvoteph.com).
    legacy_media_url: str = ""
    # Where nginx fetches /system uploads from in production (checked on Manage > Site Health). Blank = not checked.
    legacy_origin_url: str = "https://pageantvoteph.com"

    # Payment gateway (pay.pageantvote.com). Blank URL = built-in payment simulator (dev only).
    gateway_url: str = ""
    gateway_secret: str = ""

    # Public organizer commission rates are served at the root of this host (and at /commissions on the main site).
    commissions_host: str = ""  # PH has no public commissions host

    # Error log for staff (services/errorlog.py), at the root of this host. Kept in its own file so errors are still
    # written down when Postgres is the thing that's failing.
    errors_host: str = "errors.pageantvoteph.com"
    error_db: Path = ROOT / "data" / "errors.db"
    errors_timezone: str = "Asia/Manila"
    error_email: str = ""  # new errors are emailed here (comma-separated for several people). Blank = no emails.
    session_cookie: str = "pvph_session"

    # Sign-in options. PH launches with Facebook only: Gmail and email show greyed out ("Coming soon") until switched on.
    # With EMAIL_LOGIN off the server also refuses email sign-in, sign-up and password resets, except staff signing in
    # at /login?staff=1 (a fallback for admins if Facebook has trouble).
    email_login: bool = False
    google_login: bool = False

    # Social login (each provider is hidden until its keys are set)
    google_client_id: str = ""
    google_client_secret: str = ""
    facebook_client_id: str = ""
    facebook_client_secret: str = ""

    # Email. Blank SMTP host = emails are written to data/outbox and the console.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    mail_from: str = "Pageant Vote PH <no-reply@pageantvoteph.com>"
    admin_email: str = ""

    # reCAPTCHA Enterprise, score-based (services/captcha.py). Off unless all three are set.
    # The API key is a Google Cloud API key allowed to call the reCAPTCHA Enterprise API.
    recaptcha_site_key: str = ""
    recaptcha_project_id: str = ""
    recaptcha_api_key: str = ""
    recaptcha_min_score: float = 0.5  # 0.0 = bot ... 1.0 = human

    # Contact links (floating widget and the Contact Us page). Contact-form messages are emailed to contact_email.
    contact_email: str = "inquiry@pageantvote.com"
    data_deletion_email: str = "inquiry@pageantvote.com"  # shown on /info/data-deletion
    contact_whatsapp: str = "https://wa.me/639165390240"
    contact_messenger: str = "https://m.me/PageantVotePH"
    contact_instagram: str = "https://www.instagram.com/PageantVoteph"

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def payments_simulated(self) -> bool:
        return not self.gateway_url


settings = Settings()
