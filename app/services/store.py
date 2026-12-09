"""Key/value site settings and the audit log."""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from ..constants import PAYMENT_METHODS
from ..models import Activity, Pageant, Setting


def get(db: Session, key: str, default: str | None = None) -> str | None:
    row = db.get(Setting, key)
    return row.value if row and row.value is not None else default


def put(db: Session, key: str, value: str | None) -> None:
    row = db.get(Setting, key)
    if row:
        row.value = value
    else:
        db.add(Setting(key=key, value=value))


def csv_list(db: Session, key: str) -> list[str]:
    return [x.strip() for x in (get(db, key) or "").replace("\n", ",").split(",") if x.strip()]


# -- payment methods (site-wide switch + order; pageants can switch methods off for themselves)

def method_enabled(db: Session, method: str) -> bool:
    if method not in PAYMENT_METHODS:
        return False
    return get(db, f"payment_method_{method}", "1") == "1"


def ordered_methods(db: Session) -> list[str]:
    saved = [m for m in csv_list(db, "payment_method_order") if m in PAYMENT_METHODS]
    return saved + [m for m in PAYMENT_METHODS if m not in saved]


def pageant_method_enabled(db: Session, p: Pageant, method: str) -> bool:
    if not method_enabled(db, method):
        return False
    if p.voting_currency in PAYMENT_METHODS[method]["exclude"]:
        return False
    return bool((p.payment_methods or {}).get(method, True))


def homepage(db: Session) -> str:
    v = get(db, "homepage", "modern")
    return v if v in ("classic", "modern") else "modern"


# -- blocking

def blocked_ip(db: Session, ip: str | None) -> bool:
    return bool(ip) and ip in csv_list(db, "blocked_ips")


def blacklisted_email(db: Session, email: str | None) -> bool:
    if not email or "@" not in email:
        return False
    domains = {d.split("@")[-1].lower() for d in csv_list(db, "blocked_email_domains")}
    return email.split("@")[-1].lower() in domains


# -- activity log

def log(db: Session, user_id: int | None, resource: Any, action: str | None = None,
        old: dict | None = None, new: dict | None = None) -> None:
    db.add(Activity(user_id=user_id, resource_type=type(resource).__name__, resource_id=resource.id,
                    action=action, old_val=old or None, new_val=new or None))


def diff(obj: Any, fields: dict[str, Any]) -> tuple[dict, dict]:
    """Apply `fields` to obj and return (old, new) for the ones that changed."""
    old, new = {}, {}
    for k, v in fields.items():
        cur = getattr(obj, k)
        if cur != v and not (cur in (None, "") and v in (None, "")):
            old[k], new[k] = _plain(cur), _plain(v)
        setattr(obj, k, v)
    return old, new


def _plain(v: Any) -> Any:
    if hasattr(v, "value"):
        return v.value
    if hasattr(v, "isoformat"):
        return v.isoformat()
    if isinstance(v, (int, float, str, bool, dict, list)) or v is None:
        return v
    return str(v)
