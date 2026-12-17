#!/usr/bin/env python3
"""Paper trading site: login, MFA TOTP, account, orders, and PnL.

Uses SQLite and only the Alpaca paper API.
"""

import argparse
import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

PAPER_BASE = "https://paper-api.alpaca.markets"
APP_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("APP_DB", os.path.join(APP_DIR, "trading.db"))
SCHEMA = os.path.join(APP_DIR, "schema.sql")
STATIC = os.path.join(APP_DIR, "static")
VERSION = "0.1.0"


def now():
    return datetime.now(timezone.utc)


def now_text():
    return now().strftime("%Y-%m-%dT%H:%M:%SZ")


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = db()
    with open(SCHEMA, encoding="utf-8") as fh:
        conn.executescript(fh.read())
    row = conn.execute("SELECT COUNT(*) AS n FROM version_updates").fetchone()
    if row["n"] == 0:
        conn.execute(
            "INSERT INTO version_updates (version, deployed_at, note) VALUES (?, ?, ?)",
            (VERSION, now_text(), "initial paper trading site"),
        )
    conn.commit()
    conn.close()


def hash_password(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120000).hex()


def new_totp_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def totp_code(secret, for_time=None):
    padded = secret + "=" * ((8 - len(secret) % 8) % 8)
    key = base64.b32decode(padded, casefold=True)
    counter = int((time.time() if for_time is None else for_time) // 30)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return "%06d" % (number % 1000000)


def totp_ok(secret, code):
    code = (code or "").strip()
    if not code.isdigit():
        return False
    current = int(time.time())
    for delta in (-30, 0, 30):
        if hmac.compare_digest(totp_code(secret, current + delta), code):
            return True
    return False


def create_user(username, password):
    init_db()
    salt = secrets.token_hex(16)
    secret = new_totp_secret()
    conn = db()
    conn.execute(
        "INSERT INTO users (username, password_hash, password_salt, totp_secret, created_at) VALUES (?, ?, ?, ?, ?)",
        (username, hash_password(password, salt), salt, secret, now_text()),
    )
    conn.commit()
    conn.close()
    return secret


def alpaca(method, path, body=None):
    url = PAPER_BASE + path
    if url.startswith("https://api.alpaca.markets"):
        raise RuntimeError("拒绝连接实盘地址。")
    key = os.environ.get("APCA_API_KEY_ID", "").strip()
    secret = os.environ.get("APCA_API_SECRET_KEY", "").strip()
    if not key or not secret:
        raise RuntimeError("服务器上没有设置 Alpaca 模拟盘密钥。")
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("APCA-API-KEY-ID", key)
    req.add_header("APCA-API-SECRET-KEY", secret)
    req.add_header("Accept", "application/json")
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        raise RuntimeError("HTTP %s: %s" % (exc.code, detail)) from exc


def save_snapshot(account):
    equity = account.get("equity")
    last_equity = account.get("last_equity")
    pnl = None
    try:
        pnl = str(float(equity) - float(last_equity))
    except (TypeError, ValueError):
        pnl = None
    conn = db()
    conn.execute(
        "INSERT INTO account_snapshots (captured_at, cash, equity, buying_power, last_equity) VALUES (?, ?, ?, ?, ?)",
        (now_text(), account.get("cash"), equity, account.get("buying_power"), last_equity),
    )
    conn.execute(
        "INSERT INTO pnl_records (captured_at, equity, last_equity, pnl) VALUES (?, ?, ?, ?)",
        (now_text(), equity, last_equity, pnl),
    )
    conn.commit()
    conn.close()
    return pnl


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def send_json(self, status, payload, cookie=None):
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(raw)

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode())

    def cookie_token(self):
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            name, _, value = part.strip().partition("=")
            if name == "session":
                return value
        return ""

    def session(self, need_mfa=True):
        token = self.cookie_token()
        if not token:
            return None
        conn = db()
        row = conn.execute("SELECT * FROM sessions WHERE token = ?", (token,)).fetchone()
        conn.close()
        if not row:
            return None
        if row["expires_at"] < now_text():
            return None
        if need_mfa and not row["mfa_ok"]:
            return None
        return row

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            return self.send_file("index.html", "text/html; charset=utf-8")
        if path == "/api/me":
            row = self.session(need_mfa=False)
            if not row:
                return self.send_json(401, {"error": "未登录"})
            return self.send_json(200, {"logged_in": True, "mfa_ok": bool(row["mfa_ok"])})
        if path == "/api/account":
            if not self.session():
                return self.send_json(401, {"error": "需要登录并通过 MFA"})
            try:
                account = alpaca("GET", "/v2/account")
                pnl = save_snapshot(account)
            except Exception as exc:
                return self.send_json(502, {"error": str(exc)})
            return self.send_json(200, {
                "status": account.get("status"),
                "currency": account.get("currency"),
                "cash": account.get("cash"),
                "equity": account.get("equity"),
                "buying_power": account.get("buying_power"),
                "last_equity": account.get("last_equity"),
                "pnl": pnl,
                "paper": True,
            })
        if path == "/api/positions":
            if not self.session():
                return self.send_json(401, {"error": "需要登录并通过 MFA"})
            try:
                positions = alpaca("GET", "/v2/positions")
            except Exception as exc:
                return self.send_json(502, {"error": str(exc)})
            return self.send_json(200, {"positions": positions})
        if path == "/api/orders":
            if not self.session():
                return self.send_json(401, {"error": "需要登录并通过 MFA"})
            conn = db()
            rows = [dict(row) for row in conn.execute("SELECT * FROM orders ORDER BY id DESC LIMIT 50")]
            conn.close()
            return self.send_json(200, {"orders": rows})
        if path == "/api/pnl":
            if not self.session():
                return self.send_json(401, {"error": "需要登录并通过 MFA"})
            conn = db()
            rows = [dict(row) for row in conn.execute("SELECT * FROM pnl_records ORDER BY id DESC LIMIT 50")]
            conn.close()
            return self.send_json(200, {"pnl": rows})
        if path == "/api/versions":
            if not self.session():
                return self.send_json(401, {"error": "需要登录并通过 MFA"})
            conn = db()
            rows = [dict(row) for row in conn.execute("SELECT * FROM version_updates ORDER BY id DESC")]
            conn.close()
            return self.send_json(200, {"versions": rows})
        self.send_json(404, {"error": "没有这个地址"})

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            body = self.read_json()
        except Exception:
            return self.send_json(400, {"error": "请求内容不是 JSON"})
        if path == "/api/login":
            return self.login(body)
        if path == "/api/mfa":
            return self.mfa(body)
        if path == "/api/logout":
            token = self.cookie_token()
            conn = db()
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
            conn.commit()
            conn.close()
            return self.send_json(200, {"ok": True}, "session=; HttpOnly; Path=/; Max-Age=0")
        if path == "/api/orders":
            return self.place_order(body)
        self.send_json(404, {"error": "没有这个地址"})

    def login(self, body):
        username = (body.get("username") or "").strip()
        password = body.get("password") or ""
        conn = db()
        user = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        ok = bool(user) and hmac.compare_digest(user["password_hash"], hash_password(password, user["password_salt"]))
        conn.execute(
            "INSERT INTO login_events (username, success, detail, created_at) VALUES (?, ?, ?, ?)",
            (username, 1 if ok else 0, "password", now_text()),
        )
        if not ok:
            conn.commit()
            conn.close()
            return self.send_json(401, {"error": "账号或密码不正确"})
        token = secrets.token_urlsafe(32)
        expires = (now() + timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M:%SZ")
        conn.execute(
            "INSERT INTO sessions (token, user_id, mfa_ok, created_at, expires_at) VALUES (?, ?, 0, ?, ?)",
            (token, user["id"], now_text(), expires),
        )
        conn.commit()
        conn.close()
        cookie = "session=%s; HttpOnly; Path=/; SameSite=Lax" % token
        return self.send_json(200, {"ok": True, "mfa_required": True}, cookie)

    def mfa(self, body):
        row = self.session(need_mfa=False)
        if not row:
            return self.send_json(401, {"error": "请先输入账号和密码"})
        conn = db()
        user = conn.execute("SELECT * FROM users WHERE id = ?", (row["user_id"],)).fetchone()
        ok = bool(user) and totp_ok(user["totp_secret"], body.get("code"))
        conn.execute(
            "INSERT INTO login_events (username, success, detail, created_at) VALUES (?, ?, ?, ?)",
            (user["username"] if user else "", 1 if ok else 0, "mfa", now_text()),
        )
        if not ok:
            conn.commit()
            conn.close()
            return self.send_json(401, {"error": "验证码不正确"})
        conn.execute("UPDATE sessions SET mfa_ok = 1 WHERE token = ?", (row["token"],))
        conn.commit()
        conn.close()
        return self.send_json(200, {"ok": True})

    def place_order(self, body):
        if not self.session():
            return self.send_json(401, {"error": "需要登录并通过 MFA"})
        symbol = (body.get("symbol") or "").strip().upper()
        side = (body.get("side") or "").strip().lower()
        qty = (body.get("qty") or "").strip()
        notional = (body.get("notional") or "").strip()
        if symbol not in ("BTC/USD", "ETH/USD"):
            return self.send_json(400, {"error": "只允许 BTC/USD 或 ETH/USD"})
        if side not in ("buy", "sell"):
            return self.send_json(400, {"error": "side 只能是 buy 或 sell"})
        if bool(qty) == bool(notional):
            return self.send_json(400, {"error": "qty 和 notional 只能填一个"})
        payload = {
            "symbol": symbol,
            "side": side,
            "type": "market",
            "time_in_force": "gtc",
        }
        if qty:
            payload["qty"] = qty
        else:
            payload["notional"] = notional
        try:
            order = alpaca("POST", "/v2/orders", payload)
        except Exception as exc:
            return self.send_json(502, {"error": str(exc)})
        conn = db()
        conn.execute(
            """INSERT INTO orders
               (alpaca_order_id, symbol, side, qty, notional, order_type, status, filled_avg_price, submitted_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                order.get("id"), symbol, side, qty or None, notional or None,
                "market", order.get("status"), order.get("filled_avg_price"), now_text(),
            ),
        )
        conn.commit()
        conn.close()
        return self.send_json(200, {"order": order, "paper": True})

    def send_file(self, name, content_type):
        path = os.path.join(STATIC, name)
        with open(path, "rb") as fh:
            raw = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--create-user", metavar="USERNAME")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    init_db()
    if args.create_user:
        password = os.environ.get("APP_NEW_PASSWORD", "")
        if not password:
            raise SystemExit("请先设置 APP_NEW_PASSWORD，不要把密码发到聊天里。")
        secret = create_user(args.create_user, password)
        print("user created:", args.create_user)
        print("TOTP secret:", secret)
        print("把这个 TOTP secret 加到验证器 App 里。不要发到聊天里。")
        return
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print("paper trading site on http://%s:%s version %s" % (args.host, args.port, VERSION), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
