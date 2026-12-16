"""Gate 1 - Alert check: repeat? too old? odd size? (rules + Isolation Forest)."""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from datetime import datetime, timezone

from ..models.anomaly import AnomalyModel, features
from .common import check, gate_result


class AlertError(ValueError):
    pass


def _parse_time(v) -> float | None:
    if v is None or v == "" or (isinstance(v, str) and v.startswith("{{")):
        return None
    if isinstance(v, (int, float)) or (isinstance(v, str) and v.replace(".", "", 1).isdigit()):
        x = float(v)
        return x / 1000 if x > 1e11 else x
    s = str(v).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def normalize_symbol(s: str) -> str:
    s = str(s).strip().upper()
    if ":" in s:
        s = s.split(":", 1)[1]
    if s.endswith(".P"):
        s = s[:-2]
    return s


def _signed(pos: str | None, size) -> float | None:
    if pos is None:
        return None
    p = str(pos).strip().lower()
    if p.startswith("{{"):
        return None
    try:
        sz = abs(float(size)) if size not in (None, "") else None
    except ValueError:
        sz = None
    if p == "flat":
        return 0.0
    if sz is None:
        return None
    if p == "long":
        return sz
    if p == "short":
        return -sz
    return None


def parse_alert(raw: str | dict, source: str = "webhook", received_at: float | None = None) -> dict:
    """Accepts Delta's Trading Bot message format plus optional TradingView strategy fields.

    Delta format : {"symbol":"{{ticker}}","side":"{{strategy.order.action}}","qty":{{strategy.order.contracts}},
                    "trigger_time":"{{timenow}}"}
    Optional     : "prev_position":"{{strategy.prev_market_position}}",
                   "prev_position_size":{{strategy.prev_market_position_size}},
                   "position":"{{strategy.market_position}}", "position_size":{{strategy.market_position_size}},
                   "order_id":"{{strategy.order.id}}", "strategy":"my-strat", "leverage":10, "passphrase":"..."
    """
    received_at = received_at or time.time()
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            raise AlertError(f"alert is not valid JSON: {e.msg}") from e
    else:
        data = dict(raw)
    if not isinstance(data, dict):
        raise AlertError("alert must be a JSON object")
    missing = [k for k in ("symbol", "side", "qty") if k not in data]
    if missing:
        raise AlertError(f"alert is missing {', '.join(missing)}")
    side = str(data["side"]).strip().lower()
    side = {"long": "buy", "short": "sell"}.get(side, side)
    if side not in ("buy", "sell"):
        raise AlertError(f"side must be buy or sell, got {data['side']!r}")
    try:
        qty = float(data["qty"])
    except (TypeError, ValueError) as e:
        raise AlertError(f"qty must be a number, got {data['qty']!r}") from e
    if qty <= 0:
        raise AlertError("qty must be positive")
    trig_raw = data.get("trigger_time")
    a = {
        "id": uuid.uuid4().hex[:12],
        "received_at": received_at,
        "source": source,
        "raw": data,
        "symbol": normalize_symbol(data["symbol"]),
        "side": side,
        "qty": int(round(qty)),
        "trigger_time_raw": trig_raw,
        "trigger_time": _parse_time(trig_raw),
        "order_id": data.get("order_id"),
        "strategy": str(data.get("strategy") or "default"),
        "prev_position": _signed(data.get("prev_position"), data.get("prev_position_size")),
        "target_position": _signed(data.get("position"), data.get("position_size")),
        "leverage": float(data["leverage"]) if str(data.get("leverage", "")).replace(".", "", 1).isdigit() else None,
    }
    fp_src = json.dumps([a["symbol"], a["side"], a["qty"], str(trig_raw), str(a["order_id"]), a["strategy"]])
    a["fingerprint"] = hashlib.sha1(fp_src.encode()).hexdigest()[:16]
    return a


class AlertMemory:
    """Recent alert stream per strategy+symbol, used for duplicate / rhythm checks."""

    def __init__(self):
        self.recent: list[dict] = []  # {fp, symbol, strategy, side, qty, t}

    def last(self, a: dict) -> dict | None:
        for r in reversed(self.recent):
            if r["symbol"] == a["symbol"] and r["strategy"] == a["strategy"] and r["id"] != a["id"] \
                    and r["t"] <= a["received_at"]:
                return r
        return None

    def remember(self, a: dict) -> None:
        self.recent.append({"fp": a["fingerprint"], "symbol": a["symbol"], "strategy": a["strategy"],
                            "side": a["side"], "qty": a["qty"], "t": a["received_at"], "id": a["id"]})
        self.recent = self.recent[-2000:]


def run_alert_gate(a: dict, mem: AlertMemory, settings, model: AnomalyModel) -> tuple[dict, list[float]]:
    t0 = time.perf_counter()
    now = a["received_at"]
    checks = []

    # 1. exact duplicate
    dup = next((r for r in reversed(mem.recent)
                if r["fp"] == a["fingerprint"] and r["id"] != a["id"] and 0 <= now - r["t"] <= settings.duplicate_window_s), None)
    if dup and a["trigger_time"] is not None:
        checks.append(check("Duplicate", "block",
                            f"Identical alert (same signal time) already received {now - dup['t']:.0f}s ago",
                            value=f"{now - dup['t']:.0f}s ago", duplicate_of=dup["id"]))
    else:
        near = next((r for r in reversed(mem.recent)
                     if r["id"] != a["id"] and r["symbol"] == a["symbol"] and r["strategy"] == a["strategy"]
                     and r["side"] == a["side"] and r["qty"] == a["qty"] and 0 <= now - r["t"] <= settings.near_duplicate_s), None)
        if near:
            checks.append(check("Duplicate", "ask",
                                f"Same side and size {now - near['t']:.1f}s after the previous alert - possible double fire",
                                value=f"{now - near['t']:.1f}s", threshold=f"{settings.near_duplicate_s}s"))
        else:
            checks.append(check("Duplicate", "pass", "Not seen before"))

    # 2. staleness
    age = None if a["trigger_time"] is None else now - a["trigger_time"]
    if age is None:
        checks.append(check("Freshness", "info", "No trigger_time in alert, so its age cannot be verified"))
    elif age < -5:
        checks.append(check("Freshness", "ask", f"Signal time is {-age:.0f}s in the future - clock problem",
                            value=f"{age:.0f}s"))
    elif age > settings.stale_block_s:
        checks.append(check("Freshness", "block", f"Signal fired {age:.0f}s ago - far too old to trade on",
                            value=f"{age:.0f}s", threshold=f"{settings.stale_block_s}s"))
    elif age > settings.stale_ask_s:
        checks.append(check("Freshness", "ask", f"Signal fired {age:.0f}s ago - late delivery",
                            value=f"{age:.0f}s", threshold=f"{settings.stale_ask_s}s"))
    else:
        checks.append(check("Freshness", "pass", f"Arrived {max(age, 0):.1f}s after the signal",
                            value=f"{max(age, 0):.1f}s", threshold=f"{settings.stale_ask_s}s"))

    # 3. size vs typical
    typical = float(settings.typical_qty.get(a["symbol"]) or 0)
    if typical <= 0:
        sizes = sorted(r["qty"] for r in mem.recent if r["symbol"] == a["symbol"]) or [a["qty"]]
        typical = float(sizes[len(sizes) // 2])
    ratio = a["qty"] / typical
    if ratio >= settings.size_block_multiple:
        checks.append(check("Size", "block", f"{a['qty']} contracts is {ratio:.1f}x your usual {typical:.0f}",
                            value=f"{ratio:.1f}x", threshold=f"{settings.size_block_multiple}x"))
    elif ratio >= settings.size_ask_multiple:
        checks.append(check("Size", "ask", f"{a['qty']} contracts is {ratio:.1f}x your usual {typical:.0f}",
                            value=f"{ratio:.1f}x", threshold=f"{settings.size_ask_multiple}x"))
    else:
        checks.append(check("Size", "pass", f"{a['qty']} contracts ({ratio:.2f}x usual)", value=f"{ratio:.2f}x",
                            threshold=f"{settings.size_ask_multiple}x"))

    # 4. AI: Isolation Forest on the alert-stream pattern
    prev = mem.last(a)
    gap = None if prev is None else now - prev["t"]
    same = None if prev is None else prev["side"] == a["side"]
    x = features(a["qty"], typical, gap, same, age, a["trigger_time"] or now)
    s = model.score(x)
    sev = "ask" if s["score"] >= settings.anomaly_ask_score else "pass"
    checks.append(check("Anomaly model", sev,
                        (f"Unusual alert: stranger than {s['score'] * 100:.1f}% of normal alerts; "
                         f"main driver: {s['top_feature_text']}") if sev == "ask"
                        else f"Looks normal ({s['score'] * 100:.0f}th percentile)",
                        value=s["score"], threshold=settings.anomaly_ask_score, model=s))

    facts = {"age_s": age, "typical_qty": typical, "size_ratio": ratio, "anomaly": s,
             "prev_alert_gap_s": gap, "same_side_as_prev": same}
    return gate_result("alert", "Alert check", checks, facts, (time.perf_counter() - t0) * 1000), x
