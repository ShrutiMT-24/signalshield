"""Delta Exchange connectivity.

Market data  : public REST on DELTA_MARKET_BASE (no key) or a replay of recorded Delta snapshots.
Account      : DeltaAccount (signed REST on DELTA_TRADE_BASE, testnet by default) or PaperAccount
               (local ledger whose fills are priced against the live Delta order book).

Auth (docs.delta.exchange): headers api-key, timestamp (unix seconds), signature, User-Agent.
signature = hex(HMAC_SHA256(secret, METHOD + timestamp + path + query_string + body)).
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx

from .config import DATA_DIR, ENV

UA = "signalshield/1.0 (techfest-hackathon)"
BOOK_MAX_AGE = 3.0  # seconds an order book / ticker may be reused for a decision


def _f(x, default=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def normalize_book(raw: dict) -> dict:
    """Delta l2orderbook result -> {'bids': [(p, s)], 'asks': [(p, s)], 'ts'} sorted best-first."""
    bids = [(_f(l["price"]), _f(l["size"])) for l in raw.get("buy", []) if _f(l.get("size")) > 0]
    asks = [(_f(l["price"]), _f(l["size"])) for l in raw.get("sell", []) if _f(l.get("size")) > 0]
    bids.sort(key=lambda x: -x[0])
    asks.sort(key=lambda x: x[0])
    ts = raw.get("last_updated_at")
    return {"bids": bids, "asks": asks, "ts": _f(ts) / 1e6 if ts and _f(ts) > 1e12 else time.time()}


def normalize_product(p: dict) -> dict:
    mm = _f(p.get("maintenance_margin"), 0.5)
    im = _f(p.get("initial_margin"), 1.0)
    return {
        "id": p.get("id"),
        "symbol": p.get("symbol"),
        "description": p.get("description", ""),
        "contract_type": p.get("contract_type", ""),
        "contract_value": _f(p.get("contract_value"), 0.001),
        "tick_size": _f(p.get("tick_size"), 0.5),
        "taker_rate": _f(p.get("taker_commission_rate"), 0.0005),
        "maker_rate": _f(p.get("maker_commission_rate"), 0.0002),
        "maintenance_margin_pct": mm if mm < 50 else 0.5,
        "initial_margin_pct": im,
        "state": p.get("state", "live"),
        "underlying": (p.get("underlying_asset") or {}).get("symbol", ""),
        "settling": (p.get("settling_asset") or {}).get("symbol", ""),
    }


def normalize_ticker(t: dict) -> dict:
    q = t.get("quotes") or {}
    return {
        "symbol": t.get("symbol"),
        "mark_price": _f(t.get("mark_price")),
        "spot_price": _f(t.get("spot_price")),
        "close": _f(t.get("close")),
        "best_bid": _f(q.get("best_bid")),
        "best_ask": _f(q.get("best_ask")),
        "volume": _f(t.get("volume")),
        "turnover_usd": _f(t.get("turnover_usd")),
        "oi": _f(t.get("oi")),
        "ts": time.time(),
    }


class DeltaError(Exception):
    pass


class DeltaMarket:
    """Live public market data from Delta (no key)."""

    source = "delta-live"

    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self.client = httpx.AsyncClient(timeout=8.0, headers={"User-Agent": UA})
        self._products: dict[str, dict] = {}
        self._cache: dict = {}
        self.last_latency_ms: float | None = None
        self.last_ok: float | None = None
        self.last_error: str | None = None

    async def _get(self, path: str, params: dict | None = None):
        t0 = time.perf_counter()
        try:
            r = await self.client.get(self.base + path, params=params)
            data = r.json()
        except Exception as e:  # network / json
            self.last_error = f"{type(e).__name__}: {e}"
            raise DeltaError(self.last_error) from e
        self.last_latency_ms = (time.perf_counter() - t0) * 1000
        if r.status_code >= 400 or not data.get("success", False):
            self.last_error = f"HTTP {r.status_code}: {str(data)[:200]}"
            raise DeltaError(self.last_error)
        self.last_ok = time.time()
        self.last_error = None
        return data["result"]

    async def get_product(self, symbol: str) -> dict:
        if symbol not in self._products:
            self._products[symbol] = normalize_product(await self._get(f"/v2/products/{symbol}"))
            _cache_products(self._products)
        return self._products[symbol]

    async def list_products(self) -> list[dict]:
        res = await self._get("/v2/products", {"contract_types": "perpetual_futures", "states": "live"})
        out = [normalize_product(p) for p in res]
        for p in out:
            self._products[p["symbol"]] = p
        _cache_products(self._products)
        return out

    async def _cached(self, key, max_age: float, fetch):
        """Reuse a recent answer. The background recorder refreshes books + tickers every ~2 s, so an alert
        normally needs no extra round trip to Delta for market data (important on slow venue wifi)."""
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] <= max_age:
            return hit[1]
        val = await fetch()
        self._cache[key] = (time.time(), val)
        return val

    async def get_orderbook(self, symbol: str, depth: int = 100, max_age: float = BOOK_MAX_AGE) -> dict:
        return await self._cached(("book", symbol, depth), max_age, lambda: self._book(symbol, depth))

    async def _book(self, symbol, depth):
        return normalize_book(await self._get(f"/v2/l2orderbook/{symbol}", {"depth": depth}))

    async def get_ticker(self, symbol: str, max_age: float = BOOK_MAX_AGE) -> dict:
        return await self._cached(("ticker", symbol), max_age, lambda: self._ticker(symbol))

    async def _ticker(self, symbol):
        return normalize_ticker(await self._get(f"/v2/tickers/{symbol}"))

    async def get_candles(self, symbol: str, resolution: str = "1m", minutes: int = 60) -> list[dict]:
        # 1-minute candles barely change within 30 s
        return await self._cached(("candles", symbol, resolution, minutes), 30.0,
                                  lambda: self._candles(symbol, resolution, minutes))

    async def _candles(self, symbol, resolution, minutes):
        end = int(time.time())
        res = await self._get(
            "/v2/history/candles",
            {"resolution": resolution, "symbol": symbol, "start": end - minutes * 60, "end": end},
        )
        c = [
            {"time": int(x["time"]), "open": _f(x["open"]), "high": _f(x["high"]), "low": _f(x["low"]),
             "close": _f(x["close"]), "volume": _f(x.get("volume"))}
            for x in res
        ]
        c.sort(key=lambda x: x["time"])
        return c


def _cache_products(products: dict) -> None:
    try:
        (DATA_DIR / "products.json").write_text(json.dumps(products))
    except Exception:
        pass


class ReplayMarket:
    """Replays order books + tickers previously recorded from Delta by the collector.

    Backup for when venue internet is down. Clearly labelled 'delta-replay' in the UI.
    """

    source = "delta-replay"

    def __init__(self, path: str):
        self.path = Path(path)
        self.snaps: dict[str, list[dict]] = {}
        self.last_latency_ms = 0.0
        self.last_ok = time.time()
        self.last_error = None
        self._t0 = time.time()
        self._load()
        pf = DATA_DIR / "products.json"
        self._products = json.loads(pf.read_text()) if pf.exists() else {}

    def _load(self) -> None:
        if not self.path.exists():
            self.last_error = f"no recording at {self.path}"
            return
        for line in self.path.read_text().splitlines():
            try:
                s = json.loads(line)
            except Exception:
                continue
            self.snaps.setdefault(s["symbol"], []).append(s)
        for v in self.snaps.values():
            v.sort(key=lambda s: s["ts"])

    def _at(self, symbol: str, t: float | None = None) -> dict:
        arr = self.snaps.get(symbol)
        if not arr:
            raise DeltaError(f"no recorded data for {symbol}")
        span = max(arr[-1]["ts"] - arr[0]["ts"], 1.0)
        offset = ((t or time.time()) - self._t0) % span
        target = arr[0]["ts"] + offset
        lo, hi = 0, len(arr) - 1
        while lo < hi:
            mid = (lo + hi) // 2
            if arr[mid]["ts"] < target:
                lo = mid + 1
            else:
                hi = mid
        return arr[lo]

    async def get_product(self, symbol: str) -> dict:
        if symbol in self._products:
            return self._products[symbol]
        raise DeltaError(f"product {symbol} not in recording")

    async def list_products(self) -> list[dict]:
        return [p for s, p in self._products.items() if s in self.snaps]

    async def get_orderbook(self, symbol: str, depth: int = 100, max_age: float = 0) -> dict:
        s = self._at(symbol)
        b = s["book"]
        return {"bids": [tuple(x) for x in b["bids"][:depth]], "asks": [tuple(x) for x in b["asks"][:depth]], "ts": time.time()}

    async def get_ticker(self, symbol: str, max_age: float = 0) -> dict:
        s = self._at(symbol)
        t = dict(s["ticker"])
        t["ts"] = time.time()
        return t

    async def get_candles(self, symbol: str, resolution: str = "1m", minutes: int = 60) -> list[dict]:
        arr = self.snaps.get(symbol, [])
        if not arr:
            return []
        buckets: dict[int, list[float]] = {}
        span = max(arr[-1]["ts"] - arr[0]["ts"], 1.0)
        now = time.time()
        base = now - (((now - self._t0) % span))  # wall time corresponding to arr[0]
        for s in arr:
            mid = s["ticker"].get("mark_price") or 0
            wall = base + (s["ts"] - arr[0]["ts"])
            if wall > now:
                wall -= span
            buckets.setdefault(int(wall // 60) * 60, []).append(mid)
        out = [{"time": k, "open": v[0], "high": max(v), "low": min(v), "close": v[-1], "volume": 0} for k, v in sorted(buckets.items())]
        return out[-minutes:]


class DeltaAccount:
    """Signed private REST calls on the trade base (testnet by default)."""

    def __init__(self, base: str, key: str, secret: str, send_orders: bool = True):
        self.base = base.rstrip("/")
        self.key = key
        self.secret = secret
        self.send_orders = send_orders
        self.client = httpx.AsyncClient(timeout=8.0)
        self._products: dict[str, dict] = {}
        self.last_error: str | None = None

    def sign(self, method: str, path: str, query: dict | None, body: dict | None) -> tuple[dict, str, str]:
        ts = str(int(time.time()))
        qs = ("?" + urlencode(query)) if query else ""
        body_s = json.dumps(body, separators=(",", ":")) if body else ""
        msg = method + ts + path + qs + body_s
        sig = hmac.new(self.secret.encode(), msg.encode(), hashlib.sha256).hexdigest()
        headers = {
            "api-key": self.key,
            "timestamp": ts,
            "signature": sig,
            "User-Agent": UA,
            "Content-Type": "application/json",
        }
        return headers, qs, body_s

    async def _req(self, method: str, path: str, query: dict | None = None, body: dict | None = None):
        headers, qs, body_s = self.sign(method, path, query, body)
        try:
            r = await self.client.request(method, self.base + path + qs, headers=headers, content=body_s or None)
            data = r.json()
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {e}"
            raise DeltaError(self.last_error) from e
        if r.status_code >= 400 or not data.get("success", False):
            self.last_error = f"HTTP {r.status_code}: {json.dumps(data.get('error', data))[:300]}"
            raise DeltaError(self.last_error)
        self.last_error = None
        return data.get("result")

    async def product(self, symbol: str) -> dict:
        if symbol not in self._products:
            r = await self.client.get(self.base + f"/v2/products/{symbol}", headers={"User-Agent": UA})
            d = r.json()
            if not d.get("success"):
                raise DeltaError(f"product {symbol} not found on trade env: {d}")
            self._products[symbol] = normalize_product(d["result"])
        return self._products[symbol]

    async def get_position(self, symbol: str) -> dict:
        p = await self.product(symbol)
        res = await self._req("GET", "/v2/positions/margined", {"product_ids": str(p["id"])})
        for pos in res or []:
            if pos.get("product_symbol") == symbol or pos.get("product_id") == p["id"]:
                return {
                    "symbol": symbol,
                    "size": int(_f(pos.get("size"))),
                    "entry_price": _f(pos.get("entry_price")),
                    "liquidation_price": _f(pos.get("liquidation_price")),
                    "margin": _f(pos.get("margin")),
                    "source": f"delta-{ENV.trade_env_label}",
                }
        return {"symbol": symbol, "size": 0, "entry_price": 0.0, "liquidation_price": 0.0, "margin": 0.0,
                "source": f"delta-{ENV.trade_env_label}"}

    async def get_balances(self) -> dict:
        res = await self._req("GET", "/v2/wallet/balances")
        return {b.get("asset_symbol"): _f(b.get("available_balance")) for b in res or []}

    async def place_order(self, symbol: str, side: str, size: int, reduce_only: bool = False,
                          client_order_id: str | None = None, market=None) -> dict:
        p = await self.product(symbol)
        body = {"product_id": p["id"], "size": int(size), "side": side, "order_type": "market_order"}
        if reduce_only:
            body["reduce_only"] = True
        if client_order_id:
            body["client_order_id"] = client_order_id[:32]
        request = {"method": "POST", "url": self.base + "/v2/orders", "body": body}
        if not self.send_orders:
            headers, _, _ = self.sign("POST", "/v2/orders", None, body)
            return {"status": "prepared", "request": request,
                    "signed_headers": {k: (v if k != "api-key" else v[:4] + "…") for k, v in headers.items()}}
        res = await self._req("POST", "/v2/orders", None, body)
        return {"status": "sent", "request": request, "response": res,
                "order_id": (res or {}).get("id"), "state": (res or {}).get("state"),
                "avg_fill_price": _f((res or {}).get("average_fill_price"))}


class PaperAccount:
    """Local position ledger. Fills are priced by walking the *live* Delta order book."""

    def __init__(self):
        self.path = DATA_DIR / "paper_positions.json"
        self.pos: dict[str, dict] = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.last_error = None
        self.send_orders = True

    def _save(self):
        self.path.write_text(json.dumps(self.pos, indent=1))

    async def get_position(self, symbol: str) -> dict:
        p = self.pos.get(symbol, {"size": 0, "entry_price": 0.0, "leverage": 10.0})
        out = {"symbol": symbol, "size": int(p["size"]), "entry_price": p["entry_price"],
               "liquidation_price": 0.0, "margin": 0.0, "source": "paper"}
        return out

    async def get_balances(self) -> dict:
        return {"USD": 10000.0}

    def set_position(self, symbol: str, size: int, entry_price: float):
        self.pos[symbol] = {"size": int(size), "entry_price": float(entry_price)}
        self._save()

    async def place_order(self, symbol: str, side: str, size: int, reduce_only: bool = False,
                          client_order_id: str | None = None, market=None) -> dict:
        from .gates.market_gate import walk_book  # local import to avoid cycle

        book = await market.get_orderbook(symbol)
        w = walk_book(book, side, size)
        fill = w["vwap"] or 0.0
        cur = self.pos.get(symbol, {"size": 0, "entry_price": 0.0})
        signed = size if side == "buy" else -size
        if reduce_only:
            if cur["size"] == 0 or (cur["size"] > 0) == (signed > 0):
                return {"status": "rejected", "reason": "reduce_only would increase position"}
            signed = max(-abs(cur["size"]), min(abs(cur["size"]), signed))
        new = cur["size"] + signed
        if cur["size"] == 0 or (cur["size"] > 0) != (new > 0) and new != 0:
            entry = fill  # opened or flipped
        elif abs(new) > abs(cur["size"]):
            entry = (cur["entry_price"] * abs(cur["size"]) + fill * abs(signed)) / abs(new)
        else:
            entry = cur["entry_price"] if new != 0 else 0.0
        self.set_position(symbol, new, entry)
        body = {"product_symbol": symbol, "size": abs(signed), "side": side, "order_type": "market_order",
                "reduce_only": reduce_only, "client_order_id": client_order_id}
        return {"status": "filled-paper", "request": {"method": "POST", "url": "paper://orders", "body": body},
                "avg_fill_price": fill, "levels_used": w["levels"], "new_size": new}


def make_market():
    if ENV.market_source == "replay":
        return ReplayMarket(ENV.replay_file)
    return DeltaMarket(ENV.market_base)


def make_account():
    if ENV.has_keys:
        return DeltaAccount(ENV.trade_base, ENV.api_key, ENV.api_secret, ENV.send_orders)
    return PaperAccount()


async def gather_safe(*aws):
    """asyncio.gather that returns exceptions instead of raising."""
    return await asyncio.gather(*aws, return_exceptions=True)