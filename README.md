# R3U Scalper: a Coins.ph trading bot you run on your own PC

This bot watches a list of coins on Coins.ph and looks for short trades. It chooses its own entry, take-profit and stop-loss. It starts in **paper mode**, which means it pretends to trade with 10,000 PHP of play money and never sends a real order. You switch it to live mode yourself, only when you're ready.

> **Honest warning.** No bot is guaranteed to make money. Fees on Coins.ph are large compared with the small moves a scalper chases, and the tests I could run here show a small loss after fees (details under "Backtest results"). Run it in paper mode for at least a week or two, and only go live with money you can afford to lose.

## Start here: double-click `RUN-BOT.bat`

That's the whole setup. Put this folder somewhere simple, for example `C:\r3u-scalper\`, and double-click **`RUN-BOT.bat`**. It:

1. Uses Python if your PC already has 3.10 or newer. If not, it downloads Python 3.14.11 (about 11 MB) from python.org into a `python` folder inside the bot, and checks it against python.org's published fingerprint before using it. Nothing is installed on Windows itself.
2. Runs the self-test the first time only, so you know the maths and safety checks work on your PC.
3. Starts the bot in **Demo** mode (pretend money, no API key needed).
4. Opens the dashboard in your browser. If you fill in `dashboard.pages_url` in `config.json` with your GitHub Pages address, it opens that instead.

The first run takes a few minutes. Later runs skip the steps already done and start in seconds. To stop the bot, close its window or press `Ctrl+C`.

## Try it in your browser first (no PC needed)

`dashboard-web/demo.html` is the same strategy running inside one web page with ₱10,000 of pretend money (you can change the amount), a coin list, the timeframe picker and the full dashboard. It uses real Coins.ph prices when the page can reach them, and clearly labelled made-up prices when it can't. No API key, no orders, no login.

Online copy: https://claude.ai/artifact/Bqp8p1bFhmVLQGgmJPRrgo (it always shows made-up prices there, because that page isn't allowed to fetch from Coins.ph).

The Demo / Actual trade toggle on that page stays locked on Demo. Actual trading only runs from the bot on your PC.

---

## The manual way (optional)

You don't need this if `RUN-BOT.bat` works. These older shortcuts still do one step each.

### What you need

- A Windows PC that stays on while the bot runs.
- **Python 3.10 or newer** from https://www.python.org/downloads/ . During install, tick **"Add python.exe to PATH"**.
- Nothing else. The bot uses only Python's built-in parts, so there is nothing to `pip install`.

Put this whole folder somewhere simple, for example `C:\r3u-scalper\`.

### Step by step

Double-click these, in this order:

1. **`selftest.bat`** checks the bot's own maths and safety logic. It should end with `OK`.
2. **`list-coins.bat`** shows which coins Coins.ph lists right now. Compare it with the `coins` list in `config.json` and remove any that aren't there. (I couldn't reach Coins.ph from my workspace, so the starting list is my best guess. The bot also skips missing coins by itself and says so in the log.)
3. **`backtest.bat`** downloads about 30 days of real candles and replays the strategy on 1m, 5m and 15m, fees included. It prints a table and saves the results for the dashboard. The first run takes a few minutes.
4. **`start-bot.bat`** starts the bot in paper mode and opens the dashboard at http://127.0.0.1:8787 .

To stop the bot, close its window or press `Ctrl+C`.

## 1. Settings (`config.json`)

Open `config.json` in Notepad. The ones you're most likely to change:

| Setting | What it does | Default |
|---|---|---|
| `mode` | `"paper"` (play money) or `"live"` (real money) | `"paper"` |
| `timeframe` | Candle size: `1m`, `2m`, `3m`, `5m`, `10m`, `15m` or `30m`. You can also change it from the picker at the top of the dashboard | `"5m"` |
| `coins` | Which pairs to watch, e.g. `"BTCPHP"` | 10 pairs |
| `paper_balance_quote` | Play money for paper mode, in PHP | 10000 |
| `risk.per_trade_pct` | Most of your balance one trade can use | 10 |
| `risk.max_trade_quote` | Hard cap per trade, in PHP | 2000 |
| `risk.max_risk_per_trade_pct` | Most you can lose on one trade if the stop is hit | 1.0 |
| `risk.max_open_trades` | Trades open at the same time | 4 |
| `risk.daily_loss_limit_pct` | Bot stops opening trades for the day after this loss | 3.0 |
| `risk.max_spread_pct` | Skips a coin when buy and sell prices are too far apart | 0.25 |

**Timeframes.** The **Candles** picker at the top of the dashboard switches the bot within a few seconds and saves your choice in `config.json`. Open trades keep the take-profit and stop-loss they were opened with. 2m and 10m aren't offered by Coins.ph, so the bot builds them from 1-minute candles. Shorter candles mean more trades, but also more fees and more false signals. Longer candles mean fewer, slower trades. Run `backtest.bat` and compare before you change it.

## 2. How the bot decides

For every coin, on every new candle, it checks:

1. **Enough trading:** the coin trades at least 1,000,000 PHP a day, so orders fill.
2. **Uptrend:** price is above the 200-candle average, the 50 is above the 200, and the 200 is rising. It only buys in an uptrend.
3. **Pullback:** RSI has dropped to 40 or lower.
4. **Touched the lower band:** price dipped to the lower Bollinger Band.
5. **Buyers stepped in:** that candle closed green.
6. **MACD turning up:** the MACD histogram (12/26/9) is higher than one candle before, so selling pressure is fading.
7. **Volume confirms:** that candle traded at least as much as the average of the last 20 candles.
8. **Stop not too wide:** the stop-loss would be at most 3% below the entry.
9. **Target beats fees:** the take-profit is at least 0.6% and at least 3 times the round-trip fees.

Each check is a vote. Only when all nine vote yes, and the risk rules allow another trade, does it place does it place a **limit buy** just under the market (as a "maker" order, which pays the lower fee). The take-profit is 2.5 × ATR above the entry and the stop is 1.5 × ATR below. If the buy doesn't fill in 10 minutes, it cancels it. A trade still open after 4 hours is closed. After a loss on a coin, it waits an hour before trading that coin again.

Every buy, sell and skipped trade is written to the decision log with the reason, each indicator's reading and whether it voted for or against, and the dashboard shows it under **Why it traded**. You can turn MACD or volume off with `strategy.use_macd` and `strategy.use_volume` in `config.json`.

### The coin scanner

Every 30 minutes the bot checks every Coins Pro spot pair in PHP and scores each one out of 100: how much it trades (volume and number of trades), its trend, momentum and RSI, whether it moves enough to beat fees, and the buy/sell gap. Thin pairs and pairs with a wide gap are skipped. The top picks show on the **Scanner** tab with a plain reason, for example "bullish, high volume".

- **Auto-pick unticked (default):** the bot only suggests. Tap **Add to my coins** to trade one, or **Not now** to hide it for a day.
- **Auto-pick ticked:** the bot swaps the weakest coin in your list for its top pick by itself, when the pick scores at least 10 points higher. It never drops a coin that has an open trade; it waits until that trade closes. Every swap is written to the log with the reason.

Auto-pick keeps your list the same size, and your per-trade budget, maximum open trades and daily loss limit still apply. Scanner settings are in the `scanner` section of `config.json`.

## 3. The dashboard

It shows:

- **Overview:** equity, profit and loss, win rate, fees, drawdown, open trades with their target and stop, and the latest decisions.
- **Candles picker** at the top: 1, 2, 3, 5, 10, 15 or 30 minutes.
- **Demo / Actual trade switch** at the top. It starts on Demo. See "Going live".
- **Signals:** a card per coin with each of the 9 checks passed or failed. Tap a card for the candle chart: Bollinger Bands and the 50 and 200 averages on the price, with RSI, MACD and volume panels under it, plus buy and sell markers, target and stop. Coin tabs above the chart switch to another coin.
- **Scanner:** the ranked market, suggestions, and the auto-pick checkbox. Tap any coin to see its chart before you add it.
- **Trades:** every closed trade, with why it bought and why it sold.
- **Why it traded:** the full decision log, with filters.
- **Backtests:** results for each timeframe, side by side.
- A **Pause new trades** button. Open trades keep their target and stop.
- **Light / dark mode** button (the moon or sun at the top right). The first time it follows your computer's setting; after that it remembers your choice. It works on the PC, the phone and the GitHub Pages copy.

Paper and live mode are labelled at the top. Your API key never goes near the dashboard.

### On your phone, at home (same Wi-Fi)

1. Copy `.env.example` to a new file named `.env`, and set `DASHBOARD_PIN=` to a PIN of 6 or more characters.
2. In `config.json`, set `"allow_phone": true` under `dashboard`.
3. Restart the bot. Its window prints the phone address, like `http://192.168.1.20:8787`.
4. Open that on your phone, enter the PIN, then use Chrome's menu → **Add to Home screen**.

Windows may ask whether Python can use the network the first time. Allow it on **Private networks** only.

### On your phone, away from home (Tailscale, free)

Don't open a port on your router. Use Tailscale instead, which links only your own devices:

1. Install Tailscale on the PC and the phone from https://tailscale.com/download and sign in with the same account on both.
2. On the PC, open Command Prompt and run: `tailscale serve --bg 8787`
3. It prints an address like `https://your-pc.tail1234.ts.net`. Open that on your phone and enter your PIN.

You don't need `allow_phone` for this, but you do need the PIN.

### Dashboard on GitHub Pages (like your MJ Dashboard)

The `dashboard-web` folder holds only the page files: no keys, no bot code, no trade data. It can go in a public GitHub repo, and the page reads the numbers from your PC when you open it.

1. Create an empty **public** repo under r3u-software, for example `r3u-scalper`.
2. Copy everything **inside** `dashboard-web` (not the folder itself) into that repo and push it.
3. In the repo, go to **Settings → Pages**, choose **Deploy from a branch**, branch `main`, folder `/ (root)`.
4. Your page will be at `https://r3u-software.github.io/r3u-scalper/`.
5. Make sure `.env` has `DASHBOARD_PIN` set, and that `allowed_origins` in `config.json` lists `https://r3u-software.github.io` (it does by default). Restart the bot.
6. `RUN-BOT.bat` now opens this GitHub page for you (`pages_url` in `config.json`) with the bot address already filled in, so you only type the PIN. If no PIN is set, it opens the local page `http://127.0.0.1:8787` instead.
7. Open the page yourself if needed. It asks for the bot address and PIN:
   - on the PC itself, use `http://127.0.0.1:8787`
   - on your phone, use your Tailscale address from above (an `https://` address is required, because a GitHub page can't talk to a plain `http://` address on your Wi-Fi)

Never copy `.env`, `logs`, `state.json` or `config.json` into that repo. The `.gitignore` files block them, but check before you push.

## 4. Going live (only when you're ready)

1. In the Coins.ph app or website, create an API key:
   - Turn on **spot trading** only.
   - **Do not** turn on withdrawals.
   - Restrict it to **your home IP address** if Coins.ph offers it.
2. Put the key in `.env` (copy `.env.example` to `.env` first):
   ```
   COINS_API_KEY=your key here
   COINS_API_SECRET=your secret here
   ```
   Never paste these into a chat, an email or GitHub.
3. Double-click **`check-key.bat`**. It checks your key, your balances and the real fee rate, and sends one **test** order that Coins.ph checks but never fills.
4. On the PC that runs the bot, tap **Actual trade** at the top of the dashboard and type `LIVE` to confirm. This only works in a browser on that PC, and only when the key is in `.env`. After a restart, the bot goes back to Demo unless `config.json` says `"mode": "live"` (then it asks you to type `LIVE` in its window before it does anything).

Start with small limits, for example `"max_trade_quote": 500`.

## 5. Keeping it running

- **Sleep:** while the bot runs, it asks Windows not to sleep. Also set **Settings → System → Power → Screen and sleep → "When plugged in, put my device to sleep after": Never**, to be safe.
- **Restart or lost internet:** the bot saves its open trades in `state.json`. When it starts again, it checks Coins.ph for its own orders, cancels half-finished buys, and puts back any missing take-profit orders. If the internet drops, it waits 30 seconds and tries again.
- **While the bot is off**, the take-profit orders stay on Coins.ph, but **nothing watches the stop-loss**. Don't leave it off with open trades for long.
- **Pause:** the dashboard button, or create an empty file named `STOP` in this folder. Delete it, or press Resume, to carry on.
- **Logs:** everything goes to the `logs` folder, one file per day (Manila time), plus `trades.csv` for a spreadsheet.

## 6. Backtest results

I couldn't reach Coins.ph from my own workspace, so I haven't run the backtest on real prices. `backtest.bat` does that on your PC.

To check that the accounting works, I ran it on 8 days of made-up prices for 10 coins with 10,000 PHP:

| Timeframe | Trades | Won | Net result | Fees paid |
|---|---|---|---|---|
| 1m | 118 | 44% | −2.86% | 266 PHP |
| 2m | 103 | 44% | −2.20% | 232 PHP |
| 5m | 28 | 32% | −1.27% | 65 PHP |
| 15m | 14 | 43% | −0.46% | 33 PHP |

Made-up prices say nothing about how the bot will do in a real market. What they do show is the pattern: the shorter the candles, the more of the result goes to fees.

The backtest assumes:

- fees of 0.10% for limit orders and 0.15% for market-style exits (Coins.ph's starting tier according to a third-party guide; the live bot reads your real rates)
- an extra 0.15% slippage on stop-loss exits
- a buy fills only when the price trades below it
- if the target and the stop are both touched in the same candle, it counts the stop

## 7. What's been tested

- **Tested:** the indicators (including MACD and volume), the order signature, price and size rounding, building 2m and 10m candles, the backtest accounting, paper trading, live trading against a fake exchange (fills, targets, stops and partial fills), recovery after a crash, the Demo / Actual trade switch, the timeframe picker, the scanner and auto-pick (including never dropping a coin with an open trade), and the dashboard and demo page (load with no errors on every tab, the chart and coin tabs, the PIN login, the GitHub Pages connection, Pause and Resume).
- **Not tested:** `RUN-BOT.bat` and the other `.bat` files on Windows itself, the Python download from python.org, the real Coins.ph API and real prices (including whether its 24-hour figures include the number of trades), and how the dashboard looks on a real phone screen.

## Files

| File | What it is |
|---|---|
| `RUN-BOT.bat` | Start here: sets everything up and starts the bot |
| `bot.py` | The bot |
| `strategy.py` | The 9 checks, the indicators and position sizing |
| `scanner.py` | Scores every Coins Pro pair and picks suggestions |
| `coinsph.py` | Talks to the Coins.ph API |
| `backtest.py` | Replays the strategy on past prices |
| `dashboard.py` | The small web server on your PC that feeds the dashboard |
| `dashboard-web/` | The dashboard page (this is what goes on GitHub Pages), plus `demo.html`, the try-it-now page |
| `tools/` | Builds `demo.html` from the dashboard and the in-browser copy of the strategy |
| `common.py` | Settings, logs and the decision journal |
| `config.json` | Your settings |
| `.env.example` | Template for your private keys and PIN |
| `tests/` | The self-test |
| `*.bat` | Double-click shortcuts for Windows |
