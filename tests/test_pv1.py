from types import SimpleNamespace

import httpx

from app.config import settings
from app.services import pv1

BASE = settings.base_url.rstrip("/")


def test_subdomain_url_follows_admin_app_rule():
    assert pv1.subdomain_url("Rizal Runway Superstar Season 6 Little Miss Category") == \
        "https://RizalRunwaySuperstarSeason6LittleMissCategory.pv1.live"
    assert pv1.subdomain_url("Mr & Ms. Q.N.H.S 2026") == "https://MrMsQNHS2026.pv1.live"
    assert pv1.subdomain_url("!!!") is None


def _contestant(cid, pid=7):
    return SimpleNamespace(id=cid, pageant_id=pid)


def test_links_come_from_the_pv1_list(monkeypatch):
    listing = {f"{BASE}/pageants/7": {"link": "https://Good.pv1.live",
                                       "candidates": {"5": "https://Good.pv1.live/Ana-Cruz"}}}
    calls = []
    monkeypatch.setattr(pv1, "_fetch", lambda: calls.append(1) or listing)

    assert pv1.link(SimpleNamespace(id=7)) == "https://Good.pv1.live"
    assert pv1.contestant_link(_contestant(5)) == "https://Good.pv1.live/Ana-Cruz"
    assert pv1.contestant_link(_contestant(6)) is None          # not in the list: normal link
    assert pv1.link(SimpleNamespace(id=8)) is None
    assert pv1.contestant_link(_contestant(5, pid=8)) is None
    assert len(calls) == 1                                       # fetched once, then cached


def test_pv1_down_means_normal_links(monkeypatch):
    def down():
        raise httpx.ConnectError("down")
    monkeypatch.setattr(pv1, "_fetch", down)
    assert pv1.link(SimpleNamespace(id=7)) is None
    assert pv1.contestant_link(_contestant(5)) is None
