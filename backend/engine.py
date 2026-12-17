"""SignalShield pipeline: receive -> Gate 1/2/3 -> decide -> explain -> act (send / ask / block)."""
from __future__ import annotations

import asyncio
import json
import time
import traceback

from .config import DATA_DIR, ENV, SETTINGS
from .decide import decide, llm_explanation, template_explanation
from .delta_client import PaperAccount, make_account, make_market
from .gates.alert_gate import AlertMemory, parse_alert, run_alert_gate
from .gates.market_gate import run_market_gate
from .gates.position_gate import fmt_pos, run_position_gate
from .models.anomaly import AnomalyModel
from .models.slippage import SlippageModel
from .store import Store
from .telegram import Telegram

FETCH_TIMEOUT = 5.0


async def _timed(coro, timeout=FETCH_TIMEOUT):
    try:
        return await asyncio.wait_for(coro, timeout)
    except Exception as e:  # noqa: BLE001  - surfaced to the gate as a data error
        return e


class Ledger:
    """What the strategy believes it holds, per strategy+symbol, as seen through the alerts we received."""

    def __init__(self):
        self.path = DATA_DIR / "ledger.json"
        self.d = json.loads(self.path.read_text()) if self.path.exists() else {}

    def get(self, a):
        return self.d.get(f"{a['strategy']}|{a['symbol']}")

    def set(self, a, v):
        if v is None:
            return
        self.d[f"{a['strategy']}|{a['symbol']}"] = v
        self.path.write_text(json.dumps(self.d))

    def clear(self):
        self.d = {}
        self.path.write_text("{}")


class Engine:
    def __init__(self):
        self.settings = SETTINGS
        self.market = make_market()
        self.account = make_account()
        self.anomaly = AnomalyModel()
        self.slippage = SlippageModel()
        self.memory = AlertMemory()
        self.ledger = Ledger()
        self.store = Store()
        self.queue: asyncio.Queue = asyncio.Queue()
        self.subscribers: set[asyncio.Queue] = set()
        self.pending: dict[str, asyncio.Task] = {}
        self.telegram = Telegram(self)
        self.started = time.time()
        for rec in self.store.recent(300)[::-1]:  # warm duplicate memory after restart
            self.memory.remember(rec["alert"])

    # ---------- pub/sub ----------
    async def publish(self, event: str, data: dict) -> None:
        msg = json.dumps({"event": event, "data": data}, default=str)
        for q in list(self.subscribers):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                pass

    # ---------- intake ----------
    async def submit(self, raw, source: str = "webhook") -> dict:
        a = parse_alert(raw, source=source)
        rec = {"alert": a, "status": "queued", "timeline": [{"step": "received", "t": a["received_at"]}]}
        self.store.put(rec)
        await self.publish("alert", rec)
        await self.queue.put(a["id"])
        return a

    async def worker(self) -> None:
        while True:
            aid = await self.queue.get()
            try:
                await self.process(aid)
            except Exception:  # never let one alert kill the worker
                traceback.print_exc()

    # ---------- core ----------
    async def evaluate(self, a: dict, ledger_expected=None) -> dict:
        s = self.settings
        g1, x = run_alert_gate(a, self.memory, s, self.anomaly)
        sym = a["symbol"]
        position, product, book, ticker, candles = await asyncio.gather(
            _timed(self.account.get_position(sym)), _timed(self.market.get_product(sym)),
            _timed(self.market.get_orderbook(sym)), _timed(self.market.get_ticker(sym)),
            _timed(self.market.get_candles(sym, "1m", 45)))
        if isinstance(self.account, PaperAccount) and not isinstance(position, Exception) and position["size"] \
                and not isinstance(product, Exception) and not isinstance(ticker, Exception):
            lev = float(a.get("leverage") or s.leverage)
            from .gates.market_gate import liquidation_price
            position["liquidation_price"] = liquidation_price(position["entry_price"], 1 if position["size"] > 0 else -1,
                                                              lev, product["maintenance_margin_pct"] / 100)
        g2 = run_position_gate(a, position, ledger_expected, s)
        g3 = run_market_gate(a, product, book, ticker, candles, g2["facts"], s, self.slippage)
        gates = [g1, g2, g3]
        d = decide(gates, a, s)
        expl = template_explanation(a, gates, d)
        return {"gates": gates, "decision": d, "explanation": expl, "explained_by": "rules template",
                "features": x, "market_source": self.market.source}

    async def process(self, aid: str) -> None:
        rec = self.store.get(aid)
        a = rec["alert"]
        t0 = time.time()
        rec["ledger_before"] = self.ledger.get(a)
        ev = await self.evaluate(a, rec["ledger_before"])
        x = ev.pop("features")
        rec.update(ev)
        rec["timeline"].append({"step": "decided", "t": time.time()})
        rec["latency_ms"] = round((time.time() - a["received_at"]) * 1000, 1)
        rec["eval_ms"] = round((time.time() - t0) * 1000, 1)
        rec["settings_snapshot"] = self.settings.as_dict()
        self.memory.remember(a)
        g2f = rec["gates"][1]["facts"]
        base = self.ledger.get(a)
        base = base if base is not None else g2f.get("actual")
        self.ledger.set(a, g2f["target"] if g2f.get("target") is not None else (
            base + g2f.get("signed_order", 0) if base is not None else None))
        v = rec["decision"]["verdict"]
        rec["safe_mode"] = bool(self.settings.safe_mode)
        if not self.settings.safe_mode:
            # Today's Trading Bot behaviour: send every alert as is. The checks still ran, so the page can show
            # what Safe Mode would have done.
            rec["would_have"] = v
            rec["status"] = "executing"
            self.store.put(rec)
            await self.publish("decision", rec)
            await self._execute(rec, "original", via="Safe Mode OFF - sent straight to Delta")
        elif v == "ALLOW":
            rec["status"] = "executing"
            self.store.put(rec)
            await self.publish("decision", rec)
            await self._execute(rec, "original", via="auto")
            self.anomaly.learn(x)
        elif v == "ASK":
            rec["status"] = "pending"
            rec["features"] = x
            rec["expires_at"] = time.time() + self.settings.approval_timeout_s
            self.store.put(rec)
            await self.publish("decision", rec)
            self.pending[aid] = asyncio.create_task(self._expire(aid, self.settings.approval_timeout_s))
            asyncio.create_task(self.telegram.notify(rec))
        else:
            rec["status"] = "blocked"
            rec["action"] = {"choice": "block", "via": "rules", "summary": "Blocked - no order sent", "t": time.time()}
            self.store.put(rec)
            await self.publish("decision", rec)
            asyncio.create_task(self.telegram.notify(rec))
        asyncio.create_task(self._llm(aid))

    async def _llm(self, aid: str) -> None:
        rec = self.store.get(aid)
        res = await llm_explanation(rec["alert"], rec["gates"], rec["decision"], rec["explanation"])
        if res:
            rec = self.store.get(aid)
            rec["explanation_llm"], rec["explained_by_llm"] = res
            self.store.put(rec)
            await self.publish("update", rec)

    async def _expire(self, aid: str, after: float) -> None:
        await asyncio.sleep(after)
        await self.resolve(aid, "skip", via="timeout (no answer - safe default)")

    async def resolve(self, aid: str, choice: str, via: str = "web") -> tuple[bool, str]:
        rec = self.store.get(aid)
        if not rec:
            return False, "unknown alert"
        if rec.get("status") != "pending":
            return False, f"already {rec.get('status')}"
        if choice not in {o["key"] for o in rec["decision"]["options"]}:
            return False, f"option {choice} not available"
        t = self.pending.pop(aid, None)
        if t and not t.done() and asyncio.current_task() is not t:
            t.cancel()
        x = rec.pop("features", None)
        if choice == "skip":
            rec["status"] = "skipped"
            rec["action"] = {"choice": "skip", "via": via, "summary": "Skipped - no order sent", "t": time.time()}
            self.store.put(rec)
            await self.publish("decision", rec)
        else:
            rec["status"] = "executing"
            self.store.put(rec)
            await self._execute(rec, choice, via=via)
            if x and choice == "original":
                self.anomaly.learn(x)
        rec = self.store.get(aid)
        asyncio.create_task(self.telegram.resolved(rec))
        return True, rec["action"]["summary"]

    async def _execute(self, rec: dict, choice: str, via: str) -> None:
        a = rec["alert"]
        opt = next(o for o in rec["decision"]["options"] if o["key"] == choice)
        try:
            res = await self.account.place_order(a["symbol"], opt["side"], int(opt["size"]),
                                                 reduce_only=bool(opt.get("reduce_only")),
                                                 client_order_id=f"ss{a['id']}", market=self.market)
            ok = res.get("status") in ("sent", "prepared", "filled-paper")
            verb = {"sent": "Sent to Delta", "prepared": "Prepared (signed, not sent)",
                    "filled-paper": "Paper fill at live Delta prices"}.get(res.get("status"), res.get("status"))
            summary = f"{verb}: {opt['side'].upper()} {opt['size']} {a['symbol']}"
            if res.get("avg_fill_price"):
                summary += f" @ {res['avg_fill_price']:,.2f}"
        except Exception as e:  # noqa: BLE001
            ok, res, summary = False, {"status": "error", "error": str(e)}, f"Order failed: {e}"
        rec["order"] = res
        rec["status"] = "executed" if ok else "order_error"
        rec["action"] = {"choice": choice, "via": via, "summary": summary, "t": time.time()}
        rec["timeline"].append({"step": "acted", "t": time.time()})
        self.store.put(rec)
        await self.publish("decision", rec)

    async def recheck(self, aid: str) -> dict | None:
        """Re-run all gates on a stored alert with fresh market data and the current limits."""
        rec = self.store.get(aid)
        if not rec:
            return None
        ev = await self.evaluate(rec["alert"], rec.get("ledger_before"))
        ev.pop("features")
        return {"alert": rec["alert"], **ev, "recheck": True, "settings_snapshot": self.settings.as_dict()}

    # ---------- account helpers ----------
    async def account_state(self, symbol: str) -> dict:
        pos = await _timed(self.account.get_position(symbol))
        return {"mode": ENV.account_mode, "env": ENV.trade_env_label, "send_orders": getattr(self.account, "send_orders", True),
                "position": None if isinstance(pos, Exception) else {**pos, "label": fmt_pos(pos["size"])},
                "error": str(pos) if isinstance(pos, Exception) else None}

    async def manual_order(self, symbol: str, side: str, size: int, reduce_only=False) -> dict:
        return await self.account.place_order(symbol, side, size, reduce_only=reduce_only,
                                              client_order_id=f"ssman{int(time.time())}", market=self.market)
