# Hackathon playbook: Team Zero Friction

## Before you leave home (16 Dec)
1. **Delta accounts.** Log in to Delta Exchange India. Open the **demo (testnet)** account and create an API key there with trading permission. Also note where AlgoHub > APIs lives on the live site; the Prototype Guidelines ask for your own key.
2. **Find the IP you will run from and whitelist it.** Delta India keys only work from whitelisted **Indian** IPs. Pick one:
   - *Laptop on campus (simplest):* on IITB wifi, run `curl ifconfig.me` and whitelist that IP. Campus NAT can change it, so re-check in the morning.
   - *Mumbai VM (most robust):* an AWS Lightsail instance in ap-south-1 with a static IP (or GCP asia-south1). Run `docker run` there and whitelist the static IP.
3. `cp .env.example .env` and add the testnet key and secret. Run `./run.sh`. Check that the top bar shows **Market: Delta live** and **Account: Delta testnet**. On the Live tab, press **Open long** and confirm the position appears.
4. **Leave the app running as long as you can before the demo.** It records Delta order books into `data/books.jsonl`, and the LightGBM slippage model trains itself every 10 minutes once it has enough data (Setup tab shows the test metrics). Hours of data give a much better model than minutes.
5. Copy `data/books.jsonl` somewhere safe. If venue internet dies, `MARKET_SOURCE=replay` replays real Delta data.
6. Optional extras: a Telegram bot (@BotFather → token; message the bot; chat id from `/getUpdates`) for phone approvals, and an `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` for LLM-worded explanations.
7. Optional: a TradingView paid plan with 2FA, so a real chart alert can hit the webhook during the demo. Use `scripts/example_strategy.pine` on a 1-minute chart.

## 17 Dec: build day and judging of all 50
- Deploy, then put **all three** submission links (live web app URL, repo URL, 2-page README) somewhere you can paste in 10 seconds.
- `./run.sh tunnel` prints a public `https://…trycloudflare.com` URL. Set `PUBLIC_URL` to it so the Setup tab shows the right webhook.
- Run **Benchmark** once with 1,000 signals and write down the numbers. Run **Value for Delta** and write down the revenue figure. These are your "numbers your prototype produces".
- Use the day to tune limits, practise the script, and improve whatever judges ask about in round 1.

## The 7-minute demo (18 Dec), mapped to the scorecard
| Time | Do | Say (short) | Criterion |
|---|---|---|---|
| 0:00 | Live tab | "Delta's Trading Bot turns every TradingView alert into an order. Alerts carry no position, so one lost alert makes the next order go the wrong way. SignalShield checks each alert before it becomes an order." | Story |
| 0:40 | Point to the top bar | "Live Delta India market data, our Delta testnet account, real signed orders." | Shippable |
| 1:00 | **Normal trade** → Send | "Webhook answered in milliseconds. Three gates pass. ALLOW. The order went to Delta; here is the request and Delta's response." | Working demo |
| 2:00 | **Lost alert (Ravi)** → Send | "TradingView thinks long, Delta holds flat. Sending SELL would open a new short. Held, with a plain reason. Recommended: Skip." Press Skip (or tap it in Telegram). | AI + UX |
| 3:00 | **High leverage** → Send | "At 50x, liquidation would sit about 1.5% away. Blocked." Then move the liquidation-buffer slider and press **Re-check**: "the trader's limits, not ours." | Interactivity |
| 3:45 | **Big size / thin book** | "We walk the live Delta book for this exact size. LightGBM forecasts the p90 cost over the next 10 s, shown as % of margin. It offers the largest safe size: one click to resize." | Quality of AI |
| 4:30 | **Duplicate** and **Fat finger** | Quick: blocked as an identical alert; 20x usual size. | Coverage |
| 5:00 | Benchmark tab → Run | "1,000 signals with injected faults, against today's live book. Caught %, false blocks, latency, and out-of-sync time with vs. without." | Value numbers |
| 5:45 | Value for Delta tab | "Live order size and taker fee; caught rate from the benchmark. Traders who don't get burned keep automating, and Safe Mode brings in cautious traders. That means more orders and fee revenue. Every assumption is editable." | Value for Delta (25) |
| 6:30 | Close | "It ships as a Safe Mode switch on the existing Trading Bot, using existing endpoints only and about 4 reads per alert. Rules decide, AI informs, the human approves risky cases, and it blocks when unsure." | Ship it |

**Let the judges drive.** Hand them the keyboard and suggest: change the symbol, drag "signal fired" to 5 minutes, set "TradingView thinks you hold" to short, raise leverage. Every input changes the result.

## Likely questions, with short answers
- **"Isn't this just rules?"** Rules make the final decision on purpose (deck slide 3: guardrails). The AI does what rules can't. The Isolation Forest scores how unusual an alert pattern is, learned per strategy. LightGBM gives a calibrated p90 execution cost from Delta book features (spread, depth ratio, imbalance, volatility, momentum). Setup shows held-out test metrics on the newest 20% of data, against a book-walk-only baseline.
- **"Why not just use TradingView's position?"** We do, through `{{strategy.prev_market_position}}`. The problem is that TradingView's belief and Delta's truth drift apart. We compare the two on every order.
- **"What if Delta's API is slow or down?"** Each fetch has a 2.5-second timeout. Missing data means ask (or block, if the trader turns that on), never auto-send. Unanswered asks auto-skip.
- **"Latency?"** The webhook replies at once and the gates run in a background worker. A decision takes tens of milliseconds, mostly the Delta reads, which run in parallel.
- **"How does Delta make money?"** Bad automated trades are a main reason traders quit bots. Keeping them, and bringing in cautious traders, means more orders and taker fees. Fewer forced liquidations is good for the platform too. See the Value tab.
- **"Could Delta ship it?"** It is stateless apart from a tiny ledger. It uses six public endpoints with no matching-engine or margin changes. It could run inside the Trading Bot service as an opt-in Safe Mode.
- **"Options?"** The market gate works on any Delta product symbol. The next step in our deck is catching a missed option leg that leaves a naked short; the position gate generalises to multi-leg targets.
- **"Limitations?"** Liquidation uses the isolated-margin formula. The benchmark faults are simulated. The model quality depends on how many hours of books we recorded.

## If something breaks
- Market pill red: check internet. Otherwise switch to `MARKET_SOURCE=replay` and restart (UI shows "replay").
- Account error `ip_not_whitelisted_for_api_key`: run `curl ifconfig.me` and update the whitelist. Or remove the keys to fall back to paper mode, which is still priced on the live Delta book.
- `SignatureExpired`: sync the clock (`sudo sntp -sS time.apple.com` or `timedatectl set-ntp true`).
- Clean slate before judging: Setup → **Reset demo data**, then **Flatten** on the account card.
