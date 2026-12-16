# SignalShield: Safe Mode for Delta's Trading Bot

**Team Zero Friction · Team ID TM-CAB3CB6BF67 · Delta Exchange × Techfest 2026-27 · Features: Trading Bot + APIs**

When a TradingView webhook alert is lost, doubled or late, Delta's Trading Bot still turns the next alert into an order. The alert carries only symbol, side, quantity and time, so it cannot know that the strategy and the real account no longer agree. One lost BUY makes the next SELL open a fresh short. At 10x leverage that can cost a large part of the margin, and nobody is told.

SignalShield sits between TradingView and Delta. It checks every alert before it becomes an order and then **ALLOWS** it, **ASKS** the trader (web or Telegram, with a recommended fix), or **BLOCKS** it with a plain-language reason.

## The user journey that runs end to end
1. TradingView (or the built-in simulator, which posts to the same URL) sends an alert to `/webhook/tradingview`. SignalShield replies in milliseconds, well within TradingView's 3-second limit.
2. **Gate 1, Alert check:** exact and near duplicates, freshness, size against the trader's usual size, and an **Isolation Forest** anomaly score on the alert stream (size, gap, side pattern, delivery delay, time of day). It starts from a seeded profile and is refit on every alert the trader lets through.
3. **Gate 2, Position check:** reads the real position from **Delta `/v2/positions/margined`** and compares it with what TradingView believes (`{{strategy.prev_market_position}}`). It works out what the order would leave you holding and proposes the corrected order: skip, or resize so you end at the strategy's target.
4. **Gate 3, Market check:** walks the live **Delta L2 order book** for the exact size and checks spread, fill against mark price, and price drift since the signal. A **LightGBM quantile model** (p50/p90) forecasts the cost over the next few seconds and converts it to % of margin at the trader's leverage. It also estimates the liquidation price after the order and offers the largest size that stays within the limit.
5. **Decision:** fixed rules decide; the AI never acts alone. Missing data means ask (or block, if the trader chooses), never auto-send. An unanswered ask is skipped automatically.
6. **Action:** the order goes to **Delta `POST /v2/orders`**, signed with HMAC-SHA256 as Delta's docs specify. It can be sent as is, resized, made reduce-only, or not sent. Every step, number and request is shown on the page.

Judges can change any input (symbol, side, size, signal age, what TradingView believes, leverage, every risk limit) and see the result change. **Re-check** re-runs an old alert with new limits and fresh market data without sending anything.

## Run it
```bash
cp .env.example .env          # add Delta testnet API key + secret (or leave empty for paper mode)
./run.sh                      # http://localhost:8000   (./run.sh tunnel gives a public https URL)
python -m pytest -q tests     # 15 tests: every gate, signing, and a full journey through the app
```
Docker: `docker build -t signalshield . && docker run -p 8000:8000 --env-file .env -v $PWD/data:/app/data signalshield`

| Mode | Market data | Positions and orders |
|---|---|---|
| Paper (no key) | Live Delta India public REST | Local ledger, filled by walking the live Delta book |
| Testnet (default with key) | Live Delta India public REST | Delta India testnet account: real orders, no real funds |
| Prepare-only (`SEND_ORDERS=false`) | Live | Order is built and signed but not sent; the request is shown |
| Replay (`MARKET_SOURCE=replay`) | Delta books recorded earlier by the app | Backup if venue internet fails; labelled "replay" in the UI |

**Important:** Delta India API keys only work from **whitelisted Indian IP addresses**, both trading and read-only keys. Run the backend on a laptop on campus (with `./run.sh tunnel` for the public link), or on a Mumbai-region VM with a static IP, and whitelist that IP on the key. Keep the clock in sync, because signatures expire after 5 seconds.

## Connecting real TradingView
The Setup tab shows the webhook URL and the alert message. The message is Delta's own Trading Bot format (`symbol, side, qty, trigger_time`) plus TradingView's strategy-position placeholders. Without those placeholders SignalShield falls back to its own record of earlier alerts. TradingView webhooks need a paid plan and 2FA. `scripts/example_strategy.pine` is a minimal test strategy.

## Architecture
`backend/app.py` FastAPI (webhook, REST, WebSocket) → `engine.py` (queue, pipeline, approvals, timeouts) → `gates/alert_gate.py`, `position_gate.py`, `market_gate.py` → `decide.py` (rules, options, explanation; an optional LLM only rewords, and any number not in the facts is rejected) → `delta_client.py` (public market data, signed account calls, paper ledger, replay). Supporting modules: `models/anomaly.py` (IsolationForest), `models/slippage.py` (LightGBM p50/p90, trained on books recorded by `collector.py`, retrained every 10 minutes, tested on the newest 20%), `benchmark.py`, `value.py`, `telegram.py` (Approve/Skip buttons). The frontend is plain HTML/JS with no build step. Storage is SQLite.

**Delta endpoints used:** `GET /v2/products/{symbol}`, `/v2/tickers/{symbol}`, `/v2/l2orderbook/{symbol}`, `/v2/history/candles`, `/v2/positions/margined`, `POST /v2/orders`. That is about 4 weighted reads per alert (weight 12) against a quota of 20,000 per 5 minutes. No new infrastructure is needed at Delta, and the matching engine and margin rules are unchanged.

## Case for Delta
- **Benchmark tab:** 1,000 simulated signals with lost, doubled, late and oversized alerts, run through the same gate code against a live Delta order book. The goals from our Round 1 deck are 95%+ of faulty alerts caught, under 2% of clean alerts blocked, and under 1 second per decision. The tab also shows how often the account drifts out of sync with the strategy, with and without SignalShield.
- **Value tab:** average order size and taker fee come from live Delta data, and the catch rate from the benchmark; every other assumption can be edited. It shows trader losses avoided and the extra fee revenue from traders who keep automating and traders who start because Safe Mode exists.
- **Ship path:** an optional **Safe Mode** switch on the existing Trading Bot, using the same alert message plus four strategy fields. Marketplace creators could ship strategies with safety defaults turned on.

**Limits (stated honestly):** the liquidation estimate uses the isolated-margin formula with the product's maintenance margin. The slippage model is only as good as the hours of books recorded. The benchmark uses simulated faults, not measured TradingView failure rates. Leverage is used for risk maths; SignalShield does not change the position's leverage on Delta.
