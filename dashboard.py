"""Dashboard for the bot.

  python dashboard.py      # on its own (e.g. to look at backtests while the bot is off)
  The bot starts it automatically unless you run: python bot.py --no-dashboard

Default: only this computer can open it (http://127.0.0.1:8787), no PIN needed.
With a PIN in config.json ("dashboard": {"pin": "..."}) you can also open it:
  - on your phone on the same Wi-Fi ("allow_phone": true), and/or
  - from the public GitHub Pages copy of the dashboard-web folder ("allowed_origins").
It never sees your API key. The only thing it can change is Pause / Resume new trades.
"""
import hmac
import json
import re
import os
import secrets
import socket
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from common import ALLOWED_TIMEFRAMES, replace_file

HERE = os.path.dirname(os.path.abspath(__file__))
LOGS = os.path.join(HERE, "logs")
WEB = os.path.join(HERE, "dashboard-web")    # the same files the public GitHub Pages repo holds
STOP_FILE = os.path.join(HERE, "STOP")
TIMEFRAMES = ["1m", "2m", "3m", "5m", "10m", "15m", "30m"]
STATIC = {"/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
          "/sw.js": ("sw.js", "text/javascript"),
          "/icon-192.png": ("icon-192.png", "image/png"),
          "/icon-512.png": ("icon-512.png", "image/png")}


def read_json(name, default=None):
    try:
        with open(os.path.join(LOGS, name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def tail_jsonl(name, n):
    path = os.path.join(LOGS, name)
    if not os.path.exists(path):
        return []
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        block = min(size, 600_000)
        f.seek(size - block)
        lines = f.read().decode("utf-8", errors="replace").splitlines()
    if block < size:
        lines = lines[1:]           # first line may be cut
    out = []
    for line in lines[-n:]:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def backtest_list():
    out = []
    for tf in TIMEFRAMES:
        bt = read_json(f"backtest-{tf}.json")
        if bt:
            out.append({k: bt.get(k) for k in ("timeframe", "made", "days", "coins", "trades", "win_rate", "net",
                                                "return_pct", "fees", "profit_factor", "max_dd_pct",
                                                "buy_hold_pct", "exits", "start")})
    return out


def clean(o):
    """Replace NaN/Infinity (not valid JSON) with None."""
    if isinstance(o, float):
        return o if o == o and o not in (float("inf"), float("-inf")) else None
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, list):
        return [clean(v) for v in o]
    return o


class Auth:
    """PIN login. The token is HMAC(secret, PIN): it survives bot restarts and
    stops working as soon as you change the PIN. The secret lives in
    .dashboard-secret (never commit it)."""

    def __init__(self, pin):
        self.pin = pin or ""
        self.fails = {}          # ip -> (count, first_fail_time)
        path = os.path.join(HERE, ".dashboard-secret")
        if not os.path.exists(path):
            with open(path, "w", encoding="utf-8") as f:
                f.write(secrets.token_hex(32))
        with open(path, encoding="utf-8") as f:
            self.secret = f.read().strip()

    @property
    def needed(self):
        return bool(self.pin)

    def token(self):
        return hmac.new(self.secret.encode(), ("pin:" + self.pin).encode(), "sha256").hexdigest()

    def locked(self, ip):
        n, t0 = self.fails.get(ip, (0, 0))
        if time.time() - t0 >= 300:
            self.fails.pop(ip, None)
            return False
        return n >= 5

    def login(self, ip, pin):
        if not self.needed or self.locked(ip):
            return None
        if hmac.compare_digest(str(pin).encode(), self.pin.encode()):
            self.fails.pop(ip, None)
            return self.token()
        n, t0 = self.fails.get(ip, (0, time.time()))
        self.fails[ip] = (n + 1, t0)
        return None

    def ok(self, auth_header):
        if not self.needed:
            return False
        tok = (auth_header or "").removeprefix("Bearer ").strip()
        return bool(tok) and hmac.compare_digest(tok, self.token())


def make_handler(auth, allowed_origins):
    allowed_origins = {o.rstrip("/") for o in allowed_origins}

    class Handler(BaseHTTPRequestHandler):
        server_version = "r3u"
        sys_version = ""

        def log_message(self, *a):
            pass

        # ----- who is asking -----
        def origin(self):
            return self.headers.get("Origin")

        def cross_origin(self):
            o = self.origin()
            return bool(o) and o.rstrip("/") not in (f"http://{self.headers.get('Host')}",
                                                     f"https://{self.headers.get('Host')}")

        def local_same_origin(self):
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
            return (self.client_address[0] in ("127.0.0.1", "::1") and host in ("127.0.0.1", "localhost", "::1")
                    and not self.cross_origin())

        def allowed(self):
            """May this request read data / press Pause?"""
            if self.cross_origin() and self.origin().rstrip("/") not in allowed_origins:
                return False
            if auth.ok(self.headers.get("Authorization")):
                return True
            # Without a PIN, only this computer's own browser on the bot's own page.
            return not auth.needed and self.local_same_origin()

        def _send(self, code, body, ctype, extra=None):
            data = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            o = self.origin()
            if o and o.rstrip("/") in allowed_origins:
                self.send_header("Access-Control-Allow-Origin", o)
                self.send_header("Vary", "Origin")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(clean(obj), allow_nan=False, default=str), "application/json")

        def do_OPTIONS(self):          # CORS preflight from the GitHub Pages copy
            o = self.origin()
            if not o or o.rstrip("/") not in allowed_origins:
                return self._send(403, "origin not allowed", "text/plain")
            self._send(204, b"", "text/plain", {
                "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                "Access-Control-Allow-Headers": "Authorization, Content-Type, X-R3U",
                "Access-Control-Allow-Private-Network": "true",
                "Access-Control-Max-Age": "600"})

        def do_GET(self):
            u = urlparse(self.path)
            if u.path in ("/", "/index.html"):
                return self._file("index.html", "text/html; charset=utf-8")
            if u.path in STATIC:                     # app files hold no data
                return self._file(*STATIC[u.path])
            if u.path == "/api/hello":
                return self._json({"app": "r3u-scalper", "needs_pin": auth.needed,
                                   "ok": self.allowed()})
            if not u.path.startswith("/api/"):
                return self._send(404, "not found", "text/plain")
            if not self.allowed():
                return self._json({"error": "login needed"}, 401)
            if u.path == "/api/all":
                status = read_json("status.json")
                if status:
                    status["paused_by_you"] = os.path.exists(STOP_FILE)
                return self._json({
                    "status": status,
                    "signals": read_json("signals.json"),
                    "scanner": read_json("scanner.json"),
                    "trades": tail_jsonl("trades.jsonl", 1000),
                    "decisions": tail_jsonl("decisions.jsonl", 400),
                    "equity": tail_jsonl("equity.jsonl", 3000),
                    "backtests": backtest_list(),
                    "paused_by_you": os.path.exists(STOP_FILE),
                    # The Demo / Actual trade switch works only in a browser on this PC, never from a phone or GitHub Pages.
                    "switch": {"on_this_pc": self.local_same_origin(),
                               "has_key": bool(os.environ.get("COINS_API_KEY") and os.environ.get("COINS_API_SECRET"))},
                })
            if u.path == "/api/chart":
                # one coin's chart: from the live signals if it's in your list, else from the last scan
                sym = parse_qs(u.query).get("symbol", [""])[0]
                if not re.fullmatch(r"[A-Z0-9]{2,20}", sym):
                    return self._send(400, "bad coin name", "text/plain")
                for name in ("signals.json", "scan-charts.json"):
                    snap = ((read_json(name) or {}).get("coins") or {}).get(sym)
                    if snap:
                        return self._json(snap)
                return self._json({"error": "no chart for this coin yet"}, 404)
            if u.path == "/api/backtest":
                tf = parse_qs(u.query).get("tf", [""])[0]
                if tf not in TIMEFRAMES:
                    return self._send(400, "bad timeframe", "text/plain")
                return self._json(read_json(f"backtest-{tf}.json"))
            self._send(404, "not found", "text/plain")

        def _file(self, name, ctype):
            try:
                with open(os.path.join(WEB, name), "rb") as f:
                    data = f.read()
            except OSError:
                return self._send(404, "file missing: " + name, "text/plain")
            self._send(200, data, ctype)

        def do_POST(self):
            u = urlparse(self.path)
            try:
                n = max(0, min(int(self.headers.get("Content-Length") or 0), 2000))
            except ValueError:
                n = 0
            body = self.rfile.read(n).decode(errors="replace")
            if self.cross_origin() and self.origin().rstrip("/") not in allowed_origins:
                return self._send(403, "origin not allowed", "text/plain")
            if u.path == "/api/login":
                ip = self.client_address[0]
                if not auth.needed:
                    return self._json({"error": "No PIN is set in config.json, so only this computer can open the dashboard."}, 400)
                if auth.locked(ip):
                    return self._json({"error": "Too many wrong PINs. Wait 5 minutes."}, 429)
                try:
                    pin = json.loads(body or "{}").get("pin", "")
                except ValueError:
                    pin = ""
                tok = auth.login(ip, pin)
                return self._json({"token": tok}) if tok else self._json({"error": "Wrong PIN"}, 401)
            # Controls need a login (or this PC with no PIN) plus a custom header,
            # which blocks plain cross-site form posts.
            if not self.allowed() or self.headers.get("X-R3U") != "1":
                return self._send(403, "forbidden", "text/plain")
            if u.path == "/api/pause":
                with open(STOP_FILE, "w", encoding="utf-8") as f:
                    f.write("Paused from the dashboard at %s\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
                return self._json({"paused": True})
            if u.path == "/api/mode":
                try:
                    req = json.loads(body or "{}")
                except ValueError:
                    req = {}
                want = req.get("mode")
                if want not in ("paper", "live"):
                    return self._json({"error": "mode must be paper or live"}, 400)
                if want == "live":
                    if not self.local_same_origin():
                        return self._json({"error": "Actual trading can only be turned on in a browser on the PC "
                                                    "that runs the bot."}, 403)
                    if str(req.get("confirm", "")).strip() != "LIVE":
                        return self._json({"error": "Type LIVE to confirm."}, 400)
                    if not (os.environ.get("COINS_API_KEY") and os.environ.get("COINS_API_SECRET")):
                        return self._json({"error": "No Coins.ph API key in the .env file on this PC yet."}, 400)
                os.makedirs(LOGS, exist_ok=True)
                with open(os.path.join(LOGS, "mode-request.json"), "w", encoding="utf-8") as f:
                    json.dump({"mode": want, "t": int(time.time() * 1000)}, f)
                return self._json({"requested": want})
            if u.path == "/api/timeframe":
                # The header's candle picker. The bot switches between checks and saves it in config.json.
                try:
                    tf = json.loads(body or "{}").get("timeframe")
                except ValueError:
                    tf = None
                if tf not in ALLOWED_TIMEFRAMES:
                    return self._json({"error": "timeframe must be one of " + ", ".join(ALLOWED_TIMEFRAMES)}, 400)
                os.makedirs(LOGS, exist_ok=True)
                with open(os.path.join(LOGS, "timeframe-request.json"), "w", encoding="utf-8") as f:
                    json.dump({"timeframe": tf, "t": int(time.time() * 1000)}, f)
                return self._json({"requested": tf})
            if u.path == "/api/scanner":
                # Add / Not now / Remove on a coin, or the auto-pick checkbox. The bot acts on it within seconds.
                try:
                    req = json.loads(body or "{}")
                except ValueError:
                    req = {}
                act, sym = req.get("action"), str(req.get("symbol") or "")
                if act not in ("add", "dismiss", "remove", "auto_pick"):
                    return self._json({"error": "unknown action"}, 400)
                if act != "auto_pick" and not re.fullmatch(r"[A-Z0-9]{2,20}", sym):
                    return self._json({"error": "bad coin name"}, 400)
                item = {"action": act, "symbol": sym or None, "value": bool(req.get("value")),
                        "t": int(time.time() * 1000)}
                os.makedirs(LOGS, exist_ok=True)
                path = os.path.join(LOGS, "scanner-request.json")
                try:
                    with open(path, encoding="utf-8") as f:
                        queue = json.load(f)
                    queue = queue if isinstance(queue, list) else []
                except (OSError, ValueError):
                    queue = []
                queue = (queue + [item])[-50:]
                tmp = path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(queue, f)
                replace_file(tmp, path)
                return self._json({"queued": item})
            if u.path == "/api/resume":
                if os.path.exists(STOP_FILE):
                    os.remove(STOP_FILE)
                return self._json({"paused": False})
            self._send(404, "not found", "text/plain")

    return Handler


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))        # no packet is sent; just picks the LAN interface
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return None


def settings(cfg):
    d = (cfg or {}).get("dashboard", {})
    # DASHBOARD_PIN in .env wins, so the PIN never has to sit in config.json.
    pin = os.environ.get("DASHBOARD_PIN") or d.get("pin", "")
    return (d.get("port", 8787), bool(d.get("allow_phone")), str(pin).strip(),
            d.get("allowed_origins", []))


def serve(cfg=None, open_browser=True, log=None):
    say = log.info if log else print
    port, allow_phone, pin, origins = settings(cfg)
    host = "127.0.0.1"
    if pin and len(pin) < 6:
        say("Dashboard: the PIN in config.json is shorter than 6 characters, so it is ignored. "
            "Only this computer can open the dashboard.")
        pin = ""
    if allow_phone:
        if pin:
            host = "0.0.0.0"
        else:
            say("Dashboard: allow_phone is on but no PIN (6+ characters) is set, so the phone link stays OFF.")
    if origins and not pin:
        say("Dashboard: allowed_origins is set but no PIN, so the GitHub Pages copy can't connect. Set a PIN.")
    auth = Auth(pin)
    os.makedirs(LOGS, exist_ok=True)
    httpd = ThreadingHTTPServer((host, port), make_handler(auth, origins if pin else []))
    url = f"http://127.0.0.1:{port}"
    say(f"Dashboard on this computer: {url}")
    if host == "0.0.0.0":
        ip = lan_ip()
        say(f"Dashboard on your phone (same Wi-Fi): http://{ip or 'YOUR-PC-IP'}:{port}  (PIN required)")
    if open_browser:
        target = url
        pages = str(((cfg or {}).get("dashboard", {}) or {}).get("pages_url", "") or "").strip()
        if pages and pin:
            # The GitHub Pages copy fills in this PC's address by itself; you only type the PIN.
            target = pages.rstrip("/") + "/?bot=" + url
        elif pages:
            say("Dashboard: pages_url is set but there is no PIN, so the local dashboard opens instead.")
        say(f"Opening the dashboard: {target}")
        threading.Timer(1.5, lambda: webbrowser.open(target)).start()
    httpd.serve_forever()


def start_in_background(cfg, log=None):
    t = threading.Thread(target=serve, args=(cfg, True, log), daemon=True)
    t.start()
    return t


if __name__ == "__main__":
    sys.path.insert(0, HERE)
    from common import load_config, load_env
    load_env()
    try:
        serve(load_config(sys.argv[1] if len(sys.argv) > 1 else None))
    except KeyboardInterrupt:
        pass
