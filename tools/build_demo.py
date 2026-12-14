"""Builds dashboard-web/demo.html: the normal dashboard plus an in-browser paper bot.
Run again after changing index.html, strategy rules or config.json:  py tools/build_demo.py"""
import json, os, re

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
web = os.path.join(HERE, "dashboard-web")
html = open(os.path.join(web, "index.html"), encoding="utf-8").read()
cfg = json.load(open(os.path.join(HERE, "config.json"), encoding="utf-8"))
keep = {k: cfg[k] for k in ("coins", "paper_balance_quote", "risk", "strategy", "fees")}
engine = open(os.path.join(HERE, "tools", "demo_engine.js"), encoding="utf-8").read()
engine = engine.replace("__CONFIG__", json.dumps(keep))

def sub(old, new, count=1):
    global html
    assert old in html, old[:60]
    html = html.replace(old, new, count)

sub("<title>R3U Scalper</title>",
    '<title>R3U Scalper demo</title>\n<meta name="claude:search" content="A practice dashboard for a crypto scalping bot. It trades pretend pesos on '
    'made-up or replayed coin prices and shows signals, open trades, profit and loss, and the reason for every buy and sell. Dark, glassy trading-terminal look.">')
sub('<link rel="manifest" href="manifest.webmanifest">', "")
sub("<script>", "<script>\n" + engine + "\n</script>\n<script>")
sub('const onBotServer=!/github\\.io$/.test(location.hostname)&&location.protocol!=="file:";', "const onBotServer=true;  // demo: answered in the page")
html = re.sub(r'if\("serviceWorker" in navigator.*?\n', "", html, count=1)
sub("boot();setInterval(", "window.R3U_DEMO_START();boot();setInterval(")
sub("No backtests yet. Run <code>python backtest.py --compare 1m,5m,15m</code> and they show up here.",
    "In the demo, the replay itself is the backtest. Full backtests on real Coins.ph prices run on your PC with backtest.bat.")
open(os.path.join(web, "demo.html"), "w", encoding="utf-8", newline="\n").write(html)
print("wrote dashboard-web/demo.html", len(html), "bytes")
