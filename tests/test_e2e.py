"""End to end through the real FastAPI app, with Delta replaced by tests/fake_delta (in-process)."""
import json
import os
import tempfile
import time

os.environ["DATA_DIR"] = tempfile.mkdtemp()
os.environ["COLLECT_BOOKS"] = "false"
os.environ.pop("DELTA_API_KEY", None)

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import backend.app as appmod  # noqa: E402
from tests import fake_delta  # noqa: E402


def wait(c, aid, until=("executed", "pending", "blocked", "skipped", "order_error")):
    for _ in range(100):
        r = c.get(f"/api/alerts/{aid}").json()
        if r["status"] in until:
            return r
        time.sleep(0.05)
    raise AssertionError(r)


def test_full_journey():
    with TestClient(appmod.app) as c:
        eng = appmod.engine
        eng.market.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=fake_delta.app))
        eng.market.base = "http://fake"
        now = time.time()
        iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))  # noqa: E731

        # normal entry -> ALLOW, paper fill at fake-Delta book price
        r = c.post("/webhook/tradingview", content=json.dumps(
            {"symbol": "BTCUSD", "side": "buy", "qty": 100, "trigger_time": iso(now - 1), "order_id": "a",
             "prev_position": "flat", "prev_position_size": 0, "position": "long", "position_size": 100}))
        assert r.status_code == 200
        rec = wait(c, r.json()["id"])
        assert rec["decision"]["verdict"] == "ALLOW" and rec["status"] == "executed"
        assert c.get("/api/account/BTCUSD").json()["position"]["size"] == 100

        # Ravi from the other side: lost SELL; Delta long 100 but strategy thinks flat and sends BUY 100
        r = c.post("/webhook/tradingview", content=json.dumps(
            {"symbol": "BTCUSD", "side": "buy", "qty": 100, "trigger_time": iso(time.time() - 1), "order_id": "b",
             "prev_position": "flat", "prev_position_size": 0, "position": "long", "position_size": 100}))
        rec = wait(c, r.json()["id"])
        assert rec["decision"]["verdict"] == "ASK" and rec["decision"]["recommended"] == "skip"
        r2 = c.post(f"/api/alerts/{rec['alert']['id']}/resolve", json={"choice": "skip"})
        assert r2.json()["status"] == "skipped"
        assert c.get("/api/account/BTCUSD").json()["position"]["size"] == 100

        # re-check obeys new limits
        c.post("/api/settings", json={"block_wrong_way": True})
        assert c.post(f"/api/alerts/{rec['alert']['id']}/recheck").json()["decision"]["verdict"] == "BLOCK"
        c.post("/api/settings", json={"block_wrong_way": False})

        # garbage -> 400, webhook secret not set -> open
        assert c.post("/webhook/tradingview", content="hello").status_code == 400

        st = c.get("/api/stats").json()
        assert st["by_verdict"]["ALLOW"] == 1 and st["by_verdict"]["ASK"] == 1
        assert c.get("/api/market/BTCUSD").json()["curve"]
        b = c.post("/api/benchmark", json={"n": 200, "fault_rate": 0.2, "seed": 1, "symbol": "BTCUSD"}).json()
        assert b["caught_pct"] >= 95 and b["false_block_pct"] < 2
        v = c.post("/api/value", json={"symbol": "BTCUSD"}).json()
        assert v["extra_fee_revenue_usd"] > 0 and v["inputs"]["avg_order_usd"] > 0
