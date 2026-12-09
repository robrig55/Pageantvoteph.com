"""Deploy the PageantVote PH rebuild to pageantvoteph.com (Contabo VPS, `ssh contabo`).

    .venv/bin/python tools/deploy_site.py --setup         # first run: user, dirs, venv, database, systemd, nginx
    .venv/bin/python tools/deploy_site.py                 # sync code, apply PROD_* settings, migrate, restart, check
    .venv/bin/python tools/deploy_site.py --env-only      # only apply PROD_* settings and restart
    .venv/bin/python tools/deploy_site.py --dry-run       # show which PROD_* settings are filled in; change nothing
    .venv/bin/python tools/deploy_site.py --import DUMP   # upload a pvph.sql.gz and import it into a NEW database
    .venv/bin/python tools/deploy_site.py --cert          # get the Let's Encrypt certificate (DNS must point here)
    .venv/bin/python tools/deploy_site.py --nginx         # only rewrite + reload the nginx site (after a hostname change)
    .venv/bin/python tools/deploy_site.py --copy-pvcom-home   # pageantvote.com's home banners + cards (re-run after --import)
    .venv/bin/python tools/deploy_site.py --test-email you@example.com

Server layout: code in /opt/pageantvoteph/app (user pvph), virtualenv /opt/pageantvoteph/venv, systemd unit
"pageantvoteph" (uvicorn 127.0.0.1:8002), nginx site "pageantvoteph". The box is shared: the payment gateway
(/opt/pay-gateway, :8000, nginx "pay-gateway") and pageantvote.com (/opt/pageantvote, :8001, nginx "pageantvote")
are never touched. nginx serves /static and /media from disk, and proxies + caches /system (old uploads) from the
live pageantvoteph.com origin, so the 19 GB of legacy uploads are never copied in bulk.

Settings: every PROD_<NAME>=value in the local .env becomes <NAME>=value in the server's .env. Blank PROD_ values
leave the server's value alone, and nothing else from the local .env is copied. The server keeps its own
SECRET_KEY and DATABASE_URL. Uploads (media/) and data/ on the server are never touched.
"""
from __future__ import annotations

import argparse
import shlex
import subprocess
import sys
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
SSH = "contabo"
BASE = "/opt/pageantvoteph"
APP = f"{BASE}/app"
HOST = "pageantvoteph.com"   # cut over from new.pageantvoteph.com on 2026-12-06
ALIASES = ("www.pageantvoteph.com", "new.pageantvoteph.com")   # 301 to HOST
SITE_URL = f"https://{HOST}"
# Certificate: one Let's Encrypt cert for HOST + ALIASES (live/pageantvoteph.com). Until it exists, the older
# new.pageantvoteph.com cert stands in so Cloudflare "Full" mode keeps working during the switch.
CERT_DIRS = (HOST, "new.pageantvoteph.com")
USER = "pvph"
UNIT = "pageantvoteph"
PORT = 8002
WORKERS = 6
LEGACY_ORIGIN = "173.249.26.64"  # old pageantvoteph.com server (nginx on :80), for /system uploads
# Values that are secret: shown as "set" only.
SECRET_WORDS = ("PASSWORD", "SECRET", "API_KEY", "TOKEN")
RSYNC_EXCLUDES = [".venv", ".env*", ".pytest_cache", ".ruff_cache", "__pycache__", "/data/", "/media/", "tools/bin",
                  ".DS_Store"]
# dev/test-only packages that don't belong on the server
SKIP_REQUIREMENTS = ("pgserver", "pytest", "ruff")


def ssh(cmd: str, *, input: str | None = None, check: bool = True) -> str:
    r = subprocess.run(["ssh", "-o", "BatchMode=yes", SSH, cmd], input=input, capture_output=True, text=True, check=False)
    if check and r.returncode != 0:
        sys.exit(f"remote command failed ({r.returncode}): {cmd.splitlines()[0][:120]}\n{r.stderr.strip()}")
    return r.stdout


def prod_settings() -> dict[str, str]:
    local = dotenv_values(ROOT / ".env")
    return {k[len("PROD_"):]: (v or "").strip() for k, v in local.items() if k.startswith("PROD_")}


def is_secret(name: str) -> bool:
    return any(w in name for w in SECRET_WORDS)


def show(settings: dict[str, str]) -> None:
    for name, value in settings.items():
        shown = ("set" if is_secret(name) else value) if value else "(blank: server value kept)"
        print(f"  {name:28} {shown}")


def env_line(name: str, value: str) -> str:
    if value and all(c.isalnum() or c in "-_.:/@+" for c in value):
        return f"{name}={value}"
    return f'{name}="' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def merge_env(current: str, updates: dict[str, str]) -> str:
    lines, done = current.splitlines(), set()
    for i, line in enumerate(lines):
        name = line.split("=", 1)[0].strip()
        if "=" in line and not line.lstrip().startswith("#") and name in updates:
            lines[i] = env_line(name, updates[name])
            done.add(name)
    missing = [n for n in updates if n not in done]
    if missing:
        lines += ["", "# Added by tools/deploy_site.py (from PROD_* in the local .env)"]
        lines += [env_line(n, updates[n]) for n in missing]
    return "\n".join(lines) + "\n"


# Settings that only make sense together: if the first is blank, none of the group is applied yet.
GROUPS = {"SMTP_PASSWORD": ("SMTP_HOST", "SMTP_PORT", "SMTP_USER", "MAIL_FROM")}


def apply_env() -> None:
    prod = prod_settings()
    updates = {k: v for k, v in prod.items() if v}
    for needed, group in GROUPS.items():
        if not prod.get(needed) and any(k in updates for k in group):
            for k in group:
                updates.pop(k, None)
            print(f"settings: {needed} is blank, so {', '.join(group)} are held back until it's filled in")
    if not updates:
        print("settings: no PROD_* values filled in, server .env unchanged")
        return
    current = ssh(f"cat {APP}/.env")
    new = merge_env(current, updates)
    if new == current:
        print("settings: server .env already up to date")
        return
    ssh(f"cp {APP}/.env /root/pageantvoteph.env.bak && umask 077 && cat > {APP}/.env.new && "
        f"chown {USER}:{USER} {APP}/.env.new && mv {APP}/.env.new {APP}/.env", input=new)
    print(f"settings: updated {', '.join(sorted(updates))} (backup: /root/pageantvoteph.env.bak)")


def sync_code() -> None:
    cmd = ["rsync", "-az", "--delete"] + [f"--exclude={e}" for e in RSYNC_EXCLUDES] + [f"{ROOT}/", f"{SSH}:{APP}/"]
    subprocess.run(cmd, check=True)
    reqs = "\n".join(line for line in (ROOT / "requirements.txt").read_text().splitlines()
                     if not line.startswith(SKIP_REQUIREMENTS))
    ssh(f"chown -R {USER}:{USER} {APP} && cat > /tmp/pvph-requirements.txt && "
        f"sudo -u {USER} {BASE}/venv/bin/pip install -q -r /tmp/pvph-requirements.txt", input=reqs + "\n")
    ssh(f"cd {APP} && sudo -u {USER} {BASE}/venv/bin/alembic upgrade head")
    print("code: synced, requirements installed, database migrated")


def restart_and_check() -> None:
    ssh(f"systemctl restart {UNIT}")
    status = ssh(f"for i in $(seq 1 30); do c=$(curl -s -o /dev/null -w '%{{http_code}}' http://127.0.0.1:{PORT}/); "
                 "[ \"$c\" = 200 ] && break; sleep 1; done; echo $c", check=False).strip()
    if status != "200":
        log = ssh(f"journalctl -u {UNIT} -n 30 --no-pager", check=False)
        sys.exit(f"site did not come back (HTTP {status}). Last log lines:\n{log}")
    public = subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", SITE_URL + "/"],
                            capture_output=True, text=True, check=False).stdout
    print(f"restart: ok (server 200, {SITE_URL} {public})")


def test_email(to: str) -> None:
    code = ("from app.config import settings; from app.services import mail; "
            f"ok = mail.send({to!r}, 'Pageant Vote PH test email', 'This is a test email from new.pageantvoteph.com.'); "
            "print('sent' if ok else 'FAILED', 'via', settings.smtp_host or '(no SMTP: written to data/outbox)', "
            "'as', settings.mail_from)")
    out = ssh(f"cd {APP} && sudo -u {USER} {BASE}/venv/bin/python -c {shlex.quote(code)} 2>&1", check=False).strip()
    lines = out.splitlines()
    print("test email:", lines[-1] if lines else "no output")
    if "FAILED" in out:
        print("\n".join(lines[-15:-1]))  # the logged SMTP error


UNIT_FILE = f"""[Unit]
Description=PageantVote PH rebuild (FastAPI) at {HOST}
After=network.target postgresql.service
Requires=postgresql.service

[Service]
User={USER}
Group={USER}
WorkingDirectory={APP}
ExecStart={BASE}/venv/bin/uvicorn app.main:app --host 127.0.0.1 --port {PORT} --workers {WORKERS} --proxy-headers --forwarded-allow-ips=127.0.0.1
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
"""

NGINX_CACHE = """# PageantVote PH: on-disk cache for old uploads (/system) proxied from the legacy pageantvoteph.com server.
proxy_cache_path /var/cache/nginx/pvph_system levels=1:2 keys_zone=pvph_system:50m max_size=25g inactive=60d use_temp_path=off;
"""

PROXY = f"""proxy_pass http://127.0.0.1:{PORT};
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto https;
        proxy_read_timeout 60s;"""

LOCATIONS = f"""    client_max_body_size 20m;
    gzip on; gzip_vary on; gzip_proxied any; gzip_comp_level 5; gzip_min_length 512;
    gzip_types text/css application/javascript application/json image/svg+xml text/plain text/xml;

    # assets carry ?v=<mtime> cache-busters: let browsers and Cloudflare keep them
    location /static/ {{ alias {APP}/app/static/; expires 30d; add_header Cache-Control "public"; access_log off; }}
    location /media/  {{ alias {APP}/media/; expires 7d; add_header Cache-Control "public"; access_log off; }}

    # the old Rails site's home page was /home (bookmarks, shared links)
    location = /home {{ return 301 https://$host/; }}

    # old Paperclip uploads: fetched once from the legacy server, then served from the local cache
    location /system/ {{
        proxy_pass http://{LEGACY_ORIGIN};
        proxy_set_header Host pageantvoteph.com;
        proxy_cache pvph_system;
        proxy_cache_valid 200 301 60d;
        proxy_cache_valid 404 10m;
        proxy_cache_use_stale error timeout updating http_500 http_502 http_503 http_504;
        proxy_cache_lock on;
        proxy_ignore_headers Set-Cookie Cache-Control Expires;
        proxy_hide_header Set-Cookie;
        add_header X-Cache $upstream_cache_status;
        expires 30d;
        access_log off;
    }}
"""


def nginx_site(cert: str | None) -> str:
    """cert: the /etc/letsencrypt/live/<cert> directory to use for 443, or None for http only."""
    aliases = " ".join(ALIASES)
    head = f"""# PageantVote PH at {HOST} ({aliases} redirect here): uvicorn 127.0.0.1:{PORT}, systemd unit "{UNIT}".
# Written by PageantVotePH.com/tools/deploy_site.py. Shares nginx with "pay-gateway" and "pageantvote": don't touch those.
# Behind Cloudflare: port 80 serves Cloudflare "Flexible" mode (X-Forwarded-Proto https) without a redirect loop.
"""
    http = f"""server {{
    listen 80;
    listen [::]:80;
    server_name {HOST};
    include snippets/cloudflare-realip.conf;
    location /.well-known/acme-challenge/ {{ root /var/www/html; }}
{LOCATIONS}
    location / {{
        if ($http_x_forwarded_proto != "https") {{ return 301 https://$host$request_uri; }}
        {PROXY}
    }}
}}

server {{
    listen 80;
    listen [::]:80;
    server_name {aliases};
    location /.well-known/acme-challenge/ {{ root /var/www/html; }}
    location / {{ return 301 https://{HOST}$request_uri; }}
}}
"""
    if not cert:
        return head + http
    tls = f"""    listen 443 ssl http2;
    listen [::]:443 ssl http2;
    ssl_certificate     /etc/letsencrypt/live/{cert}/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/{cert}/privkey.pem;"""
    return head + http + f"""
server {{
{tls}
    server_name {HOST};
    include snippets/cloudflare-realip.conf;
{LOCATIONS}
    location / {{
        {PROXY}
    }}
}}

server {{
{tls}
    server_name {aliases};
    return 301 https://{HOST}$request_uri;
}}
"""


def current_cert() -> str | None:
    for d in CERT_DIRS:
        if ssh(f"test -f /etc/letsencrypt/live/{d}/fullchain.pem && echo yes || echo no").strip() == "yes":
            return d
    return None


def write_nginx() -> None:
    cert = current_cert()
    ssh("mkdir -p /var/cache/nginx/pvph_system && cat > /etc/nginx/conf.d/pageantvoteph-cache.conf", input=NGINX_CACHE)
    ssh(f"cp -a /etc/nginx/sites-available/{UNIT} /root/nginx-{UNIT}.bak 2>/dev/null; "
        f"cat > /etc/nginx/sites-available/{UNIT} && ln -sf /etc/nginx/sites-available/{UNIT} /etc/nginx/sites-enabled/{UNIT}",
        input=nginx_site(cert))
    test = subprocess.run(["ssh", SSH, "nginx -t"], capture_output=True, text=True)
    if test.returncode != 0:
        ssh(f"if [ -f /root/nginx-{UNIT}.bak ]; then cp -a /root/nginx-{UNIT}.bak /etc/nginx/sites-available/{UNIT}; "
            f"else rm -f /etc/nginx/sites-enabled/{UNIT} /etc/nginx/sites-available/{UNIT}; fi; "
            "rm -f /etc/nginx/conf.d/pageantvoteph-cache.conf", check=False)
        sys.exit(f"nginx -t failed, change rolled back:\n{test.stderr}")
    ssh("systemctl reload nginx")
    print(f"nginx: site {UNIT} written ({'https with cert ' + cert if cert else 'http only, run --cert once DNS points here'}), reloaded")


def setup() -> None:
    ssh(f"id -u {USER} >/dev/null 2>&1 || useradd --system --home {BASE} --shell /usr/sbin/nologin {USER}; "
        f"mkdir -p {APP} {BASE}/imports && chown -R {USER}:{USER} {BASE}; "
        f"test -x {BASE}/venv/bin/python || sudo -u {USER} python3 -m venv {BASE}/venv; "
        f"sudo -u {USER} {BASE}/venv/bin/pip install -q --upgrade pip")
    ssh(f"""cd /tmp && (sudo -u postgres psql -Atc "select 1 from pg_roles where rolname='{USER}'" | grep -q 1 || sudo -u postgres createuser {USER}) && """
        f"""(sudo -u postgres psql -Atc "select 1 from pg_database where datname='pageantvoteph'" | grep -q 1 || sudo -u postgres createdb -O {USER} pageantvoteph)""")
    have_env = ssh(f"test -f {APP}/.env && echo yes || echo no").strip() == "yes"
    if not have_env:
        import secrets
        env = (f"APP_ENV=production\nAPP_NAME=Pageant Vote PH\nBASE_URL={SITE_URL}\nSECRET_KEY={secrets.token_urlsafe(48)}\n"
               f"DATABASE_URL=postgresql+psycopg://{USER}@/pageantvoteph?host=/var/run/postgresql\n")
        ssh(f"umask 077 && cat > {APP}/.env && chown {USER}:{USER} {APP}/.env", input=env)
        print("setup: server .env created (SECRET_KEY generated for the server)")
    sync_code()
    ssh(f"cat > /etc/systemd/system/{UNIT}.service && systemctl daemon-reload && systemctl enable -q {UNIT}", input=UNIT_FILE)
    write_nginx()
    print("setup: done")


def import_dump(dump: Path) -> None:
    """Upload a dump and import it into a fresh database pageantvoteph_<date>, then switch DATABASE_URL to it.
    The previous database is kept (rollback = point DATABASE_URL back and restart)."""
    import datetime as _dt
    name = "pageantvoteph_" + _dt.datetime.now().strftime("%Y%m%d_%H%M")
    remote = f"{BASE}/imports/{dump.name}"
    subprocess.run(["rsync", "-a", str(dump), f"{SSH}:{remote}"], check=True)
    ssh(f"chown {USER}:{USER} {remote} && cd /tmp && sudo -u postgres createdb -O {USER} {name}")
    url = f"postgresql+psycopg://{USER}@/{name}?host=/var/run/postgresql"
    print(f"import: loading {dump.name} into {name} (takes ~10 minutes)")
    r = subprocess.run(["ssh", SSH, f"cd {APP} && sudo -u {USER} env DATABASE_URL='{url}' {BASE}/venv/bin/alembic upgrade head "
                        f"&& sudo -u {USER} env DATABASE_URL='{url}' {BASE}/venv/bin/python -u tools/import_legacy.py {remote}"])
    if r.returncode != 0:
        sys.exit(f"import failed; {name} left in place for inspection, site unchanged")
    current = ssh(f"cat {APP}/.env")
    ssh(f"cp {APP}/.env /root/pageantvoteph.env.bak && umask 077 && cat > {APP}/.env.new && "
        f"chown {USER}:{USER} {APP}/.env.new && mv {APP}/.env.new {APP}/.env", input=merge_env(current, {"DATABASE_URL": url}))
    print(f"import: DATABASE_URL now points at {name} (old .env in /root/pageantvoteph.env.bak)")
    restart_and_check()


def get_cert() -> None:
    domains = " ".join(f"-d {d}" for d in (HOST, *ALIASES))
    r = subprocess.run(["ssh", SSH, f"certbot certonly --webroot -w /var/www/html --cert-name {HOST} {domains} --non-interactive --agree-tos "
                        f"--register-unsafely-without-email --keep-until-expiring --deploy-hook 'systemctl reload nginx'"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"certbot failed (do {HOST} and its aliases resolve to this server yet?):\n{r.stdout[-1500:]}{r.stderr[-1500:]}")
    write_nginx()


PVCOM_MEDIA = "/opt/pageantvote/legacy-media/system"   # pageantvote.com's old uploads (read only)


def copy_pvcom_home() -> None:
    """Copy pageantvote.com's homepage banners (hero slideshow) and cards: the image files unchanged into this site's
    media/home/pvcom/, and the rows (title, link, order, published) into the current database. Replaces the banners and
    cards here. Re-run after every --import, which starts a fresh database."""
    pvcom_db = ssh("grep -o '^DATABASE_URL=[^?]*' /opt/pageantvote/app/.env | sed 's#.*/##'").strip()
    our_db = ssh(f"grep -o '^DATABASE_URL=[^?]*' {APP}/.env | sed 's#.*/##'").strip()
    if not pvcom_db or not our_db:
        sys.exit("couldn't read the pageantvote.com or PH DATABASE_URL")
    script = f"""set -e
dest={APP}/media/home/pvcom
mkdir -p $dest
cd /tmp
q() {{ sudo -u postgres psql -d "$1" -AtF '|' -c "$2"; }}
q {pvcom_db} "select 'b', title, '', image, position, published from home_carousel_items
              union all select 'c', title, coalesce(link_url, ''), image, position, published from home_cards" > /tmp/pvcom_home.txt
sql="BEGIN; DELETE FROM home_carousel_items; DELETE FROM home_cards;"
while IFS='|' read -r kind title link image pos pub; do
  case "$image" in legacy:*) src={PVCOM_MEDIA}/$(echo "${{image#legacy:}}" | sed 's#{{style}}#original#') ;; *) continue ;; esac
  name=$kind-$(basename "$src"); cp "$src" "$dest/$name"
  t=$(printf '%s' "$title" | sed "s/'/''/g"); l=$(printf '%s' "$link" | sed "s/'/''/g")
  if [ "$kind" = b ]; then
    sql="$sql INSERT INTO home_carousel_items (title, image, position, published, created_at, updated_at) VALUES ('$t', '/media/home/pvcom/$name', $pos, '$pub'::boolean, now(), now());"
  else
    sql="$sql INSERT INTO home_cards (title, link_url, image, position, published, created_at, updated_at) VALUES ('$t', nullif('$l', ''), '/media/home/pvcom/$name', $pos, '$pub'::boolean, now(), now());"
  fi
done < /tmp/pvcom_home.txt
chown -R {USER}:{USER} {APP}/media
echo "$sql COMMIT;" | sudo -u postgres psql -q -v ON_ERROR_STOP=1 -d {our_db}
rm -f /tmp/pvcom_home.txt
q {our_db} "select (select count(*) from home_carousel_items) || ' banners, ' || (select count(*) from home_cards) || ' cards'"
"""
    print("home: " + ssh("bash -s", input=script).strip() + f" copied from pageantvote.com ({pvcom_db} -> {our_db})")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--env-only", action="store_true")
    ap.add_argument("--test-email", metavar="ADDRESS")
    ap.add_argument("--setup", action="store_true")
    ap.add_argument("--import", dest="dump", metavar="DUMP", type=Path)
    ap.add_argument("--cert", action="store_true")
    ap.add_argument("--nginx", action="store_true", help="only rewrite the nginx site (hostnames, cert) and reload")
    ap.add_argument("--copy-pvcom-home", action="store_true", help="copy pageantvote.com's home banners and cards")
    a = ap.parse_args()
    if a.copy_pvcom_home:
        copy_pvcom_home()
        return
    if a.setup:
        setup()
        apply_env()
        restart_and_check()
        return
    if a.dump:
        import_dump(a.dump)
        return
    if a.cert:
        get_cert()
        return
    if a.nginx:
        write_nginx()
        return
    if a.dry_run:
        print("PROD_* settings in the local .env:")
        show(prod_settings())
        return
    if a.test_email:
        test_email(a.test_email)
        return
    if not a.env_only:
        sync_code()
    apply_env()
    restart_and_check()


if __name__ == "__main__":
    main()
