"""Load reference data (packages, commission rates, CMS pages) and optionally an admin + demo pageants.

    .venv/bin/python tools/seed.py                                  # reference data only (safe to re-run)
    .venv/bin/python tools/seed.py --admin you@example.com          # + admin account (prompts for password)
    .venv/bin/python tools/seed.py --demo                           # + demo organizer, pageants, contestants, votes

Reference data in tools/seed_data/ was exported from the live pageantvote.net database (no user data).
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import random
import sys
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlalchemy import select  # noqa: E402

from app.db import SessionLocal, utcnow  # noqa: E402
from app.models import (Category, Contestant, Content, Gender, HomeCard, HomeCarouselItem, Package, Pageant,  # noqa: E402
                        PageantStatus, Photo, PromoVoting, Role, User, Vote, VotingCurrencyCommission)
from app.security import hash_password  # noqa: E402
from app.services import images, store  # noqa: E402

DATA = ROOT / "tools" / "seed_data"
ASSETS = ROOT / "tools" / "seed_assets"
LEGACY_HOST = "https://pageantvote.net"


def seed_reference(db) -> None:
    for r in json.load(open(DATA / "packages.json")):
        row = db.scalar(select(Package).where(Package.code == r["code"])) or Package(code=r["code"])
        row.name, row.description = r["name"], r["description"]
        row.price, row.validity = Decimal(r["price"]), int(r["validity"])
        for m in ("paypal", "stripe", "tazapay", "paymongo"):
            setattr(row, f"{m}_charge_as", r[f"{m}_charge_as"])
        db.add(row)
    for r in json.load(open(DATA / "commissions.json")):
        row = db.scalar(select(VotingCurrencyCommission).where(VotingCurrencyCommission.currency_code == r["currency_code"])) \
            or VotingCurrencyCommission(currency_code=r["currency_code"])
        row.free_vote_commission = Decimal(r["free_vote_commission"])
        row.premium_price, row.premium_commission = Decimal(r["premium_price"]), Decimal(r["premium_commission"])
        db.add(row)
    for r in json.load(open(DATA / "contents.json")):
        if db.scalar(select(Content).where(Content.area == r["area"])):
            continue  # never overwrite pages edited here
        script = r["script"].replace('src="/system/', f'src="{LEGACY_HOST}/system/').replace('href="/system/', f'href="{LEGACY_HOST}/system/')
        db.add(Content(area=r["area"], title=r["title"], description=r["description"], script=script,
                       enabled=r["enabled"], position=r["position"]))
    if store.get(db, "homepage") is None:
        store.put(db, "homepage", "modern")
    db.commit()
    print("reference data: packages, commission rates, content pages loaded")


def seed_admin(db, email: str) -> None:
    pw = os.environ.get("SEED_ADMIN_PASSWORD") or getpass.getpass(f"Password for {email} (8+ chars): ")
    if len(pw) < 8:
        sys.exit("password too short")
    u = db.scalar(select(User).where(User.email == email.lower())) or User(email=email.lower(), first_name="Site", last_name="Admin")
    u.password_hash, u.role, u.email_verified = hash_password(pw), Role.admin, True
    db.add(u)
    db.commit()
    print(f"admin ready: {email}")


def _img(path: Path, kind: str) -> str:
    return images.save_bytes(path.read_bytes(), kind)


def seed_demo(db) -> None:
    if db.scalar(select(User).where(User.email == "organizer@demo.test")):
        print("demo data already present")
        return
    org = User(email="organizer@demo.test", first_name="Demo", last_name="Organizer", email_verified=True,
               password_hash=hash_password("demo-password"), paypal_email="organizer@demo.test", country="Philippines")
    voter = User(email="voter@demo.test", first_name="Demo", last_name="Voter", email_verified=True,
                 password_hash=hash_password("demo-password"))
    db.add_all([org, voter])
    db.flush()
    models = sorted(ASSETS.glob("model*.jpg"))
    now = utcnow()
    specs = [
        ("Miss & Mister Universe PV 2026", "USD", Category.male_and_female, now - timedelta(days=3), now + timedelta(days=10), "usa_nye_est", "United States", "New York"),
        ("Binibining Pilipinas Online 2026", "PHP", Category.female_only, now - timedelta(days=1), now + timedelta(days=20), "tanzania_gmt_plus_8", "Philippines", "Manila"),
        ("Miss Kenya Digital 2026", "KES", Category.female_only, now + timedelta(days=5), now + timedelta(days=30), "kenya_gmt_plus_3", "Kenya", "Nairobi"),
        ("Mister Global Fan Vote 2025", "USD", Category.male_only, now - timedelta(days=60), now - timedelta(days=30), "usa_pacific_pst", "United States", "Los Angeles"),
    ]
    names_f = ["Ana Reyes", "Bea Santos", "Carla Lim", "Dana Cruz", "Ella Tan", "Faith Mendoza", "Gia Ramos", "Hana Diaz"]
    names_m = ["Aaron Cruz", "Ben Torres", "Carlo Uy", "Dan Lee", "Eli Garcia", "Franco Cortez"]
    for i, (name, cur, cat, start, end, tz, country, city) in enumerate(specs):
        p = Pageant(user_id=org.id, name=name, description=f"Official online voting for {name}.", voting_currency=cur,
                    timezone=tz, category=cat, voting_start=start, voting_end=end, country=country, city=city,
                    status=PageantStatus.published, payment_methods={}, show_transaction_history=True)
        if models:
            p.thumb_image = _img(models[i % len(models)], "pageant_thumb")
        db.add(p)
        db.flush()
        groups = [(Gender.male, names_m), (Gender.female, names_f)] if cat == Category.male_and_female else \
            [(Gender.male if cat == Category.male_only else Gender.female, names_m if cat == Category.male_only else names_f)]
        for g, names in groups:
            for n, cname in enumerate(names[:6], 1):
                c = Contestant(pageant_id=p.id, number=n, name=cname, gender=g, description=random.choice(["", "Quezon City", "Cebu", "Davao", "Nairobi", "Texas"]) or None)
                db.add(c)
                db.flush()
                if models:
                    db.add(Photo(contestant_id=c.id, image=_img(models[(n + i) % len(models)], "photo")))
                if start < now:
                    qty = random.randint(5, 400)
                    db.add(Vote(contestant_id=c.id, user_id=voter.id, quantity=qty, ip_address="127.0.0.1", platform="Seed",
                                created_at=start + timedelta(hours=1)))
                    c.votes_count += qty
                    p.votes_count += qty
        if i == 0:
            db.add(PromoVoting(pageant_id=p.id, promo_start=now - timedelta(hours=2), promo_end=now + timedelta(days=2), multiplier="x2"))
    org.pageants_count = len(specs)
    if not db.scalar(select(HomeCarouselItem)):
        for n, f in enumerate(sorted((ASSETS / "carousel").glob("*"))):
            db.add(HomeCarouselItem(title=f.stem, image=_img(f, "banner"), position=n, published=True))
        for n, f in enumerate(sorted((ASSETS / "cards").glob("*"))):
            db.add(HomeCard(title=f.stem, image=_img(f, "card"), position=n, published=True, link_url="/current"))
    db.commit()
    print("demo data: organizer@demo.test / voter@demo.test (password: demo-password)")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--admin", metavar="EMAIL")
    ap.add_argument("--demo", action="store_true")
    a = ap.parse_args()
    with SessionLocal() as db:
        seed_reference(db)
        if a.admin:
            seed_admin(db, a.admin)
        if a.demo:
            seed_demo(db)


if __name__ == "__main__":
    main()
