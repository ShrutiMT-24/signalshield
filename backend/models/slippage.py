"""Gate 3 AI: forecast the execution cost of a market order over the next few seconds.

Training data: Delta L2 order books recorded by the built-in collector (data/books.jsonl).
For each snapshot t and order size Q we compute features at t and the *realised* adverse cost of walking
the book at t+h (h = 5..15 s) relative to the mid at t. LightGBM learns p50 and p90 (quantile) of that cost.

Before enough data is recorded, a transparent heuristic is used and the UI says so.
"""
from __future__ import annotations

import json
import math
import threading
import time
from pathlib import Path

import numpy as np

from ..config import DATA_DIR

FEATS = ["spread_bps", "walk_bps", "depth_ratio", "adverse_imbalance", "vol_bps", "adverse_ret_bps", "horizon_s"]
MIN_SAMPLES = 400


def walk_book(book: dict, side: str, size: float) -> dict:
    """Walk Delta's L2 book for a market order of `size` contracts."""
    levels = book["asks"] if side == "buy" else book["bids"]
    bb = book["bids"][0][0] if book["bids"] else None
    ba = book["asks"][0][0] if book["asks"] else None
    mid = (bb + ba) / 2 if bb and ba else (bb or ba or 0.0)
    rem, cost, used, worst = float(size), 0.0, 0, None
    for price, sz in levels:
        if rem <= 0:
            break
        take = min(rem, sz)
        cost += take * price
        rem -= take
        used += 1
        worst = price
    filled = size - rem
    vwap = cost / filled if filled > 0 else None
    slip = 0.0
    if vwap and mid:
        slip = ((vwap - mid) / mid if side == "buy" else (mid - vwap) / mid) * 1e4
    spread = ((ba - bb) / mid * 1e4) if bb and ba and mid else None
    return {"vwap": vwap, "mid": mid, "best_bid": bb, "best_ask": ba, "filled": filled, "unfilled": rem,
            "levels": used, "worst_price": worst, "slippage_bps": slip, "spread_bps": spread}


def depth_within(book: dict, side_key: str, mid: float, bps: float) -> float:
    lim = mid * (1 + bps / 1e4) if side_key == "asks" else mid * (1 - bps / 1e4)
    tot = 0.0
    for p, s in book[side_key]:
        if (side_key == "asks" and p > lim) or (side_key == "bids" and p < lim):
            break
        tot += s
    return tot


def book_features(book: dict, side: str, size: float, vol_bps: float, adverse_ret_bps: float, horizon_s: float) -> dict:
    w = walk_book(book, side, size)
    mid = w["mid"] or 1.0
    ask25 = depth_within(book, "asks", mid, 25)
    bid25 = depth_within(book, "bids", mid, 25)
    own = ask25 if side == "buy" else bid25
    imb = (bid25 - ask25) / (bid25 + ask25) if (bid25 + ask25) > 0 else 0.0
    return {
        "spread_bps": w["spread_bps"] or 0.0,
        "walk_bps": w["slippage_bps"] if w["unfilled"] <= 0 else 500.0,
        "depth_ratio": size / own if own > 0 else 50.0,
        "adverse_imbalance": imb if side == "buy" else -imb,
        "vol_bps": vol_bps,
        "adverse_ret_bps": adverse_ret_bps,
        "horizon_s": horizon_s,
    }


def heuristic(f: dict) -> tuple[float, float]:
    drift = 1.2816 * f["vol_bps"] * math.sqrt(max(f["horizon_s"], 1) / 60.0)
    p50 = f["walk_bps"]
    p90 = f["walk_bps"] + drift + 0.5 * f["spread_bps"] * max(f["depth_ratio"], 0.1) ** 0.5
    return p50, p90


def pinball(y, q, alpha: float) -> float:
    """Quantile loss: the right score for a p90 forecast (lower is better)."""
    d = np.asarray(y) - np.asarray(q)
    return float(np.mean(np.maximum(alpha * d, (alpha - 1) * d)))


def build_dataset(path: Path, sizes_per_symbol: dict | None = None, rng=None) -> tuple[np.ndarray, np.ndarray]:
    rng = rng or np.random.default_rng(1)
    snaps: dict[str, list[dict]] = {}
    for line in path.read_text().splitlines():
        try:
            s = json.loads(line)
        except Exception:
            continue
        snaps.setdefault(s["symbol"], []).append(s)
    X, y = [], []
    for sym, arr in snaps.items():
        arr.sort(key=lambda s: s["ts"])
        mids = []
        for s in arr:
            b = s["book"]
            mids.append((b["bids"][0][0] + b["asks"][0][0]) / 2 if b["bids"] and b["asks"] else np.nan)
        mids = np.array(mids)
        ts = np.array([s["ts"] for s in arr])
        base = (sizes_per_symbol or {}).get(sym, 100)
        for i in range(30, len(arr)):
            if np.isnan(mids[i]):
                continue
            h = rng.uniform(5, 15)
            j = int(np.searchsorted(ts, ts[i] + h))
            if j >= len(arr) or ts[j] - ts[i] > h + 6:
                continue
            win = mids[max(0, i - 30): i + 1]
            win = win[~np.isnan(win)]
            if len(win) < 5:
                continue
            dt = max((ts[i] - ts[max(0, i - 30)]) / max(len(win) - 1, 1), 0.5)
            r = np.diff(np.log(win))
            vol = float(np.std(r) * math.sqrt(60.0 / dt) * 1e4)
            k = int(np.searchsorted(ts, ts[i] - 60))
            ret60 = (mids[i] / mids[k] - 1) * 1e4 if not np.isnan(mids[k]) else 0.0
            for _ in range(2):
                side = "buy" if rng.random() < 0.5 else "sell"
                size = max(1, int(base * float(rng.choice([0.25, 0.5, 1, 2, 5, 10, 20]))))
                f = book_features({"bids": [tuple(x) for x in arr[i]["book"]["bids"]],
                                   "asks": [tuple(x) for x in arr[i]["book"]["asks"]]},
                                  side, size, vol, ret60 if side == "buy" else -ret60, ts[j] - ts[i])
                wj = walk_book({"bids": [tuple(x) for x in arr[j]["book"]["bids"]],
                                "asks": [tuple(x) for x in arr[j]["book"]["asks"]]}, side, size)
                if not wj["vwap"] or wj["unfilled"] > 0:
                    continue
                cost = ((wj["vwap"] - mids[i]) / mids[i] if side == "buy" else (mids[i] - wj["vwap"]) / mids[i]) * 1e4
                X.append([f[k2] for k2 in FEATS])
                y.append(cost)
    return np.array(X), np.array(y)


class SlippageModel:
    def __init__(self, data_path: Path | None = None):
        self.data_path = Path(data_path or DATA_DIR / "books.jsonl")
        self.p50 = self.p90 = None
        self.n_samples = 0
        self.trained_at = None
        self.metrics: dict = {}
        self._lock = threading.Lock()
        self._load()

    def _load(self):
        try:
            import lightgbm as lgb

            f50, f90, meta = DATA_DIR / "slip_p50.txt", DATA_DIR / "slip_p90.txt", DATA_DIR / "slip_meta.json"
            if f50.exists() and f90.exists():
                self.p50 = lgb.Booster(model_file=str(f50))
                self.p90 = lgb.Booster(model_file=str(f90))
                m = json.loads(meta.read_text()) if meta.exists() else {}
                self.n_samples, self.trained_at, self.metrics = m.get("n", 0), m.get("t"), m.get("metrics", {})
        except Exception:
            self.p50 = self.p90 = None

    def train(self, sizes_per_symbol: dict | None = None) -> dict:
        import lightgbm as lgb

        if not self.data_path.exists():
            return {"trained": False, "reason": "no recorded order books yet"}
        X, y = build_dataset(self.data_path, sizes_per_symbol)
        if len(y) < MIN_SAMPLES:
            return {"trained": False, "reason": f"only {len(y)} samples (need {MIN_SAMPLES})", "n": int(len(y))}
        idx = np.arange(len(y))
        cut = int(len(y) * 0.8)  # time-ordered split, no shuffling: test on the most recent 20%
        tr, te = idx[:cut], idx[cut:]
        params = dict(n_estimators=200, learning_rate=0.05, num_leaves=15, min_child_samples=20, verbose=-1)
        m50 = lgb.LGBMRegressor(objective="regression", **params).fit(X[tr], y[tr])
        m90 = lgb.LGBMRegressor(objective="quantile", alpha=0.9, **params).fit(X[tr], y[tr])
        p50, p90 = m50.predict(X[te]), m90.predict(X[te])
        h50 = np.array([heuristic(dict(zip(FEATS, r)))[0] for r in X[te]])
        h90 = np.array([heuristic(dict(zip(FEATS, r)))[1] for r in X[te]])
        metrics = {
            "test_samples": int(len(te)),
            "mae_bps_model": float(np.mean(np.abs(p50 - y[te]))),
            "mae_bps_book_walk_only": float(np.mean(np.abs(h50 - y[te]))),
            "p90_coverage_model": float(np.mean(y[te] <= p90)),
            "p90_coverage_heuristic": float(np.mean(y[te] <= h90)),
            "pinball_p90_model": pinball(y[te], p90, 0.9),
            "pinball_p90_heuristic": pinball(y[te], h90, 0.9),
        }
        m50.booster_.save_model(str(DATA_DIR / "slip_p50.txt"))
        m90.booster_.save_model(str(DATA_DIR / "slip_p90.txt"))
        (DATA_DIR / "slip_meta.json").write_text(json.dumps({"n": int(len(y)), "t": time.time(), "metrics": metrics}))
        with self._lock:
            self.p50, self.p90 = m50.booster_, m90.booster_
            self.n_samples, self.trained_at, self.metrics = int(len(y)), time.time(), metrics
        return {"trained": True, "n": int(len(y)), "metrics": metrics}

    def predict(self, f: dict) -> dict:
        hp50, hp90 = heuristic(f)
        with self._lock:
            if self.p50 is not None:
                x = np.array([[f[k] for k in FEATS]])
                p50 = float(self.p50.predict(x)[0])
                p90 = float(self.p90.predict(x)[0])
                # never forecast below what the book walk already costs right now
                return {"p50_bps": max(p50, f["walk_bps"]), "p90_bps": max(p90, p50, f["walk_bps"]),
                        "method": "lightgbm", "n_samples": self.n_samples}
        return {"p50_bps": hp50, "p90_bps": hp90, "method": "heuristic", "n_samples": 0}

    def status(self) -> dict:
        return {"type": "LightGBM quantile (p50/p90)" if self.p50 is not None else "heuristic (warming up)",
                "n_samples": self.n_samples, "trained_at": self.trained_at, "metrics": self.metrics}
