"""Backtest the strategy on real Coins.ph price history (public data, no API key).

Examples:
  python backtest.py                         # config.json coins + timeframe, last 30 days
  python backtest.py --days 60
  python backtest.py --compare 1m,5m,15m     # same coins, several timeframes side by side
  python backtest.py --csv-dir data          # use saved CSV files instead of downloading

Assumptions (kept on the cautious side):
- Signals use only CLOSED candles. The buy is a limit order at the signal close,
  filled only if a later candle trades BELOW it (touching is not enough).
- If stop and target could both be hit inside one candle, the stop is assumed first.
- Entries and targets pay the maker fee; stops and time exits pay the taker fee
  plus stop slippage. Real spreads and queue position can make results worse.
"""
import os as _os, sys as _sys
_HERE_FOR_IMPORTS = _os.path.dirname(_os.path.abspath(__file__))
if _HERE_FOR_IMPORTS not in _sys.path:
    _sys.path.insert(0, _HERE_FOR_IMPORTS)  # the bundled Windows Python doesn't add this by itself
import argparse
import csv
import math
import os
import sys

from coinsph import CoinsPH
from common import HERE, bars, load_config, manila_day, with_timeframe
from strategy import Indicators, entry_signal, position_size, warmup


def download(cfg, days, cache_dir):
    api = CoinsPH()
    os.makedirs(cache_dir, exist_ok=True)
    data = {}
    for sym in cfg["coins"]:
        try:
            rows = api.history(sym, cfg["timeframe"], days)
        except Exception as e:
            print(f"  {sym}: skipped ({e})")
            continue
        if not rows:
            print(f"  {sym}: no data (not listed?)")
            continue
        data[sym] = rows
        save_csv(os.path.join(cache_dir, f"{sym}_{cfg['timeframe']}.csv"), rows)
        print(f"  {sym}: {len(rows)} candles")
    return data


def save_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["t", "o", "h", "l", "c", "v", "qv"])
        for r in rows:
            w.writerow([r["t"], r["o"], r["h"], r["l"], r["c"], r["v"], r["qv"]])


def load_csv_dir(cfg, folder):
    data = {}
    for sym in cfg["coins"]:
        p = os.path.join(folder, f"{sym}_{cfg['timeframe']}.csv")
        if not os.path.exists(p):
            continue
        with open(p, encoding="utf-8") as f:
            rows = [{k: (int(v) if k == "t" else float(v)) for k, v in r.items()} for r in csv.DictReader(f)]
        data[sym] = rows
    return data


def run(cfg, data, start_balance=None, trades_out=None):
    """Portfolio simulation across all coins in time order. Returns a stats dict."""
    r, s, fee = cfg["risk"], cfg["strategy"], cfg["fees"]
    maker, taker, slip = fee["maker_pct"] / 100, fee["taker_pct"] / 100, fee["stop_slippage_pct"] / 100
    entry_timeout = bars(cfg, s["entry_timeout_minutes"])
    max_hold = bars(cfg, s["max_hold_minutes"])
    cooldown = bars(cfg, r["cooldown_minutes_after_loss"])
    wu = warmup(cfg)

    ind = {sym: Indicators(rows, cfg) for sym, rows in data.items()}
    index = {sym: {row["t"]: i for i, row in enumerate(rows)} for sym, rows in data.items()}
    times = sorted({row["t"] for rows in data.values() for row in rows})

    cash = start_balance or cfg["paper_balance_quote"]
    start = cash
    pending, open_pos, trades = {}, {}, []
    last_close = {}
    cool_until = {}
    day, day_start_eq, day_pnl, halted_day = None, cash, 0.0, None
    peak, max_dd = cash, 0.0
    curve = []
    first_close, last_close_px = {}, {}

    def equity():
        return cash + sum(p["qty"] * last_close[sym] for sym, p in open_pos.items()) + \
            sum(o["reserved"] for o in pending.values())

    def close_trade(sym, p, px, kind, bar_t, fee_rate):
        nonlocal cash, day_pnl
        gross = p["qty"] * px
        f = gross * fee_rate
        cash += gross - f
        pnl = gross - f - p["cost"]
        day_pnl += pnl
        chg = (px / p["entry"] - 1) * 100
        why = {"target": f"Price reached the target ({chg:+.2f}% from entry), so the bot took the profit.",
               "stop": f"Price fell to the stop; sold at {chg:+.2f}% to keep the loss small.",
               "time": f"No target or stop after {p['held']} candles; sold at {chg:+.2f}% to free the money.",
               "end": "Backtest ended; closed at the last price."}[kind]
        trades.append({"symbol": sym, "entry_time": p["t"], "exit_time": bar_t, "entry": p["entry"],
                       "exit": px, "qty": p["qty"], "pnl": pnl, "fees": p["fee"] + f, "exit_kind": kind,
                       "bars": p["held"], "tp": p["tp"], "sl": p["sl"], "cost": p["cost"],
                       "pnl_pct": pnl / p["cost"] * 100, "entry_reason": p.get("reason", ""),
                       "exit_reason": why})
        if pnl < 0:
            cool_until[sym] = index[sym][bar_t] + cooldown

    for t in times:
        d = manila_day(t)
        if d != day:
            day, day_start_eq, day_pnl = d, equity() if last_close else cash, 0.0
        for sym, rows in data.items():
            i = index[sym].get(t)
            if i is None:
                continue
            c = rows[i]
            last_close[sym] = c["c"]
            first_close.setdefault(sym, c["c"]) if i >= wu else None
            last_close_px[sym] = c["c"]

            # 1) pending buy orders
            if sym in pending:
                o = pending[sym]
                o["age"] += 1
                if c["l"] < o["price"]:
                    qty = o["reserved"] / o["price"]
                    f = o["reserved"] * maker
                    cash -= f
                    open_pos[sym] = {"t": t, "entry": o["price"], "qty": qty, "cost": o["reserved"] + f,
                                     "fee": f, "tp": o["tp"], "sl": o["sl"], "held": 0, "reason": o["reason"]}
                    del pending[sym]
                    if c["l"] <= o["sl"]:        # fill candle also hit the stop: assume the worst
                        p = open_pos.pop(sym)
                        close_trade(sym, p, o["sl"] * (1 - slip), "stop", t, taker)
                    continue
                elif o["age"] >= entry_timeout:
                    cash += o["reserved"]
                    del pending[sym]

            # 2) open positions
            if sym in open_pos:
                p = open_pos[sym]
                p["held"] += 1
                if c["l"] <= p["sl"]:
                    px = min(p["sl"], c["o"]) * (1 - slip)    # gap below stop fills worse
                    close_trade(sym, open_pos.pop(sym), px, "stop", t, taker)
                elif c["h"] > p["tp"]:
                    close_trade(sym, open_pos.pop(sym), p["tp"], "target", t, maker)
                elif p["held"] >= max_hold:
                    close_trade(sym, open_pos.pop(sym), c["c"] * (1 - slip), "time", t, taker)
                continue   # one position per coin; no new signal this candle

            # 3) new signal on this closed candle
            if i < wu or sym in pending:
                continue
            if halted_day == d:
                continue
            if day_pnl <= -day_start_eq * r["daily_loss_limit_pct"] / 100:
                halted_day = d
                continue
            if cool_until.get(sym, -1) > i:
                continue
            if len(open_pos) + len(pending) >= r["max_open_trades"]:
                continue
            sig = entry_signal(ind[sym], i, cfg)
            if not sig:
                continue
            amt = position_size(equity(), cash, sig["entry"], sig["sl"], cfg)
            if amt < 100:      # too small to matter / below typical minimums
                continue
            cash -= amt
            pending[sym] = {"price": sig["entry"], "tp": sig["tp"], "sl": sig["sl"], "reserved": amt, "age": 0,
                            "reason": sig["reason"]}

        eq = equity()
        curve.append((t, eq))
        peak = max(peak, eq)
        if peak > 0:
            max_dd = max(max_dd, (peak - eq) / peak)

    # close anything still open at the last price (taker)
    for sym in list(open_pos):
        p = open_pos.pop(sym)
        close_trade(sym, p, last_close[sym] * (1 - slip), "end", times[-1], taker)
    for sym in list(pending):
        cash += pending.pop(sym)["reserved"]

    if trades_out:
        with open(trades_out, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(trades[0].keys()) if trades else ["symbol"])
            w.writeheader()
            for tr in trades:
                w.writerow(tr)

    wins = [x for x in trades if x["pnl"] > 0]
    losses = [x for x in trades if x["pnl"] <= 0]
    gross_win = sum(x["pnl"] for x in wins)
    gross_loss = -sum(x["pnl"] for x in losses)
    hold = [(last_close_px[s_] / first_close[s_] - 1) for s_ in first_close if first_close[s_] > 0]
    per_coin = {}
    for x in trades:
        pc = per_coin.setdefault(x["symbol"], [0, 0.0])
        pc[0] += 1
        pc[1] += x["pnl"]
    days = (times[-1] - times[0]) / 86_400_000 if times else 0
    return {
        "timeframe": cfg["timeframe"], "days": days, "coins": len(data), "trades": len(trades),
        "win_rate": len(wins) / len(trades) * 100 if trades else 0.0,
        "net": cash - start, "return_pct": (cash / start - 1) * 100,
        "fees": sum(x["fees"] for x in trades),
        "profit_factor": gross_win / gross_loss if gross_loss > 0 else math.inf if gross_win else 0.0,
        "max_dd_pct": max_dd * 100,
        "exits": {k: sum(1 for x in trades if x["exit_kind"] == k) for k in ("target", "stop", "time", "end")},
        "buy_hold_pct": sum(hold) / len(hold) * 100 if hold else 0.0,
        "per_coin": per_coin, "start": start,
        "curve": curve[::max(1, len(curve) // 800)] + curve[-1:],
        "trades_list": trades,
    }


def save_json(cfg, st, data):
    """Results file the dashboard shows under Backtests."""
    import json
    import time as _t
    out = {k: v for k, v in st.items() if k not in ("trades_list", "curve")}
    out["profit_factor"] = None if math.isinf(st["profit_factor"]) else st["profit_factor"]
    out["made"] = int(_t.time() * 1000)
    out["curve"] = [[t, round(e, 4)] for t, e in st["curve"]]
    out["trades"] = st["trades"]
    out["trade_list"] = st["trades_list"][-500:]
    out["settings"] = {"strategy": cfg["strategy"], "risk": cfg["risk"], "fees": cfg["fees"]}
    out["first_candle"] = min(rows[0]["t"] for rows in data.values())
    out["last_candle"] = max(rows[-1]["t"] for rows in data.values())
    path = os.path.join(HERE, "logs", f"backtest-{cfg['timeframe']}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f)


def print_stats(st):
    print(f"\n=== {st['timeframe']} | {st['days']:.1f} days | {st['coins']} coins ===")
    print(f"Trades: {st['trades']}  Win rate: {st['win_rate']:.1f}%  Profit factor: {st['profit_factor']:.2f}")
    print(f"Net result: {st['net']:+,.2f} ({st['return_pct']:+.2f}%) on {st['start']:,.0f} start, fees paid {st['fees']:,.2f}")
    print(f"Worst drop from a high (max drawdown): {st['max_dd_pct']:.2f}%")
    print(f"Exits: {st['exits']}")
    print(f"For comparison, holding the same coins equally: {st['buy_hold_pct']:+.2f}%")
    for sym, (n, pnl) in sorted(st["per_coin"].items(), key=lambda kv: kv[1][1]):
        print(f"   {sym:10s} trades={n:4d}  net={pnl:+,.2f}")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--config")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--compare", help="comma list of timeframes, e.g. 1m,5m,15m")
    ap.add_argument("--csv-dir", help="read saved candles from this folder instead of downloading")
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    tfs = a.compare.split(",") if a.compare else [cfg["timeframe"]]
    results = []
    for tf in tfs:
        c = with_timeframe(cfg, tf.strip())
        if a.csv_dir:
            data = load_csv_dir(c, a.csv_dir)
        else:
            print(f"Downloading {a.days} days of {tf} candles from Coins.ph ...")
            data = download(c, a.days, os.path.join(HERE, "data"))
        if not data:
            print(f"No data for {tf}.")
            continue
        out = os.path.join(HERE, "logs", f"backtest-trades-{tf}.csv")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        st = run(c, data, trades_out=out)
        save_json(c, st, data)
        print_stats(st)
        print(f"Trade list: {out}")
        results.append(st)
    if len(results) > 1:
        print("\n timeframe  trades  win%   net%    fees      maxDD%")
        for st in results:
            print(f" {st['timeframe']:>8s}  {st['trades']:6d}  {st['win_rate']:5.1f}  {st['return_pct']:+6.2f}  "
                  f"{st['fees']:9,.2f}  {st['max_dd_pct']:6.2f}")
    print("\nPast results do not predict future results. Paper trade before going live.")
    return results


if __name__ == "__main__":
    sys.exit(0 if main() is not None else 1)
