"""FastAPI app: TradingView webhook, REST API for the web UI, WebSocket live feed."""
from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import value as value_model
from .benchmark import run_benchmark
from .collector import Collector
from .config import ENV
from .delta_client import PaperAccount
from .engine import Engine, _timed
from .gates.alert_gate import AlertError
from .models.slippage import book_features, walk_book

FRONT = Path(__file__).resolve().parent.parent / "frontend"
engine: Engine | None = None
collector: Collector | None = None

ALERT_TEMPLATE = (
    '{"symbol":"{{ticker}}","side":"{{strategy.order.action}}","qty":{{strategy.order.contracts}},'
    '"trigger_time":"{{timenow}}","order_id":"{{strategy.order.id}}",'
    '"prev_position":"{{strategy.prev_market_position}}","prev_position_size":{{strategy.prev_market_position_size}},'
    '"position":"{{strategy.market_position}}","position_size":{{strategy.market_position_size}},'
    '"strategy":"my-strategy","leverage":10}'
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global engine, collector
    engine = Engine()
    collector = Collector(engine)
    tasks = [asyncio.create_task(engine.worker()), asyncio.create_task(collector.run()),
             asyncio.create_task(engine.telegram.poll())]
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(title="SignalShield", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=FRONT), name="static")


@app.get("/")
async def index():
    return FileResponse(FRONT / "index.html")


@app.get("/health")
async def health():
    return {"ok": True}


# ---------------- TradingView webhook ----------------
@app.post("/webhook/tradingview")
async def webhook(request: Request):
    """Replies immediately (TradingView cancels requests over 3 s); the checks run in the background worker."""
    body = (await request.body()).decode("utf-8", "replace")
    if ENV.webhook_secret:
        try:
            pw = json.loads(body).get("passphrase")
        except Exception:
            pw = None
        if request.query_params.get("key") != ENV.webhook_secret and pw != ENV.webhook_secret:
            raise HTTPException(401, "bad webhook key")
    source = request.headers.get("x-signalshield-source", "tradingview")
    try:
        a = await engine.submit(body, source=source)
    except AlertError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "id": a["id"], "received_at": a["received_at"]}


# ---------------- alerts ----------------
@app.get("/api/alerts")
async def alerts(n: int = 60):
    return engine.store.recent(n)


@app.get("/api/alerts/{aid}")
async def alert(aid: str):
    rec = engine.store.get(aid)
    if not rec:
        raise HTTPException(404)
    return rec


@app.post("/api/alerts/{aid}/resolve")
async def resolve(aid: str, body: dict):
    ok, msg = await engine.resolve(aid, body.get("choice", "skip"), via="web")
    if not ok:
        raise HTTPException(409, msg)
    return engine.store.get(aid)


@app.post("/api/alerts/{aid}/recheck")
async def recheck(aid: str):
    r = await engine.recheck(aid)
    if not r:
        raise HTTPException(404)
    return r


# ---------------- settings / status ----------------
@app.get("/api/settings")
async def get_settings():
    return engine.settings.as_dict()


@app.post("/api/settings")
async def set_settings(patch: dict):
    engine.settings.update(patch)
    return engine.settings.as_dict()


@app.get("/api/status")
async def status(request: Request):
    m = engine.market
    base = ENV.public_url or str(request.base_url).rstrip("/")
    return {
        "market": {"source": m.source, "base": getattr(m, "base", ENV.replay_file), "latency_ms": m.last_latency_ms,
                   "last_ok": m.last_ok, "error": m.last_error},
        "account": {"mode": ENV.account_mode, "env": ENV.trade_env_label, "base": ENV.trade_base if ENV.has_keys else None,
                    "send_orders": getattr(engine.account, "send_orders", True), "error": engine.account.last_error},
        "models": {"anomaly": engine.anomaly.status(), "slippage": engine.slippage.status()},
        "collector": collector.status(),
        "telegram": {"enabled": engine.telegram.enabled, "error": engine.telegram.last_error},
        "llm": {"enabled": bool(ENV.anthropic_key or ENV.openai_key)},
        "webhook_url": f"{base}/webhook/tradingview" + (f"?key={ENV.webhook_secret[:2]}…" if ENV.webhook_secret else ""),
        "alert_template": ALERT_TEMPLATE,
        "symbols": ENV.symbols,
        "uptime_s": time.time() - engine.started,
        "queue": engine.queue.qsize(),
    }


@app.get("/api/stats")
async def stats():
    recs = engine.store.all()
    by = {"ALLOW": 0, "ASK": 0, "BLOCK": 0}
    lat, avoided_notional, avoided_cost, wrong_way, unprotected = [], 0.0, 0.0, 0, 0
    for r in recs:
        d = r.get("decision")
        if not d:
            continue
        if r.get("safe_mode") is False:
            unprotected += 1
            continue
        by[d["verdict"]] += 1
        if r.get("latency_ms"):
            lat.append(r["latency_ms"])
        if r.get("status") in ("blocked", "skipped") or (r.get("action", {}).get("choice") == "corrected"):
            mk = r["gates"][2]["facts"]
            pf = r["gates"][1]["facts"]
            n = mk.get("notional_usd") or 0
            if r.get("action", {}).get("choice") == "corrected":
                opt = next((o for o in d["options"] if o["key"] == "corrected"), None)
                if opt:
                    n = n * max(0, 1 - opt["size"] / max(r["alert"]["qty"], 1))
            avoided_notional += n
            avoided_cost += (mk.get("cost_bps") or 0) / 1e4 * n + 2 * (mk.get("taker_rate") or 0.0005) * n
            wrong_way += 1 if (pf.get("wrong_way") or pf.get("over_exposed")) else 0
    return {"total": sum(by.values()), "by_verdict": by, "avg_latency_ms": sum(lat) / len(lat) if lat else None,
            "unwanted_notional_avoided_usd": avoided_notional, "fees_slippage_avoided_usd": avoided_cost,
            "wrong_way_trades_stopped": wrong_way, "sent_with_safe_mode_off": unprotected}


# ---------------- market ----------------
@app.get("/api/products")
async def products():
    try:
        ps = await asyncio.wait_for(engine.market.list_products(), 5)
        ps = sorted(ps, key=lambda p: (p["symbol"] not in ENV.symbols, p["symbol"]))
        return [{"symbol": p["symbol"], "contract_value": p["contract_value"], "underlying": p["underlying"]} for p in ps]
    except Exception:
        return [{"symbol": s, "contract_value": None, "underlying": None} for s in ENV.symbols]


@app.get("/api/market/{symbol}")
async def market(symbol: str, side: str = "buy", leverage: float | None = None):
    product, book, ticker, candles = await asyncio.gather(
        _timed(engine.market.get_product(symbol)), _timed(engine.market.get_orderbook(symbol)),
        _timed(engine.market.get_ticker(symbol)), _timed(engine.market.get_candles(symbol, "1m", 45)))
    for x in (product, book, ticker):
        if isinstance(x, Exception):
            return JSONResponse({"error": str(x), "source": engine.market.source}, status_code=502)
    candles = [] if isinstance(candles, Exception) else candles
    lev = leverage or engine.settings.leverage
    from .gates.market_gate import candle_stats

    cs = candle_stats(candles, ticker["mark_price"], side, None, time.time())
    levels = book["asks"] if side == "buy" else book["bids"]
    total = sum(s for _, s in levels)
    curve = []
    if total > 0:
        size = 1.0
        while size <= total:
            w = walk_book(book, side, int(size))
            f = book_features(book, side, int(size), cs["vol_bps"], cs["adverse_ret_bps"], engine.settings.delay_horizon_s)
            fc = engine.slippage.predict(f)
            curve.append({"size": int(size), "walk_bps": w["slippage_bps"], "p90_bps": fc["p90_bps"],
                          "margin_pct": fc["p90_bps"] / 100 * lev})
            size = max(size + 1, size * 1.35)
    return {"source": engine.market.source, "product": product, "ticker": ticker,
            "book": {"bids": book["bids"][:15], "asks": book["asks"][:15]},
            "depth_total": total, "curve": curve, "vol_1m_bps": cs["vol_bps"],
            "candles": [{"t": c["time"], "c": c["close"]} for c in candles][-45:],
            "latency_ms": engine.market.last_latency_ms}


# ---------------- account ----------------
@app.get("/api/account/{symbol}")
async def account(symbol: str):
    return await engine.account_state(symbol)


@app.post("/api/account/order")
async def account_order(body: dict):
    """Manually open/close a position (demo setup). Paper mode fills at live prices; Delta mode sends a real order."""
    try:
        res = await engine.manual_order(body["symbol"], body["side"], int(body["size"]), bool(body.get("reduce_only")))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, str(e))
    await engine.publish("account", {"symbol": body["symbol"]})
    return res


@app.post("/api/account/flatten")
async def flatten(body: dict):
    st = await engine.account_state(body["symbol"])
    size = (st.get("position") or {}).get("size", 0)
    if not size:
        return {"status": "already flat"}
    res = await engine.manual_order(body["symbol"], "sell" if size > 0 else "buy", abs(size), True)
    await engine.publish("account", {"symbol": body["symbol"]})
    return res


# ---------------- benchmark / value / admin ----------------
@app.post("/api/benchmark")
async def benchmark(body: dict):
    sym = body.get("symbol", ENV.symbols[0])
    product, book, ticker = await asyncio.gather(engine.market.get_product(sym), engine.market.get_orderbook(sym),
                                                 engine.market.get_ticker(sym))
    n = max(50, min(int(body.get("n", 1000)), 3000))
    res = await asyncio.to_thread(run_benchmark, n, float(body.get("fault_rate", 0.15)), int(body.get("seed", 42)),
                                  sym, product, book, ticker, engine.settings, engine.slippage,
                                  bool(body.get("include_state", True)))
    res["book_source"] = engine.market.source
    res["mark_price"] = ticker["mark_price"]
    return res


@app.post("/api/value")
async def value(body: dict):
    inp = dict(body)
    sym = inp.pop("symbol", ENV.symbols[0])
    try:
        product, ticker = await asyncio.gather(engine.market.get_product(sym), engine.market.get_ticker(sym))
        if not float(inp.get("avg_order_usd") or 0):
            q = engine.settings.typical_qty.get(sym, 100)
            inp["avg_order_usd"] = q * product["contract_value"] * ticker["mark_price"]
        if inp.get("taker_rate_pct") in (None, "", 0, "0"):
            inp["taker_rate_pct"] = product["taker_rate"] * 100
    except Exception:  # noqa: BLE001
        inp.setdefault("avg_order_usd", 1000)
    out = value_model.compute(inp)
    out["session"] = await stats()
    return out


@app.post("/api/train")
async def train():
    return await asyncio.to_thread(engine.slippage.train, engine.settings.typical_qty)


@app.post("/api/reset")
async def reset():
    engine.store.clear()
    engine.ledger.clear()
    engine.memory.recent.clear()
    for t in engine.pending.values():
        t.cancel()
    engine.pending.clear()
    if isinstance(engine.account, PaperAccount):
        engine.account.pos = {}
        engine.account._save()
    await engine.publish("reset", {})
    return {"ok": True}


@app.websocket("/ws")
async def ws(websocket: WebSocket):
    await websocket.accept()
    q: asyncio.Queue = asyncio.Queue(maxsize=200)
    engine.subscribers.add(q)
    try:
        while True:
            msg = await q.get()
            await websocket.send_text(msg)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        engine.subscribers.discard(q)
