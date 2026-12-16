"""Shared types for gates. Each check has a severity: pass | info | ask | block | error."""
from __future__ import annotations

SEVERITY_ORDER = {"pass": 0, "info": 1, "ask": 2, "error": 3, "block": 4}


def check(name: str, severity: str, detail: str, value=None, threshold=None, **extra) -> dict:
    d = {"name": name, "severity": severity, "detail": detail}
    if value is not None:
        d["value"] = value
    if threshold is not None:
        d["threshold"] = threshold
    d.update(extra)
    return d


def gate_result(gate: str, title: str, checks: list[dict], facts: dict | None = None, ms: float = 0.0) -> dict:
    worst = max((c["severity"] for c in checks), key=lambda s: SEVERITY_ORDER[s], default="pass")
    status = {"pass": "pass", "info": "pass", "ask": "warn", "error": "error", "block": "fail"}[worst]
    return {"gate": gate, "title": title, "status": status, "worst": worst, "checks": checks,
            "facts": facts or {}, "ms": round(ms, 2)}
