"""Persistent bot stats: users + downloads in SQLite.

DB path: DB_PATH env var, else /data/bot.db when a /data volume exists,
else bot.db next to this file.
"""
import os
import sqlite3
import threading
from datetime import datetime, timezone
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
