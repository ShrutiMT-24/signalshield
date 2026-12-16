"""Gate 2 - Position check: does what TradingView thinks you hold match what Delta really holds?"""
from __future__ import annotations

import time

from .common import check, gate_result


def fmt_pos(size: float | None) -> str:
    if size is None:
        return "unknown"
    if size == 0:
        return "flat"
    return f"{'long' if size > 0 else 'short'} {abs(int(size))}"


def _sign(x: float) -> int:
    return (x > 0) - (x < 0)


def run_position_gate(a: dict, position: dict | Exception, ledger_expected: float | None, settings) -> dict:
    t0 = time.perf_counter()
    signed_order = a["qty"] if a["side"] == "buy" else -a["qty"]
    checks: list[dict] = []

    if isinstance(position, Exception) or position is None:
        checks.append(check("Delta position", "error", f"Could not read position from Delta: {position}"))
        return gate_result("position", "Position check", checks, {"signed_order": signed_order},
                           (time.perf_counter() - t0) * 1000)

    actual = int(position["size"])
    if a["prev_position"] is not None:
        expected, src = a["prev_position"], "TradingView strategy state in the alert"
    elif a["target_position"] is not None:
        expected, src = a["target_position"] - signed_order, "TradingView target position in the alert"
    elif ledger_expected is not None:
        expected, src = ledger_expected, "SignalShield's record of earlier alerts"
    else:
        expected, src = None, None

    target = a["target_position"] if a["target_position"] is not None else (
        expected + signed_order if expected is not None else None)
    result_if_sent = actual + signed_order
    facts = {"actual": actual, "expected_before": expected, "expected_source": src, "target": target,
             "result_if_sent": result_if_sent, "signed_order": signed_order,
             "entry_price": position.get("entry_price"), "liquidation_price": position.get("liquidation_price"),
             "position_source": position.get("source")}

    if expected is None:
        checks.append(check("Strategy vs Delta", "info",
                            f"Delta holds {fmt_pos(actual)}. Alert carries no strategy state, so it cannot be "
                            "compared (add prev_position fields to the alert)", value=fmt_pos(actual)))
        facts["suggestion"] = None
        return gate_result("position", "Position check", checks, facts, (time.perf_counter() - t0) * 1000)

    if int(round(expected)) == actual:
        checks.append(check("Strategy vs Delta", "pass",
                            f"Delta holds {fmt_pos(actual)}, as the strategy expects", value=fmt_pos(actual)))
        checks.append(check("Result of this order", "pass",
                            f"After the order: {fmt_pos(result_if_sent)} (strategy wants {fmt_pos(target)})",
                            value=fmt_pos(result_if_sent)))
        facts["suggestion"] = None
        return gate_result("position", "Position check", checks, facts, (time.perf_counter() - t0) * 1000)

    # Mismatch - an earlier alert was lost, doubled or filled differently.
    wrong_way = (target == 0 and result_if_sent != 0) or (
        result_if_sent != 0 and target is not None and _sign(result_if_sent) != _sign(target))
    over = (target is not None and _sign(result_if_sent) == _sign(target) and abs(result_if_sent) > abs(target))
    checks.append(check("Strategy vs Delta", "ask",
                        f"TradingView thinks you are {fmt_pos(expected)}, Delta really holds {fmt_pos(actual)}",
                        value=f"{fmt_pos(expected)} vs {fmt_pos(actual)}"))
    if wrong_way:
        sev = "block" if settings.block_wrong_way else "ask"
        what = "open a new " + ("short" if result_if_sent < 0 else "long") if target == 0 else "flip you the wrong way"
        checks.append(check("Result of this order", sev,
                            f"Sending it would {what}: {fmt_pos(result_if_sent)} instead of {fmt_pos(target)}",
                            value=fmt_pos(result_if_sent), threshold=fmt_pos(target)))
    elif over:
        checks.append(check("Result of this order", "block" if settings.block_wrong_way else "ask",
                            f"Sending it would leave {fmt_pos(result_if_sent)}, more than the "
                            f"{fmt_pos(target)} the strategy wants", value=fmt_pos(result_if_sent),
                            threshold=fmt_pos(target)))
    else:
        checks.append(check("Result of this order", "ask",
                            f"Sending it would leave {fmt_pos(result_if_sent)}; strategy wants {fmt_pos(target)}",
                            value=fmt_pos(result_if_sent), threshold=fmt_pos(target)))

    corrected = int(target - actual) if target is not None else None
    if corrected == 0:
        facts["suggestion"] = {"action": "skip", "text": f"Skip: you are already {fmt_pos(actual)}, which is "
                                                         f"where the strategy wants to be"}
    elif corrected is not None:
        side = "buy" if corrected > 0 else "sell"
        reduce_only = target == 0 or (_sign(target) == _sign(actual) and abs(target) < abs(actual))
        facts["suggestion"] = {"action": "resize", "side": side, "size": abs(corrected), "reduce_only": reduce_only,
                               "text": f"Send {side.upper()} {abs(corrected)} instead, to reach {fmt_pos(target)}"}
    else:
        facts["suggestion"] = None
    facts["wrong_way"] = wrong_way
    facts["over_exposed"] = over
    return gate_result("position", "Position check", checks, facts, (time.perf_counter() - t0) * 1000)
