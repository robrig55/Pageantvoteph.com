# PageantVote PH (rebuild) — new.pageantvoteph.com

A modern rebuild of pageantvoteph.com (Rails 4.1 / Ruby 2.4 / MySQL 5.5 on Ubuntu 20.04, `ssh pageantvoteph`),
forked on 2026-12-03 from the PageantVote.net rebuild (`../PageantVote.net`, live as pageantvote.com).

**Stack:** Python 3.12 · FastAPI · SQLAlchemy 2 · Alembic · PostgreSQL 16 · Jinja templates styled with **Tailwind CSS v4**
(standalone CLI, no Node) and made interactive with **htmx**. Payments go through the shared gateway
**pay.pageantvote.com** (gateway site `pageantvoteph`, project `../PageantVote.com`).

Why this stack is faster than the old site: no Rails/Passenger boot, async ASGI server with several workers, a real
PostgreSQL schema with indexes on every lookup, server-rendered HTML with htmx partial updates (no SPA bundle), one
minified CSS file, nginx serving static files and cached legacy uploads directly. Pages render in 3–10 ms on the full
live data set (1M users, 2.4M votes); the old site's time to first byte is 0.5–0.9 s.

## Run locally

```bash
.venv/bin/python tools/local_postgres.py         # start local Postgres (shared cluster with PageantVote.net; DBs pageantvoteph*)
.venv/bin/alembic upgrade head
tools/build_css.sh                               # build app/static/css/site.css
.venv/bin/uvicorn app.main:app --port 8010 --reload
.venv/bin/pytest                                 # 53 end-to-end tests (database pageantvoteph_test)
```

Port 8010 because 8000–8003 are taken by the gateway and other local projects. Old uploads (`/system/...`) redirect to
the live pageantvoteph.com (`LEGACY_MEDIA_URL`). Locally `GATEWAY_URL` is blank, so checkout uses the built-in
simulator and never charges anyone. Emails go to http://localhost:8010/dev/outbox.

## What's PH-specific (vs. the PageantVote.net rebuild)

- **One currency and zone:** every pageant is PHP and Asia/Manila (`SITE_CURRENCY`, `TIMEZONE_DEFAULT` in
  `app/constants.py`); the organizer form doesn't ask for either. Money shows as ₱; withdrawals need ₱100+.
- **Fees on top, so the site receives the package price** (user's rule, 2026-12-04; `GROSS_UP_FEES` in
  `app/constants.py`): total = (price + fixed fee) / (1 − percent), rounded up. PayMongo is **GCash only** (2.5%;
  the gateway limits PH's checkout with `SITE_PAGEANTVOTEPH_PAYMONGO_METHODS=gcash`), PayPal 4.4% + ₱15, Stripe is
  charged in **HK$** (converted at the snapshot's highest rate, then 3.9% + HK$2.35). E.g. ₱100 → GCash ₱102.57,
  ₱200 → PayPal ₱224.90. The old stored per-method totals (`packages.paymongo_price`, …) are ignored for these three;
  Tazapay still uses its stored total, else no fee.
- **PayPal minimum:** greyed out ("Minimum US$2") for packages worth less than US$2 before fees (so the ₱100 pack
  can't use PayPal). The other methods have no minimum.
- **Payment methods:** PayMongo, PayPal, Stripe, Tazapay, Direct Deposit, all on, in that order (migration
  `c5f8a1e2d704`; Settings › Payment gateways). Tazapay asks for the payer's name and (if logged out or without an
  email) email in the Boost window, shown only while Tazapay is selected, as on pageantvote.com.
- **Commissions:** one PHP row — ₱0.05 per free vote, ₱50 per paid premium (₱170), 70% of boosts. No commissions
  subdomain.
- **Sign-in options:** Facebook is live; Gmail and email (plus LinkedIn and X) show greyed out with "Coming soon".
  Switch them on with `EMAIL_LOGIN=true` / `GOOGLE_LOGIN=true` (Google also needs its keys). While email is off, the
  server refuses email sign-in, sign-up and password resets; staff can still sign in with a password at `/login?staff=1`.
- **Login:** old accounts are Facebook logins (`users.fb_uid` → `oauth_accounts`). Facebook ids are per app, so the site
  uses PH's own Facebook app (id 473986140775020, copied from the old server).
- Branding "Pageant Vote PH", Philippines copy on the homepage, Messenger m.me/PageantVotePH, transaction refs `PVPH-…`.

## Live data

`tools/import_legacy.py` reads a mysqldump of `pv2024_ph` (tables not needed are left out of the dump) and maps it onto
the new schema, keeping the old ids (pageant 1124 is still `/pageants/1124`). Snapshots live in
`../PageantVote.com/data/backups/pageantvoteph/<date>/pvph.sql.gz`. Take one read-only (InnoDB, no locks):

```bash
ssh pageantvoteph 'cd /home/deploy/pv2024_ph; P=$(grep -A8 "^production" current/config/database.yml | grep password | awk "{print \$2}" | tr -d "\"'\''"); I=""; for t in versions webhook_requests infographs user_pageant_accesses countries states cities bundles schema_migrations; do I="$I --ignore-table=pv2024_ph.$t"; done; MYSQL_PWD=$P nice -n 19 /usr/local/mysql/bin/mysqldump -uroot -h127.0.0.1 --single-transaction --skip-lock-tables --quick --default-character-set=utf8mb4 $I pv2024_ph | nice -n 19 gzip -6' > pvph.sql.gz
```

Import locally: `.venv/bin/python tools/import_legacy.py path/to/pvph.sql.gz` (about 11 minutes; empties the target DB
first). Checked on 2026-12-03: every user, pageant, contestant, vote and transaction comes across, and per-contestant
vote totals match the old site exactly at the snapshot time. Note the old server's clock is CET while MySQL stores UTC.

## Production: new.pageantvoteph.com

On the Contabo VPS (`ssh contabo`) next to the gateway (`/opt/pay-gateway`, :8000) and pageantvote.com
(`/opt/pageantvote`, :8001); neither is touched by this project's tools.

- Code `/opt/pageantvoteph/app` (user `pvph`), venv `/opt/pageantvoteph/venv`, systemd unit `pageantvoteph`
  (uvicorn 127.0.0.1:8002, 6 workers), nginx site `pageantvoteph` + `/etc/nginx/conf.d/pageantvoteph-cache.conf`.
- Database: each `--import` creates a new `pageantvoteph_<YYYYMMDD_HHMM>` and switches `DATABASE_URL` to it; older ones
  stay as rollbacks (`/root/pageantvoteph.env.bak` holds the previous `.env`).
- nginx serves `/static` and `/media` from disk with long cache headers, and proxies `/system` (19 GB of old uploads)
  from the old server's origin, caching each file on disk for 60 days (`X-Cache` header shows HIT/MISS). Nothing is
  copied in bulk; before the old server is retired, rsync its `shared/public/system` here and switch to `LEGACY_MEDIA_DIR`.
- Behind Cloudflare. Port 80 works in Flexible mode; `--cert` adds a Let's Encrypt cert and the 443 server.

```bash
.venv/bin/python tools/deploy_site.py --setup            # first time only (done 2026-12-03)
.venv/bin/python tools/deploy_site.py                    # sync code, PROD_* settings, migrate, restart, check
.venv/bin/python tools/deploy_site.py --env-only
.venv/bin/python tools/deploy_site.py --import path/to/pvph.sql.gz   # fresh live data into a new database
.venv/bin/python tools/deploy_site.py --copy-pvcom-home  # pageantvote.com's home banners + cards (re-run after --import)
.venv/bin/python tools/deploy_site.py --cert             # once new.pageantvoteph.com resolves to 77.216.132.35
.venv/bin/python tools/deploy_site.py --test-email you@example.com
```

Production settings are the `PROD_<NAME>` lines in the local `.env` (gateway URL + secret, Facebook app, SendGrid).
Mail goes out as "Pageant Vote PH <no-reply@pageantvote.com>" because only pageantvote.com is authenticated in SendGrid.

## Not done yet

- reCAPTCHA and Google login are off (the old site had neither in this form).
- The old Rails server (173.249.26.64) is in maintenance (503) since the cut-over but must stay up: nginx here
  proxies `/system` uploads from it. Its pre-maintenance nginx config is in /root/pv2024_ph.nginx.pre-maintenance.

## Cut-over (done 2026-12-06)

pageantvoteph.com moved from the old Rails server to this site at 01:00 Manila: maintenance page on the old site,
final dump (`../PageantVote.com/data/backups/pageantvoteph/2026-12-06-cutover/`), import into
`pageantvoteph_20261206_0105`, Cloudflare apex A record → 77.216.132.35, Let's Encrypt cert for pageantvoteph.com +
www + new, gateway `SITE_PAGEANTVOTEPH_CALLBACK_URL` → pageantvoteph.com. www, new.pageantvoteph.com and the old `/home`
URL redirect to https://pageantvoteph.com/. Rollback: DNS back to 173.249.26.64 and restore the old nginx config there.
The `--import` over SSH can hang after the import itself has finished (the legacy schema is gone, data is complete):
check the target DB and switch `DATABASE_URL` by hand if the tool never returns.
