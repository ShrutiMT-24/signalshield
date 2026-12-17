"""Configuration: environment (secrets, endpoints) + runtime risk limits editable from the UI."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except Exception:  # dotenv is optional
    pass

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("DATA_DIR", ROOT / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None or v == "":
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Env:
    # Public market data (no key needed). Delta India production by default.
    market_base: str = os.getenv("DELTA_MARKET_BASE", "https://api.india.delta.exchange")
    # Account + orders. Delta India testnet (demo account) by default.
    trade_base: str = os.getenv("DELTA_TRADE_BASE", "https://cdn-ind.testnet.deltaex.org")
    api_key: str = os.getenv("DELTA_API_KEY", "")
    api_secret: str = os.getenv("DELTA_API_SECRET", "")
    # If false, orders are fully built + signed but not transmitted ("prepared").
    send_orders: bool = _bool("SEND_ORDERS", True)
    # "delta" = live Delta REST; "replay" = recorded Delta snapshots (backup if venue wifi fails)
    market_source: str = os.getenv("MARKET_SOURCE", "delta")
    replay_file: str = os.getenv("REPLAY_FILE", str(DATA_DIR / "books.jsonl"))
    webhook_secret: str = os.getenv("WEBHOOK_SECRET", "")
    telegram_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "")
    anthropic_key: str = os.getenv("ANTHROPIC_API_KEY", "")
    openai_key: str = os.getenv("OPENAI_API_KEY", "")
    llm_base_url: str = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1")
    llm_model: str = os.getenv("LLM_MODEL", "")
    symbols: list[str] = field(
        default_factory=lambda: [s.strip() for s in os.getenv("SYMBOLS", "BTCUSD,ETHUSD,SOLUSD").split(",") if s.strip()]
    )
    collect_books: bool = _bool("COLLECT_BOOKS", True)
    collect_interval_s: float = float(os.getenv("COLLECT_INTERVAL_S", "2"))
    public_url: str = os.getenv("PUBLIC_URL", "")

    @property
    def has_keys(self) -> bool:
        return bool(self.api_key and self.api_secret)

    @property
    def account_mode(self) -> str:
        """paper = local ledger filled against the live Delta book; delta = real Delta account."""
        return "delta" if self.has_keys else "paper"

    @property
    def trade_env_label(self) -> str:
        if not self.has_keys:
            return "paper"
        return "testnet" if "testnet" in self.trade_base else "live"


ENV = Env()


@dataclass
class RiskSettings:
    # Gate 1: alert check
    duplicate_window_s: int = 300
    near_duplicate_s: int = 10
    stale_ask_s: int = 30
    stale_block_s: int = 180
    size_ask_multiple: float = 3.0
    size_block_multiple: float = 10.0
    anomaly_ask_score: float = 0.985  # percentile vs normal alerts (0.985 = stranger than 98.5%)
    # Gate 2: position check
    block_wrong_way: bool = False  # wrong-way or doubled position: False => hold and ask (deck: "Ravi taps Skip")
    # Gate 3: market check
    leverage: float = 10.0
    slip_margin_ask_pct: float = 3.0  # expected slippage as % of margin
    slip_margin_block_pct: float = 10.0
    max_spread_bps: float = 15.0
    liq_buffer_pct: float = 3.0  # min distance (price %) between fill and liquidation after the trade
    delay_horizon_s: int = 10  # slippage forecast horizon (execution delay)
    # Decision
    safe_mode: bool = True  # OFF = alerts go straight to Delta like today's Trading Bot (checks still shown)
    approval_timeout_s: int = 120
    block_when_data_missing: bool = False  # False => ask; True => block
    typical_qty: dict = field(default_factory=lambda: {"BTCUSD": 100, "ETHUSD": 100, "SOLUSD": 100})

    def update(self, patch: dict) -> None:
        for k, v in patch.items():
            if not hasattr(self, k):
                continue
            cur = getattr(self, k)
            if isinstance(cur, bool):
                v = v if isinstance(v, bool) else str(v).lower() in {"1", "true", "yes", "on"}
            elif isinstance(cur, int) and not isinstance(cur, bool):
                v = int(float(v))
            elif isinstance(cur, float):
                v = float(v)
            elif isinstance(cur, dict) and isinstance(v, dict):
                v = {**cur, **{kk: int(float(vv)) for kk, vv in v.items()}}
            setattr(self, k, v)
        self.save()

    def save(self) -> None:
        (DATA_DIR / "settings.json").write_text(json.dumps(asdict(self), indent=2))

    @classmethod
    def load(cls) -> "RiskSettings":
        p = DATA_DIR / "settings.json"
        s = cls()
        if p.exists():
            try:
                for k, v in json.loads(p.read_text()).items():
                    if hasattr(s, k):
                        setattr(s, k, v)
            except Exception:
                pass
        return s

    def as_dict(self) -> dict:
        return asdict(self)


SETTINGS = RiskSettings.load()
