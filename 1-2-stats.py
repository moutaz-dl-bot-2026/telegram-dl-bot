"""Persistent bot stats: users + downloads in SQLite.

DB path: DB_PATH env var, else /data/bot.db when a /data volume exists,
else bot.db next to this file.
"""
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

_lock = threading.Lock()
_conn = None


def _db_path():
    p = os.environ.get("DB_PATH", "").strip()
    if p:
        return p
    if os.path.isdir("/data"):
        return "/data/bot.db"
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot.db")


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _today():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def init():
    global _conn
    if _conn is not None:
        return
    _conn = sqlite3.connect(_db_path(), check_same_thread=False)
    with _lock, _conn:
        _conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users(
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                first_seen TEXT,
                last_seen TEXT,
                blocked INTEGER DEFAULT 0,
                blocked_at TEXT
            );
            CREATE TABLE IF NOT EXISTS downloads(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                kind TEXT,
                url TEXT,
                domain TEXT,
                size INTEGER,
                ok INTEGER,
                ts TEXT
            );
            CREATE TABLE IF NOT EXISTS blocked_domains(
                domain TEXT PRIMARY KEY,
                blocked_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_dl_ts ON downloads(ts);
            CREATE INDEX IF NOT EXISTS idx_dl_user ON downloads(user_id);
            """
        )


def _ensure():
    if _conn is None:
        init()


def _domain_of(url):
    try:
        d = urlparse(url).netloc.lower()
        return d[4:] if d.startswith("www.") else d
    except Exception:
        return ""


def touch_user(user_id, username, first_name):
    """Insert or refresh the user; return True if the user is blocked."""
    if not user_id:
        return False
    _ensure()
    now = _now()
    with _lock, _conn:
        row = _conn.execute(
            "SELECT blocked FROM users WHERE user_id=?", (user_id,)).fetchone()
        if row is None:
            _conn.execute(
                "INSERT INTO users(user_id,username,first_name,first_seen,last_seen)"
                " VALUES(?,?,?,?,?)",
                (user_id, username or "", first_name or "", now, now))
            blocked = 0
        else:
            _conn.execute(
                "UPDATE users SET username=?,first_name=?,last_seen=? WHERE user_id=?",
                (username or "", first_name or "", now, user_id))
            blocked = row[0]
    return bool(blocked)


def record(user_id, kind, url, size, ok):
    """Record one download attempt."""
    _ensure()
    with _lock, _conn:
        _conn.execute(
            "INSERT INTO downloads(user_id,kind,url,domain,size,ok,ts)"
            " VALUES(?,?,?,?,?,?,?)",
            (user_id or 0, kind or "", url or "", _domain_of(url or ""),
             int(size or 0), 1 if ok else 0, _now()))


def totals():
    _ensure()
    t = _today()
    with _lock:
        users = _conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        users_today = _conn.execute(
            "SELECT COUNT(*) FROM users WHERE first_seen >= ?", (t,)).fetchone()[0]
        downloads, ok = _conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(ok),0) FROM downloads").fetchone()
        downloads_today, ok_today = _conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(ok),0) FROM downloads WHERE ts >= ?",
            (t,)).fetchone()
    return {
        "users": users,
        "users_today": users_today,
        "downloads": downloads,
        "downloads_today": downloads_today,
        "ok": ok,
        "failed": downloads - ok,
        "ok_today": ok_today,
    }


def domains():
    _ensure()
    with _lock:
        rows = _conn.execute(
            "SELECT DISTINCT domain FROM downloads WHERE domain != ''"
            " ORDER BY domain").fetchall()
    return [r[0] for r in rows]


def latest(filters=None, limit=50):
    """Newest downloads joined with user info, honoring filters.

    filters keys: date (YYYY-MM-DD), kind, domain, user (id or username
    substring), status ("ok" or "fail").
    """
    _ensure()
    filters = filters or {}
    where, args = [], []
    if filters.get("date"):
        where.append("d.ts >= ? AND d.ts < ?")
        args += [filters["date"], filters["date"] + " 99"]
    if filters.get("kind"):
        where.append("d.kind = ?")
        args.append(filters["kind"])
    if filters.get("domain"):
        where.append("d.domain = ?")
        args.append(filters["domain"])
    if filters.get("user"):
        u = str(filters["user"])
        if u.isdigit():
            where.append("d.user_id = ?")
            args.append(int(u))
        else:
            where.append("(u.username LIKE ? OR u.first_name LIKE ?)")
            args += ["%" + u + "%", "%" + u + "%"]
    if filters.get("status") == "ok":
        where.append("d.ok = 1")
    elif filters.get("status") == "fail":
        where.append("d.ok = 0")
    sql = (
        "SELECT d.id,d.user_id,d.kind,d.url,d.domain,d.size,d.ok,d.ts,"
        " u.username,u.first_name,u.blocked"
        " FROM downloads d LEFT JOIN users u ON u.user_id = d.user_id")
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY d.id DESC LIMIT ?"
    args.append(int(limit))
    with _lock:
        cur = _conn.execute(sql, args)
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


def blocklist():
    """Blocked users with their pre-ban download count."""
    _ensure()
    with _lock:
        cur = _conn.execute(
            "SELECT u.user_id,u.username,u.first_name,u.blocked_at,"
            " (SELECT COUNT(*) FROM downloads d WHERE d.user_id = u.user_id) AS dl"
            " FROM users u WHERE u.blocked = 1 ORDER BY u.blocked_at DESC")
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


def set_blocked(user_id, blocked):
    _ensure()
    with _lock, _conn:
        _conn.execute(
            "UPDATE users SET blocked=?, blocked_at=? WHERE user_id=?",
            (1 if blocked else 0, _now() if blocked else None, user_id))


def is_blocked(user_id):
    _ensure()
    with _lock:
        row = _conn.execute(
            "SELECT blocked FROM users WHERE user_id=?", (user_id,)).fetchone()
    return bool(row and row[0])


def norm_domain(d):
    d = (d or "").strip().lower()
    if "//" in d:
        d = urlparse(d).netloc
    d = d.split("/")[0].split(":")[0]
    return d[4:] if d.startswith("www.") else d


def block_domain(domain):
    d = norm_domain(domain)
    if not d or "." not in d:
        return
    _ensure()
    with _lock, _conn:
        _conn.execute("INSERT OR REPLACE INTO blocked_domains VALUES(?,?)", (d, _now()))


def unblock_domain(domain):
    _ensure()
    with _lock, _conn:
        _conn.execute("DELETE FROM blocked_domains WHERE domain=?", (norm_domain(domain),))


def blocked_domains():
    _ensure()
    with _lock:
        cur = _conn.execute(
            "SELECT b.domain,b.blocked_at,"
            " (SELECT COUNT(*) FROM downloads d WHERE d.domain=b.domain OR d.domain LIKE '%.'||b.domain)"
            " FROM blocked_domains b ORDER BY b.blocked_at DESC")
        return [{"domain": r[0], "blocked_at": r[1], "dl": r[2]} for r in cur.fetchall()]


def is_domain_blocked(url):
    d = _domain_of(url)
    if not d:
        return False
    _ensure()
    parts = d.split(".")
    cands = [".".join(parts[i:]) for i in range(len(parts) - 1)]
    with _lock:
        for c in cands:
            if _conn.execute("SELECT 1 FROM blocked_domains WHERE domain=?", (c,)).fetchone():
                return True
    return False


# ---------------- app (Android) + ads stats ----------------
_app_ready = False


def _ensure_app():
    global _app_ready
    if _app_ready:
        return
    _ensure()
    with _lock, _conn:
        _conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS app_installs(
                install TEXT PRIMARY KEY,
                first_seen TEXT,
                last_seen TEXT,
                version TEXT,
                platform TEXT,
                first_open INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS app_days(
                day TEXT,
                install TEXT,
                opens INTEGER DEFAULT 0,
                merges INTEGER DEFAULT 0,
                PRIMARY KEY(day, install)
            );
            CREATE TABLE IF NOT EXISTS ads_stats(
                app_id TEXT,
                date TEXT,
                impressions INTEGER DEFAULT 0,
                clicks INTEGER DEFAULT 0,
                ctr REAL DEFAULT 0,
                fill_rate REAL DEFAULT 0,
                ecpm REAL DEFAULT 0,
                revenue REAL DEFAULT 0,
                updated_at TEXT,
                PRIMARY KEY(app_id, date)
            );
            CREATE INDEX IF NOT EXISTS idx_app_days_day ON app_days(day);
            CREATE INDEX IF NOT EXISTS idx_ads_date ON ads_stats(date);
            """
        )
    _app_ready = True


def _as_int(v, default=0):
    try:
        return int(float(v))
    except Exception:
        return default


def _as_float(v, default=0.0):
    try:
        return float(v)
    except Exception:
        return default


def app_ping(data):
    """Record one app ping (open or merge). Never raises on missing fields."""
    data = data or {}
    install = str(data.get("install") or "").strip()[:80]
    if not install:
        return
    event = str(data.get("event") or "open").strip().lower()
    count = max(0, _as_int(data.get("count"), 0))
    version = str(data.get("version") or "")[:20]
    platform = str(data.get("platform") or "")[:20]
    _ensure_app()
    now, day = _now(), _today()
    with _lock, _conn:
        row = _conn.execute(
            "SELECT first_open FROM app_installs WHERE install=?", (install,)).fetchone()
        if row is None:
            _conn.execute(
                "INSERT INTO app_installs(install,first_seen,last_seen,version,platform,first_open)"
                " VALUES(?,?,?,?,?,0)", (install, now, now, version, platform))
            first_open = 0
        else:
            first_open = row[0] or 0
            _conn.execute(
                "UPDATE app_installs SET last_seen=?,version=?,platform=? WHERE install=?",
                (now, version, platform, install))
        if event == "merge":
            _conn.execute(
                "INSERT INTO app_days(day,install,opens,merges) VALUES(?,?,0,?)"
                " ON CONFLICT(day,install) DO UPDATE SET merges = merges + excluded.merges",
                (day, install, count))
        else:
            _conn.execute(
                "INSERT INTO app_days(day,install,opens,merges) VALUES(?,?,1,0)"
                " ON CONFLICT(day,install) DO UPDATE SET opens = opens + 1",
                (day, install))
            if not first_open:
                _conn.execute(
                    "UPDATE app_installs SET first_open=1 WHERE install=?", (install,))


def ads_upsert(data):
    """Upsert one ads day for one app_id."""
    data = data or {}
    app_id = str(data.get("app_id") or "").strip()[:40]
    day = str(data.get("date") or "").strip()[:10]
    if not day:
        day = _today()
    _ensure_app()
    with _lock, _conn:
        _conn.execute(
            "INSERT INTO ads_stats(app_id,date,impressions,clicks,ctr,fill_rate,ecpm,revenue,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(app_id,date) DO UPDATE SET"
            " impressions=excluded.impressions, clicks=excluded.clicks, ctr=excluded.ctr,"
            " fill_rate=excluded.fill_rate, ecpm=excluded.ecpm, revenue=excluded.revenue,"
            " updated_at=excluded.updated_at",
            (app_id, day, _as_int(data.get("impressions")), _as_int(data.get("clicks")),
             _as_float(data.get("ctr")), _as_float(data.get("fill_rate")),
             _as_float(data.get("ecpm")), _as_float(data.get("revenue")), _now()))


def app_stats(days=30):
    """Totals the app dashboard needs."""
    days = max(1, min(_as_int(days, 30) or 30, 365))
    _ensure_app()
    now = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    d7 = (now - timedelta(days=6)).strftime("%Y-%m-%d")
    d30 = (now - timedelta(days=29)).strftime("%Y-%m-%d")
    with _lock:
        def one(sql, args=()):
            r = _conn.execute(sql, args).fetchone()
            return (r[0] if r and r[0] is not None else 0)

        installs_total = one("SELECT COUNT(*) FROM app_installs")
        installs_today = one(
            "SELECT COUNT(*) FROM app_installs WHERE first_seen >= ?", (today,))
        first_opens = one("SELECT COUNT(*) FROM app_installs WHERE first_open=1")
        dau = one("SELECT COUNT(DISTINCT install) FROM app_days WHERE day=?", (today,))
        wau = one("SELECT COUNT(DISTINCT install) FROM app_days WHERE day>=?", (d7,))
        mau = one("SELECT COUNT(DISTINCT install) FROM app_days WHERE day>=?", (d30,))
        opens_total = one("SELECT COALESCE(SUM(opens),0) FROM app_days")
        opens_today = one("SELECT COALESCE(SUM(opens),0) FROM app_days WHERE day=?", (today,))
        merges_total = one("SELECT COALESCE(SUM(merges),0) FROM app_days")
        merges_today = one("SELECT COALESCE(SUM(merges),0) FROM app_days WHERE day=?", (today,))
        merges_7d = one("SELECT COALESCE(SUM(merges),0) FROM app_days WHERE day>=?", (d7,))
        cur = _conn.execute(
            "SELECT date,COALESCE(SUM(impressions),0),COALESCE(SUM(clicks),0),"
            " COALESCE(AVG(fill_rate),0),COALESCE(SUM(revenue),0)"
            " FROM ads_stats WHERE date>=? GROUP BY date ORDER BY date ASC",
            ((now - timedelta(days=days - 1)).strftime("%Y-%m-%d"),))
        hist = [{"date": r[0], "impressions": r[1], "clicks": r[2],
                 "fill_rate": round(r[3], 4), "revenue": round(r[4], 4)}
                for r in cur.fetchall()]
    imp = sum(h["impressions"] for h in hist)
    clk = sum(h["clicks"] for h in hist)
    rev = sum(h["revenue"] for h in hist)
    fills = [h["fill_rate"] for h in hist if h["fill_rate"]]
    ads = {
        "date": hist[-1]["date"] if hist else None,
        "impressions": imp,
        "clicks": clk,
        "ctr": round(clk / imp, 4) if imp else 0,
        "fill_rate": round(sum(fills) / len(fills), 4) if fills else 0,
        "ecpm": round(rev / imp * 1000, 4) if imp else 0,
        "revenue": round(rev, 4),
    }
    return {
        "installs_total": installs_total,
        "installs_today": installs_today,
        "first_opens_total": first_opens,
        "dau": dau, "wau": wau, "mau": mau,
        "opens_total": opens_total, "opens_today": opens_today,
        "merges_total": merges_total, "merges_today": merges_today, "merges_7d": merges_7d,
        "ads": ads,
        "ads_history": hist,
        "updated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
