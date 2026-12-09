"""Import the live pageantvoteph.com MySQL dump (Rails app pv2024_ph) into the new PostgreSQL schema.

    DATABASE_URL=...pageantvoteph .venv/bin/python tools/import_legacy.py /path/pvph.sql.gz

Stage 1 streams the mysqldump (gzip) and COPYs the tables we need, as text, into schema `legacy`.
Stage 2 maps them onto the app tables with plain SQL, keeping the legacy ids (so old URLs still work),
then resets sequences and recounts votes. The target tables are emptied first; run it on a fresh database.

How PH differs from the pageantvote.net import this was forked from:
- One currency (PHP) and one zone (Asia/Manila, Rails config.time_zone), so MySQL datetimes are plain UTC:
  no New York wall-clock shuffle. Pageants get voting_currency PHP and timezone Asia/Manila.
- Facebook logins live in users.fb_uid (the authentications table is empty): they become oauth_accounts.
  Facebook ids are per app, so the site must use PH's own Facebook app for old accounts to be found.
- users.deleted/deleted_at -> removed/removed_at; pageants.show_ranking/category_term -> show_rankings/category_other.
- Packages keep their per-method totals (paypal_price, ...), and PVP-30D becomes PR-PHP (the premium code here).
- No voting_currency_commissions: one PHP row from the legacy Vote constants (REG_PRICE 0.05, premium 50 of 170).
- Transactions with no payment_method came from PH's PayMongo-only premium checkout: they become paymongo.
- Paperclip uploads become keys like "legacy:photos/images/000/000/582/{style}/a.jpg", served at /system
  (in production nginx proxies and caches /system from the old server).
- Skipped: versions, webhook_requests, infographs, user_pageant_accesses, countries/states/cities, bundles
  (left out of the dump as well).
"""
from __future__ import annotations

import gzip
import re
import sys
import time
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings  # noqa: E402

WANTED = {
    "users", "authentications", "pageants", "contestants", "photos", "votes", "premium_denominations",
    "premium_transactions", "bulk_votes", "packaged_votes", "user_premia", "promo_votings", "settings", "contents",
    "block_user_requests", "blocked_users", "bonus", "withdrawals",
    "wallet_logs", "wallets", "notes", "pageant_notes", "user_notes", "activities",
}
ZONE = "Asia/Manila"

TOKEN = re.compile(r"'((?:[^'\\]|\\.)*)'|(NULL)|(-?[0-9][0-9.eE+-]*)|(\()|(\))", re.S)
ESC = {"0": "\0", "n": "\n", "r": "\r", "t": "\t", "Z": "\x1a", "b": "\b"}
UNESC = re.compile(r"\\(.)", re.S)


def _unescape(s: str) -> str:
    if "\\" not in s:
        return s
    return UNESC.sub(lambda m: ESC.get(m.group(1), m.group(1)), s).replace("\0", "")


def rows(values: str):
    row = None
    for m in TOKEN.finditer(values):
        s, null, num, op, cl = m.groups()
        if op:
            row = []
        elif cl:
            if row is not None:
                yield row
            row = None
        elif row is not None:
            row.append(None if null else (num if num is not None else _unescape(s)))


def pg_url() -> str:
    return settings.database_url.replace("postgresql+psycopg://", "postgresql://")


def stage1(conn: psycopg.Connection, dump: Path) -> None:
    t0 = time.time()
    conn.execute("DROP SCHEMA IF EXISTS legacy CASCADE; CREATE SCHEMA legacy")
    columns: dict[str, list[str]] = {}
    current, cols = None, []
    counts: dict[str, int] = {}
    with gzip.open(dump, "rt", encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.startswith("CREATE TABLE `"):
                current, cols = line.split("`")[1], []
                continue
            if current and line.startswith("  `"):
                cols.append(line.split("`")[1])
                continue
            if current and line.startswith(")"):
                if current in WANTED:
                    columns[current] = cols
                    defs = ", ".join(f'"{c}" text' for c in cols)
                    conn.execute(f'CREATE TABLE legacy."{current}" ({defs})')
                current = None
                continue
            if line.startswith("INSERT INTO `"):
                table = line.split("`")[1]
                if table not in columns:
                    continue
                values = line[line.index(" VALUES ") + 8:]
                n = len(columns[table])
                with conn.cursor().copy(f'COPY legacy."{table}" FROM STDIN') as cp:
                    for r in rows(values):
                        if len(r) == n:
                            cp.write_row(r)
                            counts[table] = counts.get(table, 0) + 1
    conn.commit()
    print(f"stage 1: loaded {sum(counts.values()):,} rows from {len(counts)} tables in {time.time() - t0:.0f}s")
    for t in sorted(counts):
        print(f"   {t:30} {counts[t]:>9,}")


def _ts(col: str) -> str:
    return f"(CASE WHEN {col} IS NULL OR {col} LIKE '0000%' THEN NULL ELSE ({col})::timestamp AT TIME ZONE 'UTC' END)"


def _paperclip(table: str, attachment: str, id_col: str, name_col: str) -> str:
    part = f"lpad({id_col}, 9, '0')"
    return (f"CASE WHEN {name_col} IS NULL OR {name_col} = '' THEN NULL ELSE 'legacy:{table}/{attachment}/' || "
            f"substr({part},1,3) || '/' || substr({part},4,3) || '/' || substr({part},7,3) || '/{{style}}/' || {name_col} END")


def _b(col: str) -> str:
    return f"(coalesce({col}, '0') = '1')"


def stage2(conn: psycopg.Connection) -> None:
    t0 = time.time()
    rt = ("CASE {c} WHEN 'PremiumTransaction' THEN 'Transaction' WHEN 'PackagedVote' THEN 'DepositRequest' "
          "WHEN 'BlockUserRequest' THEN 'BlockList' ELSE {c} END")
    steps: list[tuple[str, str]] = [
        ("clear", """TRUNCATE users, oauth_accounts, pageants, contestants, photos, promo_votings, votes, packages,
            transactions, gateway_events, deposit_requests, user_premiums, voting_currency_commissions, wallet_logs,
            bonuses, withdrawals, activities, notes, settings, contents, home_carousel_items, home_cards,
            block_lists, blocked_entries RESTART IDENTITY CASCADE"""),
        ("users", f"""INSERT INTO users (id, email, email_verified, first_name, last_name, password_hash, role, gender,
            birth_date, country, location, mobile_no, avatar_url, profile_url, paypal_email, blocked, auto_block,
            disabled, removed, removed_at, merged, code_attempts, last_login_at, votes_count, pageants_count,
            created_at, updated_at)
            SELECT id::int, nullif(left(email, 254), ''), {_b('email_verified')},
              left(coalesce(nullif(first_name, ''), split_part(coalesce(name, ''), ' ', 1)), 80),
              left(coalesce(nullif(last_name, ''), nullif(substr(coalesce(name, ''), length(split_part(coalesce(name, ''), ' ', 1)) + 2), ''), ''), 80),
              CASE WHEN auth ~ '^\\$2[aby]\\$' THEN left(auth, 100) END,
              CASE role WHEN '2' THEN 'admin' WHEN '1' THEN 'vip' ELSE 'user' END,
              CASE gender WHEN '1' THEN 'male' END,
              CASE WHEN birth_date ~ '^[12][0-9]{{3}}-' AND birth_date NOT LIKE '%-00%' THEN birth_date::date END,
              left(country, 80), left(location, 160), left(mobile_no, 40), avatar, url, left(paypal_email, 254),
              {_b('blocked')}, {_b('auto_block')}, {_b('disabled')}, {_b('deleted')}, {_ts('deleted_at')}, {_b('merged')},
              0, {_ts('updated_at')}, coalesce(votes_count, '0')::int, coalesce(pageants_count, '0')::int,
              coalesce({_ts('created_at')}, now()), coalesce({_ts('updated_at')}, now())
            FROM legacy.users"""),
        ("user merges", """UPDATE users u SET merged_to_id = l.merged_to_id::int, merged_by_id = l.merged_by_id::int
            FROM legacy.users l WHERE l.id::int = u.id
              AND (l.merged_to_id IS NULL OR l.merged_to_id::int IN (SELECT id FROM users))
              AND (l.merged_by_id IS NULL OR l.merged_by_id::int IN (SELECT id FROM users))
              AND (l.merged_to_id IS NOT NULL OR l.merged_by_id IS NOT NULL)"""),
        ("oauth accounts", """INSERT INTO oauth_accounts (user_id, provider, uid, created_at, updated_at)
            SELECT DISTINCT ON (provider, uid) user_id, provider, uid, now(), now() FROM (
              SELECT id::int AS user_id, 'facebook' AS provider, left(fb_uid, 120) AS uid, id::int AS ord
                FROM legacy.users WHERE coalesce(fb_uid, '') <> ''
              UNION ALL
              SELECT user_id::int, left(provider, 20), left(uid, 120), id::int
                FROM legacy.authentications WHERE uid <> '' AND provider <> '' AND user_id::int IN (SELECT id FROM users)
            ) a ORDER BY provider, uid, ord"""),
        ("packages", """INSERT INTO packages (id, code, name, description, price, validity, paypal_price, stripe_price,
            tazapay_price, paymongo_price, created_at, updated_at)
            SELECT DISTINCT ON (code) id::int, CASE code WHEN 'PVP-30D' THEN 'PR-PHP' ELSE code END, coalesce(name, code),
              description, coalesce(price, '0')::numeric, coalesce(validity, '0')::int,
              nullif(paypal_price, '0.00')::numeric, nullif(stripe_price, '0.00')::numeric,
              nullif(tazapay_price, '0.00')::numeric, nullif(paymongo_price, '0.00')::numeric, now(), now()
            FROM legacy.premium_denominations ORDER BY code, id::int"""),
        ("commission rates", """INSERT INTO voting_currency_commissions (currency_code, free_vote_commission, premium_price,
            premium_commission, created_at, updated_at)
            SELECT 'PHP', 0.05, coalesce((SELECT price FROM packages WHERE code = 'PR-PHP'), 170), 50, now(), now()"""),
        ("pageants", f"""INSERT INTO pageants (id, user_id, name, description, voting_currency, timezone, category,
            category_other, voting_start, voting_end, country, state, city, status, show_votes, show_rankings,
            show_transaction_history, allow_free_votes, allow_premium, boost_votes, enabled_profit, payment_methods,
            fb_button, join_url, header_image, banner_image, thumb_image, votes_count, created_at, updated_at)
            SELECT id::int, user_id::int, coalesce(name, 'Untitled'), description, 'PHP', '{ZONE}',
              CASE category WHEN '1' THEN 'male_only' WHEN '2' THEN 'female_only' WHEN '3' THEN 'other' ELSE 'male_and_female' END,
              left(category_term, 80), {_ts('voting_start')}, {_ts('voting_end')},
              left(country, 80), left(state, 80), left(city, 80),
              CASE status WHEN '1' THEN 'published' WHEN '2' THEN 'unpublished' WHEN '3' THEN 'deleted' ELSE 'draft' END,
              {_b('show_votes')}, {_b('show_ranking')}, false, true, true, {_b('boost_votes')}, {_b('enabled_profit')},
              '{{}}'::json, fb_button, join_url,
              {_paperclip('pageants', 'headers', 'id', 'header_file_name')},
              {_paperclip('pageants', 'banners', 'id', 'banner_file_name')},
              {_paperclip('pageants', 'thumbs', 'id', 'thumb_file_name')},
              coalesce(votes_count, '0')::int, coalesce({_ts('created_at')}, now()), coalesce({_ts('updated_at')}, now())
            FROM legacy.pageants
            WHERE user_id::int IN (SELECT id FROM users) AND voting_start IS NOT NULL AND voting_end IS NOT NULL"""),
        ("contestants", f"""INSERT INTO contestants (id, pageant_id, number, name, description, gender, deleted,
            votes_count, custom_votes_count, created_at, updated_at)
            SELECT id::int, pageant_id::int, number::int, coalesce(name, ''), description,
              CASE gender WHEN '1' THEN 'male' ELSE 'female' END, status = '1', coalesce(votes_count, '0')::int,
              coalesce(custom_votes_count, vote_count)::int, coalesce({_ts('created_at')}, now()), coalesce({_ts('updated_at')}, now())
            FROM legacy.contestants WHERE pageant_id::int IN (SELECT id FROM pageants)"""),
        ("photos", f"""INSERT INTO photos (id, contestant_id, image, created_at, updated_at)
            SELECT id::int, contestant_id::int, {_paperclip('photos', 'images', 'id', 'image_file_name')},
              coalesce({_ts('created_at')}, now()), coalesce({_ts('updated_at')}, now())
            FROM legacy.photos WHERE contestant_id::int IN (SELECT id FROM contestants) AND coalesce(image_file_name, '') <> ''"""),
        ("promos", f"""INSERT INTO promo_votings (id, pageant_id, promo_start, promo_end, multiplier, created_at, updated_at)
            SELECT id::int, pageant_id::int, {_ts('promo_start')}, {_ts('promo_end')}, coalesce(multiplier, 'x2'), now(), now()
            FROM legacy.promo_votings WHERE pageant_id::int IN (SELECT id FROM pageants)"""),
        ("transactions", f"""INSERT INTO transactions (id, reference, kind, status, user_id, email, package_id, pageant_id,
            contestant_id, price, currency, quantity, promo_multiplier, payment_method, charge_amount, charge_currency,
            processing_fee, service_fee, txn_id, completed_at, canceled_at, created_at, updated_at)
            SELECT t.id::int, 'LEGACY-' || t.id,
              CASE WHEN d.code LIKE 'PR-%' OR d.code LIKE 'PVP-30D%' OR d.code LIKE 'PVP-TRIAL%' THEN 'premium' ELSE 'boost' END,
              CASE t.status WHEN '1' THEN 'completed' WHEN '2' THEN 'failed' WHEN '3' THEN 'canceled' WHEN '4' THEN 'processing' ELSE 'pending' END,
              CASE WHEN t.user_id::int IN (SELECT id FROM users) THEN t.user_id::int END, left(t.email, 254),
              t.premium_denomination_id::int, x.pageant_id,
              CASE WHEN t.contestant_id::int IN (SELECT id FROM contestants) THEN t.contestant_id::int END,
              coalesce(t.price, '0')::numeric, 'PHP',
              coalesce(t.quantity, '1')::int, nullif(t.promo_multiplier, ''),
              CASE WHEN coalesce(t.payment_method, '') = '' THEN 'paymongo' WHEN t.payment_method = 'direct deposit' THEN 'deposit'
                   ELSE t.payment_method END,
              coalesce(t.price, '0')::numeric + coalesce(t.processing_fee, '0')::numeric + coalesce(t.service_fee, '0')::numeric,
              'PHP', coalesce(t.processing_fee, '0')::numeric, coalesce(t.service_fee, '0')::numeric,
              left(coalesce(nullif(t.txn_id, ''), nullif(t.payment_intent_id, '')), 120),
              {_ts('t.completed_at')}, {_ts('t.canceled_at')}, coalesce({_ts('t.created_at')}, now()), coalesce({_ts('t.updated_at')}, now())
            FROM legacy.premium_transactions t
            JOIN packages d ON d.id = t.premium_denomination_id::int
            CROSS JOIN LATERAL (SELECT coalesce(
                (SELECT id FROM pageants WHERE id = t.pageant_id::int),
                (SELECT b.pageant_id::int FROM legacy.bulk_votes b WHERE b.premium_transaction_id = t.id AND b.pageant_id::int IN (SELECT id FROM pageants) LIMIT 1),
                (SELECT c.pageant_id FROM contestants c WHERE c.id = t.contestant_id::int)) AS pageant_id) x
            WHERE x.pageant_id IS NOT NULL"""),
        ("votes", f"""INSERT INTO votes (id, contestant_id, user_id, transaction_id, bought, quantity, ip_address, platform,
            browser, created_at)
            SELECT v.id::int, v.contestant_id::int, CASE WHEN v.user_id::int IN (SELECT id FROM users) THEN v.user_id::int END,
              CASE WHEN v.rn = 1 AND v.premium_transaction_id::int IN (SELECT id FROM transactions) THEN v.premium_transaction_id::int END,
              {_b('v.bought')}, coalesce(v.quantity, '1')::int, left(v.ip_address, 64), left(v.platform, 60), left(v.browser, 80),
              coalesce({_ts('v.created_at')}, now())
            FROM (SELECT *, row_number() OVER (PARTITION BY premium_transaction_id ORDER BY id::int) rn FROM legacy.votes) v
            WHERE v.contestant_id::int IN (SELECT id FROM contestants)"""),
        ("premium memberships", """INSERT INTO user_premiums (user_id, pageant_id, transaction_id, assigned_by_id, txn_ids,
            commission, valid_until, created_at, updated_at)
            SELECT up.user_id::int, up.pageant_id::int,
              max(CASE WHEN up.premium_transaction_id::int IN (SELECT id FROM transactions) THEN up.premium_transaction_id::int END),
              min(CASE WHEN up.assigned_by_id::int IN (SELECT id FROM users) THEN up.assigned_by_id::int END),
              coalesce((SELECT json_agg(DISTINCT trim(both '''" ' FROM m[1])) FROM legacy.user_premia u2,
                 regexp_matches(coalesce(u2.txn_id, ''), '^- *(.+)$', 'gm') m
                 WHERE u2.user_id = up.user_id AND u2.pageant_id = up.pageant_id AND trim(m[1]) NOT IN ('', '''''')), '[]'::json),
              bool_or(up.commission = '1'), max(up.valid_until::date), coalesce(min((up.created_at)::timestamp AT TIME ZONE 'UTC'), now()), now()
            FROM legacy.user_premia up
            WHERE up.user_id::int IN (SELECT id FROM users) AND up.pageant_id::int IN (SELECT id FROM pageants)
              AND up.valid_until IS NOT NULL
            GROUP BY up.user_id, up.pageant_id"""),
        ("direct deposits", f"""INSERT INTO deposit_requests (id, status, user_id, email, package_id, pageant_id, contestant_id,
            reference_no, amount, currency, attachment, notes, created_at, updated_at)
            SELECT pv.id::int, CASE pv.status WHEN '1' THEN 'approved' WHEN '2' THEN 'rejected' ELSE 'pending' END,
              CASE WHEN pv.user_id::int IN (SELECT id FROM users) THEN pv.user_id::int END, coalesce(pv.email, ''),
              coalesce(pv.premium_denomination_id::int, (SELECT id FROM packages WHERE code = 'PVP-BV')), pv.pageant_id::int,
              CASE WHEN pv.contestant_id::int IN (SELECT id FROM contestants) THEN pv.contestant_id::int END,
              coalesce(pv.reference_no, ''), coalesce(pv.amount, '0')::numeric, 'PHP',
              {_paperclip('packaged_votes', 'attachments', 'pv.id', 'pv.attachment_file_name')}, pv.notes,
              coalesce({_ts('pv.created_at')}, now()), coalesce({_ts('pv.updated_at')}, now())
            FROM legacy.packaged_votes pv WHERE pv.pageant_id::int IN (SELECT id FROM pageants)"""),
        ("bonuses", f"""INSERT INTO bonuses (id, user_id, amount, notes, created_at, updated_at)
            SELECT id::int, user_id::int, amount::numeric, notes, coalesce({_ts('created_at')}, now()), now()
            FROM legacy.bonus WHERE user_id::int IN (SELECT id FROM users)"""),
        ("withdrawals", f"""INSERT INTO withdrawals (id, user_id, amount, status, txn_id, notes, created_at, updated_at)
            SELECT id::int, user_id::int, amount::numeric,
              CASE status WHEN '1' THEN 'completed' WHEN '2' THEN 'approved' WHEN '3' THEN 'rejected' ELSE 'pending' END,
              left(txn_id, 120), notes, coalesce({_ts('created_at')}, now()), coalesce({_ts('updated_at')}, now())
            FROM legacy.withdrawals WHERE user_id::int IN (SELECT id FROM users)"""),
        ("wallet ledger", f"""INSERT INTO wallet_logs (id, user_id, amount, note, resource_type, resource_id, created_at, updated_at)
            SELECT l.id::int, w.user_id::int, l.amount::numeric, l.note, {rt.format(c='l.resource_type')}, l.resource_id::int,
              coalesce({_ts('l.created_at')}, now()), now()
            FROM legacy.wallet_logs l JOIN legacy.wallets w ON w.id = l.wallet_id
            WHERE w.user_id::int IN (SELECT id FROM users)"""),
        ("activities", f"""INSERT INTO activities (id, user_id, resource_type, resource_id, action, created_at)
            SELECT id::int, CASE WHEN user_id::int IN (SELECT id FROM users) THEN user_id::int END,
              {rt.format(c='resource_type')}, resource_id::int, nullif(action, ''), coalesce({_ts('created_at')}, now())
            FROM legacy.activities WHERE resource_type IS NOT NULL AND resource_id IS NOT NULL"""),
        ("notes", f"""INSERT INTO notes (resource_type, resource_id, author_id, title, content, created_at, updated_at)
            SELECT resource_type, resource_id::int, CASE WHEN user_id::int IN (SELECT id FROM users) THEN user_id::int END,
              title, content, coalesce({_ts('created_at')}, now()), now() FROM legacy.notes WHERE resource_id IS NOT NULL
            UNION ALL
            SELECT 'Pageant', pageant_id::int, CASE WHEN user_id::int IN (SELECT id FROM users) THEN user_id::int END,
              title, content, coalesce({_ts('created_at')}, now()), now() FROM legacy.pageant_notes WHERE pageant_id IS NOT NULL
            UNION ALL
            SELECT 'User', user_id::int, CASE WHEN author_id::int IN (SELECT id FROM users) THEN author_id::int END,
              title, content, coalesce({_ts('created_at')}, now()), now() FROM legacy.user_notes WHERE user_id IS NOT NULL"""),
        ("settings", """INSERT INTO settings (key, value)
            SELECT key, value FROM legacy.settings WHERE key IN ('blocked_ips', 'blocked_email_domains')
            UNION ALL VALUES ('homepage', 'modern'),
              -- all five on, in the user's order (2026-12-04; the old site had Tazapay and Stripe off)
              ('payment_method_order', 'paymongo,paypal,stripe,tazapay,deposit'),
              ('payment_method_paymongo', '1'), ('payment_method_paypal', '1'), ('payment_method_deposit', '1'),
              ('payment_method_tazapay', '1'), ('payment_method_stripe', '1')"""),
        ("content pages", f"""INSERT INTO contents (id, area, title, description, script, enabled, position, created_at, updated_at)
            SELECT DISTINCT ON (area) id::int, area, coalesce(title, area), description, script, status = '1',
              coalesce(position, '0')::int, coalesce({_ts('created_at')}, now()), coalesce({_ts('updated_at')}, now())
            FROM legacy.contents WHERE area IS NOT NULL ORDER BY area, id::int"""),
        ("block lists", f"""INSERT INTO block_lists (id, user_id, filename, status, created_at, updated_at)
            SELECT id::int, CASE WHEN user_id::int IN (SELECT id FROM users) THEN user_id::int END,
              coalesce(list_file_name, 'list.csv'), coalesce(status, 'processed'), coalesce({_ts('created_at')}, now()), now()
            FROM legacy.block_user_requests"""),
        ("blocked entries", f"""INSERT INTO blocked_entries (id, block_list_id, user_id, active, fb_uid, name, email, created_at, updated_at)
            SELECT id::int, CASE WHEN block_user_request_id::int IN (SELECT id FROM block_lists) THEN block_user_request_id::int END,
              CASE WHEN user_id::int IN (SELECT id FROM users) THEN user_id::int END, {_b('active')},
              nullif(left(fb_uid, 120), ''), left(name, 200), nullif(lower(left(email, 254)), ''),
              coalesce({_ts('created_at')}, now()), now()
            FROM legacy.blocked_users"""),
        ("recount votes", """
            UPDATE contestants c SET votes_count = coalesce(v.total, 0)
              FROM (SELECT c2.id, (SELECT sum(quantity) FROM votes WHERE contestant_id = c2.id) total FROM contestants c2) v
             WHERE v.id = c.id;
            UPDATE pageants p SET votes_count = coalesce((SELECT sum(c.votes_count) FROM contestants c WHERE c.pageant_id = p.id AND NOT c.deleted), 0)"""),
    ]
    for name, sql in steps:
        t = time.time()
        with conn.cursor() as cur:
            cur.execute(sql)
            n = cur.rowcount
        print(f"   {name:22} {n if n >= 0 else '':>9}  ({time.time() - t:.1f}s)")
    for table in ("users", "oauth_accounts", "pageants", "contestants", "photos", "promo_votings", "votes", "packages",
                  "transactions", "deposit_requests", "user_premiums", "voting_currency_commissions", "wallet_logs",
                  "bonuses", "withdrawals", "activities", "notes", "contents", "home_carousel_items", "home_cards",
                  "block_lists", "blocked_entries"):
        conn.execute(f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), coalesce((SELECT max(id) FROM {table}), 0) + 1, false)")
    conn.commit()
    print(f"stage 2 done in {time.time() - t0:.0f}s")


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    dump = Path(sys.argv[1])
    with psycopg.connect(pg_url()) as conn:
        if "--skip-load" not in sys.argv:
            stage1(conn, dump)
        stage2(conn)
        if "--keep-staging" not in sys.argv:
            conn.execute("DROP SCHEMA legacy CASCADE")
            conn.commit()


if __name__ == "__main__":
    main()
