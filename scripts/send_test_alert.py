"""Fire a TradingView-style alert at a running SignalShield (same path TradingView uses).

python scripts/send_test_alert.py                      # normal BUY 100 BTCUSD, strategy flat -> long
python scripts/send_test_alert.py --lost               # Ravi: strategy thinks long 100, sends SELL 100
python scripts/send_test_alert.py --age 300 --qty 2000 --url https://<tunnel>/webhook/tradingview
"""
import argparse
import json
import time

import httpx

p = argparse.ArgumentParser()
p.add_argument("--url", default="http://localhost:8000/webhook/tradingview")
p.add_argument("--symbol", default="BTCUSD")
p.add_argument("--side", default="buy")
p.add_argument("--qty", type=int, default=100)
p.add_argument("--age", type=float, default=1, help="seconds since the signal fired")
p.add_argument("--prev", default="flat", help="what the strategy thinks it holds: flat|long|short")
p.add_argument("--prev-size", type=int, default=0)
p.add_argument("--leverage", type=float, default=10)
p.add_argument("--lost", action="store_true")
a = p.parse_args()
if a.lost:
    a.side, a.prev, a.prev_size = "sell", "long", a.qty
signed = {"flat": 0, "long": a.prev_size, "short": -a.prev_size}[a.prev] + (a.qty if a.side == "buy" else -a.qty)
msg = {"symbol": a.symbol, "side": a.side, "qty": a.qty,
       "trigger_time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - a.age)),
       "order_id": f"cli-{int(time.time())}", "prev_position": a.prev, "prev_position_size": a.prev_size,
       "position": "flat" if signed == 0 else ("long" if signed > 0 else "short"), "position_size": abs(signed),
       "strategy": "cli", "leverage": a.leverage}
t0 = time.perf_counter()
r = httpx.post(a.url, content=json.dumps(msg), headers={"content-type": "application/json"})
print(f"{r.status_code} in {(time.perf_counter() - t0) * 1000:.0f} ms: {r.text}")
if r.status_code == 200:
    base = a.url.split("/webhook")[0]
    for _ in range(40):
        rec = httpx.get(f"{base}/api/alerts/{r.json()['id']}").json()
        if rec.get("decision"):
            print(rec["decision"]["verdict"], "-", rec.get("explanation"))
            break
        time.sleep(0.1)
