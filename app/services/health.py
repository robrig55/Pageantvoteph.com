"""Live figures for Manage > Site Health (/manage/health), ported from pageantvote.com (same page as vantle.com/manage/health).

`snapshot(db)` returns RAM, disk, CPU, server details, record counts and whether the outside
services the site depends on answer. Server figures come from /proc and statvfs (Linux), so on a
Mac in development some of them are None. Slow parts (folder sizes, outside checks) are cached so
the page can refresh every 30 s without load.
"""
from __future__ import annotations

import os
import platform
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from ..config import settings
from ..models import Pageant, PageantStatus, Transaction, TxStatus, User

_cache: dict[str, tuple[float, object]] = {}
_lock = threading.Lock()


def cached(key: str, ttl: float, fn):
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    val = fn()
    with _lock:
        _cache[key] = (time.time(), val)
    return val


def meminfo() -> dict | None:
    try:
        m = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":", 1)
                m[k] = int(v.split()[0]) * 1024
    except OSError:
        return None
    total, avail = m.get("MemTotal", 0), m.get("MemAvailable", m.get("MemFree", 0))
    return {"total": total, "used": total - avail, "free": avail,
            "swap_total": m.get("SwapTotal", 0), "swap_used": m.get("SwapTotal", 0) - m.get("SwapFree", 0)}


def _cpu_times() -> tuple[int, int]:
    with open("/proc/stat") as f:
        vals = [int(x) for x in f.readline().split()[1:]]
    return sum(vals), vals[3] + (vals[4] if len(vals) > 4 else 0)


def cpu_percent() -> float | None:
    try:
        t1, i1 = _cpu_times()
        time.sleep(0.25)
        t2, i2 = _cpu_times()
    except OSError:
        return None
    dt = t2 - t1
    return round(100.0 * (dt - (i2 - i1)) / dt, 1) if dt > 0 else 0.0


def app_rss() -> int | None:
    """Memory of this site: the uvicorn master and its workers (we are one of the workers)."""
    if not os.path.isdir("/proc/self"):
        return None
    master, total = os.getppid(), 0
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/stat") as f:
                ppid = int(f.read().rsplit(")", 1)[1].split()[1])
            if int(pid) != master and ppid != master:
                continue
            with open(f"/proc/{pid}/status") as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        total += int(line.split()[1]) * 1024
        except (OSError, ValueError, IndexError):
            continue
    return total


def folder_size(path: Path | None) -> int:
    total = 0
    if not path:
        return 0
    for root, _, files in os.walk(path):
        for fn in files:
            try:
                total += os.lstat(os.path.join(root, fn)).st_size
            except OSError:
                pass
    return total


def os_name() -> str:
    try:
        with open("/etc/os-release") as f:
            for line in f:
                if line.startswith("PRETTY_NAME="):
                    return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return platform.system()


def uptime() -> int | None:
    try:
        with open("/proc/uptime") as f:
            return int(float(f.read().split()[0]))
    except OSError:
        return None


def check_http(name: str, url: str) -> dict:
    t = time.time()
    try:
        r = httpx.get(url, timeout=8, follow_redirects=False)
        return {"name": name, "ok": r.status_code < 500, "code": r.status_code, "ms": int((time.time() - t) * 1000)}
    except httpx.HTTPError as e:
        return {"name": name, "ok": False, "code": None, "ms": None, "error": type(e).__name__}


def check_tcp(name: str, host: str, port: int) -> dict:
    t = time.time()
    try:
        with socket.create_connection((host, port), timeout=8):
            pass
        return {"name": name, "ok": True, "code": f"port {port} open", "ms": int((time.time() - t) * 1000)}
    except OSError as e:
        return {"name": name, "ok": False, "code": None, "ms": None, "error": type(e).__name__}


def _targets() -> list:
    t: list = [(check_http, settings.base_url.split("://", 1)[-1], settings.base_url.rstrip("/") + "/")]
    if settings.gateway_url:
        t.append((check_http, "Payment gateway (" + urlsplit(settings.gateway_url).netloc + ")",
                  settings.gateway_url.rstrip("/") + "/health"))
    if settings.google_client_id:
        t.append((check_http, "Google sign-in", "https://oauth2.googleapis.com/tokeninfo"))
    if settings.facebook_client_id:
        t.append((check_http, "Facebook sign-in", "https://graph.facebook.com/"))
    if settings.legacy_origin_url:
        # PH: old photos (/system/...) are fetched from the old pageantvoteph.com server on first view, then cached
        t.append((check_http, "Old photos server (" + urlsplit(settings.legacy_origin_url).netloc + ")",
                  settings.legacy_origin_url.rstrip("/") + "/"))
    if settings.smtp_host:
        t.append((check_tcp, f"Email ({settings.smtp_host})", settings.smtp_host, settings.smtp_port))
    return t


def outside() -> list[dict]:
    targets = _targets()
    with ThreadPoolExecutor(len(targets)) as ex:
        return list(ex.map(lambda t: t[0](*t[1:]), targets))


def _db_size(db: Session) -> int | None:
    try:
        if db.bind.dialect.name == "postgresql":
            return int(db.scalar(text("SELECT pg_database_size(current_database())")))
        path = db.bind.url.database
        return sum(os.path.getsize(p) for p in (path, path + "-wal") if p and os.path.exists(p))
    except Exception:  # noqa: BLE001 - report, don't crash the health page
        return None


def snapshot(db: Session) -> dict:
    try:
        db.execute(text("SELECT 1"))
        records = {
            "pageants": db.scalar(select(func.count(Pageant.id)).where(Pageant.status != PageantStatus.deleted)) or 0,
            "users": db.scalar(select(func.count(User.id))) or 0,
            "paid_orders": db.scalar(select(func.count(Transaction.id)).where(Transaction.status == TxStatus.completed)) or 0,
        }
        db_ok = True
    except Exception:  # noqa: BLE001
        db.rollback()
        records, db_ok = {}, False
    st = os.statvfs("/")
    disk_total, disk_free = st.f_blocks * st.f_frsize, st.f_bavail * st.f_frsize
    mem = meminfo()
    if mem is not None:
        mem["app"] = app_rss()
    try:
        load = [round(x, 2) for x in os.getloadavg()]
    except OSError:
        load = None
    media = cached("media_size", 600, lambda: folder_size(settings.media_dir) + folder_size(settings.legacy_media_dir))
    return {
        "checked_at": int(time.time()),
        "memory": mem,
        "disk": {"total": disk_total, "used": disk_total - disk_free, "free": disk_free,
                 "database": _db_size(db), "media": media},
        "cpu": {"percent": cpu_percent(), "cores": os.cpu_count() or 1, "load": load},
        "server": {"host": socket.gethostname(), "system": f"{os_name()} · kernel {platform.release()}",
                   "uptime": uptime(), "database_ok": db_ok,
                   "media_writable": os.access(settings.media_dir, os.W_OK), "records": records},
        "services": cached("outside", 60, outside),
    }
