"""Tiny stdlib HTTP server: Telegram webhook + password-protected /admin dashboard."""
import hashlib
import hmac
import html
import json
import logging
import os
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse, quote

import stats

log = logging.getLogger("admin")
SESSIONS = set()
_SLOCK = threading.Lock()


def webhook_secret(token):
    return hashlib.sha256(("wh:" + token).encode()).hexdigest()[:48]


def _admin_password():
    return os.environ.get("ADMIN_PASSWORD", "")


def _esc(x):
    return html.escape(str(x if x is not None else ""))


def _fmt_size(n):
    n = int(n or 0)
    return f"{n / 1048576:.1f} MB" if n else "-"


PAGE = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>لوحة البوت</title><style>
body{{font-family:system-ui,Arial;margin:0;background:#f4f5f7;color:#222}}
.w{{max-width:1100px;margin:auto;padding:16px}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}}
.c{{background:#fff;border-radius:10px;padding:14px;box-shadow:0 1px 3px #0001}}
.c b{{display:block;font-size:26px}}
table{{width:100%;border-collapse:collapse;background:#fff;border-radius:10px;overflow:hidden;font-size:13px}}
th,td{{padding:7px 9px;border-bottom:1px solid #eee;text-align:right;word-break:break-all}}
th{{background:#eceff3}}
form.f{{display:flex;flex-wrap:wrap;gap:8px;margin:14px 0;background:#fff;padding:10px;border-radius:10px}}
input,select,button{{padding:6px 9px;border:1px solid #ccc;border-radius:6px;font-size:14px}}
button{{background:#2b6cb0;color:#fff;border:0;cursor:pointer}}
button.r{{background:#c53030}} button.g{{background:#2f855a}}
h2{{margin-top:26px}} .ok{{color:#2f855a}} .no{{color:#c53030}}
</style></head><body><div class="w">{body}</div></body></html>"""


def render_login(err=""):
    b = ('<h2>تسجيل الدخول</h2>' + (f'<p class="no">{_esc(err)}</p>' if err else "") +
         '<form method="post" action="/admin/login" class="f">'
         '<input type="password" name="password" placeholder="الباسورد" autofocus>'
         '<button>دخول</button></form>')
    return PAGE.format(body=b)


def render_dashboard(q, csrf):
    t = stats.totals()
    flt = {k: (q.get(k, [""])[0]).strip() for k in ("date", "kind", "domain", "user", "status")}
    rows = stats.latest(flt, 50)
    bl = stats.blocklist()
    doms = stats.domains()

    def sel(name, opts, cur):
        o = '<option value="">الكل</option>' + "".join(
            f'<option value="{_esc(v)}"{" selected" if v == cur else ""}>{_esc(l)}</option>'
            for v, l in opts)
        return f'<select name="{name}">{o}</select>'

    out = ['<h1>📊 لوحة تحكم البوت</h1><div class="cards">']
    for label, val in (("المستخدمين", t["users"]), ("جدد اليوم", t["users_today"]),
                       ("التحميلات", t["downloads"]), ("تحميلات اليوم", t["downloads_today"]),
                       ("نجحت", t["ok"]), ("فشلت", t["failed"])):
        out.append(f'<div class="c">{label}<b>{val}</b></div>')
    out.append("</div>")
    out.append('<form class="f" method="get" action="/admin">'
               f'<input type="date" name="date" value="{_esc(flt["date"])}">'
               + sel("kind", [("video", "فيديو"), ("audio", "صوت"), ("image", "صورة")], flt["kind"])
               + sel("domain", [(d, d) for d in doms], flt["domain"])
               + f'<input name="user" placeholder="ID أو اسم المستخدم" value="{_esc(flt["user"])}">'
               + sel("status", [("ok", "نجحت"), ("fail", "فشلت")], flt["status"])
               + '<button>فلترة</button> <a href="/admin">مسح</a></form>')
    out.append(f'<h2>آخر التحميلات ({len(rows)})</h2><table><tr><th>الوقت (UTC)</th><th>المستخدم</th>'
               '<th>النوع</th><th>الموقع</th><th>اللينك</th><th>الحجم</th><th>الحالة</th><th></th></tr>')
    for r in rows:
        name = r["username"] and "@" + r["username"] or r["first_name"] or ""
        act = ("محظور" if r["blocked"] else
               f'<form method="post" action="/admin/block" style="margin:0">'
               f'<input type="hidden" name="csrf" value="{csrf}">'
               f'<input type="hidden" name="user_id" value="{r["user_id"]}">'
               f'<button class="r">حظر</button></form>')
        out.append(
            f'<tr><td>{_esc(r["ts"])}</td><td>{_esc(name)}<br><small>{r["user_id"]}</small></td>'
            f'<td>{_esc(r["kind"])}</td><td>{_esc(r["domain"])}</td>'
            f'<td><a href="{_esc(r["url"])}" rel="noreferrer">{_esc(r["url"][:60])}</a></td>'
            f'<td>{_fmt_size(r["size"])}</td>'
            f'<td class="{"ok" if r["ok"] else "no"}">{"✓" if r["ok"] else "✗"}</td><td>{act}</td></tr>')
    out.append("</table>")
    out.append(f'<h2>قائمة الحظر ({len(bl)})</h2><table><tr><th>ID</th><th>الاسم</th>'
               '<th>تاريخ الحظر</th><th>عدد تحميلاته</th><th></th></tr>')
    for u in bl:
        name = u["username"] and "@" + u["username"] or u["first_name"] or ""
        out.append(
            f'<tr><td>{u["user_id"]}</td><td>{_esc(name)}</td><td>{_esc(u["blocked_at"])}</td>'
            f'<td>{u["dl"]}</td><td><form method="post" action="/admin/unblock" style="margin:0">'
            f'<input type="hidden" name="csrf" value="{csrf}">'
            f'<input type="hidden" name="user_id" value="{u["user_id"]}">'
            '<button class="g">إلغاء الحظر</button></form></td></tr>')
    out.append("</table>")
    bd = stats.blocked_domains()
    out.append(f'<h2>المواقع المحظورة ({len(bd)})</h2><table><tr><th>الدومين</th>'
               '<th>تاريخ الحظر</th><th>تحميلات سابقة</th><th></th></tr>')
    for d in bd:
        out.append(
            f'<tr><td>{_esc(d["domain"])}</td><td>{_esc(d["blocked_at"])}</td><td>{d["dl"]}</td>'
            '<td><form method="post" action="/admin/unblock_domain" style="margin:0">'
            f'<input type="hidden" name="csrf" value="{csrf}">'
            f'<input type="hidden" name="domain" value="{_esc(d["domain"])}">'
            '<button class="g">إلغاء الحظر</button></form></td></tr>')
    out.append("</table>")
    out.append('<form class="f" method="post" action="/admin/block_domain">'
               f'<input type="hidden" name="csrf" value="{csrf}">'
               '<input name="domain" placeholder="example.com"><button class="r">حظر موقع</button></form>')
    out.append('<h2>حظر بالـID</h2><form class="f" method="post" action="/admin/block">'
               f'<input type="hidden" name="csrf" value="{csrf}">'
               '<input name="user_id" placeholder="Telegram ID"><button class="r">حظر</button></form>')
    return PAGE.format(body="".join(out))


def serve(port, token, secret, on_update):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body=b"", ctype="text/html; charset=utf-8", headers=None):
            if isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _session(self):
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == "sid":
                    with _SLOCK:
                        return v if v in SESSIONS else None
            return None

        def _form(self):
            n = int(self.headers.get("Content-Length") or 0)
            return parse_qs(self.rfile.read(min(n, 100000)).decode(), keep_blank_values=True)

        def do_GET(self):
            u = urlparse(self.path)
            if u.path in ("/", "/health"):
                return self._send(200, "ok", "text/plain")
            if u.path == "/admin":
                if not _admin_password():
                    return self._send(503, "ADMIN_PASSWORD not set", "text/plain")
                sid = self._session()
                if not sid:
                    return self._send(200, render_login())
                return self._send(200, render_dashboard(parse_qs(u.query), sid))
            self._send(404, "not found", "text/plain")

        def do_POST(self):
            u = urlparse(self.path)
            if u.path == "/" + token:
                if not hmac.compare_digest(
                        self.headers.get("X-Telegram-Bot-Api-Secret-Token") or "", secret):
                    return self._send(403, "forbidden", "text/plain")
                n = int(self.headers.get("Content-Length") or 0)
                try:
                    data = json.loads(self.rfile.read(n))
                    if on_update:
                        on_update(data)
                except Exception:
                    log.exception("bad webhook update")
                return self._send(200, "ok", "text/plain")
            if u.path == "/admin/login":
                pw = _admin_password()
                f = self._form()
                if pw and hmac.compare_digest(f.get("password", [""])[0], pw):
                    sid = secrets.token_urlsafe(24)
                    with _SLOCK:
                        SESSIONS.add(sid)
                    return self._send(303, "", headers={
                        "Location": "/admin",
                        "Set-Cookie": f"sid={sid}; HttpOnly; Secure; SameSite=Strict; Path=/"})
                return self._send(401, render_login("باسورد غلط"))
            if u.path in ("/admin/block", "/admin/unblock"):
                sid = self._session()
                f = self._form()
                if not sid or f.get("csrf", [""])[0] != sid:
                    return self._send(403, "forbidden", "text/plain")
                uid = f.get("user_id", [""])[0].strip()
                if uid.lstrip("-").isdigit():
                    if u.path.endswith("/block"):
                        stats.touch_user(int(uid), None, None) if not stats.is_blocked(int(uid)) else None
                    stats.set_blocked(int(uid), u.path.endswith("/block"))
                return self._send(303, "", headers={"Location": "/admin"})
            if u.path in ("/admin/block_domain", "/admin/unblock_domain"):
                sid = self._session()
                f = self._form()
                if not sid or f.get("csrf", [""])[0] != sid:
                    return self._send(403, "forbidden", "text/plain")
                dom = f.get("domain", [""])[0]
                (stats.block_domain if u.path.endswith("/block_domain") else stats.unblock_domain)(dom)
                return self._send(303, "", headers={"Location": "/admin"})
            self._send(404, "not found", "text/plain")

    srv = ThreadingHTTPServer(("0.0.0.0", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log.info("http server on %s", port)
    return srv
