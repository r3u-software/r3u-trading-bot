"""Self-tests. Run from the project folder:  python -m unittest discover tests -v

They use made-up price data and a fake exchange, so they check that the code
works (indicators, order rounding, fills, fees, stops, accounting) - NOT that
the strategy makes money.
"""
import math
import os
import random
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import backtest  # noqa: E402
import bot as botmod  # noqa: E402
from coinsph import CoinsPH, SymbolRules, aggregate  # noqa: E402
from common import Journal, load_config, with_timeframe  # noqa: E402
import json  # noqa: E402
import logging  # noqa: E402
from strategy import atr, avg_before, bollinger, ema, macd, rsi  # noqa: E402


def synthetic_1m(seed, minutes, start_price=100.0, t0=1_700_000_000_000):
    """Random walk with trending and choppy stretches, 1-minute candles."""
    rnd = random.Random(seed)
    rows, p, drift = [], start_price, 0.0
    t0 -= t0 % 60_000
    for k in range(minutes):
        if k % 720 == 0:
            drift = rnd.choice([0.00004, 0.00002, 0.0, -0.00002, -0.00004])
        o = p
        steps = [o]
        for _ in range(4):
            steps.append(steps[-1] * (1 + drift / 4 + rnd.gauss(0, 0.0009)))
        c = steps[-1]
        h = max(steps) * (1 + abs(rnd.gauss(0, 0.0003)))
        l = min(steps) * (1 - abs(rnd.gauss(0, 0.0003)))
        v = 50 + rnd.random() * 100
        rows.append({"t": t0 + k * 60_000, "o": o, "h": h, "l": l, "c": c, "v": v, "qv": v * c * 20})
        p = c
    return rows


class Indicators(unittest.TestCase):
    def test_ema_constant(self):
        self.assertAlmostEqual(ema([5.0] * 30, 10)[-1], 5.0)

    def test_rsi_extremes(self):
        self.assertAlmostEqual(rsi(list(range(1, 40)), 14)[-1], 100.0)
        self.assertAlmostEqual(rsi(list(range(40, 1, -1)), 14)[-1], 0.0)

    def test_bollinger(self):
        lo, mid, up = bollinger([1, 2, 3, 4, 5], 5, 2)
        sd = math.sqrt(2)
        self.assertAlmostEqual(mid[-1], 3)
        self.assertAlmostEqual(lo[-1], 3 - 2 * sd)
        self.assertAlmostEqual(up[-1], 3 + 2 * sd)

    def test_macd_and_volume_average(self):
        line, sig, hist = macd([10.0] * 60)
        self.assertAlmostEqual(line[-1], 0.0)
        self.assertAlmostEqual(hist[-1], 0.0)
        line, sig, hist = macd([10.0 + i * 0.1 for i in range(60)] + [16.0 - i * 0.3 for i in range(10)])
        self.assertGreater(line[59], 0)                 # rising prices: fast EMA above slow
        self.assertLess(hist[-1], hist[-6])             # turning down: histogram falls
        self.assertTrue(math.isnan(avg_before([1, 2, 3], 3)[2]))
        self.assertEqual(avg_before([1, 2, 3, 9], 3)[3], 2.0)   # the candle itself is left out

    def test_atr_constant_range(self):
        h = [11.0] * 30
        l = [9.0] * 30
        c = [10.0] * 30
        self.assertAlmostEqual(atr(h, l, c, 14)[-1], 2.0)


class Client(unittest.TestCase):
    def test_signature(self):
        # Widely published HMAC-SHA256 example used by Binance-style APIs.
        api = CoinsPH("k", "NhqPtmdSJYdKjVHjA7PZj4Mge3R5YNiP1e3UZjInClVN65XAbvqqM6A7H5fATj0j")
        qs = "symbol=LTCBTC&side=BUY&type=LIMIT&timeInForce=GTC&quantity=1&price=0.1&recvWindow=5000&timestamp=1499827319559"
        self.assertEqual(api.sign(qs), "c8db56825ae71d6d79447849e617115f4a920fa2acdcab2b053c4b2838bd6b71")

    def test_rounding(self):
        r = SymbolRules({"symbol": "XRPPHP", "filters": [
            {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
            {"filterType": "LOT_SIZE", "stepSize": "0.1", "minQty": "1"},
            {"filterType": "MIN_NOTIONAL", "minNotional": "100"}]})
        self.assertEqual(r.price(31.239), "31.23")
        self.assertEqual(r.price(31.231, up=True), "31.24")
        self.assertEqual(r.qty(12.399), "12.3")
        self.assertFalse(r.ok("3", "31.23"))     # 93.69 < 100 minimum
        self.assertTrue(r.ok("4", "31.23"))

    def test_aggregate(self):
        rows = synthetic_1m(1, 60)
        for n in (2, 10):
            agg = aggregate([dict(r) for r in rows], n)
            self.assertEqual(len(agg), math.ceil(60 / n) + (0 if rows[0]["t"] % (n * 60000) == 0 else 1))
            first = [r for r in rows if r["t"] - r["t"] % (n * 60000) == agg[1]["t"]]
            self.assertAlmostEqual(agg[1]["h"], max(r["h"] for r in first))
            self.assertAlmostEqual(agg[1]["c"], first[-1]["c"])


class Backtest(unittest.TestCase):
    def test_accounting_each_timeframe(self):
        base = load_config(os.path.join(HERE, "config.json"))
        base["coins"] = ["AAAPHP", "BBBPHP", "CCCPHP"]
        one = {s: synthetic_1m(i + 7, 60 * 24 * 20) for i, s in enumerate(base["coins"])}
        for tf, n in (("1m", 1), ("2m", 2), ("5m", 5), ("15m", 15)):
            cfg = with_timeframe(base, tf)
            data = {s: aggregate([dict(r) for r in rows], n) for s, rows in one.items()}
            tmp = tempfile.mktemp(suffix=".csv")
            st = backtest.run(cfg, data, trades_out=tmp)
            import csv
            with open(tmp, newline="", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            os.remove(tmp)
            pnl_sum = sum(float(r["pnl"]) for r in rows) if st["trades"] else 0.0
            self.assertAlmostEqual(pnl_sum, st["net"], places=6, msg=tf)   # cash ties out to trades
            self.assertEqual(sum(st["exits"].values()), st["trades"])
            self.assertGreater(st["fees"], 0 if st["trades"] else -1)
            print(f"  [synthetic {tf}] trades={st['trades']} win%={st['win_rate']:.0f} "
                  f"net%={st['return_pct']:+.2f} fees={st['fees']:.0f} exits={st['exits']}")


class FakeExchange:
    """Plays 1m candles forward and matches orders against them."""

    def __init__(self, series, quote_start=10000.0, buy_fee_in_base=0.001):
        self.series = series
        self.idx = {s: {r["t"]: i for i, r in enumerate(rows)} for s, rows in series.items()}
        self.now = next(iter(series.values()))[0]["t"]
        self.time_offset_ms = 0
        self.bal = {"PHP": [quote_start, 0.0]}
        for s in series:
            self.bal[s[:-3]] = [0.0, 0.0]
        self.orders = {}
        self.next_id = 1
        self.fee = buy_fee_in_base
        self.log = []

    def _bar(self, sym):
        t = self.now - self.now % 60_000
        return self.series[sym][self.idx[sym][t]]

    def price(self, sym):
        return self._bar(sym)["c"]

    # API surface used by the bot
    def sync_time(self):
        return 0

    def exchange_info(self):
        return {"symbols": [{"symbol": s, "status": "TRADING", "baseAsset": s[:-3], "quoteAsset": "PHP",
                             "orderTypes": ["LIMIT", "LIMIT_MAKER", "MARKET"],
                             "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.0001"},
                                         {"filterType": "LOT_SIZE", "stepSize": "0.0001", "minQty": "0.0001"},
                                         {"filterType": "MIN_NOTIONAL", "minNotional": "50"}]}
                            for s in self.series]}

    def trade_fee(self, sym):
        return 0.001, 0.0015

    trades_24h = {}

    def ticker_24h_all(self):
        out = []
        for s, rows in self.series.items():
            i = self.idx[s][self.now - self.now % 60_000]
            day = rows[max(0, i - 1439):i + 1]
            out.append({"symbol": s, "quoteVolume": str(sum(r["qv"] for r in day)), "lastPrice": str(day[-1]["c"]),
                        "priceChangePercent": str((day[-1]["c"] / day[0]["o"] - 1) * 100),
                        "count": self.trades_24h.get(s, 5000)})
        return out

    def book_tickers(self):
        return {s: (self.price(s) * 0.9997, self.price(s) * 1.0003) for s in self.series}

    def klines(self, sym, tf, limit):
        n = int(tf[:-1])
        rows = [dict(r) for r in self.series[sym] if r["t"] <= self.now]
        return aggregate(rows, n)[-limit:]

    def balances(self):
        return {a: tuple(v) for a, v in self.bal.items()}

    def new_order(self, test=False, **p):
        oid = self.next_id
        self.next_id += 1
        qty, price = float(p["quantity"]), float(p["price"])
        base = p["symbol"][:-3]
        o = {"orderId": oid, "clientOrderId": p.get("newClientOrderId", ""), "symbol": p["symbol"], "side": p["side"], "type": p["type"], "tif": p.get("timeInForce"),
             "origQty": qty, "price": price, "executedQty": 0.0, "cummulativeQuoteQty": 0.0, "status": "NEW"}
        bid, ask = self.book_tickers()[p["symbol"]]
        if p["side"] == "BUY":
            if p["type"] == "LIMIT_MAKER" and price >= ask:
                raise botmod.ApiError(400, "would match")
            self.bal["PHP"][0] -= qty * price
            self.bal["PHP"][1] += qty * price
        else:
            assert self.bal[base][0] + 1e-12 >= qty, "selling more than free balance"
            self.bal[base][0] -= qty
            self.bal[base][1] += qty
            if p.get("timeInForce") == "IOC":
                if bid >= price:
                    self._fill(o, bid)
                else:
                    o["status"] = "EXPIRED"
                    self.bal[base][0] += qty
                    self.bal[base][1] -= qty
        self.orders[oid] = o
        self.log.append(("new", dict(o)))
        return dict(o)

    def _fill(self, o, px):
        q = o["origQty"]
        base = o["symbol"][:-3]
        if o["side"] == "BUY":
            self.bal["PHP"][1] -= q * o["price"]
            self.bal["PHP"][0] += q * (o["price"] - px)
            self.bal[base][0] += q * (1 - self.fee)
        else:
            self.bal[base][1] -= q
            self.bal["PHP"][0] += q * px * (1 - 0.001)
        o.update(status="FILLED", executedQty=q, cummulativeQuoteQty=q * px)

    def step(self, ms):
        self.now += ms
        for o in self.orders.values():
            if o["status"] != "NEW":
                continue
            bar = self._bar(o["symbol"])
            if o["side"] == "BUY" and bar["l"] < o["price"]:
                self._fill(o, o["price"])
            elif o["side"] == "SELL" and bar["h"] > o["price"]:
                self._fill(o, o["price"])

    def open_orders(self, sym):
        return [dict(o, clientOrderId=o.get("clientOrderId", "")) for o in self.orders.values()
                if o["symbol"] == sym and o["status"] == "NEW"]

    def get_order(self, sym, oid):
        return dict(self.orders[oid])

    def cancel_order(self, sym, oid):
        o = self.orders[oid]
        if o["status"] != "NEW":
            raise botmod.ApiError(400, "not open")
        o["status"] = "CANCELED"
        base = o["symbol"][:-3]
        if o["side"] == "BUY":
            self.bal["PHP"][1] -= o["origQty"] * o["price"]
            self.bal["PHP"][0] += o["origQty"] * o["price"]
        else:
            self.bal[base][1] -= o["origQty"]
            self.bal[base][0] += o["origQty"]
        return dict(o)


class BotEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        botmod.STATE_FILE = os.path.join(self.tmp, "state.json")
        botmod.TRADES_FILE = os.path.join(self.tmp, "trades.csv")
        os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, mode, days=6, tf="5m"):
        cfg = with_timeframe(load_config(os.path.join(HERE, "config.json")), tf)
        cfg["mode"] = mode
        cfg["coins"] = ["AAAPHP", "BBBPHP"]
        cfg["risk"]["min_24h_volume_quote"] = 0
        series = {s: synthetic_1m(i + 21, 60 * 24 * days) for i, s in enumerate(cfg["coins"])}
        fake = FakeExchange(series)
        fake.now = series["AAAPHP"][1500]["t"]           # enough history for warm-up
        os.environ["COINS_API_KEY"], os.environ["COINS_API_SECRET"] = "x", "y"
        log = botmod.setup_logging("selftest")
        from common import Journal
        b = botmod.Bot(cfg, log, journal=Journal(log, os.path.join(self.tmp, "logs")))
        b.api = fake
        b.now = lambda: fake.now
        b.load_markets()
        end = series["AAAPHP"][-2]["t"]
        while fake.now < end:
            b.tick()
            fake.step(cfg["poll_seconds"] * 1000)
        return b, fake

    def test_paper(self):
        b, _ = self._run("paper")
        with open(botmod.TRADES_FILE, encoding="utf-8") as f:
            rows = f.read().strip().splitlines()[1:]
        self.assertGreater(len(rows), 0)
        pnl = sum(float(r.split(",")[6]) for r in rows)
        eq, _ = b.equity({})
        open_cost = sum(p["cost"] for p in b.state["positions"].values()) + \
            sum(o["reserved"] for o in b.state["pending"].values())
        # cash + money tied up == start + realised pnl
        self.assertAlmostEqual(b.state["cash"] + open_cost, b.cfg["paper_balance_quote"] + pnl, places=2)
        print(f"  [paper bot] closed trades={len(rows)} realised pnl={pnl:+.2f}")

    def test_live_against_fake_exchange(self):
        b, fake = self._run("live")
        with open(botmod.TRADES_FILE, encoding="utf-8") as f:
            rows = f.read().strip().splitlines()[1:]
        self.assertGreater(len(rows), 0)
        kinds = {r.split(",")[8] for r in rows}
        sells = [o for k, o in fake.log if o["side"] == "SELL"]
        self.assertTrue(sells)
        for a, (free, locked) in fake.bal.items():
            self.assertGreaterEqual(free, -1e-9, a)
            self.assertGreaterEqual(locked, -1e-9, a)
        print(f"  [live bot vs fake exchange] closed trades={len(rows)} exit kinds={kinds} "
              f"PHP now={fake.bal['PHP'][0] + fake.bal['PHP'][1]:.2f}")


class Restart(unittest.TestCase):
    def test_reconcile_after_crash(self):
        t = BotEndToEnd()
        t.setUp()
        try:
            b, fake = t._run("live", days=6)
            # Simulate: an orphan buy order the bot lost, and a position whose target order was lost.
            sym = "AAAPHP"
            px_ = fake.price(sym)
            orphan = fake.new_order(symbol=sym, side="BUY", type="LIMIT_MAKER", quantity="1", price=str(round(px_ * .5, 4)),
                                    newClientOrderId="r3uORPHAN")
            fake.bal["AAA"][0] += 2.0
            b.state["positions"][sym] = {"qty": 2.0, "entry": px_, "tp": px_ * 1.05, "sl": px_ * .97,
                                         "opened": fake.now, "cost": 2 * px_, "fee": 0.0, "reason": "test"}
            b.save()
            b2 = botmod.Bot(b.cfg, b.log, journal=b.j)
            b2.api = fake
            b2.now = lambda: fake.now
            b2.load_markets()
            b2.reconcile()
            self.assertEqual(fake.orders[orphan["orderId"]]["status"], "CANCELED")
            self.assertTrue(b2.state["positions"][sym].get("tp_order_id"))
            print("  [restart] orphan order cancelled, lost target order placed again")
        finally:
            t.tearDown()


class ModeSwitch(unittest.TestCase):
    def test_switch_request(self):
        tmp = tempfile.mkdtemp()
        old = botmod.STATE_FILE, botmod.MODE_REQUEST
        botmod.STATE_FILE = os.path.join(tmp, "state.json")
        botmod.MODE_REQUEST = os.path.join(tmp, "mode-request.json")
        log = logging.getLogger("switch-test")
        try:
            cfg = load_config()
            b = botmod.Bot(cfg, log, journal=Journal(log, tmp))
            for k in ("COINS_API_KEY", "COINS_API_SECRET"):
                os.environ.pop(k, None)
            old_load = botmod.load_env
            botmod.load_env = lambda *a: None            # don't read a real .env during the test
            try:
                with open(botmod.MODE_REQUEST, "w", encoding="utf-8") as f:
                    f.write('{"mode": "live"}')
                b.check_mode_request()                   # no key: stays in demo, request used up
                self.assertFalse(os.path.exists(botmod.MODE_REQUEST))
                os.environ["COINS_API_KEY"], os.environ["COINS_API_SECRET"] = "k", "s"
                with open(botmod.MODE_REQUEST, "w", encoding="utf-8") as f:
                    f.write('{"mode": "live"}')
                with self.assertRaises(botmod.SwitchMode) as cm:
                    b.check_mode_request()
                self.assertEqual(cm.exception.mode, "live")
                live = botmod.Bot(dict(cfg, mode="live"), log, journal=Journal(log, tmp))
                self.assertNotEqual(live.state_path, b.state_path)       # demo and live never share a file
                live.state["positions"]["BTCPHP"] = {"qty": 1}
                with open(botmod.MODE_REQUEST, "w", encoding="utf-8") as f:
                    f.write('{"mode": "paper"}')
                live.check_mode_request()                # real trade open: refuses to leave live
            finally:
                botmod.load_env = old_load
                os.environ.pop("COINS_API_KEY", None)
                os.environ.pop("COINS_API_SECRET", None)
            with open(os.path.join(tmp, "decisions.jsonl"), encoding="utf-8") as f:
                notes = [json.loads(x)["reason"] for x in f]
            self.assertTrue(any("no Coins.ph API key" in n for n in notes))
            self.assertTrue(any("still open" in n for n in notes))
            print("  [switch] bot: no key stays demo, key switches, open real trades block going back")
        finally:
            botmod.STATE_FILE, botmod.MODE_REQUEST = old


class TimeframeSwitch(unittest.TestCase):
    def test_picker_switches_and_saves(self):
        tmp = tempfile.mkdtemp()
        old = botmod.STATE_FILE, botmod.TF_REQUEST
        botmod.STATE_FILE = os.path.join(tmp, "state.json")
        botmod.TF_REQUEST = os.path.join(tmp, "timeframe-request.json")
        log = logging.getLogger("tf-test")
        try:
            with open(os.path.join(HERE, "config.json"), encoding="utf-8") as f:
                real_before = f.read()
            cpath = os.path.join(tmp, "config.json")
            shutil.copy(os.path.join(HERE, "config.json"), cpath)
            cfg = with_timeframe(load_config(cpath), "5m")
            self.assertEqual(cfg["_config_path"], os.path.abspath(cpath))
            b = botmod.Bot(cfg, log, journal=Journal(log, tmp))
            b.state["positions"]["BTCPHP"] = {"qty": 1, "tp": 101.0, "sl": 99.0}
            with open(botmod.TF_REQUEST, "w", encoding="utf-8") as f:
                f.write('{"timeframe": "7m"}')
            b.check_timeframe_request()                         # not a choice: ignored, request used up
            self.assertFalse(os.path.exists(botmod.TF_REQUEST))
            with open(botmod.TF_REQUEST, "w", encoding="utf-8") as f:
                f.write('{"timeframe": "15m"}')
            with self.assertRaises(botmod.SwitchTimeframe) as cm:
                b.check_timeframe_request()
            self.assertEqual(cm.exception.tf, "15m")
            self.assertEqual(load_config(cpath)["timeframe"], "15m")          # saved for next start
            with open(os.path.join(HERE, "config.json"), encoding="utf-8") as f:
                self.assertEqual(f.read(), real_before)                       # the real config is untouched
            b2 = botmod.Bot(with_timeframe(cfg, "15m"), log, journal=Journal(log, tmp))
            self.assertEqual(b2.tf_ms, 15 * 60_000)
            self.assertEqual(b2.state["positions"]["BTCPHP"]["tp"], 101.0)     # open trade keeps its target and stop
            self.assertEqual(b2.state["positions"]["BTCPHP"]["sl"], 99.0)
            with open(os.path.join(tmp, "decisions.jsonl"), encoding="utf-8") as f:
                notes = [json.loads(x)["reason"] for x in f]
            self.assertTrue(any("switched from 5m to 15m" in n and "open trade keeps" in n for n in notes))
            print("  [timeframe] picker switches candles, saves config, open trades keep target and stop")
        finally:
            botmod.STATE_FILE, botmod.TF_REQUEST = old


class Scanner(unittest.TestCase):
    def test_rank_suggest_and_auto_pick(self):
        import scanner
        tmp = tempfile.mkdtemp()
        old = botmod.STATE_FILE, botmod.SCAN_REQUEST
        botmod.STATE_FILE = os.path.join(tmp, "state.json")
        botmod.SCAN_REQUEST = os.path.join(tmp, "scanner-request.json")
        log = logging.getLogger("scanner-test")
        try:
            cfg = with_timeframe(load_config(os.path.join(HERE, "config.json")), "5m")
            cfg["coins"] = ["AAAPHP", "BBBPHP", "FFFPHP"]
            days = 4
            def trended(seed, per_min):
                rows = synthetic_1m(seed, 60 * 24 * days)
                for k, r in enumerate(rows):
                    m = math.exp(per_min * k)
                    for f in "ohlc":
                        r[f] *= m
                return rows
            series = {"AAAPHP": trended(3, -0.00004),   # sliding down: weakest
                      "BBBPHP": trended(4, -0.00004),   # also weak, but has an open trade
                      "FFFPHP": trended(8, 0.00002),
                      "CCCPHP": trended(5, 0.00004),    # steady climb: best
                      "DDDPHP": trended(6, 0.00002),
                      "EEEPHP": trended(7, 0.00004)}    # good chart but almost no trades
            fake = FakeExchange(series)
            fake.trades_24h = {"EEEPHP": 20}
            fake.now = series["AAAPHP"][-2]["t"]
            b = botmod.Bot(cfg, log, journal=Journal(log, tmp))
            b.api = fake
            b.now = lambda: fake.now
            b.load_markets()
            b.state["positions"]["BBBPHP"] = {"qty": 1.0, "entry": 1, "tp": 2, "sl": 0.5, "opened": fake.now,
                                              "cost": 1, "fee": 0, "reason": "test"}
            b.scan_markets()
            with open(os.path.join(tmp, "scanner.json"), encoding="utf-8") as f:
                sc = json.load(f)
            ranked = {r["symbol"]: r for r in sc["ranked"]}
            self.assertEqual(sc["ranked"][0]["symbol"], "CCCPHP", [(r["symbol"], r["score"]) for r in sc["ranked"]])
            self.assertIn("bullish", ranked["CCCPHP"]["tags"])
            self.assertIn("too thin", ranked["EEEPHP"]["tags"])
            self.assertFalse(ranked["EEEPHP"]["ok"])
            self.assertIn("CCCPHP", [r["symbol"] for r in sc["suggestions"]])
            self.assertNotIn("EEEPHP", [r["symbol"] for r in sc["suggestions"]])
            self.assertEqual(b.state["coins"], cfg["coins"])          # checkbox off: only suggests
            # tick the checkbox on the dashboard -> next scan swaps the weakest free coin
            with open(botmod.SCAN_REQUEST, "w", encoding="utf-8") as f:
                json.dump([{"action": "auto_pick", "value": True}], f)
            b.check_scanner_requests()
            self.assertTrue(b.auto_pick())
            self.assertTrue(b.scan_due())
            weakest = min(("AAAPHP", "FFFPHP"), key=lambda c: ranked[c]["score"])   # BBBPHP has an open trade
            b.scan_markets()
            self.assertIn("CCCPHP", b.state["coins"])
            self.assertNotIn(weakest, b.state["coins"])                 # weakest with no open trade: out
            self.assertIn("BBBPHP", b.state["coins"])                  # open trade: kept until it closes
            self.assertIn("CCCPHP", b.rules)
            # Add / Not now / Remove buttons
            keep = next(c for c in ("AAAPHP", "FFFPHP") if c != weakest)
            with open(botmod.SCAN_REQUEST, "w", encoding="utf-8") as f:
                json.dump([{"action": "add", "symbol": "DDDPHP"}, {"action": "dismiss", "symbol": "EEEPHP"},
                           {"action": "remove", "symbol": keep}, {"action": "add", "symbol": "ZZZPHP"}], f)
            b.check_scanner_requests()
            self.assertIn("DDDPHP", b.state["coins"])
            self.assertNotIn(keep, b.state["coins"])
            self.assertGreater(b.state["dismissed"]["EEEPHP"], fake.now)
            self.assertNotIn("ZZZPHP", b.state["coins"])
            # pure planner: never drops a busy coin, respects the margin
            rows = [{"symbol": "X", "score": 90, "ok": True}, {"symbol": "Y", "score": 85, "ok": True},
                    {"symbol": "Z", "score": 10, "ok": True}]
            sw, note = scanner.plan_swaps(rows, ["Y", "Z"], {"Z"}, [rows[0]], cfg)
            self.assertEqual(sw, [])                                   # Y is only 5 points weaker; Z is busy
            sw, note = scanner.plan_swaps(rows, ["Z"], {"Z"}, [rows[0]], cfg)
            self.assertEqual(sw, [])
            self.assertIn("open trade", note)
            with open(os.path.join(tmp, "decisions.jsonl"), encoding="utf-8") as f:
                acts = [json.loads(x) for x in f]
            swap = [a for a in acts if a["action"] == "SWAP"]
            self.assertEqual(len(swap), 1)
            self.assertIn(weakest + " out", swap[0]["reason"])
            self.assertTrue(any(a["action"] == "SUGGEST" for a in acts))
            print(f"  [scanner] top {sc['ranked'][0]['symbol']} {sc['ranked'][0]['score']}/100, thin pair skipped, "
                  f"auto-pick swapped {weakest} for CCCPHP, open trade kept, Add/Not now/Remove work")
        finally:
            botmod.STATE_FILE, botmod.SCAN_REQUEST = old
            shutil.rmtree(tmp, ignore_errors=True)


class Dashboard(unittest.TestCase):
    def test_server_auth_cors_pause(self):
        import json as _j
        import threading
        import urllib.request
        import dashboard as dash
        tmp = tempfile.mkdtemp()
        old_logs, old_stop, old_here = dash.LOGS, dash.STOP_FILE, dash.HERE
        dash.LOGS, dash.STOP_FILE, dash.HERE = tmp, os.path.join(tmp, "STOP"), tmp
        with open(os.path.join(tmp, "status.json"), "w", encoding="utf-8") as f:
            _j.dump({"mode": "paper", "updated": 1, "equity": 1.0, "cash": 1.0}, f)
        try:
            from http.server import ThreadingHTTPServer
            origin = "https://r3u-software.github.io"

            def start(pin):
                srv = ThreadingHTTPServer(("127.0.0.1", 0), dash.make_handler(dash.Auth(pin), [origin] if pin else []))
                threading.Thread(target=srv.serve_forever, daemon=True).start()
                return srv, f"http://127.0.0.1:{srv.server_address[1]}"

            # a work PC's proxy settings must not catch requests to this PC itself
            NOPROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))

            def req(url, method="GET", headers=None, body=None):
                r = urllib.request.Request(url, method=method, headers=headers or {}, data=body)
                try:
                    with NOPROXY.open(r) as resp:
                        return resp.status, dict(resp.headers), resp.read()
                except urllib.error.HTTPError as e:
                    return e.code, dict(e.headers), e.read()

            # 1) no PIN: this PC's own page works, other sites don't
            srv, u = start("")
            self.assertEqual(req(u + "/api/all")[0], 200)
            self.assertEqual(req(u + "/")[0], 200)
            self.assertEqual(req(u + "/manifest.webmanifest")[0], 200)
            self.assertEqual(req(u + "/api/all", headers={"Origin": "https://evil.example"})[0], 401)
            self.assertEqual(req(u + "/api/pause", "POST", {"X-R3U": "1"}, b"")[0], 200)
            self.assertTrue(os.path.exists(dash.STOP_FILE))
            self.assertEqual(req(u + "/api/resume", "POST", {}, b"")[0], 403)      # missing custom header
            srv.shutdown()
            srv.server_close()

            # 1b) Demo / Actual trade switch: only on this PC, only with a key, only with LIVE typed
            srv, u = start("")
            for k in ("COINS_API_KEY", "COINS_API_SECRET"):
                os.environ.pop(k, None)
            mreq = os.path.join(tmp, "mode-request.json")
            js = {"X-R3U": "1", "Content-Type": "application/json"}
            self.assertEqual(req(u + "/api/mode", "POST", js, b'{"mode":"live","confirm":"LIVE"}')[0], 400)  # no key
            os.environ["COINS_API_KEY"], os.environ["COINS_API_SECRET"] = "k", "s"
            try:
                self.assertEqual(req(u + "/api/mode", "POST", js, b'{"mode":"live","confirm":"yes"}')[0], 400)
                self.assertFalse(os.path.exists(mreq))
                self.assertEqual(req(u + "/api/mode", "POST", dict(js, Host="my-pc.tail.ts.net"),
                                     b'{"mode":"live","confirm":"LIVE"}')[0], 403)       # not a browser on this PC
                self.assertEqual(req(u + "/api/mode", "POST", js, b'{"mode":"live","confirm":"LIVE"}')[0], 200)
                self.assertEqual(_j.load(open(mreq, encoding="utf-8"))["mode"], "live")
                st, _, b = req(u + "/api/all")
                self.assertEqual(_j.loads(b)["switch"], {"on_this_pc": True, "has_key": True})
            finally:
                os.environ.pop("COINS_API_KEY", None)
                os.environ.pop("COINS_API_SECRET", None)
            # scanner buttons queue requests for the bot
            sreq = os.path.join(tmp, "scanner-request.json")
            self.assertEqual(req(u + "/api/scanner", "POST", js, b'{"action":"auto_pick","value":true}')[0], 200)
            self.assertEqual(req(u + "/api/scanner", "POST", js, b'{"action":"add","symbol":"SOLPHP"}')[0], 200)
            self.assertEqual(req(u + "/api/scanner", "POST", js, b'{"action":"add","symbol":"../x"}')[0], 400)
            self.assertEqual(req(u + "/api/scanner", "POST", js, b'{"action":"buy","symbol":"SOLPHP"}')[0], 400)
            self.assertEqual(req(u + "/api/scanner", "POST", {"Content-Type": "application/json"},
                                 b'{"action":"add","symbol":"SOLPHP"}')[0], 403)        # no custom header
            q = _j.load(open(sreq, encoding="utf-8"))
            self.assertEqual([(x["action"], x["symbol"], x["value"]) for x in q],
                             [("auto_pick", None, True), ("add", "SOLPHP", False)])
            # the header's candle picker queues a timeframe switch
            self.assertEqual(req(u + "/api/timeframe", "POST", js, b'{"timeframe":"15m"}')[0], 200)
            self.assertEqual(req(u + "/api/timeframe", "POST", js, b'{"timeframe":"7m"}')[0], 400)
            self.assertEqual(_j.load(open(os.path.join(tmp, "timeframe-request.json"), encoding="utf-8"))["timeframe"], "15m")
            srv.shutdown()
            srv.server_close()
            print("  [switch] actual trading needs this PC, a key and LIVE typed; scanner buttons queue for the bot")

            # 2) with PIN: login needed everywhere; GitHub Pages origin allowed after login
            srv, u = start("246810")
            self.assertEqual(req(u + "/api/all")[0], 401)
            st, h, _ = req(u + "/api/all", "OPTIONS", {"Origin": origin, "Access-Control-Request-Method": "GET"})
            self.assertEqual(st, 204)
            self.assertEqual(h.get("Access-Control-Allow-Origin"), origin)
            st, _, b = req(u + "/api/login", "POST", {"Origin": origin, "Content-Type": "application/json"},
                           b'{"pin":"000000"}')
            self.assertEqual(st, 401)
            st, h, b = req(u + "/api/login", "POST", {"Origin": origin, "Content-Type": "application/json"},
                           b'{"pin":"246810"}')
            tok = _j.loads(b)["token"]
            self.assertEqual(h.get("Access-Control-Allow-Origin"), origin)
            st, h, b = req(u + "/api/all", headers={"Origin": origin, "Authorization": "Bearer " + tok})
            self.assertEqual(st, 200)
            self.assertTrue(_j.loads(b)["paused_by_you"])
            self.assertEqual(req(u + "/api/all", headers={"Origin": "https://evil.example",
                                                          "Authorization": "Bearer " + tok})[0], 401)
            st, _, _ = req(u + "/api/resume", "POST", {"Origin": origin, "Authorization": "Bearer " + tok,
                                                        "X-R3U": "1"}, b"")
            self.assertEqual(st, 200)
            self.assertFalse(os.path.exists(dash.STOP_FILE))
            for _ in range(5):
                req(u + "/api/login", "POST", {"Content-Type": "application/json"}, b'{"pin":"1"}')
            self.assertEqual(req(u + "/api/login", "POST", {"Content-Type": "application/json"},
                                 b'{"pin":"246810"}')[0], 429)                # locked after 5 wrong PINs
            srv.shutdown()
            srv.server_close()
            print("  [dashboard] local-only, PIN login, GitHub Pages CORS, pause/resume and lockout work")
        finally:
            dash.LOGS, dash.STOP_FILE, dash.HERE = old_logs, old_stop, old_here
            shutil.rmtree(tmp, ignore_errors=True)


class Hardening(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        botmod.STATE_FILE = os.path.join(self.tmp, "state.json")
        botmod.TRADES_FILE = os.path.join(self.tmp, "trades.csv")
        os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
        self.log = botmod.setup_logging("selftest")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _cfg(self, mode):
        cfg = load_config(os.path.join(HERE, "config.json"))
        cfg["mode"] = mode
        return cfg

    def test_damaged_state_file(self):
        from common import Journal
        os.environ["COINS_API_KEY"], os.environ["COINS_API_SECRET"] = "x", "y"
        # demo: keeps the damaged file aside and starts fresh
        with open(botmod.STATE_FILE, "w", encoding="utf-8") as f:
            f.write('{"mode": "paper", "cash": 12')          # cut off in the middle
        b = botmod.Bot(self._cfg("paper"), self.log, journal=Journal(self.log, os.path.join(self.tmp, "logs")))
        self.assertEqual(b.state["cash"], b.cfg["paper_balance_quote"])
        self.assertTrue([n for n in os.listdir(self.tmp) if ".corrupt-" in n])
        # actual trade: refuses to guess
        live_state = os.path.join(self.tmp, "state-live.json")
        with open(live_state, "w", encoding="utf-8") as f:
            f.write("not json")
        with self.assertRaises(SystemExit):
            botmod.Bot(self._cfg("live"), self.log, journal=Journal(self.log, os.path.join(self.tmp, "logs")))
        print("  [hardening] damaged state file: demo restarts fresh, actual trade stops safely")

    def test_start_without_internet_waits(self):
        from common import Journal
        from coinsph import ApiError
        b = botmod.Bot(self._cfg("paper"), self.log, journal=Journal(self.log, os.path.join(self.tmp, "logs")))
        calls = {"n": 0}

        def flaky():
            calls["n"] += 1
            if calls["n"] < 3:
                raise ApiError(0, "no internet")
        b.load_markets = flaky
        b.reconcile = lambda: None
        real_sleep = botmod.time.sleep
        botmod.time.sleep = lambda s: None
        try:
            b.startup()
        finally:
            botmod.time.sleep = real_sleep
        self.assertEqual(calls["n"], 3)
        print("  [hardening] bot waits and retries when Coins.ph can't be reached at start")

    def test_dashboard_bad_request_does_not_break_it(self):
        import http.client
        import threading
        import dashboard as dash
        tmp = tempfile.mkdtemp()
        old = dash.LOGS, dash.STOP_FILE, dash.HERE, dash.WEB
        dash.LOGS, dash.STOP_FILE, dash.HERE, dash.WEB = tmp, os.path.join(tmp, "STOP"), tmp, tmp   # no web files here
        try:
            from http.server import ThreadingHTTPServer
            srv = ThreadingHTTPServer(("127.0.0.1", 0), dash.make_handler(dash.Auth(""), []))
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            port = srv.server_address[1]
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.putrequest("POST", "/api/pause")
            c.putheader("X-R3U", "1")
            c.putheader("Content-Length", "abc")                 # not a number
            c.endheaders()
            self.assertEqual(c.getresponse().status, 200)
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request("GET", "/")                                  # page file missing: a clean 404, not a crash
            self.assertEqual(c.getresponse().status, 404)
            srv.shutdown()
        finally:
            dash.LOGS, dash.STOP_FILE, dash.HERE, dash.WEB = old
            shutil.rmtree(tmp, ignore_errors=True)
        print("  [hardening] bad Content-Length and a missing page file are handled")

    def test_history_pages_back_like_coinsph(self):
        # Coins.ph ignores startTime and returns the latest 1000 candles; only endTime moves the window.
        import time as _t
        api = CoinsPH()
        step = 900_000                                   # 15m
        now = int(_t.time() * 1000) // step * step
        allrows = [{"t": now - i * step, "o": 1.0, "h": 1.0, "l": 1.0, "c": 1.0, "v": 1.0, "qv": 1.0} for i in range(3000, -1, -1)]
        calls = []

        def fake(symbol, interval, limit=1000, start_time=None, end_time=None):
            calls.append(end_time)
            rows = [r for r in allrows if end_time is None or r["t"] <= end_time]
            return rows[-limit:]
        api._raw_klines = fake
        out = api.history("BTCPHP", "15m", 20)           # 20 days = 1920 candles
        self.assertGreaterEqual(len(out), 1900)
        self.assertEqual(len({r["t"] for r in out}), len(out))
        self.assertEqual([r["t"] for r in out], sorted(r["t"] for r in out))
        self.assertGreater(len(calls), 1)
        # an unlisted coin must be a clean error, not a crash
        from coinsph import ApiError
        api2 = CoinsPH()
        api2._request = lambda *a, **k: {"code": -100011, "msg": "Not supported symbols"}
        with self.assertRaises(ApiError):
            api2.klines("AVAXPHP", "15m", 10)
        print("  [hardening] backtest history pages back past 1000 candles; unlisted coin is a clean error")

    def test_bat_opens_github_page_with_local_address(self):
        import threading
        import dashboard as dash
        opened = []
        cfg = load_config(os.path.join(HERE, "config.json"))
        self.assertEqual(cfg["dashboard"]["pages_url"], "https://r3u-software.github.io/r3u-scalper/")
        os.environ["DASHBOARD_PIN"] = "739204"
        real_open, real_timer, real_serve = dash.webbrowser.open, dash.threading.Timer, dash.ThreadingHTTPServer
        tmp = tempfile.mkdtemp()
        old_logs, old_here = dash.LOGS, dash.HERE
        dash.LOGS, dash.HERE = tmp, tmp

        class Stop(Exception):
            pass

        class FakeServer:
            def __init__(self, *a, **k):
                pass

            def serve_forever(self):
                raise Stop()
        dash.ThreadingHTTPServer = FakeServer
        dash.threading.Timer = lambda delay, fn: type("T", (), {"start": lambda self: fn()})()
        dash.webbrowser.open = lambda url: opened.append(url)
        try:
            with self.assertRaises(Stop):
                dash.serve(cfg, open_browser=True)
            self.assertEqual(opened, ["https://r3u-software.github.io/r3u-scalper/?bot=http://127.0.0.1:8787"])
            # without a PIN the GitHub page can't connect, so the local page opens instead
            os.environ["DASHBOARD_PIN"] = ""
            opened.clear()
            with self.assertRaises(Stop):
                dash.serve(cfg, open_browser=True)
            self.assertEqual(opened, ["http://127.0.0.1:8787"])
        finally:
            os.environ.pop("DASHBOARD_PIN", None)
            dash.webbrowser.open, dash.threading.Timer, dash.ThreadingHTTPServer = real_open, real_timer, real_serve
            dash.LOGS, dash.HERE = old_logs, old_here
            shutil.rmtree(tmp, ignore_errors=True)
        print("  [hardening] the bat opens the GitHub page filled with this PC's address (local page if no PIN)")

    def test_bad_key_is_a_clear_error(self):
        import io, urllib.request
        from coinsph import ApiError
        api = CoinsPH("k" * 8, "s" * 8)

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        real = urllib.request.urlopen
        urllib.request.urlopen = lambda *a, **k: Resp(b'{"code": -2018, "msg": "API-key does not exist."}')
        try:
            with self.assertRaises(ApiError) as cm:
                api.balances()
            self.assertIn("-2018", str(cm.exception))
            # a normal reply that has no "code" is still returned as is
            urllib.request.urlopen = lambda *a, **k: Resp(b'{"balances": [{"asset": "PHP", "free": "1", "locked": "0"}]}')
            self.assertEqual(api.balances(), {"PHP": (1.0, 0.0)})
        finally:
            urllib.request.urlopen = real
        print("  [hardening] a bad API key gives a clear error, not a crash")

    def test_stablecoins_are_never_suggested(self):
        import scanner
        cfg = load_config(os.path.join(HERE, "config.json"))
        for sym in ("USDTPHP", "USDCPHP", "DAIPHP"):
            self.assertIsNotNone(scanner.stable_reason(sym), sym)
        for sym in ("BTCPHP", "ENAPHP", "HYPEPHP", "XRPPHP"):
            self.assertIsNone(scanner.stable_reason(sym), sym)
        stats = {"vol24": 5e8, "trades24": 13000, "change24": 0.0, "last": 64.0, "spread": 0.02}
        row = scanner.score("USDTPHP", stats, None, cfg)
        self.assertFalse(row["ok"])
        self.assertEqual(row["score"], 0)
        print("  [hardening] stablecoins (USDT, USDC...) are never scored or suggested")

    def test_switch_to_bigger_candles_looks_at_once(self):
        # Switching 1m -> 30m used to leave the bot silent until the next 30m candle started,
        # because the last 1m candle's start time was later than the current 30m candle's start.
        from common import Journal
        b = botmod.Bot(self._cfg("paper"), self.log, journal=Journal(self.log, os.path.join(self.tmp, "logs")))
        b.cfg["_config_path"] = None
        b.state["last_bucket"] = 1_800_000_000_000
        old = botmod.TF_REQUEST
        botmod.TF_REQUEST = os.path.join(self.tmp, "timeframe-request.json")
        try:
            with open(botmod.TF_REQUEST, "w", encoding="utf-8") as f:
                json.dump({"timeframe": "30m"}, f)
            with self.assertRaises(botmod.SwitchTimeframe):
                b.check_timeframe_request()
        finally:
            botmod.TF_REQUEST = old
        self.assertEqual(b.state["last_bucket"], 0)
        self.assertEqual(b.state["last_scan"], 0)
        print("  [hardening] switching to bigger candles resets the candle marker")

    def test_light_and_dark_theme_present(self):
        for name in ("index.html", "demo.html"):
            with open(os.path.join(HERE, "dashboard-web", name), encoding="utf-8") as f:
                html = f.read()
            self.assertIn("data-theme=light", html, name)
            self.assertIn('id="themebtn"', html, name)
            self.assertIn("function toggleTheme", html, name)
            outside_light_vars = html.split("/* light theme */")[0] + html.split("[data-theme=light] .aurora")[1]
            self.assertNotIn("rgba(255,255,255,", outside_light_vars, name)   # overlays must follow the theme
        print("  [hardening] dashboard has a light and a dark theme with a switch")


if __name__ == "__main__":
    unittest.main()
