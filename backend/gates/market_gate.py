"""Gate 3 - Market check: slippage during the delay, spread, depth, and distance to liquidation."""
from __future__ import annotations

import math
import time

import numpy as np

from ..models.slippage import SlippageModel, book_features, walk_book  # noqa: F401  (walk_book re-exported)
from .common import check, gate_result


def candle_stats(candles: list[dict], mark: float, side: str, trigger_time: float | None, now: float) -> dict:
    vol_bps, adverse_ret, drift_bps, signal_price = 8.0, 0.0, None, None
    if candles and len(candles) >= 3:
        closes = np.array([c["close"] for c in candles[-31:] if c["close"] > 0])
        if len(closes) >= 3:
            vol_bps = float(np.std(np.diff(np.log(closes))) * 1e4)
        last_close = candles[-2]["close"] if len(candles) >= 2 else candles[-1]["close"]
        if last_close and mark:
            r = (mark / last_close - 1) * 1e4
            adverse_ret = r if side == "buy" else -r
        if trigger_time is not None and now - trigger_time > 2:
            c = next((c for c in reversed(candles) if c["time"] <= trigger_time), None)
            if c and c["close"] and mark:
                # price at signal: interpolate inside the 1m candle
                frac = min(max((trigger_time - c["time"]) / 60.0, 0), 1)
                signal_price = c["open"] + (c["close"] - c["open"]) * frac
                d = (mark / signal_price - 1) * 1e4
                drift_bps = d if side == "buy" else -d
    return {"vol_bps": vol_bps, "adverse_ret_bps": adverse_ret, "drift_bps": drift_bps, "signal_price": signal_price}


def liquidation_price(entry: float, side_sign: int, leverage: float, mmr: float) -> float:
    """Isolated-margin approximation: liq = entry*(1 - 1/L + mmr) for longs, entry*(1 + 1/L - mmr) for shorts."""
    if side_sign > 0:
        return entry * (1 - 1 / leverage + mmr)
    return entry * (1 + 1 / leverage - mmr)


def max_safe_size(book, side, qty, cs, horizon, leverage, limit_pct, model) -> int:
    lo, hi, best = 1, int(qty), 0
    while lo <= hi:
        mid = (lo + hi) // 2
        f = book_features(book, side, mid, cs["vol_bps"], cs["adverse_ret_bps"], horizon)
        cost = model.predict(f)["p90_bps"] + max(cs["drift_bps"] or 0, 0)
        if cost / 100 * leverage <= limit_pct and walk_book(book, side, mid)["unfilled"] <= 0:
            best, lo = mid, mid + 1
        else:
            hi = mid - 1
    return best


def run_market_gate(a: dict, product, book, ticker, candles, pos_facts: dict, settings, model: SlippageModel) -> dict:
    t0 = time.perf_counter()
    checks: list[dict] = []
    errs = [(n, x) for n, x in (("product", product), ("order book", book), ("ticker", ticker)) if isinstance(x, Exception)]
    if errs:
        for n, x in errs:
            checks.append(check("Market data", "error", f"Could not read {n} from Delta: {x}"))
        return gate_result("market", "Market check", checks, {}, (time.perf_counter() - t0) * 1000)
    if isinstance(candles, Exception):
        candles = []

    side, qty = a["side"], a["qty"]
    lev = float(a.get("leverage") or settings.leverage)
    mark = ticker["mark_price"] or 0.0
    now = a["received_at"]
    w = walk_book(book, side, qty)
    cs = candle_stats(candles, mark or w["mid"], side, a["trigger_time"], now)
    f = book_features(book, side, qty, cs["vol_bps"], cs["adverse_ret_bps"], settings.delay_horizon_s)
    fc = model.predict(f)
    cv = product["contract_value"]
    px = w["vwap"] or w["mid"] or mark
    notional = qty * cv * px
    margin = notional / lev if lev else notional

    # Depth / fill
    if w["unfilled"] > 0:
        checks.append(check("Order book depth", "block",
                            f"Book can only fill {w['filled']:.0f} of {qty} contracts", value=f"{w['filled']:.0f}/{qty}"))
    else:
        checks.append(check("Order book depth", "pass",
                            f"Fills across {w['levels']} price level(s), average {w['vwap']:,.2f}",
                            value=f"{w['levels']} levels"))

    # Spread
    sp = w["spread_bps"] or 0.0
    checks.append(check("Spread", "ask" if sp > settings.max_spread_bps else "pass",
                        f"Bid-ask spread {sp:.1f} bps" + (" - market is thin" if sp > settings.max_spread_bps else ""),
                        value=f"{sp:.1f} bps", threshold=f"{settings.max_spread_bps:.0f} bps"))

    # Price drift since the signal fired (cost already incurred by the delay)
    drift = cs["drift_bps"]
    if drift is not None:
        checks.append(check("Move since signal", "info" if drift > 5 else "pass",
                            f"Price moved {abs(drift) / 100:.2f}% {'against' if drift > 0 else 'in favour of'} the "
                            f"signal since it fired", value=f"{drift:+.1f} bps"))

    # Slippage forecast -> % of margin
    cost_bps = fc["p90_bps"] + max(drift or 0, 0)
    cost_margin_pct = cost_bps / 100 * lev
    sev = "block" if cost_margin_pct >= settings.slip_margin_block_pct else (
        "ask" if cost_margin_pct >= settings.slip_margin_ask_pct else "pass")
    checks.append(check("Slippage forecast", sev,
                        f"Expected cost up to {cost_bps / 100:.2f}% of price (p90, next {settings.delay_horizon_s}s) "
                        f"= {cost_margin_pct:.1f}% of margin at {lev:g}x",
                        value=f"{cost_margin_pct:.1f}% of margin", threshold=f"{settings.slip_margin_ask_pct}%",
                        forecast=fc))

    # Mark vs fill (Delta liquidates on mark price)
    if mark and w["vwap"]:
        dev = abs(w["vwap"] - mark) / mark * 100
        checks.append(check("Fill vs mark price", "ask" if dev > 1.0 else "pass",
                            f"Average fill {dev:.2f}% away from mark price {mark:,.2f}", value=f"{dev:.2f}%",
                            threshold="1%"))

    # Liquidation buffer (only when the order adds exposure)
    actual = pos_facts.get("actual")
    result = pos_facts.get("result_if_sent")
    liq = dist = None
    if actual is not None and result is not None and abs(result) > 0 and (
            abs(result) > abs(actual) or (actual != 0 and (result > 0) != (actual > 0))):
        mmr = product.get("maintenance_margin_pct", 0.5) / 100
        exp_fill = px * (1 + fc["p90_bps"] / 1e4) if side == "buy" else px * (1 - fc["p90_bps"] / 1e4)
        if actual != 0 and (actual > 0) == (result > 0) and pos_facts.get("entry_price"):
            entry = (pos_facts["entry_price"] * abs(actual) + exp_fill * qty) / abs(result)
        else:
            entry = exp_fill
        liq = liquidation_price(entry, 1 if result > 0 else -1, lev, mmr)
        ref = mark or exp_fill
        dist = abs(ref - liq) / ref * 100
        checks.append(check("Liquidation buffer", "block" if dist < settings.liq_buffer_pct else "pass",
                            f"After this order, liquidation at ~{liq:,.2f}, {dist:.2f}% from the mark price",
                            value=f"{dist:.2f}%", threshold=f"{settings.liq_buffer_pct}%"))
    else:
        checks.append(check("Liquidation buffer", "pass", "Order reduces exposure - no new liquidation risk"))

    safe = None
    if sev != "pass" or w["unfilled"] > 0:
        safe = max_safe_size(book, side, qty, cs, settings.delay_horizon_s, lev, settings.slip_margin_ask_pct, model)

    facts = {
        "mark_price": mark, "mid": w["mid"], "vwap": w["vwap"], "best_bid": w["best_bid"], "best_ask": w["best_ask"],
        "spread_bps": sp, "walk_slippage_bps": w["slippage_bps"], "levels": w["levels"], "unfilled": w["unfilled"],
        "forecast": fc, "features": f, "vol_1m_bps": cs["vol_bps"], "drift_since_signal_bps": drift,
        "signal_price": cs["signal_price"], "cost_bps": cost_bps, "cost_margin_pct": cost_margin_pct,
        "leverage": lev, "notional_usd": notional, "margin_usd": margin,
        "cost_usd": notional * cost_bps / 1e4, "liq_price": liq, "liq_distance_pct": dist,
        "max_safe_size": safe, "contract_value": cv, "underlying": product.get("underlying"),
        "taker_rate": product.get("taker_rate"),
    }
    return gate_result("market", "Market check", checks, facts, (time.perf_counter() - t0) * 1000)
