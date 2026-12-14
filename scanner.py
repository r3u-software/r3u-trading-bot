"""Coin scanner: ranks every Coins Pro spot pair in your quote currency (PHP) and
explains, in plain words, which ones look worth trading right now.

Score out of 100:
  liquidity 25  (24h traded value and number of trades)
  trend     30  (price above the slow average, fast above slow, slow average rising)
  momentum  20  (24h change up but not overheated, RSI in a healthy middle range)
  room      15  (does the coin move enough per candle for the target to beat fees)
  spread    10  (small gap between buy and sell price)
Thin or wide-spread pairs are listed but never suggested.
The same scoring runs in the browser demo (tools/demo_engine.js)."""
import math

DEFAULTS = {
    "enabled": True,
    "every_minutes": 30,          # how often the bot scans the market
    "candidates": 15,             # how many of the busiest pairs get a full check
    "min_trades_24h": 300,        # fewer trades than this = too thin
    "min_score": 60,              # suggestions must score at least this
    "suggest_top": 3,             # how many suggestions to show at once
    "auto_pick": False,           # the dashboard checkbox starts unticked
    "swap_margin": 10,            # a new coin must beat the weakest coin by this many points
    "max_swaps_per_scan": 1,      # change at most this many coins per scan
    "dismiss_hours": 24,          # "Not now" hides a suggestion this long
}


def settings(cfg):
    s = dict(DEFAULTS)
    s.update(cfg.get("scanner") or {})
    return s


def clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def market_stats(t24, bid, ask):
    """24h numbers for one pair from the exchange's 24h ticker and the live best bid/ask."""
    def f(k):
        try:
            return float(t24.get(k))
        except (TypeError, ValueError):
            return None
    trades = t24.get("count")
    try:
        trades = int(trades) if trades is not None else None
    except (TypeError, ValueError):
        trades = None
    spread = (ask - bid) / bid * 100 if bid and ask and bid > 0 and ask >= bid else None
    return {"vol24": f("quoteVolume") or 0.0, "trades24": trades, "change24": f("priceChangePercent"),
            "last": f("lastPrice"), "spread": spread}


STABLECOINS = {"USDT", "USDC", "USDP", "DAI", "TUSD", "FDUSD", "BUSD", "PYUSD", "USDD", "USDE", "EURT", "XSGD"}


def stable_reason(symbol, quote="PHP"):
    """Stablecoins move about 0.01% per candle, far less than the trading fees, so they can never pay."""
    base = symbol[:-len(quote)] if symbol.endswith(quote) else symbol
    if base.upper() in STABLECOINS:
        return f"{base} is a stablecoin: its price barely moves, so a trade can never beat the fees"
    return None


def prefilter(stats, cfg):
    """Cheap checks before downloading candles. Returns a reason string if the pair is too thin."""
    r, s = cfg["risk"], settings(cfg)
    if stats["vol24"] < r["min_24h_volume_quote"]:
        return f"only {stats['vol24']:,.0f} traded in 24h (minimum {r['min_24h_volume_quote']:,.0f})"
    if stats["trades24"] is not None and stats["trades24"] < s["min_trades_24h"]:
        return f"only {stats['trades24']:,} trades in 24h (minimum {s['min_trades_24h']:,})"
    if stats["spread"] is None:
        return "no live buy and sell price"
    if stats["spread"] > r["max_spread_pct"]:
        return f"buy/sell gap {stats['spread']:.2f}% (limit {r['max_spread_pct']}%)"
    return None


def score(symbol, stats, ind, cfg):
    """Full score for one pair. ind = strategy.Indicators on the bot's own timeframe."""
    r, st, f, sc = cfg["risk"], cfg["strategy"], cfg["fees"], settings(cfg)
    row = {"symbol": symbol, "score": 0, "ok": False, "verdict": "unknown", "tags": [],
           "vol24": stats["vol24"], "trades24": stats["trades24"], "change24": stats["change24"],
           "spread": stats["spread"], "price": stats["last"], "rsi": None, "atr_pct": None, "parts": {}}
    why = prefilter(stats, cfg) or stable_reason(symbol)
    i = len(ind.c) - 1 if ind else -1
    if why is None and (i < st["trend_slope_bars"] or math.isnan(ind.ema_slow[i]) or math.isnan(ind.rsi[i])
                        or math.isnan(ind.atr[i])):
        why = "not enough price history yet"
    if why:
        row["reason"] = "Skipped: " + why + "."
        row["tags"] = ["too thin"] if "trade" in why else ["skipped"]
        return row

    close, slow, fast = ind.c[i], ind.ema_slow[i], ind.ema_fast[i]
    slope = slow - ind.ema_slow[i - st["trend_slope_bars"]]
    rsi_v, atr_pct = ind.rsi[i], ind.atr[i] / close * 100
    ch = stats["change24"] or 0.0
    trades = stats["trades24"]

    # liquidity 25
    min_vol, min_tr = r["min_24h_volume_quote"], sc["min_trades_24h"]
    liq = 15 * clamp(math.log10(stats["vol24"] / min_vol) / math.log10(50)) if stats["vol24"] > 0 else 0
    liq += 10 * clamp(math.log10(trades / min_tr) / math.log10(20)) if trades else 5
    # trend 30
    above, stacked, rising = close > slow, fast > slow, slope > 0
    trend = 10 * above + 10 * stacked + 10 * rising
    # momentum 20
    mom = 10 * clamp(ch / 3) if 0 < ch <= 10 else (6 if ch > 10 else 0)
    mom += 10 if 45 <= rsi_v <= 65 else (5 if 35 <= rsi_v <= 72 else 0)
    # room 15
    need_tp = max(st["min_tp_pct"], f["maker_pct"] * 2 * st["min_tp_fee_multiple"])
    room_ratio = atr_pct * st["tp_atr"] / need_tp
    too_wild = atr_pct * st["sl_atr"] > st["max_sl_pct"]
    room = 0 if too_wild else 15 * clamp(room_ratio)
    # spread 10
    spr = 10 * clamp(1 - stats["spread"] / r["max_spread_pct"])

    total = round(liq + trend + mom + room + spr)
    verdict = ("bullish" if trend >= 20 and ch > 0 else
               "bearish" if trend == 0 or (not above and ch < 0) else "mixed")
    tags = [verdict]
    if stats["vol24"] >= 10 * min_vol:
        tags.append("high volume")
    if trades and trades >= 5 * min_tr:
        tags.append("busy")
    if stats["spread"] <= r["max_spread_pct"] / 3:
        tags.append("tight spread")
    if room_ratio >= 1 and not too_wild:
        tags.append("moves enough")
    if too_wild:
        tags.append("too wild")
    if ch > 10 or rsi_v > 72:
        tags.append("overheated")

    vol_txt = f"{stats['vol24']:,.0f} traded" + (f" in {trades:,} trades" if trades else "")
    reason = (f"{verdict.capitalize()}: price is {'above' if above else 'below'} its {st['ema_slow']}-candle average, "
              f"which is {'rising' if rising else 'falling'}; {ch:+.1f}% in 24h, RSI {rsi_v:.0f}. "
              f"{vol_txt} in 24h, buy/sell gap {stats['spread']:.2f}%. "
              f"Moves about {atr_pct:.2f}% per candle, "
              + ("too jumpy for the stop-loss limit." if too_wild else
                 "enough for a target that beats fees." if room_ratio >= 1 else
                 "a bit small for a target that beats fees."))
    row.update(score=total, ok=not too_wild, verdict=verdict, tags=tags, reason=reason,
               rsi=round(rsi_v, 1), atr_pct=round(atr_pct, 3),
               parts={"liquidity": round(liq), "trend": trend, "momentum": round(mom),
                      "room": round(room), "spread": round(spr)})
    if too_wild:
        row["reason"] = "Not suggested: " + reason
    return row


def suggestions(ranked, active, dismissed, cfg, now):
    """Top-scoring pairs that are not in your list yet."""
    s = settings(cfg)
    out = []
    for row in ranked:
        if len(out) >= s["suggest_top"]:
            break
        if (row["ok"] and row["score"] >= s["min_score"] and row["symbol"] not in active
                and dismissed.get(row["symbol"], 0) <= now):
            out.append(row)
    return out


def plan_swaps(ranked, active, busy, suggest, cfg):
    """Auto-pick: swap the weakest coins in your list for the best suggestions.
    busy = coins with an open trade or order; they are never dropped until that trade closes.
    Returns (swaps, note): swaps = [(out_symbol, in_row, out_row_or_None)]."""
    s = settings(cfg)
    by = {r["symbol"]: r for r in ranked}
    score_of = lambda sym: by[sym]["score"] if sym in by and by[sym]["ok"] else 0
    # weakest first; coins with open trades can't be swapped out yet
    weak = sorted(active, key=score_of)
    swaps, note, used = [], None, set()
    for cand in suggest:
        if len(swaps) >= s["max_swaps_per_scan"]:
            break
        out = next((w for w in weak if w not in busy and w not in used), None)
        if out is None:
            note = (f"Auto-pick wanted to add {cand['symbol']}, but every coin it could replace has an open trade. "
                    "It tries again after those trades close.")
            break
        if cand["score"] - score_of(out) < s["swap_margin"]:
            break
        used.add(out)
        swaps.append((out, cand, by.get(out)))
    return swaps, note
