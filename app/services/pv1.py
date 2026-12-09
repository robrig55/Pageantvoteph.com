"""pv1.live short links, made by hand in the pv1.live admin app (SubDomain project, tools/pageant_scraper.py):
a pageant gets <Title>.pv1.live and each candidate <Title>.pv1.live/<slug>.

Not every pageant has one, so a link is used only after a check shows the page exists and redirects
back to this pageant or candidate. Names follow the admin app's rules: drop every non-alphanumeric
character (case kept); the candidate slug is Name, or Name-Description when the pageant has several
categories, with the contestant id appended when it would be empty or clash. The slug depends on the
line-up when the subdomain was made, so every form is tried until one redirects to this candidate.
A subdomain renamed in the admin app isn't found, so those keep their normal links.

Checks run in a background thread and are cached per process, so a page view never waits on pv1.live:
the first view after a cache miss gets the normal link.
"""
from __future__ import annotations

import re
import threading
import time

import httpx

HIT_TTL = 6 * 3600   # a subdomain, once made, rarely goes away
MISS_TTL = 10 * 60   # one made after a miss shows up within 10 minutes

_cache: dict[tuple, tuple[float, str | None]] = {}
_pending: set[tuple] = set()
_lock = threading.Lock()


def clean(text: str | None) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", text or "")


def subdomain_url(name: str) -> str | None:
    sub = clean(name)
    return f"https://{sub}.pv1.live" if sub else None


def candidate_slugs(c) -> list[str]:
    """Every slug the admin app could have given this contestant, most likely first."""
    name, desc, cid = clean(c.name), clean(c.description), str(c.id)
    base = [f"{name}-{desc}" if name and desc else "", name or desc]
    multi = getattr(c.pageant.category, "value", c.pageant.category) == "male_and_female"
    if not multi:
        base.reverse()
    out = []
    for s in [*base, *(b + cid for b in base), cid]:
        if s and s not in out:
            out.append(s)
    return out


def _check(key: tuple, urls: list[str], target: str) -> None:
    found, ok = None, True
    pattern = re.compile(re.escape(target) + r"(?![0-9])")
    try:
        with httpx.Client(timeout=5, follow_redirects=False) as client:
            for url in urls:
                r = client.get(url)
                # each index.html is a meta-refresh to the page on this site
                if r.status_code == 200 and pattern.search(r.text):
                    found = url
                    break
    except httpx.HTTPError:
        ok = False
    with _lock:
        _pending.discard(key)
        if ok:
            _cache[key] = (time.monotonic() + (HIT_TTL if found else MISS_TTL), found)


def _lookup(key: tuple, urls: list[str], target: str) -> str | None:
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        if key in _pending:
            return hit[1] if hit else None
        _pending.add(key)
    threading.Thread(target=_check, args=(key, urls, target), daemon=True).start()
    return hit[1] if hit else None


def link(p) -> str | None:
    """The pageant's pv1.live link if it has one (as far as we know right now), else None."""
    url = subdomain_url(p.name)
    return _lookup(("p", p.id), [url], f"/pageants/{p.id}") if url else None


def contestant_link(c) -> str | None:
    """The candidate's pv1.live link if it has one, else None. Only looked for once the pageant has one."""
    base = link(c.pageant)
    if not base:
        return None
    urls = [f"{base}/{s}" for s in candidate_slugs(c)]
    return _lookup(("c", c.id), urls, f"/pageants/{c.pageant_id}/contestants/{c.id}")
