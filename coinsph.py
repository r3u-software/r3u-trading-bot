"""Small Coins.ph spot API client (standard library only).

Docs: https://docs.coins.ph/rest-api/
- Public endpoints need no key.
- Signed endpoints send the key in the X-COINS-APIKEY header and an
  HMAC-SHA256 hex signature of the query string made with the secret.
"""
import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal, ROUND_DOWN, ROUND_UP

BASE_URL = "https://api.pro.coins.ph"

# Intervals Coins.ph serves directly. Others (2m, 10m) are built from 1m.
NATIVE_INTERVALS = {"1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d"}


def interval_minutes(interval):
    unit = interval[-1]
    n = int(interval[:-1])
    return {"m": n, "h": n * 60, "d": n * 1440}[unit]


class ApiError(Exception):
    def __init__(self, status, body):
        super().__init__(f"HTTP {status}: {body}")
        self.status = status
        self.body = body


class CoinsPH:
    def __init__(self, api_key=None, api_secret=None, base_url=BASE_URL, min_gap=0.6, log=None):
        self.api_key = api_key
        self.api_secret = api_secret
        self.base_url = base_url
        self.min_gap = min_gap          # seconds between calls (120 req/min IP limit)
        self._last_call = 0.0
        self.time_offset_ms = 0
        self.log = log

    # ---------- low level ----------
    def sign(self, query_string):
        return hmac.new(self.api_secret.encode(), query_string.encode(), hashlib.sha256).hexdigest()

    def _request(self, method, path, params=None, signed=False, retries=3):
        params = dict(params or {})
        for attempt in range(retries + 1):
            wait = self.min_gap - (time.time() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            p = dict(params)
            headers = {"User-Agent": "r3u-scalper/1.0"}
            if signed:
                if not (self.api_key and self.api_secret):
                    raise RuntimeError("API key and secret are needed for this call (see README).")
                p["timestamp"] = int(time.time() * 1000) + self.time_offset_ms
                p.setdefault("recvWindow", 5000)
                qs = urllib.parse.urlencode(p)
                qs += "&signature=" + self.sign(qs)
                headers["X-COINS-APIKEY"] = self.api_key
            else:
                qs = urllib.parse.urlencode(p)
            url = self.base_url + path + ("?" + qs if qs else "")
            req = urllib.request.Request(url, method=method, headers=headers)
            self._last_call = time.time()
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    data = json.loads(r.read().decode())
                # Coins.ph can answer HTTP 200 with {"code": -2018, "msg": "..."} for a bad key or request.
                if isinstance(data, dict) and isinstance(data.get("code"), int) and data["code"] < 0:
                    raise ApiError(400, json.dumps({"code": data["code"], "msg": data.get("msg", "")}))
                return data
            except urllib.error.HTTPError as e:
                body = e.read().decode(errors="replace")
                if e.code in (429, 418):
                    # Rate limited or banned: back off hard. Never hammer the API.
                    delay = int(e.headers.get("Retry-After") or 60)
                    if self.log:
                        self.log.warning("Rate limited (HTTP %s). Waiting %ss.", e.code, delay)
                    time.sleep(delay)
                    continue
                if e.code >= 500 and attempt < retries:
                    time.sleep(2 * (attempt + 1))
                    continue
                raise ApiError(e.code, body)
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt < retries:
                    time.sleep(2 * (attempt + 1))
                    continue
                raise ApiError(0, str(e))
        raise ApiError(429, "gave up after repeated rate limits")

    # ---------- public ----------
    def sync_time(self):
        server = self._request("GET", "/openapi/v1/time")["serverTime"]
        self.time_offset_ms = int(server - time.time() * 1000)
        return self.time_offset_ms

    def exchange_info(self):
        return self._request("GET", "/openapi/v1/exchangeInfo")

    def book_tickers(self):
        """All symbols' best bid/ask, as {symbol: (bid, ask)}."""
        data = self._request("GET", "/openapi/quote/v1/ticker/bookTicker")
        if isinstance(data, dict):
            data = [data]
        return {d["symbol"]: (float(d["bidPrice"]), float(d["askPrice"])) for d in data}

    def ticker_24h_all(self):
        return self._request("GET", "/openapi/quote/v1/ticker/24hr")

    def _raw_klines(self, symbol, interval, limit=1000, start_time=None, end_time=None):
        p = {"symbol": symbol, "interval": interval, "limit": limit}
        if start_time is not None:
            p["startTime"] = int(start_time)
        if end_time is not None:
            p["endTime"] = int(end_time)
        rows = self._request("GET", "/openapi/quote/v1/klines", p)
        if not isinstance(rows, list):           # e.g. {"code": -100011, "msg": "Not supported symbols"}
            raise ApiError(400, str(rows))
        return [
            {"t": int(r[0]), "o": float(r[1]), "h": float(r[2]), "l": float(r[3]),
             "c": float(r[4]), "v": float(r[5]), "qv": float(r[7])}
            for r in rows
        ]

    def klines(self, symbol, interval, limit=300):
        """Most recent candles, oldest first. Works for 2m/10m by building them from 1m."""
        if interval in NATIVE_INTERVALS:
            return self._raw_klines(symbol, interval, min(limit, 1000))
        n = interval_minutes(interval)
        need = limit * n + n
        rows, end = [], None
        while len(rows) < need:
            page = self._raw_klines(symbol, "1m", min(1000, need - len(rows)), end_time=end)
            if not page:
                break
            rows = page + [r for r in rows if r["t"] > page[-1]["t"]]
            end = page[0]["t"] - 1
            if len(page) < 1000:
                break
        return aggregate(rows, n)

    def history(self, symbol, interval, days):
        """Download `days` of candles (oldest first). Coins.ph ignores startTime and always returns the latest
        1000 candles, so this pages backwards with endTime until it reaches the start."""
        base = interval if interval in NATIVE_INTERVALS else "1m"
        end = int(time.time() * 1000)
        start = end - days * 86_400_000
        got = {}
        page_end = None
        for _ in range(400):                     # safety stop: 400 pages is far more than 60 days of 1m
            rows = self._raw_klines(symbol, base, 1000, end_time=page_end)
            if not rows:
                break
            for r in rows:
                got[r["t"]] = r
            first = min(r["t"] for r in rows)
            if first <= start or len(rows) < 1000 or (page_end is not None and first >= page_end):
                break
            page_end = first - 1
        out = [got[t] for t in sorted(got) if t >= start]
        if base != interval:
            out = aggregate(out, interval_minutes(interval))
        return out

    # ---------- signed ----------
    def account(self):
        return self._request("GET", "/openapi/v1/account", signed=True)

    def balances(self):
        return {b["asset"]: (float(b["free"]), float(b["locked"])) for b in self.account()["balances"]}

    def trade_fee(self, symbol):
        data = self._request("GET", "/openapi/v1/asset/tradeFee", {"symbol": symbol}, signed=True)
        if isinstance(data, list):
            data = data[0] if data else {}
        return float(data.get("makerCommission", 0)), float(data.get("takerCommission", 0))

    def new_order(self, test=False, **params):
        path = "/openapi/v1/order/test" if test else "/openapi/v1/order"
        params.setdefault("newOrderRespType", "FULL")
        return self._request("POST", path, params, signed=True, retries=0)

    def get_order(self, symbol, order_id):
        return self._request("GET", "/openapi/v1/order", {"symbol": symbol, "orderId": order_id}, signed=True)

    def open_orders(self, symbol):
        return self._request("GET", "/openapi/v1/openOrders", {"symbol": symbol}, signed=True)

    def cancel_order(self, symbol, order_id):
        return self._request("DELETE", "/openapi/v1/order", {"symbol": symbol, "orderId": order_id}, signed=True)


def aggregate(rows, n_minutes):
    """Build n-minute candles from 1-minute candles, aligned to the clock."""
    if n_minutes == 1:
        return rows
    size = n_minutes * 60_000
    out = []
    for r in rows:
        bucket = r["t"] - r["t"] % size
        if out and out[-1]["t"] == bucket:
            c = out[-1]
            c["h"] = max(c["h"], r["h"])
            c["l"] = min(c["l"], r["l"])
            c["c"] = r["c"]
            c["v"] += r["v"]
            c["qv"] += r["qv"]
            c["_n"] += 1
        else:
            out.append({"t": bucket, "o": r["o"], "h": r["h"], "l": r["l"], "c": r["c"],
                        "v": r["v"], "qv": r["qv"], "_n": 1})
    # The last bucket may be unfinished; caller decides about closed candles by time.
    for c in out:
        c.pop("_n", None)
    return out


class SymbolRules:
    """Price/quantity rounding from exchangeInfo filters."""

    def __init__(self, info):
        self.symbol = info["symbol"]
        self.status = info.get("status")
        self.base = info.get("baseAsset")
        self.quote = info.get("quoteAsset")
        self.order_types = set(info.get("orderTypes", []))
        self.tick = Decimal("0.00000001")
        self.step = Decimal("0.00000001")
        self.min_qty = Decimal("0")
        self.min_notional = Decimal("0")
        for f in info.get("filters", []):
            ft = f.get("filterType")
            if ft == "PRICE_FILTER" and Decimal(f.get("tickSize", "0")) > 0:
                self.tick = Decimal(f["tickSize"])
            elif ft == "LOT_SIZE":
                if Decimal(f.get("stepSize", "0")) > 0:
                    self.step = Decimal(f["stepSize"])
                self.min_qty = Decimal(f.get("minQty", "0"))
            elif ft in ("MIN_NOTIONAL", "NOTIONAL"):
                self.min_notional = max(self.min_notional, Decimal(f.get("minNotional", "0")))

    def price(self, p, up=False):
        q = (Decimal(str(p)) / self.tick).quantize(Decimal("1"), rounding=ROUND_UP if up else ROUND_DOWN)
        return format((q * self.tick).normalize(), "f")

    def qty(self, q):
        n = (Decimal(str(q)) / self.step).quantize(Decimal("1"), rounding=ROUND_DOWN)
        return format((n * self.step).normalize(), "f")

    def ok(self, qty, price):
        return Decimal(qty) >= self.min_qty and Decimal(qty) > 0 and Decimal(qty) * Decimal(price) >= self.min_notional
