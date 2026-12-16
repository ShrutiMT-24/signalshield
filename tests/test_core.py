import copy
import hashlib
import hmac
import time

import pytest

from backend.config import RiskSettings
from backend.decide import decide
from backend.delta_client import DeltaAccount, normalize_book
from backend.gates.alert_gate import AlertError, AlertMemory, parse_alert, run_alert_gate
from backend.gates.market_gate import liquidation_price, run_market_gate, walk_book
from backend.gates.position_gate import run_position_gate
from backend.models.anomaly import AnomalyModel
from backend.models.slippage import SlippageModel

S = RiskSettings()
MODEL = AnomalyModel(persist=False)
SLIP = SlippageModel(data_path="/nonexistent")
SLIP.p50 = SLIP.p90 = None
PRODUCT = {"id": 27, "symbol": "BTCUSD", "contract_value": 0.001, "contract_type": "perpetual_futures",
           "maintenance_margin_pct": 0.5, "taker_rate": 0.0005, "underlying": "BTC"}
BOOK = {"bids": [(95000 - i * 0.5, 500) for i in range(40)], "asks": [(95000.5 + i * 0.5, 500) for i in range(40)]}
TICK = {"mark_price": 95000.25}


def alert(**kw):
    base = {"symbol": "BTCUSD", "side": "buy", "qty": 100, "trigger_time": time.time() - 1,
            "prev_position": "flat", "prev_position_size": 0, "position": "long", "position_size": 100}
    base.update(kw)
    return parse_alert(base)


def test_parse_delta_format_and_tradingview_symbol():
    a = parse_alert('{"symbol":"DELTAIN:BTCUSD.P","side":"BUY","qty":100,"trigger_time":"2026-12-17T10:45:00Z"}')
    assert a["symbol"] == "BTCUSD" and a["side"] == "buy" and a["qty"] == 100
    assert a["trigger_time"] == pytest.approx(1797504300.0)
    assert a["prev_position"] is None


def test_parse_rejects_bad_input():
    for bad in ["not json", '{"symbol":"BTCUSD","side":"buy"}', '{"symbol":"X","side":"hold","qty":1}',
                '{"symbol":"X","side":"buy","qty":-3}']:
        with pytest.raises(AlertError):
            parse_alert(bad)


def test_unfilled_placeholders_are_ignored():
    a = parse_alert({"symbol": "BTCUSD", "side": "sell", "qty": 1, "trigger_time": "{{timenow}}",
                     "prev_position": "{{strategy.prev_market_position}}"})
    assert a["trigger_time"] is None and a["prev_position"] is None


def test_duplicate_is_blocked():
    mem = AlertMemory()
    a = alert(order_id="o1", trigger_time="2026-12-17T10:45:00Z")
    mem.remember(a)
    b = parse_alert(a["raw"], received_at=a["received_at"] + 2)
    g, _ = run_alert_gate(b, mem, S, MODEL)
    assert g["worst"] == "block" and "Identical" in g["checks"][0]["detail"]


def test_stale_and_fat_finger():
    g, _ = run_alert_gate(alert(trigger_time=time.time() - 400), AlertMemory(), S, MODEL)
    assert any(c["name"] == "Freshness" and c["severity"] == "block" for c in g["checks"])
    g, _ = run_alert_gate(alert(qty=2000), AlertMemory(), S, MODEL)
    assert any(c["name"] == "Size" and c["severity"] == "block" for c in g["checks"])
    g, _ = run_alert_gate(alert(qty=100), AlertMemory(), S, MODEL)
    assert g["worst"] in ("pass", "info")


def test_ravi_lost_buy_is_held_with_skip():
    a = alert(side="sell", prev_position="long", prev_position_size=100, position="flat", position_size=0)
    g = run_position_gate(a, {"size": 0, "entry_price": 0, "source": "t"}, None, S)
    assert g["status"] == "warn" and g["facts"]["wrong_way"]
    assert g["facts"]["suggestion"]["action"] == "skip"
    s2 = copy.deepcopy(S)
    s2.block_wrong_way = True
    assert run_position_gate(a, {"size": 0, "entry_price": 0}, None, s2)["status"] == "fail"


def test_position_mismatch_suggests_resize():
    # strategy flat -> long 100, but Delta already long 40 (partial earlier fill) => buy 60 instead
    g = run_position_gate(alert(), {"size": 40, "entry_price": 95000}, None, S)
    sug = g["facts"]["suggestion"]
    assert sug["action"] == "resize" and sug["side"] == "buy" and sug["size"] == 60


def test_ledger_used_when_alert_has_no_state():
    a = parse_alert({"symbol": "BTCUSD", "side": "buy", "qty": 100})
    assert run_position_gate(a, {"size": 0}, 0, S)["status"] == "pass"
    assert run_position_gate(a, {"size": 100}, 0, S)["status"] == "warn"


def test_walk_book_math():
    w = walk_book(BOOK, "buy", 750)
    assert w["filled"] == 750 and w["levels"] == 2
    assert w["vwap"] == pytest.approx((500 * 95000.5 + 250 * 95001.0) / 750)
    assert walk_book(BOOK, "sell", 10 ** 6)["unfilled"] > 0


def test_liquidation_formula_and_high_leverage_block():
    assert liquidation_price(100, 1, 10, 0.005) == pytest.approx(90.5)
    assert liquidation_price(100, -1, 10, 0.005) == pytest.approx(109.5)
    a = alert(leverage=50)
    pos = run_position_gate(a, {"size": 0}, None, S)["facts"]
    g = run_market_gate(a, PRODUCT, BOOK, TICK, [], pos, S, SLIP)
    assert any(c["name"] == "Liquidation buffer" and c["severity"] == "block" for c in g["checks"])
    g = run_market_gate(alert(), PRODUCT, BOOK, TICK, [], pos, S, SLIP)
    assert g["status"] == "pass"


def test_thin_book_is_blocked_and_resize_offered():
    a = alert(qty=50000)
    pos = run_position_gate(a, {"size": 0}, None, S)["facts"]
    g = run_market_gate(a, PRODUCT, BOOK, TICK, [], pos, S, SLIP)
    assert g["status"] == "fail" and g["facts"]["max_safe_size"] is not None


def test_decision_rules():
    a = alert()
    g1, _ = run_alert_gate(a, AlertMemory(), S, MODEL)
    g2 = run_position_gate(a, {"size": 0}, None, S)
    g3 = run_market_gate(a, PRODUCT, BOOK, TICK, [], g2["facts"], S, SLIP)
    assert decide([g1, g2, g3], a, S)["verdict"] == "ALLOW"
    g2e = run_position_gate(a, RuntimeError("timeout"), None, S)
    d = decide([g1, g2e, g3], a, S)
    assert d["verdict"] == "ASK"  # fail safe: never auto-send without position data
    s2 = copy.deepcopy(S)
    s2.block_when_data_missing = True
    assert decide([g1, g2e, g3], a, s2)["verdict"] == "BLOCK"


def test_signature_matches_delta_spec():
    acct = DeltaAccount("https://x", "k", "secret", send_orders=False)
    h, qs, body = acct.sign("POST", "/v2/orders", None, {"product_id": 27, "size": 1})
    msg = "POST" + h["timestamp"] + "/v2/orders" + "" + '{"product_id":27,"size":1}'
    assert h["signature"] == hmac.new(b"secret", msg.encode(), hashlib.sha256).hexdigest()
    h, qs, _ = acct.sign("GET", "/v2/positions/margined", {"product_ids": "27"}, None)
    assert qs == "?product_ids=27" and h["User-Agent"]


def test_normalize_book_sorts():
    b = normalize_book({"buy": [{"price": "1", "size": 2}, {"price": "3", "size": 1}],
                        "sell": [{"price": "9", "size": 1}, {"price": "5", "size": 0}, {"price": "4", "size": 1}]})
    assert b["bids"][0][0] == 3 and b["asks"] == [(4.0, 1.0), (9.0, 1.0)]
