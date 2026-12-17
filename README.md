# SignalShield: Safe Mode for Delta's Trading Bot

**Team Zero Friction · TM-CAB3CB6BF67 · Delta Exchange × Techfest IIT Bombay 2026-27 · Trading Bot + APIs**
Repository: github.com/ShrutiMT-24/signalshield · Live app: https://washcloth-battalion-dry.ngrok-free.dev

## The problem
Delta's Trading Bot turns every TradingView webhook alert into an order. An alert carries only symbol, side, quantity and time, so when one alert is lost, doubled or late, the next order still goes through. One lost BUY makes the next SELL open a fresh short. At 10x leverage that can cost a large part of the margin, and nobody is told.

## What SignalShield does
SignalShield sits between TradingView and Delta. Every alert passes three checks before it becomes an order. Then it **ALLOWS** the order, **ASKS** the trader (with a recommended fix: skip or resize), or **BLOCKS** it, always with a plain-English reason.

1. **Alert check:** exact and near duplicates, delivery delay, size against the trader's usual size, and an **Isolation Forest** anomaly score on the alert stream (size, gap, side pattern, delay, time of day). It is refit on the alerts the trader lets through.
2. **Position check:** reads the real position from **Delta `/v2/positions/margined`** and compares it with what TradingView believes (`{{strategy.prev_market_position}}`). It works out what the order would leave you holding and proposes the corrected order.
3. **Market check:** walks Delta's live **L2 order book** for the exact size and checks spread and fill against mark price. A **LightGBM quantile model** (p50/p90), trained on order books the app records from Delta, forecasts the cost over the next 10 s as % of margin. It also estimates the liquidation price after the order and offers the largest safe size.

**Rules decide; the AI informs.** If Delta data is missing, SignalShield asks (or blocks, if the trader prefers) and never auto-sends. An unanswered ask is skipped after 120 s. Orders go to **Delta `POST /v2/orders`**, signed with HMAC-SHA256.

## The judge's journey (every input editable)
The page opens in a **Simple view**: one card per alert (*Sent to Delta*, *Needs your OK* or *Stopped*), one plain reason, the recommended button first and a 3-line checklist. **Detailed** shows every check, the order book and the cost curve. A **Safe Mode ON/OFF switch** previews how it could look as one setting in Delta's Trading Bot: OFF sends alerts straight to Delta like today (and shows what Safe Mode would have caught), ON checks them first. Fire an alert from the page. It is POSTed to the same webhook TradingView uses, using Delta's own alert format plus four strategy fields. Then watch the three checks, the decision and the reason. Approve, resize or skip it, and check the order ID against Delta's Order History. Seven presets are provided: normal, lost alert (Ravi), duplicate, late, fat finger, high leverage, and big size. Every risk limit is a slider, and **Re-check** re-runs an old alert under new limits with fresh data, sending nothing.

## Results on Delta's real APIs (16–17 Dec 2026)
We started testing on Delta's real APIs on 16 Dec 2026 and tested again at the venue on 17 Dec. Since 16 Dec the app has been recording live Delta order books, and the slippage model keeps learning from them (60,000+ samples so far). The benchmark rows below were measured on 16 Dec.

| What we measured | Result |
|---|---|
| Real order through the full journey | ALLOW → SELL 30 BTCUSD @ 44,964, **Delta order id 2182276683**, matched in Delta's Order History |
| Ravi's lost alert (Delta flat, TradingView long 30) | Held: *"would open a new short 30"* → Skip → no order on Delta |
| Re-run at the venue (17 Dec) | ALLOW → BUY 30 BTCUSD @ 45,078, **Delta order id 2182422898**; Ravi held and skipped from a Telegram button |
| Faulty alerts caught (1,000 signals, 15% faults, live BTCUSD book) | **100%** (213/213) · goal 95%+ |
| Clean alerts blocked / held to ask | **0.0%** / 2.0% · goal under 2% blocked |
| Decision compute time | **25 ms** avg, 28.5 ms p95 · goal under 1 s |
| Account out of sync with the strategy | **97.7% without → 7.4% with** SignalShield |
| Final position after 1,000 signals (strategy: short 30) | With SignalShield **short 30**; without: short 1,260 |
| Slippage model | LightGBM trained on 60,000+ samples from recorded Delta books |

Live end-to-end decisions took 0.4–1.7 s, mostly one fresh position read from Delta's testnet. Market data is reused for at most 3 s; the position is always read fresh.

## Case for Delta
With 5,000 bot traders × 6 alerts a day, live average order and taker fee, 0.5% faulty alerts, 95% caught, and 10% of traders quitting bots after a bad trade, the model gives **about USD 114K of extra revenue a month (+18.7% on bot fees)** at the 17 Dec average order, from three sources: (1) **traders who stay** (428 kept, about USD 52K in fees), (2) **new traders who start automating** (500, 1% of 50,000 manual traders, about USD 61K), (3) an optional **Safe Mode Pro** fee (5% × USD 3, about USD 750; can be 0 to keep it free). Traders also avoid **about USD 58K of losses a month**. All assumptions can be edited in the app's Value tab.
**If Delta adds it later (simple infrastructure):** (1) run this one small service (one Docker container) next to the Trading Bot, (2) call it once before each bot order, (3) show a Safe Mode ON/OFF switch in Trading Bot settings. It reads only data Delta already has, through six existing endpoints (products, tickers, l2orderbook, history/candles, positions/margined, orders), about 4 reads per alert. Nothing changes in the matching engine, margin rules or order engine, and OFF gives today's behaviour back.

## Run it
```bash
pip install -r requirements.txt
cp .env.example .env                    # Delta testnet key + secret (empty = paper mode)
uvicorn backend.app:app --host 0.0.0.0 --port 8000
python -m pytest -q tests               # 15 tests: checks, signing, full journey
ngrok http 8000 --url=<your-ngrok-domain>   # public link
```
Modes: paper (no key; fills priced on the live Delta book) · testnet (real orders, no real funds) · prepare-only (`SEND_ORDERS=false`) · replay (`MARKET_SOURCE=replay`, recorded Delta books, as a backup if internet fails). Optional add-ons: Telegram alerts with Skip/Send buttons (set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`), and LLM rewording of explanations (any number not in the facts is rejected).
**Delta India keys only work from whitelisted Indian IPs.** Whitelist both the IPv4 and IPv6 address of the machine running the app.

**Code:** `backend/app.py` (FastAPI, webhook, WebSocket) → `engine.py` (pipeline, approvals) → `gates/` (alert, position, market checks) → `decide.py` (rules, explanation) → `delta_client.py` (public + signed REST, paper, replay); `models/anomaly.py`, `models/slippage.py`, `collector.py`, `benchmark.py`, `value.py`; plain HTML/JS frontend; SQLite storage.
**Limits:** the liquidation estimate uses the isolated-margin formula. Benchmark faults are simulated, not measured TradingView failure rates. Leverage is used only for risk maths; it does not change Delta's setting.
