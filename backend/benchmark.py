"""Replay benchmark: N simulated TradingView alerts with injected faults, run through the *same* gate code
against a live Delta order book snapshot. Measures catch rate, false holds/blocks, latency, and how often the
account ends up out of sync with the strategy - with SignalShield vs. sending every alert blindly."""
from __future__ import annotations

import copy
import time

import numpy as np

from .decide import decide
from .gates.alert_gate import AlertMemory, parse_alert, run_alert_gate
from .gates.market_gate import run_market_gate
from .gates.position_gate import run_position_gate
from .models.anomaly import AnomalyModel

FAULTS = ["lost", "duplicate", "late", "fat_finger"]


def run_benchmark(n, fault_rate, seed, symbol, product, book, ticker, settings, slip_model, include_state=True):
    rng = np.random.default_rng(seed)
    s = copy.deepcopy(settings)
    q = int(s.typical_qty.get(symbol) or 100)
    s.typical_qty = {**s.typical_qty, symbol: q}
    model = AnomalyModel(persist=False, seed=seed)
    mem = AlertMemory()
    strat = 0          # what TradingView's strategy believes
    acct = 0           # real account with SignalShield (trader follows recommendations)
    naive = 0          # real account if every alert is sent blindly
    t = time.time() - n * 1800
    events, lat = [], []
    oid = 0
    counts = {f: 0 for f in FAULTS}
    out_sync_ss = out_sync_naive = 0
    states = [-q, 0, q]
    produced = 0
    while produced < n:
        t += rng.exponential(1800) + 30
        target = int(rng.choice([x for x in states if x != strat]))
        order = target - strat
        side, qty = ("buy" if order > 0 else "sell"), abs(order)
        oid += 1
        fault = None
        if rng.random() < fault_rate:
            fault = str(rng.choice(FAULTS))
            counts[fault] += 1
        prev = strat
        strat = target
        if fault == "lost":
            continue  # never delivered; strategy moved on, account did not
        age = abs(rng.normal(1.2, 0.8))
        if fault == "late":
            age = rng.uniform(60, 600)
        sent_qty = qty
        if fault == "fat_finger":
            sent_qty = int(qty * rng.choice([5, 10, 20, 40]))
        payload = {"symbol": symbol, "side": side, "qty": sent_qty,
                   "trigger_time": t - age, "order_id": f"o{oid}", "strategy": "bench"}
        if include_state:
            payload.update({"prev_position": "flat" if prev == 0 else ("long" if prev > 0 else "short"),
                            "prev_position_size": abs(prev),
                            "position": "flat" if target == 0 else ("long" if target > 0 else "short"),
                            "position_size": abs(target)})
        deliveries = [(t, False)]
        if fault == "duplicate":
            deliveries.append((t + rng.uniform(0.3, 4), True))
        for recv, is_dup in deliveries:
            a = parse_alert(payload, source="benchmark", received_at=recv)
            truth_faulty = bool(is_dup or fault in ("late", "fat_finger") or acct != prev)
            naive_faulty = bool(is_dup or fault in ("late", "fat_finger") or naive != prev)
            t0 = time.perf_counter()
            g1, x = run_alert_gate(a, mem, s, model)
            pos = {"size": acct, "entry_price": book["bids"][0][0] if book["bids"] else 0, "source": "sim"}
            g2 = run_position_gate(a, pos, None, s)
            g3 = run_market_gate(a, product, book, ticker, [], g2["facts"], s, slip_model)
            d = decide([g1, g2, g3], a, s)
            lat.append((time.perf_counter() - t0) * 1000)
            mem.remember(a)
            # what happens to the account
            if d["verdict"] == "ALLOW":
                acct += sent_qty if side == "buy" else -sent_qty
                model.learn(x)
            elif d["verdict"] == "ASK":
                opt = next(o for o in d["options"] if o["key"] == d["recommended"])
                if opt["key"] != "skip":
                    acct += opt["size"] if opt["side"] == "buy" else -opt["size"]
            naive += sent_qty if side == "buy" else -sent_qty
            events.append({"fault": "duplicate" if is_dup else fault, "faulty": truth_faulty,
                           "verdict": d["verdict"], "recommended": d["recommended"]})
            _ = naive_faulty
        out_sync_ss += acct != strat
        out_sync_naive += naive != strat
        produced += 1

    faulty = [e for e in events if e["faulty"]]
    clean = [e for e in events if not e["faulty"]]
    by_type = {}
    for f in ["duplicate", "late", "fat_finger", "after_lost"]:
        sel = [e for e in faulty if (e["fault"] == f) or (f == "after_lost" and e["fault"] in (None, "lost"))]
        if sel:
            by_type[f] = {"n": len(sel), "caught_pct": 100 * sum(e["verdict"] != "ALLOW" for e in sel) / len(sel)}
    return {
        "n_signals": n, "n_deliveries": len(events), "fault_rate": fault_rate, "seed": seed, "symbol": symbol,
        "include_state": include_state, "injected": counts,
        "faulty": len(faulty), "clean": len(clean),
        "caught_pct": 100 * sum(e["verdict"] != "ALLOW" for e in faulty) / max(len(faulty), 1),
        "false_hold_pct": 100 * sum(e["verdict"] == "ASK" for e in clean) / max(len(clean), 1),
        "false_block_pct": 100 * sum(e["verdict"] == "BLOCK" for e in clean) / max(len(clean), 1),
        "by_type": by_type,
        "latency_ms_avg": float(np.mean(lat)) if lat else 0, "latency_ms_p95": float(np.percentile(lat, 95)) if lat else 0,
        "out_of_sync_pct_with": 100 * out_sync_ss / n, "out_of_sync_pct_without": 100 * out_sync_naive / n,
        "final_position": {"strategy": strat, "with_signalshield": acct, "without": naive},
    }
