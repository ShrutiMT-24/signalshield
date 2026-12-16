"""Gate 1 AI: Isolation Forest over alert-stream features.

Cold start: trained on a seeded profile of 'normal' alert behaviour (size close to the trader's typical
size, regular gaps, alternating sides, ~1 s delivery). Every alert the trader lets through is added and the
forest is refit, so the model adapts to each strategy's real rhythm.

Score = percentile of the alert's isolation score against the training set (0.99 = stranger than 99%).
"""
from __future__ import annotations

import json
import math
import threading
import time

import numpy as np
from sklearn.ensemble import IsolationForest

from ..config import DATA_DIR

FEATURES = ["size_vs_typical", "gap_since_prev", "same_side_as_prev", "delivery_delay", "hour_sin", "hour_cos"]
READABLE = {
    "size_vs_typical": "order size compared with your usual size",
    "gap_since_prev": "time since the previous alert",
    "same_side_as_prev": "same side as the previous alert",
    "delivery_delay": "delay between the signal and its arrival",
    "hour_sin": "time of day",
    "hour_cos": "time of day",
}


def features(qty: float, typical: float, gap_s: float | None, same_side: bool | None, age_s: float | None,
             t: float) -> list[float]:
    hour = (time.gmtime(t).tm_hour + time.gmtime(t).tm_min / 60.0)
    return [
        math.log(max(qty, 1e-9) / max(typical, 1e-9)),
        math.log1p(min(gap_s if gap_s is not None else 1800.0, 86400.0)),
        1.0 if same_side else 0.0,
        math.log1p(max(age_s if age_s is not None else 1.0, 0.0)),
        math.sin(2 * math.pi * hour / 24),
        math.cos(2 * math.pi * hour / 24),
    ]


def seed_samples(n: int = 600, rng: np.random.Generator | None = None) -> np.ndarray:
    rng = rng or np.random.default_rng(7)
    out = []
    for _ in range(n):
        qty_ratio = math.exp(rng.normal(0, 0.15))
        gap = math.exp(rng.uniform(math.log(8), math.log(6 * 3600)))  # 8 s .. 6 h: scalpers to swing bots
        same = rng.random() < 0.2
        age = abs(rng.normal(1.2, 0.8))
        t = rng.uniform(0, 86400)
        out.append(features(qty_ratio, 1.0, gap, same, age, t))
    return np.array(out)


class AnomalyModel:
    def __init__(self, persist: bool = True, seed: int = 7):
        self.persist = persist
        self.path = DATA_DIR / "anomaly_history.json"
        self.seed = seed
        self.history: list[list[float]] = []
        if persist and self.path.exists():
            try:
                self.history = json.loads(self.path.read_text())
            except Exception:
                self.history = []
        self._lock = threading.Lock()
        self._since_fit = 0
        self.fit()

    def fit(self) -> None:
        X = np.vstack([seed_samples(600, np.random.default_rng(self.seed))] + ([np.array(self.history)] if self.history else []))
        m = IsolationForest(n_estimators=150, contamination="auto", random_state=self.seed)
        m.fit(X)
        train_scores = -m.score_samples(X)
        with self._lock:
            self.model = m
            self.train_sorted = np.sort(train_scores)
            self.mean = X.mean(axis=0)
            self.std = X.std(axis=0) + 1e-6
            self.n_train = len(X)
            self.n_user = len(self.history)
            self.fitted_at = time.time()
        self._since_fit = 0

    def score(self, x: list[float]) -> dict:
        with self._lock:
            raw = float(-self.model.score_samples(np.array([x]))[0])
            pct = float(np.searchsorted(self.train_sorted, raw) / len(self.train_sorted))
            z = (np.array(x) - self.mean) / self.std
        idx = int(np.argmax(np.abs(z)))
        return {"score": round(pct, 4), "raw": round(raw, 4), "top_feature": FEATURES[idx],
                "top_feature_text": READABLE[FEATURES[idx]], "top_z": round(float(z[idx]), 2)}

    def learn(self, x: list[float]) -> None:
        self.history.append([round(v, 5) for v in x])
        self.history = self.history[-5000:]
        self._since_fit += 1
        if self.persist:
            try:
                self.path.write_text(json.dumps(self.history))
            except Exception:
                pass
        if self._since_fit >= 25:
            self.fit()

    def status(self) -> dict:
        return {"type": "IsolationForest", "n_train": self.n_train, "n_user_alerts": self.n_user,
                "fitted_at": self.fitted_at}
