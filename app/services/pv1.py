"""pv1.live short links for the Share Link buttons: a pageant's <Title>.pv1.live and each candidate's
<Title>.pv1.live/<slug>, made in the pv1.live Subdomains app (by hand, or by its 6am/6pm auto-run).

Since 2026-12-10 the links come from the app's own list, https://pv1.live/subdomains/links.json?site=<this
site>, instead of guessing names and checking them over HTTP. That guess missed renamed subdomains and,
because each of the 6 workers cached it separately and filled the cache in the background, the first views
showed the normal link. A pageant or candidate not in the list keeps its normal link.

The list is fetched once per worker and refreshed in the background every 5 minutes, so a new subdomain
shows up within 5 minutes. If pv1.live can't be reached, the last list is kept (or normal links are used).
"""
from __future__ import annotations

import re
import threading
import time

import httpx

LIST_URL = "https://pv1.live/subdomains/links.json"
FRESH = 5 * 60       # refresh the list in the background after this
RETRY = 60           # after a failed first fetch, wait this long before blocking a page view again
TIMEOUT = 3          # only the first fetch in a worker waits for it

_lock = threading.Lock()
_links: dict | None = None      # {pageant url: {"link": str, "candidates": {contestant id: str}}}
_fetched_at = 0.0
_retry_at = 0.0
_refreshing = False


def clean(text: str | None) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", text or "")


def subdomain_url(name: str) -> str | None:
    """The default pv1.live name for a pageant title (the Subdomains app's rule), used by the how-to-vote sheet."""
    sub = clean(name)
    return f"https://{sub}.pv1.live" if sub else None


def _site() -> tuple[str, str]:
    from ..config import settings
    base = settings.base_url.rstrip("/")
    return base, re.sub(r"^https?://(www\.)?", "", base)


def _fetch() -> dict:
    """The list for this site. Raises httpx.HTTPError / ValueError when it can't be read."""
    _, host = _site()
    r = httpx.get(LIST_URL, params={"site": host}, timeout=TIMEOUT)
    r.raise_for_status()
    data = r.json()
    if not isinstance(data, dict):
        raise ValueError("links.json is not an object")
    return data


def _refresh() -> None:
    global _links, _fetched_at, _retry_at, _refreshing
    try:
        data = _fetch()
    except (httpx.HTTPError, ValueError):
        with _lock:
            _retry_at = time.monotonic() + RETRY
            _refreshing = False
        return
    with _lock:
        _links, _fetched_at, _refreshing = data, time.monotonic(), False


def _all() -> dict:
    global _refreshing
    now = time.monotonic()
    with _lock:
        if _links is not None and now - _fetched_at < FRESH:
            return _links
        if _refreshing:
            return _links or {}
        if _links is not None or now < _retry_at:
            # stale (or failed recently): serve what we have, refresh in the background
            if now >= _retry_at:
                _refreshing = True
                threading.Thread(target=_refresh, daemon=True).start()
            return _links or {}
        _refreshing = True
    _refresh()  # first use in this worker: wait for it (at most TIMEOUT seconds)
    return _links or {}


def _entry(pageant_id) -> dict | None:
    base, _ = _site()
    return _all().get(f"{base}/pageants/{pageant_id}")


def link(p) -> str | None:
    """The pageant's pv1.live link, or None."""
    e = _entry(p.id)
    return e.get("link") if e else None


def contestant_link(c) -> str | None:
    """The candidate's pv1.live link, or None."""
    e = _entry(c.pageant_id)
    return (e.get("candidates") or {}).get(str(c.id)) if e else None
