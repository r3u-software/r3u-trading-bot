"""Config loading, logging, and small helpers."""
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone

from coinsph import interval_minutes

HERE = os.path.dirname(os.path.abspath(__file__))
MANILA = timezone(timedelta(hours=8))   # Philippines has no daylight saving
ALLOWED_TIMEFRAMES = ["1m", "2m", "3m", "5m", "10m", "15m", "30m"]


def load_config(path=None):
    path = path or os.path.join(HERE, "config.json")
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    tf = cfg.get("timeframe", "5m")
    if tf not in ALLOWED_TIMEFRAMES:
        raise SystemExit(f"timeframe must be one of {ALLOWED_TIMEFRAMES}, got {tf!r}")
    if cfg.get("mode") not in ("paper", "live"):
        raise SystemExit('mode must be "paper" or "live"')
    cfg["_tf_minutes"] = interval_minutes(tf)
    cfg["_config_path"] = os.path.abspath(path)
    cfg["coins"] = [c.upper().replace("/", "").replace("-", "") for c in cfg["coins"]]
    return cfg


def replace_file(tmp, path, tries=20):
    """os.replace, but patient on Windows, where antivirus or another reader can lock a file for a moment."""
    for i in range(tries):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.05 * (i + 1))


def save_timeframe(tf, path=None):
    """Write a new timeframe into config.json, changing only that one line."""
    if tf not in ALLOWED_TIMEFRAMES:
        raise ValueError(tf)
    path = path or os.path.join(HERE, "config.json")
    with open(path, encoding="utf-8") as f:
        text = f.read()
    new, n = re.subn(r'("timeframe"\s*:\s*)"[^"]*"', lambda m: m.group(1) + '"' + tf + '"', text, count=1)
    if not n:
        raise ValueError("no timeframe line in config.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(new)
    replace_file(tmp, path)


def with_timeframe(cfg, tf):
    c = json.loads(json.dumps({k: v for k, v in cfg.items()}))
    c["timeframe"] = tf
    c["_tf_minutes"] = interval_minutes(tf)
    return c


def bars(cfg, minutes):
    """Convert a time setting in minutes into a number of candles (at least 1)."""
    return max(1, round(minutes / cfg["_tf_minutes"]))


def load_env(path=None):
    """Read KEY=VALUE lines from .env into os.environ (keeps existing values)."""
    path = path or os.path.join(HERE, ".env")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def setup_logging(name):
    os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
    day = datetime.now(MANILA).strftime("%Y-%m-%d")
    log = logging.getLogger(name)
    log.setLevel(logging.INFO)
    if not log.handlers:
        fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
        fh = logging.FileHandler(os.path.join(HERE, "logs", f"{name}-{day}.log"), encoding="utf-8")
        fh.setFormatter(fmt)
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        log.addHandler(fh)
        log.addHandler(sh)
    return log


def manila_day(ms):
    return datetime.fromtimestamp(ms / 1000, MANILA).strftime("%Y-%m-%d")


class Journal:
    """Files the dashboard reads. Everything stays on your computer in logs/."""

    def __init__(self, log, folder=None):
        self.log = log
        self.dir = folder or os.path.join(HERE, "logs")
        os.makedirs(self.dir, exist_ok=True)

    def _append(self, name, obj):
        with open(os.path.join(self.dir, name), "a", encoding="utf-8") as f:
            f.write(json.dumps(obj) + "\n")

    def write(self, name, obj):
        path = os.path.join(self.dir, name)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f)
        replace_file(tmp, path)

    def decision(self, t_ms, symbol, action, reason, price=None, **extra):
        row = {"t": t_ms, "symbol": symbol, "action": action, "price": price, "reason": reason}
        row.update(extra)
        self._append("decisions.jsonl", row)
        self.log.info("%s %s%s | %s", action, symbol, f" @ {price:.8g}" if price else "", reason)

    def trade(self, row):
        self._append("trades.jsonl", row)

    def equity(self, t_ms, equity, cash):
        self._append("equity.jsonl", {"t": t_ms, "equity": round(equity, 4), "cash": round(cash, 4)})
