"""TEST ONLY: a stand-in for Delta's REST API (same paths + response shapes, verifies HMAC signatures).
Used to test SignalShield where the real Delta API is unreachable. Never used in the demo.

Run: python -m uvicorn tests.fake_delta:app --port 9001
"""
from __future__ import annotations

import hashlib
import hmac
import math
import random
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

app = FastAPI()
SECRET = "test-secret"
KEY = "test-key"
PRODUCTS = {
    "BTCUSD": {"id": 27, "symbol": "BTCUSD", "contract_type": "perpetual_futures", "contract_value": "0.001",
               "tick_size": "0.5", "taker_commission_rate": "0.0005", "maker_commission_rate": "0.0002",
               "maintenance_margin": "0.5", "initial_margin": "1", "state": "live",
               "underlying_asset": {"symbol": "BTC"}, "settling_asset": {"symbol": "USD"}, "base": 95000.0,
               "lvl": (40, 900), "step": 0.5},
    "ETHUSD": {"id": 3136, "symbol": "ETHUSD", "contract_type": "perpetual_futures", "contract_value": "0.01",
               "tick_size": "0.05", "taker_commission_rate": "0.0005", "maker_commission_rate": "0.0002",
               "maintenance_margin": "0.5", "initial_margin": "1", "state": "live",
               "underlying_asset": {"symbol": "ETH"}, "settling_asset": {"symbol": "USD"}, "base": 3500.0,
               "lvl": (30, 600), "step": 0.05},
    "SOLUSD": {"id": 14823, "symbol": "SOLUSD", "contract_type": "perpetual_futures", "contract_value": "1",
               "tick_size": "0.01", "taker_commission_rate": "0.0005", "maker_commission_rate": "0.0002",
               "maintenance_margin": "0.5", "initial_margin": "1", "state": "live",
               "underlying_asset": {"symbol": "SOL"}, "settling_asset": {"symbol": "USD"}, "base": 180.0,
               "lvl": (1, 25), "step": 0.05},
}
positions: dict[str, dict] = {}
T0 = time.time()


def mid(sym, t=None):
    t = t or time.time()
    p = PRODUCTS[sym]
    return p["base"] * (1 + 0.004 * math.sin((t - T0) / 90) + 0.0015 * math.sin((t - T0) / 7))


def book(sym):
    p = PRODUCTS[sym]
    m = mid(sym)
    rnd = random.Random(int(time.time() * 2) + p["id"])
    step = p["step"]
    lo, hi = p["lvl"]
    bids, asks = [], []
    bb = math.floor(m / step) * step
    for i in range(60):
        bids.append({"price": f"{bb - i * step * (1 + i // 10):.4f}", "size": rnd.randint(lo, hi), "depth": "0"})
        asks.append({"price": f"{bb + step + i * step * (1 + i // 10):.4f}", "size": rnd.randint(lo, hi), "depth": "0"})
    return bids, asks


def ok(result):
    return {"success": True, "result": result}


@app.get("/v2/products/{symbol}")
async def product(symbol: str):
    if symbol not in PRODUCTS:
        return JSONResponse({"success": False, "error": {"code": "not_found"}}, 404)
    return ok({k: v for k, v in PRODUCTS[symbol].items() if k not in ("base", "lvl", "step")})


@app.get("/v2/products")
async def products():
    return ok([{k: v for k, v in p.items() if k not in ("base", "lvl", "step")} for p in PRODUCTS.values()])


@app.get("/v2/l2orderbook/{symbol}")
async def l2(symbol: str, depth: int = 100):
    b, a = book(symbol)
    return ok({"symbol": symbol, "buy": b[:depth], "sell": a[:depth], "last_updated_at": int(time.time() * 1e6)})


@app.get("/v2/tickers/{symbol}")
async def ticker(symbol: str):
    b, a = book(symbol)
    return ok({"symbol": symbol, "mark_price": f"{mid(symbol):.2f}", "spot_price": f"{mid(symbol):.2f}",
               "close": mid(symbol), "volume": 12345, "turnover_usd": 1e9, "oi": "5000",
               "quotes": {"best_bid": b[0]["price"], "best_ask": a[0]["price"]}})


@app.get("/v2/history/candles")
async def candles(resolution: str, symbol: str, start: int, end: int):
    out = []
    for t in range(start - start % 60, end, 60):
        o, c = mid(symbol, t), mid(symbol, t + 59)
        out.append({"time": t, "open": o, "high": max(o, c) * 1.0003, "low": min(o, c) * 0.9997, "close": c, "volume": 10})
    return ok(out[::-1])


async def auth(request: Request, body: bytes):
    ts = request.headers.get("timestamp", "0")
    qs = ("?" + request.url.query) if request.url.query else ""
    msg = request.method + ts + request.url.path + qs + body.decode()
    exp = hmac.new(SECRET.encode(), msg.encode(), hashlib.sha256).hexdigest()
    if request.headers.get("api-key") != KEY or request.headers.get("signature") != exp:
        return JSONResponse({"success": False, "error": {"code": "InvalidApiKey/Signature"}}, 401)
    if abs(time.time() - int(ts)) > 5:
        return JSONResponse({"success": False, "error": {"code": "SignatureExpired"}}, 401)
    if not request.headers.get("user-agent"):
        return JSONResponse({"success": False, "error": {"code": "no UA"}}, 400)
    return None


@app.get("/v2/positions/margined")
async def margined(request: Request, product_ids: str = ""):
    if (r := await auth(request, b"")):
        return r
    out = []
    for sym, p in positions.items():
        if str(PRODUCTS[sym]["id"]) in product_ids.split(",") and p["size"]:
            out.append({"product_id": PRODUCTS[sym]["id"], "product_symbol": sym, "size": p["size"],
                        "entry_price": str(p["entry"]), "margin": "100", "liquidation_price": str(p["entry"] * (0.905 if p["size"] > 0 else 1.095)),
                        "bankruptcy_price": "0"})
    return ok(out)


@app.get("/v2/wallet/balances")
async def balances(request: Request):
    if (r := await auth(request, b"")):
        return r
    return ok([{"asset_symbol": "USD", "available_balance": "10000"}])


@app.post("/v2/orders")
async def orders(request: Request):
    body = await request.body()
    if (r := await auth(request, body)):
        return r
    import json

    o = json.loads(body)
    sym = next(s for s, p in PRODUCTS.items() if p["id"] == o["product_id"])
    signed = o["size"] if o["side"] == "buy" else -o["size"]
    cur = positions.get(sym, {"size": 0, "entry": 0})
    px = mid(sym)
    new = cur["size"] + signed
    positions[sym] = {"size": new, "entry": px if new else 0}
    return ok({"id": random.randint(1, 10 ** 9), "state": "closed", "size": o["size"], "side": o["side"],
               "average_fill_price": f"{px:.2f}", "client_order_id": o.get("client_order_id")})
