"""Background recorder of Delta order books + tickers -> data/books.jsonl.

Feeds (1) the LightGBM slippage model and (2) replay mode, the offline backup for the demo.
Rate-limit cost: l2orderbook + ticker = weight 6 per symbol per tick, far below Delta's 20,000 / 5 min quota.
"""
from __future__ import annotations

import asyncio
import json
import time

from .config import DATA_DIR, ENV

MAX_BYTES = 300 * 1024 * 1024


class Collector:
    def __init__(self, engine):
        self.engine = engine
        self.path = DATA_DIR / "books.jsonl"
        self.count = 0
        self.errors = 0
        self.last_train: dict | None = None
        self.running = False

    async def run(self) -> None:
        if not ENV.collect_books or self.engine.market.source != "delta-live":
            return
        self.running = True
        last_train = 0.0
        while True:
            t0 = time.time()
            for sym in ENV.symbols:
                try:
                    book, tick = await asyncio.gather(self.engine.market.get_orderbook(sym, 100, max_age=0),
                                                      self.engine.market.get_ticker(sym, max_age=0))
                    rec = {"ts": time.time(), "symbol": sym,
                           "book": {"bids": book["bids"][:50], "asks": book["asks"][:50]}, "ticker": tick}
                    if not self.path.exists() or self.path.stat().st_size < MAX_BYTES:
                        with self.path.open("a") as f:
                            f.write(json.dumps(rec) + "\n")
                    self.count += 1
                except Exception:  # noqa: BLE001
                    self.errors += 1
            every = 600 if self.engine.slippage.p50 is not None else 120  # retry fast until first model exists
            if time.time() - last_train > every:
                last_train = time.time()
                try:
                    self.last_train = await asyncio.to_thread(self.engine.slippage.train,
                                                              self.engine.settings.typical_qty)
                except Exception as e:  # noqa: BLE001
                    self.last_train = {"trained": False, "reason": str(e)}
            await asyncio.sleep(max(0.2, ENV.collect_interval_s - (time.time() - t0)))

    def status(self) -> dict:
        size = self.path.stat().st_size if self.path.exists() else 0
        return {"running": self.running, "snapshots_this_run": self.count, "errors": self.errors,
                "file_mb": round(size / 1e6, 2), "last_train": self.last_train}