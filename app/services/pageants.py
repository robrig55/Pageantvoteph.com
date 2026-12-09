"""Pageant rules: timezones, voting window, promos, rankings, packages."""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo, available_timezones

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..constants import BOOST_CODE, BOOST_CUTOFF_SECONDS, CATEGORIES, PREMIUM_CODE, TIMEZONE_DEFAULT, TIMEZONES
from ..models import Category, Contestant, Gender, Package, Pageant, PageantStatus, PromoVoting, User


def aware(dt: datetime | None) -> datetime | None:
    """SQLite hands back naive datetimes; everything we store is UTC."""
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iana(value: str | None) -> str:
    """A stored timezone -> IANA name. Legacy rows hold keys from TIMEZONES; new ones hold IANA names."""
    if value in TIMEZONES:
        return TIMEZONES[value][1]
    if value and value in _all_zones():
        return value
    return TIMEZONES[TIMEZONE_DEFAULT][1]


def valid_tz(value: str | None) -> bool:
    return bool(value) and (value in TIMEZONES or value in _all_zones())


@lru_cache(maxsize=1)
def _all_zones() -> frozenset[str]:
    return frozenset(available_timezones())


_REGIONS = ("Africa/", "America/", "Antarctica/", "Arctic/", "Asia/", "Atlantic/", "Australia/", "Europe/", "Indian/", "Pacific/")


@lru_cache(maxsize=1)
def zone_names() -> list[str]:
    """IANA zones for the organizer's picker (as on Vantle): UTC plus every Region/City zone."""
    return ["UTC"] + sorted(z for z in _all_zones() if z.startswith(_REGIONS))


def offset_label(tz: str, at: datetime | None = None) -> str:
    """'Asia/Manila (UTC+8)': Vantle's timezone label, with the offset at `at` (default now)."""
    off = (aware(at) or now_utc()).astimezone(ZoneInfo(tz)).utcoffset() or timedelta()
    m = int(off.total_seconds() // 60)
    a = abs(m)
    return f"{tz.replace('_', ' ')} (UTC{'−' if m < 0 else '+'}{a // 60}{f':{a % 60:02d}' if a % 60 else ''})"


def tz_key(p: Pageant | None) -> str:
    return p.timezone if p and valid_tz(p.timezone) else TIMEZONE_DEFAULT


def zone(p: Pageant | None) -> ZoneInfo:
    return ZoneInfo(iana(tz_key(p)))


def tz_label(p: Pageant | None) -> str:
    key = tz_key(p)
    return TIMEZONES[key][0] if key in TIMEZONES else offset_label(key)


def local(dt: datetime | None, p: Pageant | None) -> datetime | None:
    dt = aware(dt)
    return dt.astimezone(zone(p)) if dt else None


def from_local_input(value: str, tz_name: str) -> datetime | None:
    """'2026-12-01T18:00' typed in the pageant's timezone -> aware UTC."""
    if not value:
        return None
    naive = datetime.fromisoformat(value)
    return naive.replace(tzinfo=ZoneInfo(iana(tz_name))).astimezone(timezone.utc)


def to_local_input(dt: datetime | None, p: Pageant | None) -> str:
    d = local(dt, p)
    return d.strftime("%Y-%m-%dT%H:%M") if d else ""


def phase(p: Pageant, at: datetime | None = None) -> str:
    at = at or now_utc()
    if aware(p.voting_start) > at:
        return "upcoming"
    if aware(p.voting_end) > at:
        return "ongoing"
    return "done"


def seconds_remaining(p: Pageant) -> int:
    now = now_utc()
    target = aware(p.voting_start) if phase(p, now) == "upcoming" else aware(p.voting_end)
    return max(0, int((target - now).total_seconds()))


def boost_cutoff_reached(p: Pageant) -> bool:
    return aware(p.voting_end) <= now_utc() + timedelta(seconds=BOOST_CUTOFF_SECONDS)


def local_day_bounds(p: Pageant, at: datetime | None = None) -> tuple[datetime, datetime]:
    """Start/end (UTC) of 'today' in the pageant's timezone; free votes reset at local midnight."""
    z = zone(p)
    today = (at or now_utc()).astimezone(z).date()
    start = datetime.combine(today, time.min, tzinfo=z)
    return start.astimezone(timezone.utc), (start + timedelta(days=1)).astimezone(timezone.utc)


def active_promo(p: Pageant, at: datetime | None = None) -> PromoVoting | None:
    at = at or now_utc()
    live = [pr for pr in p.promos if aware(pr.promo_start) <= at <= aware(pr.promo_end)]
    return max(live, key=lambda pr: (pr.multiplier_value, aware(pr.promo_end))) if live else None


def promo_quantity(p: Pageant, quantity: int) -> int:
    promo = active_promo(p)
    return quantity * (promo.multiplier_value if promo else 1)


def location(p: Pageant) -> str:
    return ", ".join(x for x in (p.city, p.state, p.country) if x)


def duration(p: Pageant) -> str:
    """Voting window as the old site's format_duration printed it, e.g. 'January  1 - December 31, 2026'."""
    a, b = local(p.voting_start, p), local(p.voting_end, p)
    if not a or not b:
        return ""
    if a.year == b.year:
        if a.month == b.month:
            return f"{a.strftime('%B')} {a.day:2d} - {b.day:2d}, {a.year}"
        return f"{a.strftime('%B')} {a.day:2d} - {b.strftime('%B')} {b.day:2d}, {a.year}"
    return f"{a.strftime('%B')} {a.day:2d}, {a.year} - {b.strftime('%B')} {b.day:2d}, {b.year}"


def category_label(p: Pageant) -> str:
    if p.category == Category.other:
        return (p.category_other or "Other").title()
    return CATEGORIES[p.category.value]


def contestant_group(c: Contestant) -> str:
    """Display gender; for 'other' pageants it's the organizer's own label."""
    if c.pageant.category == Category.other:
        return c.pageant.category_other or "other"
    return c.gender.value


def default_gender(p: Pageant) -> Gender | None:
    return {Category.male_only: Gender.male, Category.female_only: Gender.female}.get(p.category)


def is_owner_or_staff(p: Pageant, user: User | None) -> bool:
    return bool(user and (user.is_staff or p.user_id == user.id))


def visible_to(p: Pageant, user: User | None) -> bool:
    if p.status == PageantStatus.deleted:
        return False
    return p.status == PageantStatus.published or is_owner_or_staff(p, user)


def active_contestants(p: Pageant, gender: Gender | None = None) -> list[Contestant]:
    out = [c for c in p.contestants if not c.deleted]
    if gender is not None:
        out = [c for c in out if c.gender == gender]
    return sorted(out, key=lambda c: (c.number is None, c.number or 0, c.id))


def top(p: Pageant, limit: int = 10, gender: Gender | None = None) -> list[Contestant]:
    ranked = [c for c in active_contestants(p, gender) if c.votes_value > 0]
    ranked.sort(key=lambda c: (-c.votes_value, c.number or 0))
    return ranked[:limit]


def rank_groups(contestants: list[Contestant]) -> list[tuple[int, list[Contestant]]]:
    """Group tied vote totals together, highest first (legacy votes_ranking)."""
    groups: dict[int, list[Contestant]] = {}
    for c in contestants:
        groups.setdefault(c.votes_value, []).append(c)
    return sorted(groups.items(), key=lambda kv: -kv[0])


def boost_packages(db: Session, p: Pageant) -> list[Package]:
    rows = db.scalars(select(Package).where(Package.code.like(f"{BOOST_CODE}{p.voting_currency}-%"))).all()
    return sorted(rows, key=lambda r: r.validity)


def premium_package(db: Session, p: Pageant) -> Package | None:
    return db.scalar(select(Package).where(Package.code == f"{PREMIUM_CODE}{p.voting_currency}"))


def other_pageants(db: Session, p: Pageant, limit: int = 4) -> list[Pageant]:
    from sqlalchemy import func
    return db.scalars(select(Pageant).where(Pageant.status == PageantStatus.published, Pageant.id != p.id,
                                            Pageant.voting_end > now_utc()).order_by(func.random()).limit(limit)).all()


def info_subtitle(p: Pageant, category: str) -> str:
    done, ongoing = phase(p) == "done", phase(p) == "ongoing"
    g = Gender.male if category.endswith("_m") or category.startswith("top_m") else (
        Gender.female if category.endswith("_f") or category.startswith("top_f") else None)
    label = {Gender.male: "Male ", Gender.female: "Female "}.get(g, "")
    if category in ("top_contestants", "top_m_contestants", "top_f_contestants"):
        n = len(top(p, 10, g))
        return f"Congratulations to the top {n} {label.lower()}contestants!" if done else (
            f"Here are the top {n} {label.lower()}contestants:" if ongoing else "")
    if category.startswith("top_cat_new") or category == "top_all_new":
        n = len(top(p, 5, Gender.male)) + len(top(p, 5, Gender.female)) if category == "top_all_new" else len(top(p, 9, g))
        return f"Congratulations To The Top {n} {label}Contestants!" if done else (
            "Support Your Favorite Candidate By Voting Daily" if ongoing else "")
    return p.name


# ---- Facebook page link (organizers paste it; voters are asked to like the page before voting) ----

_FB_HOSTS = {"facebook.com", "www.facebook.com", "m.facebook.com", "web.facebook.com", "mobile.facebook.com",
             "business.facebook.com", "fb.com", "www.fb.com", "touch.facebook.com", "mbasic.facebook.com"}
_FB_NOT_PAGES = {"", "sharer", "sharer.php", "share", "login", "login.php", "home.php", "watch", "groups", "events",
                 "marketplace", "dialog", "plugins", "hashtag", "search", "story.php", "photo.php", "permalink.php"}


def facebook_page_url(value: str | None) -> str | None:
    """Whatever an organizer pastes for their Facebook page -> https://www.facebook.com/<page>.

    Takes full links (any facebook.com/fb.com host, with or without https://, tracking params and #fragments),
    profile.php?id=... links, /pages/Name/123 links, and a bare page name or @handle. Blank -> None.
    Raises ValueError when it isn't a Facebook page link."""
    from urllib.parse import parse_qs, urlsplit
    import re

    s = (value or "").strip()
    if not s:
        return None
    if re.fullmatch(r"@?[A-Za-z0-9.\-]{2,100}", s) and "." not in s.strip("."):  # bare handle, e.g. "@MissUniversePH"
        return f"https://www.facebook.com/{s.lstrip('@')}"
    if "://" not in s:
        s = "https://" + s
    u = urlsplit(s)
    host = (u.hostname or "").lower()
    if u.scheme not in ("http", "https") or host not in _FB_HOSTS:
        raise ValueError("not a facebook link")
    parts = [x for x in u.path.split("/") if x]
    if not parts or parts[0].lower() in _FB_NOT_PAGES:
        raise ValueError("not a page link")
    if parts[0].lower() == "profile.php":
        pid = (parse_qs(u.query).get("id") or [""])[0]
        if not pid.isdigit():
            raise ValueError("profile link without an id")
        return f"https://www.facebook.com/profile.php?id={pid}"
    if parts[0].lower() == "pages" and len(parts) >= 2:   # /pages/Name/123456 or /pages/category/Name-123/
        keep = parts[:3]
    elif parts[0].lower() == "people" and len(parts) >= 3:
        keep = parts[:3]
    else:
        keep = parts[:1]                                    # /PageName/posts/123 -> /PageName
    if not all(re.fullmatch(r"[A-Za-z0-9.\-_%]+", x) for x in keep):
        raise ValueError("odd characters")
    return "https://www.facebook.com/" + "/".join(keep)


def fb_page(p) -> str | None:
    """The pageant's Facebook page link, cleaned up, or None (also for old values that aren't a page link)."""
    try:
        return facebook_page_url(getattr(p, "fb_button", None))
    except ValueError:
        return None
