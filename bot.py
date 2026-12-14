"""R3U Coins.ph scalping bot: paper mode (default) or live mode.

  python bot.py --list-coins   # coins you can trade on Coins.ph, busiest first (no key needed)
  python bot.py                # run in the mode set in config.json ("paper" by default)
                               # and open the dashboard at http://127.0.0.1:8787
  python bot.py --check        # live setup check: key works, balances, fees, a TEST order (no trade)

Stop it with Ctrl+C. To stop new trades but keep managing open ones, create a file
named STOP in this folder; delete it to resume.
"""
import os as _os, sys as _sys
_HERE_FOR_IMPORTS = _os.path.dirname(_os.path.abspath(__file__))
if _HERE_FOR_IMPORTS not in _sys.path:
    _sys.path.insert(0, _HERE_FOR_IMPORTS)  # the bundled Windows Python doesn't add this by itself
import argparse
import csv
import json
import os
import time
import uuid
from datetime import datetime

from coinsph import ApiError, CoinsPH, SymbolRules
from common import (ALLOWED_TIMEFRAMES, HERE, MANILA, Journal, load_config, load_env, replace_file,
                    save_timeframe, setup_logging, with_timeframe)
import scanner
from strategy import Indicators, position_size, snapshot, warmup

STATE_FILE = os.path.join(HERE, "state.json")
TF_REQUEST = os.path.join(HERE, "logs", "timeframe-request.json")   # written by the dashboard's timeframe picker
MODE_REQUEST = os.path.join(HERE, "logs", "mode-request.json")   # written by the dashboard's Demo / Actual trade switch
SCAN_REQUEST = os.path.join(HERE, "logs", "scanner-request.json")  # Add / Not now / Remove / auto-pick checkbox


class SwitchTimeframe(Exception):
    """Raised inside run() to restart the bot on another candle timeframe."""
    def __init__(self, tf):
        super().__init__(tf)
        self.tf = tf


class SwitchMode(Exception):
    """Raised inside run() to restart the bot in the other mode (demo <-> actual trade)."""
    def __init__(self, mode):
        super().__init__(mode)
        self.mode = mode
TRADES_FILE = os.path.join(HERE, "logs", "trades.csv")


def votes_of(checks):
    """Each indicator's reading and whether it voted for (ok) or against the trade, for the decision log."""
    return [{"name": c["name"], "ok": c["ok"], "detail": c["detail"]} for c in checks]


def fmt(x):
    return f"{x:,.6g}"


class Bot:
    def __init__(self, cfg, log, journal=None):
        self.cfg, self.log = cfg, log
        self.live = cfg["mode"] == "live"
        key = os.environ.get("COINS_API_KEY") if self.live else None
        secret = os.environ.get("COINS_API_SECRET") if self.live else None
        if self.live and not (key and secret):
            raise SystemExit("Live mode needs COINS_API_KEY and COINS_API_SECRET in .env (see README).")
        self.api = CoinsPH(key, secret, log=log)
        self.tf_ms = cfg["_tf_minutes"] * 60_000
        self.fees = dict(cfg["fees"])
        self.rules = {}
        self.j = journal or Journal(log)
        self.signals = {}
        self._status_at = 0
        # Demo (paper) and actual-trade (live) keep separate files, so one never overwrites the other's trades.
        base, ext = os.path.splitext(STATE_FILE)
        self.state_path = STATE_FILE if not self.live else base + "-live" + ext
        self.state = self._load_state()

    # ---------- state ----------
    def _load_state(self):
        st = None
        if os.path.exists(self.state_path):
            try:
                with open(self.state_path, encoding="utf-8") as f:
                    st = json.load(f)
                if not isinstance(st, dict):
                    raise ValueError("state file is not a JSON object")
            except (OSError, ValueError) as e:
                bad = self.state_path + ".corrupt-" + time.strftime("%Y%m%d-%H%M%S")
                try:
                    os.replace(self.state_path, bad)
                except OSError:
                    bad = "(could not move it)"
                if self.live:
                    raise SystemExit(f"{os.path.basename(self.state_path)} is damaged ({e}); it was kept as {bad}. "
                                     "In actual-trade mode the bot will not guess what is open: check your open "
                                     "orders and balances on Coins.ph, then restore or delete that file.")
                self.log.error("%s is damaged (%s); kept as %s and starting with a fresh demo state.",
                               os.path.basename(self.state_path), e, bad)
                st = None
        if st is not None:
            if st.get("mode") != self.cfg["mode"]:
                self.log.warning("state.json was for %s mode; starting fresh state.", st.get("mode"))
                st = None
        if st is None:
            st = {"mode": self.cfg["mode"], "cash": self.cfg["paper_balance_quote"], "pending": {},
                  "positions": {}, "day": None, "day_start_equity": None, "day_pnl": 0.0,
                  "cooldown_until": {}, "last_bucket": 0, "halted_reason": None}
        # coin list: starts as config.json's list; the scanner (your Add / Remove, or auto-pick) changes it.
        # If you edit the list in config.json, your new list wins.
        if st.get("coins_config") != self.cfg["coins"] or not st.get("coins"):
            st["coins"], st["coins_config"] = list(self.cfg["coins"]), list(self.cfg["coins"])
        st.setdefault("auto_pick", None)       # None = use config.json; True/False = your dashboard checkbox
        st.setdefault("suggested", {})          # symbol -> time first suggested
        st.setdefault("dismissed", {})          # symbol -> hidden until (ms)
        st.setdefault("last_scan", 0)
        return st

    def save(self):
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.state, f, indent=1)
        replace_file(tmp, self.state_path)

    def record_trade(self, sym, pos, exit_px, kind, pnl, fees, exit_reason):
        now = self.now()
        new = not os.path.exists(TRADES_FILE)
        os.makedirs(os.path.dirname(TRADES_FILE), exist_ok=True)
        with open(TRADES_FILE, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["time", "mode", "symbol", "entry", "exit", "qty", "pnl", "fees", "exit_kind"])
            w.writerow([datetime.now(MANILA).isoformat(timespec="seconds"), self.cfg["mode"], sym,
                        pos["entry"], exit_px, pos["qty"], round(pnl, 4), round(fees, 4), kind])
        self.j.trade({"symbol": sym, "mode": self.cfg["mode"], "entry_time": pos["opened"], "exit_time": now,
                      "entry": pos["entry"], "exit": exit_px, "qty": pos["qty"], "tp": pos["tp"], "sl": pos["sl"],
                      "cost": pos["cost"], "pnl": pnl, "pnl_pct": pnl / pos["cost"] * 100 if pos["cost"] else 0,
                      "fees": fees, "exit_kind": kind, "entry_reason": pos.get("reason", ""),
                      "exit_reason": exit_reason})
        self.state["day_pnl"] += pnl
        if pnl < 0:
            self.state["cooldown_until"][sym] = now + self.cfg["risk"]["cooldown_minutes_after_loss"] * 60_000
        self.j.decision(now, sym, "SELL", f"{exit_reason} Result {pnl:+,.2f} after {fees:,.2f} fees.",
                        exit_px, pnl=pnl, kind=kind)

    # ---------- helpers ----------
    def now(self):
        return int(time.time() * 1000) + self.api.time_offset_ms

    def quote_asset(self):
        return next(iter(self.rules.values())).quote if self.rules else "PHP"

    def equity(self, tickers):
        if self.live:
            bal = self.api.balances()
            q = self.quote_asset()
            eq = sum(bal.get(q, (0, 0)))
            for sym, r in self.rules.items():
                held = sum(bal.get(r.base, (0, 0)))
                if held and sym in tickers:
                    eq += held * tickers[sym][0]
            return eq, bal.get(q, (0, 0))[0]
        eq = self.state["cash"]
        eq += sum(p["reserved"] for p in self.state["pending"].values())
        for sym, p in self.state["positions"].items():
            eq += p["qty"] * tickers.get(sym, (p["entry"], 0))[0]
        return eq, self.state["cash"]

    def write_status(self, tickers, eq=None, cash=None):
        if eq is None:
            eq, cash = self.equity(tickers)
        pos = {}
        for sym, p in self.state["positions"].items():
            bid = tickers.get(sym, (p["entry"], 0))[0]
            pos[sym] = dict(p, price=bid, upnl=p["qty"] * bid - p["cost"])
        self._status_at = self.now()
        self.j.write("status.json", {
            "updated": self.now(), "mode": self.cfg["mode"], "timeframe": self.cfg["timeframe"],
            "quote": self.quote_asset(), "coins": self.active(), "equity": eq, "cash": cash,
            "auto_pick": self.auto_pick(),
            "day": self.state["day"], "day_pnl": self.state["day_pnl"],
            "day_start_equity": self.state["day_start_equity"], "halted_reason": self.state.get("halted_reason"),
            "start_balance": self.cfg["paper_balance_quote"] if not self.live else None,
            "positions": pos, "pending": self.state["pending"],
            "risk": self.cfg["risk"], "strategy": self.cfg["strategy"], "fees": self.fees,
        })

    # ---------- startup ----------
    def load_markets(self):
        try:
            self.api.sync_time()
        except ApiError as e:
            self.log.warning("Could not sync clock with Coins.ph: %s", e)
        info = self.api.exchange_info()
        self.market = {s["symbol"]: s for s in info.get("symbols", [])}
        for sym in self.state["coins"]:
            s = self.market.get(sym)
            if not s:
                self.log.warning("%s is not listed on Coins.ph; skipping it.", sym)
                continue
            if str(s.get("status") or "").upper() != "TRADING":
                self.log.warning("%s status is %s (not TRADING); skipping it.", sym, s.get("status"))
                continue
            self.rules[sym] = SymbolRules(s)
        # coins with an open trade stay managed even if they left the list
        for sym in list(self.state["positions"]) + list(self.state["pending"]):
            if sym not in self.rules and sym in self.market:
                self.rules[sym] = SymbolRules(self.market[sym])
        quotes = {r.quote for r in self.rules.values()}
        if len(quotes) > 1:
            raise SystemExit(f"Use coins with one quote currency only (found {quotes}).")
        if not self.rules:
            raise SystemExit("None of the coins in your list can be traded. Run: python bot.py --list-coins")
        self.log.info("Trading %d coins on %s candles: %s", len(self.rules), self.cfg["timeframe"],
                      ", ".join(self.rules))
        if self.live and self.fees.get("read_real_fees_in_live"):
            try:
                mk, tk = self.api.trade_fee(next(iter(self.rules)))
                if mk or tk:
                    # Binance-style APIs return a fraction (0.001 = 0.1%); accept either form
                    self.fees["maker_pct"] = mk * 100 if mk < 0.05 else mk
                    self.fees["taker_pct"] = tk * 100 if tk < 0.05 else tk
                    self.log.info("Your fees from Coins.ph: maker %.3f%%, taker %.3f%%",
                                  self.fees["maker_pct"], self.fees["taker_pct"])
            except ApiError as e:
                self.log.warning("Could not read your fee rate (%s); using config values.", e)

    # ---------- after a restart / crash / lost internet ----------
    def reconcile(self):
        """Live mode: make state.json and Coins.ph agree before trading again."""
        if not self.live:
            return
        st = self.state
        known = {o.get("order_id") for o in st["pending"].values()}
        known |= {p.get("tp_order_id") for p in st["positions"].values()}
        for sym in self.rules:
            try:
                orders = self.api.open_orders(sym)
            except ApiError as e:
                self.log.warning("Could not read open orders for %s: %s", sym, e)
                continue
            for o in orders or []:
                cid = str(o.get("clientOrderId", ""))
                if o.get("orderId") in known or not cid.startswith("r3u"):
                    continue    # ours and tracked, or not placed by this bot (left alone)
                if o.get("side") == "BUY":
                    try:
                        self.api.cancel_order(sym, o["orderId"])
                    except ApiError as e:
                        self.log.warning("%s: could not cancel the lost buy order (%s).", sym, e)
                        continue
                    self.j.decision(self.now(), sym, "CANCEL", "Found a buy order from before the restart that the "
                                    "bot had lost track of, so it cancelled it.", float(o.get("price", 0)))
        tickers = self.api.book_tickers()
        for sym, p in list(st["positions"].items()):
            if sym not in self.rules:
                continue
            held = self.sellable_qty(sym, p["qty"])
            if held <= float(self.rules[sym].step) and not p.get("tp_order_id"):
                del st["positions"][sym]
                self.j.decision(self.now(), sym, "NOTE", "This coin is no longer in your account (sold outside the "
                                "bot?), so the bot stopped tracking the trade.")
                continue
            if not p.get("tp_order_id") and tickers.get(sym, (0, 0))[0] < p["tp"]:
                rule = self.rules[sym]
                try:
                    res = self.api.new_order(symbol=sym, side="SELL", type="LIMIT", timeInForce="GTC",
                                             quantity=rule.qty(held), price=rule.price(p["tp"], up=True),
                                             newClientOrderId="r3u" + uuid.uuid4().hex[:20])
                    p["tp_order_id"] = res["orderId"]
                    p["qty"] = held
                    self.log.info("%s: target order placed again after restart.", sym)
                except ApiError as e:
                    self.log.error("%s: could not place target order (%s); the stop is still watched.", sym, e)
        self.save()

    # ---------- main loop ----------
    def startup(self):
        """Load markets and reconcile; if Coins.ph or the internet is down, wait and try again."""
        while True:
            try:
                self.load_markets()
                self.reconcile()
                return
            except ApiError as e:
                self.log.warning("Could not start yet (%s). Trying again in 30s.", e)
                time.sleep(30)

    def run(self):
        self.startup()
        mode = "LIVE (real money)" if self.live else "PAPER (no real orders)"
        self.j.decision(self.now(), "-", "START", f"Bot started in {mode} mode on {self.cfg['timeframe']} candles "
                        f"for {len(self.rules)} coins.")
        while True:
            self.check_mode_request()
            self.check_timeframe_request()
            try:
                self.check_scanner_requests()
                self.tick()                 # first: prices, stops and the dashboard stay fresh
                if self.scan_due():
                    self.scan_markets()     # slow (many requests); it keeps watching open trades while it runs
            except KeyboardInterrupt:
                raise
            except ApiError as e:
                if e.status == 0:
                    self.log.warning("No connection to Coins.ph (%s). Retrying in 30s; open trades are kept.", e.body)
                    time.sleep(30)
                else:
                    self.log.error("Coins.ph error: %s", e)
                    time.sleep(10)
            except Exception as e:  # keep running; log the problem
                self.log.exception("Unexpected error: %s", e)
                time.sleep(10)
            time.sleep(self.cfg["poll_seconds"])

    def check_mode_request(self):
        """The dashboard's switch leaves a request file; act on it here, between checks."""
        if not os.path.exists(MODE_REQUEST):
            return
        try:
            with open(MODE_REQUEST, encoding="utf-8") as f:
                want = json.load(f).get("mode")
        except (OSError, ValueError):
            want = None
        try:
            os.remove(MODE_REQUEST)
        except OSError:
            pass
        now = self.now()
        if want not in ("paper", "live") or want == self.cfg["mode"]:
            return
        if want == "live":
            load_env()
            if not (os.environ.get("COINS_API_KEY") and os.environ.get("COINS_API_SECRET")):
                self.j.decision(now, "-", "NOTE", "Actual trading was not started: there is no Coins.ph API key in "
                                "the .env file on this PC. The bot stays in demo mode.")
                return
            self.j.decision(now, "-", "NOTE", "You switched to ACTUAL TRADING from the dashboard. The bot restarts "
                            "with your real Coins.ph balance. Demo trades are kept separately. After a restart of "
                            "the bot it goes back to the mode in config.json.")
        else:
            if self.state["positions"] or self.state["pending"]:
                self.j.decision(now, "-", "NOTE", "Demo mode was not turned on because real trades or orders are "
                                "still open. Wait until they close, or pause new trades first.")
                return
            self.j.decision(now, "-", "NOTE", "You switched back to DEMO mode from the dashboard. No real orders "
                            "will be placed.")
        self.save()
        raise SwitchMode(want)

    def check_timeframe_request(self):
        """The dashboard's timeframe picker leaves a request file; switch candles here, between checks."""
        if not os.path.exists(TF_REQUEST):
            return
        try:
            with open(TF_REQUEST, encoding="utf-8") as f:
                want = json.load(f).get("timeframe")
        except (OSError, ValueError):
            want = None
        try:
            os.remove(TF_REQUEST)
        except OSError:
            pass
        if want not in ALLOWED_TIMEFRAMES or want == self.cfg["timeframe"]:
            return
        if self.cfg.get("_config_path"):
            try:
                save_timeframe(want, self.cfg["_config_path"])
            except (OSError, ValueError) as e:
                self.log.warning("Could not save the new timeframe in config.json: %s", e)
        kept = len(self.state["positions"])
        self.j.decision(self.now(), "-", "NOTE",
                        f"You switched from {self.cfg['timeframe']} to {want} candles. Signals, the chart and the "
                        f"scanner now use {want} candles, and the choice is saved for next time."
                        + (f" The {kept} open trade{'s' if kept != 1 else ''} keep{'s' if kept == 1 else ''} the "
                           "target and stop-loss they were opened with." if kept else ""))
        self.state["last_scan"] = 0          # rescan on the new candles
        self.state["last_bucket"] = 0        # look at the new candles at once (a 30m candle starts before the last 1m one)
        self.save()
        raise SwitchTimeframe(want)

    # ---------- coin scanner ----------
    def active(self):
        return [c for c in self.state["coins"] if c in self.rules]

    def auto_pick(self):
        v = self.state.get("auto_pick")
        return scanner.settings(self.cfg)["auto_pick"] if v is None else bool(v)

    def scan_due(self):
        sc = scanner.settings(self.cfg)
        return sc["enabled"] and self.now() - self.state["last_scan"] >= sc["every_minutes"] * 60_000

    def tradable(self, sym):
        s = self.market.get(sym) if hasattr(self, "market") else None
        return bool(s and str(s.get("status") or "").upper() == "TRADING" and s.get("quoteAsset") == self.quote_asset())

    def set_list(self, coins):
        st = self.state
        st["coins"] = list(dict.fromkeys(coins))
        for sym in st["coins"]:
            if sym not in self.rules and self.tradable(sym):
                self.rules[sym] = SymbolRules(self.market[sym])
        for sym in list(self.rules):   # drop rules of coins that left the list and have nothing open
            if sym not in st["coins"] and sym not in st["positions"] and sym not in st["pending"]:
                del self.rules[sym]
                self.signals.pop(sym, None)
        self.save()

    def check_scanner_requests(self):
        """Buttons on the dashboard's Scanner tab leave requests in a file; act on them here."""
        if not os.path.exists(SCAN_REQUEST):
            return
        try:
            with open(SCAN_REQUEST, encoding="utf-8") as f:
                reqs = json.load(f)
        except (OSError, ValueError):
            reqs = []
        try:
            os.remove(SCAN_REQUEST)
        except OSError:
            pass
        now, st = self.now(), self.state
        sc = scanner.settings(self.cfg)
        changed = False
        for r in reqs if isinstance(reqs, list) else []:
            act, sym = r.get("action"), str(r.get("symbol") or "")
            if act == "auto_pick":
                on = bool(r.get("value"))
                if on != self.auto_pick():
                    st["auto_pick"] = on
                    self.j.decision(now, "-", "NOTE", "You ticked auto-pick: the bot now swaps the weakest coin in "
                                    "your list for its top suggestion by itself, and never drops a coin with an open "
                                    "trade." if on else "You unticked auto-pick: the bot only suggests coins and waits "
                                    "for you to add them.")
                    if on:
                        st["last_scan"] = 0          # look again right away
                changed = True
            elif act == "add" and sym not in st["coins"]:
                if not self.tradable(sym):
                    self.j.decision(now, sym, "NOTE", f"{sym} was not added: it is not a tradable "
                                    f"{self.quote_asset()} pair on Coins Pro.")
                    continue
                self.set_list(st["coins"] + [sym])
                st["suggested"].pop(sym, None)
                self.j.decision(now, sym, "LIST", f"You added {sym} from the scanner's suggestions. The bot watches it "
                                "for setups from the next candle, inside your usual budget and limits.")
                changed = True
            elif act == "dismiss":
                st["dismissed"][sym] = now + sc["dismiss_hours"] * 3_600_000
                st["suggested"].pop(sym, None)
                changed = True
            elif act == "remove" and sym in st["coins"]:
                if len(st["coins"]) <= 1:
                    continue
                self.set_list([c for c in st["coins"] if c != sym])
                open_ = sym in st["positions"] or sym in st["pending"]
                self.j.decision(now, sym, "LIST", f"You removed {sym} from the list. " +
                                ("Its open trade keeps its target and stop until it closes." if open_
                                 else "No new trades in it."))
                changed = True
        if changed:
            self.save()
            self.write_scanner()

    def write_scanner(self, ranked=None, note=None, universe=None):
        path = os.path.join(self.j.dir, "scanner.json")
        old = {}
        if ranked is None and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    old = json.load(f)
            except (OSError, ValueError):
                old = {}
        st, sc = self.state, scanner.settings(self.cfg)
        ranked = ranked if ranked is not None else old.get("ranked", [])
        now = self.now()
        sugg = scanner.suggestions(ranked, st["coins"], st["dismissed"], self.cfg, now)
        busy = set(st["positions"]) | set(st["pending"])
        self.j.write("scanner.json", {
            "updated": st["last_scan"] or None, "timeframe": self.cfg["timeframe"], "quote": self.quote_asset(),
            "coins": st["coins"], "open": sorted(busy), "auto_pick": self.auto_pick(),
            "every_minutes": sc["every_minutes"], "next_scan": st["last_scan"] + sc["every_minutes"] * 60_000,
            "min_score": sc["min_score"], "swap_margin": sc["swap_margin"],
            "suggestions": [dict(r, since=st["suggested"].get(r["symbol"], now)) for r in sugg],
            "ranked": ranked, "note": note if note is not None else old.get("note"),
            "scanned": len(ranked), "universe": universe if universe is not None else old.get("universe"),
        })

    def scan_markets(self):
        """Rank every pair in your quote currency, suggest the best, and (with auto-pick) swap coins."""
        st, sc = self.state, scanner.settings(self.cfg)
        now = self.now()
        st["last_scan"] = now
        try:
            info = self.api.exchange_info()
            self.market = {s["symbol"]: s for s in info.get("symbols", [])}
        except ApiError as e:
            self.log.warning("Scanner could not refresh the market list: %s", e)
        quote = self.quote_asset()
        t24 = {t["symbol"]: t for t in self.api.ticker_24h_all() or []}
        books = self.api.book_tickers()
        universe = [s for s, m in self.market.items() if str(m.get("status") or "").upper() == "TRADING" and m.get("quoteAsset") == quote]
        rows, full = [], []
        for sym in universe:
            bid, ask = books.get(sym, (0, 0))
            stats = scanner.market_stats(t24.get(sym, {}), bid, ask)
            why = scanner.prefilter(stats, self.cfg) or scanner.stable_reason(sym)
            if why and sym not in st["coins"]:
                rows.append(scanner.score(sym, stats, None, self.cfg))
            else:
                full.append((stats["vol24"], sym, stats))
        full.sort(reverse=True)
        chosen = [x for x in full if x[1] in st["coins"]]
        chosen += [x for x in full if x[1] not in st["coins"]][:sc["candidates"]]
        need = warmup(self.cfg) + 5
        charts = {}
        for n, (_, sym, stats) in enumerate(chosen):
            if n and n % 3 == 0:
                self.watch_open_trades()
            try:
                candles = [c for c in self.api.klines(sym, self.cfg["timeframe"], need)
                           if c["t"] < now // self.tf_ms * self.tf_ms]
            except ApiError as e:
                self.log.warning("Scanner could not read %s candles: %s", sym, e)
                continue
            ind = Indicators(candles, self.cfg) if len(candles) >= 30 else None
            rows.append(scanner.score(sym, stats, ind, self.cfg))
            if ind:
                charts[sym] = (ind, candles)
        ranked = sorted(rows, key=lambda r: (-r["score"], -r["vol24"]))
        # charts for the best pairs, so you can look at a suggestion before you add it
        keep = {r["symbol"] for r in ranked[:10]} | set(st["coins"])
        self.j.write("scan-charts.json", {"updated": now, "timeframe": self.cfg["timeframe"], "coins": {
            sym: dict(snapshot(ind, candles, self.cfg), state="in your list" if sym in st["coins"] else "suggestion")
            for sym, (ind, candles) in charts.items() if sym in keep}})
        sugg = scanner.suggestions(ranked, st["coins"], st["dismissed"], self.cfg, now)
        for r in sugg:
            if r["symbol"] not in st["suggested"]:
                st["suggested"][r["symbol"]] = now
                self.j.decision(now, r["symbol"], "SUGGEST", f"Scanner suggests {r['symbol']} ({r['score']}/100). "
                                f"{r['reason']}" + ("" if self.auto_pick() else " Add it on the Scanner tab, or tick "
                                                    "auto-pick to let the bot swap coins by itself."))
        for sym in list(st["suggested"]):
            if sym not in {r["symbol"] for r in sugg}:
                del st["suggested"][sym]
        note = None
        if self.auto_pick() and sugg:
            busy = set(st["positions"]) | set(st["pending"])
            swaps, note = scanner.plan_swaps(ranked, self.active(), busy, sugg, self.cfg)
            for out, new, out_row in swaps:
                self.set_list([new["symbol"] if c == out else c for c in st["coins"]])
                st["suggested"].pop(new["symbol"], None)
                weak = (f"{out} scored {out_row['score']}/100 ({out_row['reason']})" if out_row
                        else f"{out} could not be scored right now")
                self.j.decision(now, new["symbol"], "SWAP", f"Auto-pick swapped {out} out and {new['symbol']} in. "
                                f"{new['symbol']} scored {new['score']}/100: {new['reason']} {weak} "
                                f"It was the weakest coin in your list with no open trade.")
            if note and note != st.get("last_auto_note"):
                self.j.decision(now, "-", "NOTE", note)
            st["last_auto_note"] = note
        self.save()
        self.write_scanner(ranked, note, len(universe))
        self.log.info("Scanner: %d pairs checked; top: %s", len(ranked),
                      ", ".join(f"{r['symbol']} {r['score']}" for r in ranked[:5]))

    def watch_open_trades(self):
        """Called during a long scan so a stop-loss or target is never left waiting for it to finish."""
        if not (self.state["positions"] or self.state["pending"]):
            return
        try:
            tickers = self.api.book_tickers()
            now = self.now()
            self.manage_pending(tickers, now)
            self.manage_positions(tickers, now)
            self.save()
        except ApiError as e:
            self.log.warning("Could not check open trades during the scan (%s).", e)

    def tick(self):
        tickers = self.api.book_tickers()
        now = self.now()
        day = datetime.fromtimestamp(now / 1000, MANILA).strftime("%Y-%m-%d")
        if self.state["day"] != day:
            eq, _ = self.equity(tickers)
            self.state.update(day=day, day_start_equity=eq, day_pnl=0.0, halted_reason=None)
            self.log.info("New day %s. Equity %.2f %s", day, eq, self.quote_asset())

        self.manage_pending(tickers, now)
        self.manage_positions(tickers, now)

        bucket = now // self.tf_ms * self.tf_ms     # start of the candle now forming
        if bucket > self.state["last_bucket"] and now - bucket >= 3000:   # let the exchange finish the candle
            self.state["last_bucket"] = bucket
            self.look_for_entries(tickers, now, bucket)
            eq, cash = self.equity(tickers)
            self.j.equity(now, eq, cash)
            self.write_status(tickers, eq, cash)
        elif (self.state["positions"] or self.state["pending"] or not self.live
              or now - self._status_at >= 45_000
              or not os.path.exists(os.path.join(self.j.dir, "status.json"))):
            # keep "updated Ns ago" fresh on the dashboard, also on slow candles (15m, 30m)
            self.write_status(tickers)
        self.save()

    # ---------- entries ----------
    def blocked_reason(self, now):
        r, st = self.cfg["risk"], self.state
        if os.path.exists(os.path.join(HERE, "STOP")):
            return "You paused new trades (STOP file is present)."
        if st["day_start_equity"] and st["day_pnl"] <= -st["day_start_equity"] * r["daily_loss_limit_pct"] / 100:
            return (f"Daily loss limit reached ({st['day_pnl']:,.2f}, limit {r['daily_loss_limit_pct']}%). "
                    "No new trades until tomorrow (Manila time).")
        return None

    def look_for_entries(self, tickers, now, bucket):
        r = self.cfg["risk"]
        st = self.state
        halted = self.blocked_reason(now)
        if halted and halted != st.get("halted_reason"):
            self.j.decision(now, "-", "PAUSE", halted)
        st["halted_reason"] = halted
        need = warmup(self.cfg) + 5
        for sym, rule in self.rules.items():
            try:
                candles = [c for c in self.api.klines(sym, self.cfg["timeframe"], need) if c["t"] < bucket]
            except ApiError as e:
                self.log.warning("%s: could not read candles (%s); skipping it this candle.", sym, e)
                continue
            if len(candles) < 30:
                continue
            ind = Indicators(candles, self.cfg)
            snap = snapshot(ind, candles, self.cfg)
            bid, ask = tickers.get(sym, (0, 0))
            spread = (ask - bid) / bid * 100 if bid > 0 and ask > 0 else None
            snap["bid"], snap["ask"], snap["spread_pct"] = bid, ask, spread
            snap["state"] = ("in trade" if sym in st["positions"] else "order waiting" if sym in st["pending"]
                             else "ready" if snap["signal"] else "watching")
            self.signals[sym] = snap
            sig = snap["signal"]
            if sym not in st["coins"]:
                snap["state"] = "leaving list (trade still open)" if sym in st["positions"] or sym in st["pending"] \
                    else "not in your list"
                continue
            if not sig or sym in st["positions"] or sym in st["pending"]:
                continue

            # A setup is there. Now the risk rules decide.
            def skip(why):
                votes = votes_of(snap["checks"]) + [{"name": "Risk rules", "ok": False, "detail": why[0].upper() + why[1:]}]
                self.j.decision(now, sym, "SKIP", f"Setup found, but {why}", sig["entry"], setup=sig["reason"],
                                votes=votes)
                snap["state"] = "skipped"

            if halted:
                skip(halted[0].lower() + halted[1:])
                continue
            if st["cooldown_until"].get(sym, 0) > now:
                skip("this coin is cooling down after a loss.")
                continue
            if len(st["positions"]) + len(st["pending"]) >= r["max_open_trades"]:
                skip(f"the bot already has {r['max_open_trades']} trades open (your limit).")
                continue
            if spread is None:
                skip("there is no live price.")
                continue
            if spread > r["max_spread_pct"]:
                skip(f"the gap between buy and sell price is {spread:.2f}% (limit {r['max_spread_pct']}%).")
                continue
            eq, free = self.equity(tickers)
            amt = position_size(eq, free, sig["entry"], sig["sl"], self.cfg)
            price = min(sig["entry"], bid)
            price_s = rule.price(price)
            if float(price_s) <= 0:
                skip("the price is too small to place an order.")
                continue
            qty_s = rule.qty(amt / float(price_s))
            if not rule.ok(qty_s, price_s):
                skip(f"the order would be too small ({amt:,.2f} {rule.quote}).")
                continue
            reason = (f"{sig['reason']} Limit buy {qty_s} at {price_s} "
                      f"(about {float(qty_s) * float(price_s):,.2f} {rule.quote}, at the best bid or lower).")
            order = {"price": float(price_s), "qty": float(qty_s), "tp": sig["tp"], "sl": sig["sl"],
                     "placed": now, "reserved": float(qty_s) * float(price_s), "reason": reason}
            if self.live:
                otype = "LIMIT_MAKER" if "LIMIT_MAKER" in rule.order_types else "LIMIT"
                params = dict(symbol=sym, side="BUY", type=otype, quantity=qty_s, price=price_s,
                              newClientOrderId="r3u" + uuid.uuid4().hex[:20])
                if otype == "LIMIT":
                    params["timeInForce"] = "GTC"
                try:
                    res = self.api.new_order(**params)
                except ApiError as e:
                    if e.status == 0:
                        # No answer: the order may still have reached Coins.ph. Cancel it if it is there,
                        # so the bot never holds a buy order it does not know about.
                        self.cancel_by_client_id(sym, params["newClientOrderId"])
                    skip(f"Coins.ph refused the order ({e}).")
                    continue
                order["order_id"] = res["orderId"]
            else:
                st["cash"] -= order["reserved"]
            st["pending"][sym] = order
            snap["state"] = "order waiting"
            self.j.decision(now, sym, "BUY ORDER", reason, float(price_s), tp=sig["tp"], sl=sig["sl"],
                            votes=votes_of(snap["checks"]) + [{"name": "Risk rules", "ok": True, "detail":
                                f"{len(st['positions']) + len(st['pending'])} of {r['max_open_trades']} trades open, "
                                f"daily loss limit not reached, buy/sell gap {spread:.2f}%."}])
            self.save()
        self.j.write("signals.json", {"updated": now, "timeframe": self.cfg["timeframe"], "coins": self.signals})

    def cancel_by_client_id(self, sym, cid):
        try:
            for o in self.api.open_orders(sym) or []:
                if str(o.get("clientOrderId", "")) == cid:
                    self.api.cancel_order(sym, o["orderId"])
                    self.log.warning("%s: an order sent without an answer was found and cancelled.", sym)
        except ApiError as e:
            self.log.error("%s: could not check for a lost order (%s). It is cancelled at the next restart if it is "
                           "still open.", sym, e)

    def manage_pending(self, tickers, now):
        timeout = self.cfg["strategy"]["entry_timeout_minutes"] * 60_000
        maker = self.fees["maker_pct"] / 100
        for sym, o in list(self.state["pending"].items()):
            try:
                self._manage_one_pending(sym, o, tickers, now, timeout, maker)
            except ApiError as e:
                self.log.warning("%s: could not check its buy order (%s); will try again.", sym, e)

    def _manage_one_pending(self, sym, o, tickers, now, timeout, maker):
        expired = now - o["placed"] >= timeout
        if not self.live:
            bid, ask = tickers.get(sym, (0, 0))
            if 0 < ask < o["price"]:
                fee = o["reserved"] * maker
                self.state["cash"] -= fee
                self.open_position(sym, o, o["qty"], o["price"], o["reserved"] + fee, fee, now)
            elif expired:
                self.state["cash"] += o["reserved"]
                del self.state["pending"][sym]
                self.cancelled(sym, o, now)
            return
        res = self.api.get_order(sym, o["order_id"])
        status = res.get("status")
        done = status in ("FILLED", "CANCELED", "EXPIRED", "PARTIALLY_CANCELED", "REJECTED")
        if not done and not expired:
            return                        # still waiting for a fill
        if not done:                      # timed out: cancel, then see what filled
            try:
                self.api.cancel_order(sym, o["order_id"])
            except ApiError as e:
                self.log.warning("%s cancel buy: %s", sym, e)
            res = self.api.get_order(sym, o["order_id"])
        filled = float(res.get("executedQty", 0))
        if filled > 0:
            cost = float(res.get("cummulativeQuoteQty", 0)) or filled * o["price"]
            fee = cost * maker
            self.open_position(sym, o, filled, cost / filled, cost + fee, fee, now)
        else:
            del self.state["pending"][sym]
            self.cancelled(sym, o, now)

    def cancelled(self, sym, o, now):
        mins = self.cfg["strategy"]["entry_timeout_minutes"]
        self.j.decision(now, sym, "CANCEL", f"Nobody sold at {fmt(o['price'])} or lower within {mins} minutes, "
                        "so the buy order was cancelled. The bot does not chase the price.", o["price"])

    def open_position(self, sym, o, qty, entry, cost, fee, now):
        self.state["pending"].pop(sym, None)
        pos = {"qty": qty, "entry": entry, "tp": o["tp"], "sl": o["sl"], "opened": now, "cost": cost,
               "fee": fee, "reason": o.get("reason", "")}
        if self.live:
            rule = self.rules[sym]
            pos["qty"] = self.sellable_qty(sym, qty)
            try:
                res = self.api.new_order(symbol=sym, side="SELL", type="LIMIT", timeInForce="GTC",
                                         quantity=rule.qty(pos["qty"]), price=rule.price(o["tp"], up=True),
                                         newClientOrderId="r3u" + uuid.uuid4().hex[:20])
                pos["tp_order_id"] = res["orderId"]
            except ApiError as e:
                self.log.error("%s target order refused (%s). The bot will still watch the stop.", sym, e)
        self.state["positions"][sym] = pos
        self.j.decision(now, sym, "BOUGHT", f"Buy filled: {pos['qty']:.8g} at {fmt(entry)}. Target sell at "
                        f"{fmt(o['tp'])} ({(o['tp'] / entry - 1) * 100:+.2f}%), stop at {fmt(o['sl'])} "
                        f"({(o['sl'] / entry - 1) * 100:+.2f}%).", entry, tp=o["tp"], sl=o["sl"])
        self.save()

    def sellable_qty(self, sym, qty):
        """Fees may be taken from the coin you bought, so sell what is really there."""
        bal = self.api.balances()
        free, locked = bal.get(self.rules[sym].base, (0.0, 0.0))
        return min(qty, free + locked)

    # ---------- exits ----------
    def exit_reason(self, p, kind, px):
        chg = (px / p["entry"] - 1) * 100
        if kind == "target":
            return f"Price reached the target {fmt(p['tp'])} ({chg:+.2f}% from entry), so the bot took the profit."
        if kind == "stop":
            return (f"Price fell to the stop {fmt(p['sl'])}; the bot sold at {fmt(px)} ({chg:+.2f}%) "
                    "to keep the loss small.")
        mins = self.cfg["strategy"]["max_hold_minutes"]
        return (f"The trade went nowhere for {mins} minutes (no target, no stop), so the bot sold at "
                f"{fmt(px)} ({chg:+.2f}%) to free the money.")

    def manage_positions(self, tickers, now):
        max_hold = self.cfg["strategy"]["max_hold_minutes"] * 60_000
        maker, taker = self.fees["maker_pct"] / 100, self.fees["taker_pct"] / 100
        slip = self.fees["stop_slippage_pct"] / 100
        for sym, p in list(self.state["positions"].items()):
            try:
                self._manage_one_position(sym, p, tickers, now, max_hold, maker, taker, slip)
            except ApiError as e:
                self.log.warning("%s: could not manage its open trade this check (%s); will try again.", sym, e)

    def _manage_one_position(self, sym, p, tickers, now, max_hold, maker, taker, slip):
        bid, ask = tickers.get(sym, (0, 0))
        if bid <= 0:
            return
        kind = None
        if bid <= p["sl"]:
            kind = "stop"
        elif now - p["opened"] >= max_hold:
            kind = "time"
        if not self.live:
            if bid >= p["tp"]:
                self.paper_close(sym, p, p["tp"], "target", maker)
            elif kind:
                self.paper_close(sym, p, bid, kind, taker)
            return
        # live: did the target order fill?
        if p.get("tp_order_id"):
            res = self.api.get_order(sym, p["tp_order_id"])
            if res.get("status") == "FILLED":
                value = float(res.get("cummulativeQuoteQty", 0)) or p["qty"] * p["tp"]
                fee = value * maker
                px = value / p["qty"] if p["qty"] else p["tp"]
                self.finish_live(sym, p, px, "target", p.get("sold_value", 0.0) + value - fee, fee)
                return
        if kind:
            self.live_exit(sym, p, bid, kind, taker, slip)

    def paper_close(self, sym, p, px, kind, fee_rate):
        value = p["qty"] * px
        fee = value * fee_rate
        self.state["cash"] += value - fee
        del self.state["positions"][sym]
        self.record_trade(sym, p, px, kind, value - fee - p["cost"], p["fee"] + fee, self.exit_reason(p, kind, px))

    def live_exit(self, sym, p, bid, kind, taker, slip):
        rule = self.rules[sym]
        if p.get("tp_order_id"):
            try:
                self.api.cancel_order(sym, p["tp_order_id"])
            except ApiError as e:
                self.log.warning("%s cancel target: %s", sym, e)
            # count any part of the target that filled before the cancel
            res = self.api.get_order(sym, p["tp_order_id"])
            part = float(res.get("executedQty", 0))
            if part > 0:
                val = float(res.get("cummulativeQuoteQty", 0)) or part * p["tp"]
                fee = val * self.fees["maker_pct"] / 100
                p["sold_value"] = p.get("sold_value", 0.0) + val - fee
                p["fee"] += fee
                p["qty"] = max(0.0, p["qty"] - part)
            p["tp_order_id"] = None
        qty = rule.qty(self.sellable_qty(sym, p["qty"]))
        if float(qty) <= 0:
            self.finish_live(sym, p, p["tp"], "target", p.get("sold_value", 0.0), 0)
            return
        # Marketable limit (IOC) with a price floor, instead of a plain market order.
        res = self.api.new_order(symbol=sym, side="SELL", type="LIMIT", timeInForce="IOC",
                                 quantity=qty, price=rule.price(bid * (1 - slip)))
        sold = float(res.get("executedQty", 0))
        value = float(res.get("cummulativeQuoteQty", 0))
        if sold <= 0:
            self.log.warning("%s %s exit did not fill; will retry next check.", sym, kind)
            return
        fee = value * taker
        p["sold_value"] = p.get("sold_value", 0.0) + value - fee
        p["fee"] += fee
        left = float(qty) - sold
        if left > float(rule.step):
            self.log.warning("%s partly sold (%s left); will sell the rest next check.", sym, left)
            p["qty"] = left
            return
        self.finish_live(sym, p, value / sold, kind, p["sold_value"], 0)

    def finish_live(self, sym, p, px, kind, net_value, fee):
        del self.state["positions"][sym]
        self.record_trade(sym, p, px, kind, net_value - p["cost"], p["fee"] + fee, self.exit_reason(p, kind, px))
        self.save()


def list_coins(log):
    api = CoinsPH(log=log)
    info = api.exchange_info()
    vol = {}
    try:
        vol = {t["symbol"]: float(t.get("quoteVolume", 0)) for t in api.ticker_24h_all()}
    except ApiError:
        pass
    rows = [(s["symbol"], s["quoteAsset"], vol.get(s["symbol"], 0.0))
            for s in info.get("symbols", []) if str(s.get("status") or "").upper() == "TRADING"]
    rows.sort(key=lambda r: (r[1], -r[2]))
    print(f"{'symbol':12s} {'quote':6s} 24h traded value")
    for sym, q, v in rows:
        print(f"{sym:12s} {q:6s} {v:,.0f}")


def check_live(cfg, log):
    load_env()
    key, secret = os.environ.get("COINS_API_KEY"), os.environ.get("COINS_API_SECRET")
    if not (key and secret):
        raise SystemExit("Put COINS_API_KEY and COINS_API_SECRET in .env first (see README).")
    if key.lower().startswith("paste-") or secret.lower().startswith("paste-") or "your-" in key.lower():
        raise SystemExit("The .env file still has the placeholder text. Replace it with the API key and secret "
                         "that Coins.ph showed you (no quotes, no spaces), then run this again.")
    api = CoinsPH(key, secret, log=log)
    print("Clock offset (ms):", api.sync_time())
    try:
        bal = api.balances()
    except ApiError as e:
        hint = ""
        if "-2018" in str(e) or "does not exist" in str(e):
            hint = "\nCoins.ph does not know this API key. Check COINS_API_KEY in .env: copy it again from Coins.ph, with no quotes or spaces."
        elif "-1022" in str(e) or "ignature" in str(e):
            hint = "\nThe signature was rejected. Check COINS_API_SECRET in .env: it must be the secret, not the key."
        elif "-1020" in str(e):
            hint = ("\nThe key is valid, but it is not allowed to read your account balance. On Coins.ph, edit this API key "
                    "and also tick 'Enable Account' (keep 'Enable Crypto Wallet' and 'Enable Fiat' OFF), then run this again. "
                    "The bot needs the balance to size trades and to sell what it really holds.")
        elif "-2015" in str(e) or "IP" in str(e):
            hint = "\nCoins.ph refused this PC. Your public IP may have changed: update the IP whitelist on the key."
        raise SystemExit(f"Coins.ph refused the key: {e}{hint}")
    nonzero = {a: v for a, v in bal.items() if v[0] or v[1]}
    print("Balances (free, locked):", nonzero or "all zero")
    info = {s["symbol"]: s for s in api.exchange_info()["symbols"]}
    ok = [c for c in cfg["coins"] if str(info.get(c, {}).get("status") or "").upper() == "TRADING"]
    print("Tradable coins from your list:", ok)
    print("Not tradable:", [c for c in cfg["coins"] if c not in ok])
    if ok:
        sym = ok[0]
        try:
            print("Fee rate for", sym, "(maker, taker):", api.trade_fee(sym))
        except ApiError as e:
            print("Fee rate could not be read (", e, ") - the bot will use the fees in config.json.")
        rule = SymbolRules(info[sym])
        bid = api.book_tickers()[sym][0]
        price = rule.price(bid * 0.8)
        qty = rule.qty(max(float(rule.min_notional) * 1.5, 200) / float(price))
        api.new_order(test=True, symbol=sym, side="BUY", type="LIMIT", timeInForce="GTC",
                      quantity=qty, price=price)
        print(f"TEST order accepted for {sym} (not sent to the market). Trading permission works.")


def keep_awake(log):
    """Windows: stop the PC from going to sleep while the bot runs (screen may still turn off)."""
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)  # CONTINUOUS | SYSTEM_REQUIRED
            log.info("Windows sleep is blocked while the bot runs.")
        except Exception as e:  # not fatal
            log.warning("Could not block Windows sleep: %s", e)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config")
    ap.add_argument("--check", action="store_true", help="check your live API key without trading")
    ap.add_argument("--list-coins", action="store_true")
    ap.add_argument("--no-dashboard", action="store_true")
    ap.add_argument("--demo", action="store_true", help="start in demo mode whatever config.json says")
    a = ap.parse_args()
    cfg = load_config(a.config)
    if a.demo:
        cfg["mode"] = "paper"
    load_env()
    log = setup_logging("bot")
    if a.list_coins:
        return list_coins(log)
    if a.check:
        return check_live(cfg, log)
    if cfg["mode"] == "live":
        print("\n*** LIVE MODE: this bot will place REAL orders with your money on Coins.ph. ***")
        print("Losses are possible. Type LIVE and press Enter to continue, anything else to quit.")
        try:
            answer = input("> ").strip()
        except EOFError:
            answer = ""
        if answer != "LIVE":
            print("Not started.")
            return
    os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
    if not a.no_dashboard:
        import dashboard
        dashboard.start_in_background(cfg, log)
    keep_awake(log)
    for old in (MODE_REQUEST, TF_REQUEST):
        if os.path.exists(old):
            os.remove(old)               # a switch from before a restart never carries over
    while True:
        try:
            bot = Bot(cfg, log)
        except SystemExit as e:
            log.error("%s", e)
            if cfg["mode"] == "live":
                cfg = dict(cfg, mode="paper")
                log.error("Staying in demo mode.")
                continue
            raise
        try:
            bot.run()
        except SwitchTimeframe as sw:
            cfg = with_timeframe(cfg, sw.tf)
            log.warning("Restarting on %s candles (switched from the dashboard).", sw.tf)
            continue
        except SwitchMode as sw:
            cfg = dict(cfg, mode=sw.mode)
            log.warning("Restarting in %s mode (switched from the dashboard).", "ACTUAL TRADE" if sw.mode == "live" else "DEMO")
            continue
        except KeyboardInterrupt:
            bot.save()
            log.info("Stopped by you. Open trades are saved in %s.%s", os.path.basename(bot.state_path),
                     " In live mode, target orders stay on Coins.ph, but NOTHING watches the stop while the bot is off."
                     if bot.live else "")
        break


if __name__ == "__main__":
    main()
