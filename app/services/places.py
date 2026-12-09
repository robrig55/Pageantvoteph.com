"""Place suggestions for the pageant location box: type a city, state/province or country.

Data: app/data/geo (countries-states-cities-database by dr5hn, ODbL-1.0), the same files Vantle uses.
countries.json holds [[code, name, flag], ...]; <code>.json holds {"states": [[state, [city, ...]], ...]}.
"""
from __future__ import annotations

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

GEO_DIR = Path(__file__).resolve().parent.parent / "data" / "geo"
CREDIT = "Countries, states and cities: countries-states-cities-database by dr5hn, ODbL-1.0"

COUNTRY, STATE, CITY = 0, 1, 2


def norm(s: str) -> str:
    """'São Paulo' -> 'sao paulo': no accents, lowercase, punctuation as spaces."""
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


@lru_cache(maxsize=1)
def _index() -> list[tuple[str, str, int, str, str, str, str]]:
    """(name_norm, context_norm, kind, flag, country, state, city) for every country, state and city."""
    rows = []
    for code, country, flag in json.loads((GEO_DIR / "countries.json").read_text())["countries"]:
        cn = norm(country)
        rows.append((cn, "", COUNTRY, flag, country, "", ""))
        path = GEO_DIR / f"{code}.json"
        if not path.exists():
            continue
        for state, cities in json.loads(path.read_text())["states"]:
            sn = norm(state)
            rows.append((sn, cn, STATE, flag, country, state, ""))
            ctx = f"{sn} {cn}"
            rows.extend((norm(city), ctx, CITY, flag, country, state, city) for city in cities)
    return rows


def _words_match(prefix: str, text: str) -> bool:
    return text.startswith(prefix) or f" {prefix}" in f" {text}"


def search(q: str, limit: int = 8) -> list[dict]:
    """Best matches for q. 'manila' finds cities, states and countries starting with it;
    'san jose, costa' narrows by the state or country after the comma."""
    parts = [norm(p) for p in q.split(",")]
    head, rest = parts[0], [p for p in parts[1:] if p]
    if len(head) < 2:
        return []
    hits = []
    for name, ctx, kind, flag, country, state, city in _index():
        if not _words_match(head, name):
            continue
        if rest and not all(_words_match(p, ctx) for p in rest):
            continue
        # exact name, then name starts with the query, then a later word does; countries before states before
        # cities. Among same-named cities, one inside a state of the same name (Manila, Metro Manila) is
        # usually the big one, so it goes first.
        rank = 0 if name == head else 1 if name.startswith(head) else 2
        big = 0 if kind == CITY and _words_match(name, ctx) else 1
        hits.append(((rank, kind, len(name), big, name, ctx), flag, country, state, city))
    hits.sort(key=lambda h: h[0])
    out = []
    for _, flag, country, state, city in hits[:limit]:
        label = ", ".join(x for x in (city, state, country) if x)
        out.append({"label": label, "flag": flag, "country": country, "state": state, "city": city})
    return out
