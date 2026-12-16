"""Decision (fixed rules, never the AI alone) + plain-language explanation (template, optional LLM rewrite)."""
from __future__ import annotations

import asyncio
import json
import re

import httpx

from .config import ENV
from .gates.common import SEVERITY_ORDER
from .gates.position_gate import fmt_pos

WEIGHT = {"pass": 0, "info": 3, "ask": 22, "error": 30, "block": 50}


def decide(gates: list[dict], alert: dict, settings) -> dict:
    flagged = []
    for g in gates:
        for c in g["checks"]:
            if c["severity"] in ("ask", "block", "error"):
                flagged.append({**c, "gate": g["gate"], "gate_title": g["title"]})
    sev = {c["severity"] for c in flagged}
    if "block" in sev:
        verdict = "BLOCK"
    elif "error" in sev:
        verdict = "BLOCK" if settings.block_when_data_missing else "ASK"
    elif "ask" in sev:
        verdict = "ASK"
    else:
        verdict = "ALLOW"
    flagged.sort(key=lambda c: -SEVERITY_ORDER[c["severity"]])
    score = min(100, sum(WEIGHT[c["severity"]] for g in gates for c in g["checks"]))
    if verdict == "ALLOW":
        score = min(score, 25)

    pos = next((g for g in gates if g["gate"] == "position"), {"facts": {}})["facts"]
    mkt = next((g for g in gates if g["gate"] == "market"), {"facts": {}})["facts"]
    alg = next((g for g in gates if g["gate"] == "alert"), {"facts": {}})["facts"]
    options = [{"key": "original", "side": alert["side"], "size": alert["qty"], "reduce_only": False,
                "label": f"Send as is: {alert['side'].upper()} {alert['qty']}"}]
    corrected = None
    sug = pos.get("suggestion")
    if sug and sug["action"] == "resize":
        corrected = {"key": "corrected", "side": sug["side"], "size": sug["size"], "reduce_only": sug["reduce_only"],
                     "label": sug["text"], "why": "position"}
    elif not (sug and sug["action"] == "skip"):
        safe = mkt.get("max_safe_size")
        typical = alg.get("typical_qty")
        if safe and 0 < safe < alert["qty"]:
            corrected = {"key": "corrected", "side": alert["side"], "size": int(safe), "reduce_only": False,
                         "label": f"Resize to {int(safe)} contracts (largest size within your slippage limit)",
                         "why": "slippage"}
        elif typical and alg.get("size_ratio", 1) >= settings.size_ask_multiple:
            corrected = {"key": "corrected", "side": alert["side"], "size": int(typical), "reduce_only": False,
                         "label": f"Resize to your usual {int(typical)} contracts", "why": "size"}
    if corrected:
        options.append(corrected)
    options.append({"key": "skip", "label": sug["text"] if sug and sug["action"] == "skip" else "Skip this order"})

    if verdict == "ALLOW":
        recommended = "original"
    elif sug and sug["action"] == "skip":
        recommended = "skip"
    elif corrected and verdict == "ASK":
        recommended = "corrected"
    else:
        recommended = "skip"
    if verdict == "BLOCK":
        options = [o for o in options if o["key"] == "skip"]  # a block cannot be overridden from the alert
    return {"verdict": verdict, "risk_score": score, "reasons": flagged, "options": options,
            "recommended": recommended}


def template_explanation(alert: dict, gates: list[dict], d: dict) -> str:
    order = f"{alert['side'].upper()} {alert['qty']} {alert['symbol']}"
    pos = next(g for g in gates if g["gate"] == "position")["facts"]
    mkt = next(g for g in gates if g["gate"] == "market")["facts"]
    if d["verdict"] == "ALLOW":
        bits = ["the alert is fresh and normal"]
        if pos.get("expected_before") is not None:
            bits.append(f"Delta holds {fmt_pos(pos.get('actual'))} as the strategy expects")
        if mkt.get("cost_margin_pct") is not None:
            bits.append(f"expected slippage is {mkt['cost_margin_pct']:.1f}% of margin")
        return f"Allowed {order}: " + ", ".join(bits) + "."
    head = {"ASK": f"Held {order} for your approval", "BLOCK": f"Blocked {order}"}[d["verdict"]]
    reasons = [r["detail"] for r in d["reasons"][:3]]
    text = f"{head}. " + " ".join(r.rstrip(".") + "." for r in reasons)
    rec = next((o for o in d["options"] if o["key"] == d["recommended"]), None)
    if d["verdict"] == "ASK" and rec:
        text += f" Recommended: {rec['label']}."
    return text


_NUM = re.compile(r"\d+(?:[.,]\d+)?")


async def llm_explanation(alert: dict, gates: list[dict], d: dict, template: str) -> tuple[str, str] | None:
    """Optional: rewrite the template for a trader in <=3 sentences. Guardrail: every number in the output must
    already be in the template/facts, otherwise the LLM text is discarded."""
    if not (ENV.anthropic_key or ENV.openai_key):
        return None
    facts = {"order": f"{alert['side']} {alert['qty']} {alert['symbol']}", "decision": d["verdict"],
             "reasons": [r["detail"] for r in d["reasons"]], "options": [o["label"] for o in d["options"]],
             "recommended": d["recommended"], "draft": template}
    prompt = ("You explain an automated trading safety decision to a retail crypto futures trader on their phone. "
              "Rewrite the draft in at most 3 short plain sentences. Use ONLY facts and numbers given; do not add "
              "advice or new numbers. Start with what happened to the order.\n\n" + json.dumps(facts))
    try:
        async with httpx.AsyncClient(timeout=4.0) as c:
            if ENV.anthropic_key:
                model = ENV.llm_model or "claude-haiku-5-5"
                r = await c.post("https://api.anthropic.com/v1/messages",
                                 headers={"x-api-key": ENV.anthropic_key, "anthropic-version": "2023-06-01"},
                                 json={"model": model, "max_tokens": 200,
                                       "messages": [{"role": "user", "content": prompt}]})
                text = r.json()["content"][0]["text"].strip()
            else:
                model = ENV.llm_model or "gpt-4o-mini"
                r = await c.post(ENV.llm_base_url.rstrip("/") + "/chat/completions",
                                 headers={"Authorization": f"Bearer {ENV.openai_key}"},
                                 json={"model": model, "max_tokens": 200,
                                       "messages": [{"role": "user", "content": prompt}]})
                text = r.json()["choices"][0]["message"]["content"].strip()
    except (httpx.HTTPError, KeyError, IndexError, ValueError, asyncio.TimeoutError):
        return None
    allowed = set(_NUM.findall(json.dumps(facts)))
    if any(n not in allowed for n in _NUM.findall(text)):
        return None  # hallucinated number -> keep the deterministic text
    return text, model
