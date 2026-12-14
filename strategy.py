"""Indicators and the entry rule. Shared by the backtester and the live/paper bot,
so both trade exactly the same way."""
import math

VOL_WINDOW_MAX = 600   # candles used for the 24h volume estimate


def ema(values, n):
    out = [math.nan] * len(values)
    if len(values) < n:
        return out
    k = 2 / (n + 1)
    prev = sum(values[:n]) / n
    out[n - 1] = prev
    for i in range(n, len(values)):
        prev = values[i] * k + prev * (1 - k)
        out[i] = prev
    return out


def rsi(closes, n=14):
    out = [math.nan] * len(closes)
    if len(closes) <= n:
        return out
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    ag, al = gains / n, losses / n
    out[n] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def bollinger(closes, n=20, k=2.0):
    mid = [math.nan] * len(closes)
    lower = [math.nan] * len(closes)
    upper = [math.nan] * len(closes)
    for i in range(n - 1, len(closes)):
        w = closes[i - n + 1:i + 1]
        m = sum(w) / n
        sd = math.sqrt(sum((x - m) ** 2 for x in w) / n)
        mid[i], lower[i], upper[i] = m, m - k * sd, m + k * sd
    return lower, mid, upper


def macd(closes, fast=12, slow=26, signal=9):
    """MACD line (fast EMA - slow EMA), its signal line, and the histogram (line - signal)."""
    f, sl = ema(closes, fast), ema(closes, slow)
    line = [a - b if not (math.isnan(a) or math.isnan(b)) else math.nan for a, b in zip(f, sl)]
    first = next((i for i, v in enumerate(line) if not math.isnan(v)), None)
    sig = [math.nan] * len(closes)
    if first is not None:
        part = ema(line[first:], signal)
        sig[first:] = part
    hist = [a - b if not (math.isnan(a) or math.isnan(b)) else math.nan for a, b in zip(line, sig)]
    return line, sig, hist


def avg_before(values, n):
    """Average of the n values before each point (the point itself is left out)."""
    out = [math.nan] * len(values)
    run = 0.0
    for i, v in enumerate(values):
        if i >= n:
            out[i] = run / n
            run -= values[i - n]
        run += v
    return out


def atr(highs, lows, closes, n=14):
    out = [math.nan] * len(closes)
    if len(closes) <= n:
        return out
    trs = [highs[0] - lows[0]]
    for i in range(1, len(closes)):
        trs.append(max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])))
    prev = sum(trs[1:n + 1]) / n
    out[n] = prev
    for i in range(n + 1, len(closes)):
        prev = (prev * (n - 1) + trs[i]) / n
        out[i] = prev
    return out


class Indicators:
    def __init__(self, candles, cfg):
        s = cfg["strategy"]
        self.o = [c["o"] for c in candles]
        self.h = [c["h"] for c in candles]
        self.l = [c["l"] for c in candles]
        self.c = [c["c"] for c in candles]
        self.qv = [c["qv"] for c in candles]
        self.ema_fast = ema(self.c, s["ema_fast"])
        self.ema_slow = ema(self.c, s["ema_slow"])
        self.rsi = rsi(self.c, s["rsi_period"])
        self.bb_lower, self.bb_mid, self.bb_upper = bollinger(self.c, s["bb_period"], s["bb_std"])
        self.macd, self.macd_signal, self.macd_hist = macd(self.c, s.get("macd_fast", 12), s.get("macd_slow", 26),
                                                           s.get("macd_signal", 9))
        self.vol_avg = avg_before(self.qv, s.get("volume_period", 20))
        self.atr = atr(self.h, self.l, self.c, s["atr_period"])
        # rolling 24h traded value (in quote currency, e.g. PHP)
        # (estimated from the last few hundred candles when 24h doesn't fit)
        per_day = max(1, int(1440 / cfg["_tf_minutes"]))
        win = min(per_day, VOL_WINDOW_MAX)
        scale = per_day / win
        self.vol24 = [math.nan] * len(candles)
        run = 0.0
        for i, v in enumerate(self.qv):
            run += v
            if i >= win:
                run -= self.qv[i - win]
            if i >= win - 1:
                self.vol24[i] = run * scale


def warmup(cfg):
    s = cfg["strategy"]
    win = min(int(1440 / cfg["_tf_minutes"]), VOL_WINDOW_MAX)
    return max(s["ema_slow"] + s["trend_slope_bars"], s["bb_period"], s["atr_period"] + 1, win) + 1


def explain(ind, i, cfg):
    """Check every entry condition on the CLOSED candle i.
    Returns (checks, signal). checks = list of {name, ok, detail} in plain words;
    signal = dict(entry, tp, sl, atr, reason) when every check passes, else None."""
    s = cfg["strategy"]
    f = cfg["fees"]
    r = cfg["risk"]
    checks = []

    def add(name, ok, detail):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        return ok

    vals = (ind.ema_slow[i], ind.ema_fast[i], ind.rsi[i], ind.bb_lower[i], ind.atr[i], ind.vol24[i],
            ind.macd_hist[i], ind.macd_hist[i - 1] if i > 0 else math.nan, ind.vol_avg[i])
    if any(math.isnan(v) for v in vals) or i < s["trend_slope_bars"]:
        add("Enough history", False, "Not enough candles yet to measure the trend.")
        return checks, None
    close = ind.c[i]
    fmt = lambda x: f"{x:,.6g}"

    liq = add("Enough trading", ind.vol24[i] >= r["min_24h_volume_quote"],
              f"About {ind.vol24[i]:,.0f} traded in 24h (minimum {r['min_24h_volume_quote']:,.0f}).")
    slope = ind.ema_slow[i] - ind.ema_slow[i - s["trend_slope_bars"]]
    trend = add("Uptrend", close > ind.ema_slow[i] and ind.ema_fast[i] > ind.ema_slow[i] and slope > 0,
                f"Price {fmt(close)} vs slow average {fmt(ind.ema_slow[i])}; fast average "
                f"{fmt(ind.ema_fast[i])} {'above' if ind.ema_fast[i] > ind.ema_slow[i] else 'below'} slow; "
                f"slow average {'rising' if slope > 0 else 'falling'}.")
    rsi_ok = add("Pullback (RSI)", ind.rsi[i] <= s["rsi_max"],
                 f"RSI {ind.rsi[i]:.1f} (needs {s['rsi_max']} or lower).")
    band = add("Touched lower band", ind.l[i] <= ind.bb_lower[i],
               f"Candle low {fmt(ind.l[i])} vs lower Bollinger Band {fmt(ind.bb_lower[i])}.")
    green = True
    if s["require_green_candle"]:
        green = add("Buyers stepped in", close > ind.o[i],
                    f"Candle closed {'up' if close > ind.o[i] else 'down'} ({fmt(ind.o[i])} to {fmt(close)}).")
    mom = True
    if s.get("use_macd", True):
        h0, h1 = ind.macd_hist[i - 1], ind.macd_hist[i]
        mom = add("MACD turning up", h1 > h0,
                  f"MACD histogram {h1:+.4g} vs {h0:+.4g} one candle before: momentum "
                  f"{'turning up' if h1 > h0 else 'still falling'}.")
    vol_ok = True
    vr = ind.qv[i] / ind.vol_avg[i] if ind.vol_avg[i] > 0 else 0.0
    if s.get("use_volume", True):
        need_v = s.get("volume_mult", 1.0)
        vol_ok = add("Volume confirms", vr >= need_v,
                     f"This candle traded {ind.qv[i]:,.0f}, {vr:.1f}x the average of the last "
                     f"{s.get('volume_period', 20)} candles (needs {need_v:g}x).")
    a = ind.atr[i]
    entry = close
    sl = entry - s["sl_atr"] * a
    tp = entry + s["tp_atr"] * a
    sl_pct = (entry - sl) / entry * 100
    tp_pct = (tp - entry) / entry * 100
    need_tp = max(s["min_tp_pct"], f["maker_pct"] * 2 * s["min_tp_fee_multiple"])
    risk_ok = add("Stop not too wide", sl_pct <= s["max_sl_pct"],
                  f"Stop would be {sl_pct:.2f}% below entry (max {s['max_sl_pct']}%).")
    room = add("Target beats fees", tp_pct >= need_tp,
               f"Target {tp_pct:.2f}% above entry; fees need at least {need_tp:.2f}%.")
    if not all((liq, trend, rsi_ok, band, green, mom, vol_ok, risk_ok, room)):
        return checks, None
    extra = []
    if s.get("use_macd", True):
        extra.append("MACD momentum turning up")
    if s.get("use_volume", True):
        extra.append(f"volume {vr:.1f}x normal")
    reason = (f"Uptrend (price above its {s['ema_slow']}-candle average) with a pullback: RSI {ind.rsi[i]:.1f}, "
              f"price dipped to the lower Bollinger Band and the candle closed up"
              + (", with " + " and ".join(extra) if extra else "") + ". Volatility (ATR) "
              f"{a / entry * 100:.2f}% sets the target +{tp_pct:.2f}% at {fmt(tp)} and the stop -{sl_pct:.2f}% at {fmt(sl)}.")
    return checks, {"entry": entry, "tp": tp, "sl": sl, "atr": a, "reason": reason,
                    "rsi": ind.rsi[i], "tp_pct": tp_pct, "sl_pct": sl_pct}


def entry_signal(ind, i, cfg):
    """Look at the CLOSED candle i. Return dict(entry, tp, sl, reason) or None."""
    return explain(ind, i, cfg)[1]


def snapshot(ind, candles, cfg, keep=150):
    """Data for the dashboard: indicators, checks and recent candles for one coin."""
    i = len(candles) - 1
    checks, sig = explain(ind, i, cfg)
    lo = max(0, i - keep + 1)
    nz = lambda v: None if math.isnan(v) else round(v, 10)
    return {
        "t": candles[i]["t"], "price": ind.c[i], "rsi": nz(ind.rsi[i]), "ema_fast": nz(ind.ema_fast[i]),
        "ema_slow": nz(ind.ema_slow[i]), "bb_lower": nz(ind.bb_lower[i]), "bb_mid": nz(ind.bb_mid[i]),
        "atr": nz(ind.atr[i]), "vol24": nz(ind.vol24[i]), "checks": checks,
        "passed": sum(1 for c in checks if c["ok"]), "total": len(checks), "signal": sig,
        "candles": [[c["t"], c["o"], c["h"], c["l"], c["c"]] for c in candles[lo:]],
        "ema_fast_line": [nz(x) for x in ind.ema_fast[lo:]],
        "ema_slow_line": [nz(x) for x in ind.ema_slow[lo:]],
        "bb_lower_line": [nz(x) for x in ind.bb_lower[lo:]],
        "bb_mid_line": [nz(x) for x in ind.bb_mid[lo:]],
        "bb_upper_line": [nz(x) for x in ind.bb_upper[lo:]],
        "rsi_line": [nz(x) for x in ind.rsi[lo:]],
        "macd_line": [nz(x) for x in ind.macd[lo:]],
        "macd_signal_line": [nz(x) for x in ind.macd_signal[lo:]],
        "macd_hist_line": [nz(x) for x in ind.macd_hist[lo:]],
        "vol_line": [nz(x) for x in ind.qv[lo:]],
        "vol_avg_line": [nz(x) for x in ind.vol_avg[lo:]],
        "macd_hist": nz(ind.macd_hist[i]), "vol_ratio": (round(ind.qv[i] / ind.vol_avg[i], 2)
                                                         if ind.vol_avg[i] and not math.isnan(ind.vol_avg[i]) else None),
    }


def position_size(equity, cash, entry, sl, cfg):
    """Quote-currency amount to spend: the smallest of per-trade share,
    the max trade size, the risk cap, and cash on hand."""
    r = cfg["risk"]
    by_share = equity * r["per_trade_pct"] / 100
    risk_per_unit = (entry - sl) / entry
    by_risk = (equity * r["max_risk_per_trade_pct"] / 100) / risk_per_unit if risk_per_unit > 0 else 0
    return max(0.0, min(by_share, r["max_trade_quote"], by_risk, cash))
