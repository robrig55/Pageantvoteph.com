import time
from types import SimpleNamespace

import httpx

from app.services import pv1

REAL_CHECK = pv1._check  # taken at import, before conftest's stub


def test_subdomain_url_follows_admin_app_rule():
    assert pv1.subdomain_url("Rizal Runway Superstar Season 6 Little Miss Category") == \
        "https://RizalRunwaySuperstarSeason6LittleMissCategory.pv1.live"
    assert pv1.subdomain_url("Mr & Ms. Q.N.H.S 2026") == "https://MrMsQNHS2026.pv1.live"
    assert pv1.subdomain_url("!!!") is None


def _contestant(cid, name, desc, category="female_only"):
    p = SimpleNamespace(id=7, name="Good", category=category)
    return SimpleNamespace(id=cid, pageant_id=7, pageant=p, name=name, description=desc)


def test_candidate_slugs_follow_admin_app_rules():
    assert pv1.candidate_slugs(_contestant(5, "Ana Cruz", "Batangas"))[0] == "AnaCruz"
    assert pv1.candidate_slugs(_contestant(5, "Ana Cruz", "Batangas", "male_and_female"))[0] == "AnaCruz-Batangas"
    assert "AnaCruz5" in pv1.candidate_slugs(_contestant(5, "Ana Cruz", ""))
    assert pv1.candidate_slugs(_contestant(5, "", "")) == ["5"]


class _Client:
    def __init__(self, pages):
        self.pages = pages

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def get(self, url):
        code, text = self.pages.get(url, (404, ""))
        return SimpleNamespace(status_code=code, text=text)


def _settle(fn, *args):
    assert fn(*args) is None  # the first view never waits
    for _ in range(100):
        if not pv1._pending:
            break
        time.sleep(0.01)
    return fn(*args)


def test_links_used_only_when_they_point_back(monkeypatch):
    pages = {"https://Good.pv1.live": (200, 'content="0; url=https://pageantvoteph.com/pageants/7">'),
             "https://Good.pv1.live/AnaCruz": (200, "url=https://pageantvoteph.com/pageants/7/contestants/50"),  # someone else
             "https://Good.pv1.live/AnaCruz5": (200, "url=https://pageantvoteph.com/pageants/7/contestants/5"),
             "https://Other.pv1.live": (200, "url=https://pageantvoteph.com/pageants/70")}
    monkeypatch.setattr(httpx, "Client", lambda **kw: _Client(pages))
    monkeypatch.setattr(pv1, "_check", REAL_CHECK)

    assert _settle(pv1.link, SimpleNamespace(id=7, name="Good")) == "https://Good.pv1.live"
    assert _settle(pv1.contestant_link, _contestant(5, "Ana Cruz", "")) == "https://Good.pv1.live/AnaCruz5"
    assert _settle(pv1.contestant_link, _contestant(6, "Nobody", "")) is None
    pv1._cache.clear()
    assert _settle(pv1.link, SimpleNamespace(id=7, name="Other")) is None
    assert _settle(pv1.link, SimpleNamespace(id=7, name="Missing")) is None
