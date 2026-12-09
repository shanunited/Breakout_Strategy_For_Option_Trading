"""Validated paper-only configuration. Monetary values are INR; clocks are IST."""
import os
from dataclasses import dataclass, asdict
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

ENV_PATH = Path(__file__).resolve().parent / '.env'
load_dotenv(ENV_PATH,encoding='utf-8-sig')
IST = ZoneInfo("Asia/Kolkata")


def clock(name, default):
    return time.fromisoformat(os.getenv(name, default))


def flag(name, default=False):
    return os.getenv(name, str(default)).lower() in {"1", "true", "yes"}


@dataclass(frozen=True)
class Settings:
    capital: float = float(os.getenv("PAPER_CAPITAL", "200000"))
    threshold_pct: float = float(os.getenv("MOMENTUM_THRESHOLD_PCT", "3"))
    stop_points: float = float(os.getenv("STOP_POINTS", "5"))
    target_points: float = float(os.getenv("TARGET_POINTS", "5"))
    top_per_side: int = int(os.getenv("TOP_PER_SIDE", "0"))
    max_open: int = int(os.getenv("MAX_OPEN_POSITIONS", "0"))
    max_trades: int = int(os.getenv("MAX_DAILY_TRADES", "0"))
    max_daily_loss: float = float(os.getenv("MAX_DAILY_LOSS", "0"))
    one_entry_per_stock: bool = flag("ONE_ENTRY_PER_STOCK", True)
    recycle_capital: bool = flag("RECYCLE_CAPITAL")
    max_spread_pct: float = float(os.getenv("MAX_SPREAD_PCT", "2"))
    min_equity_volume: int = int(os.getenv("MIN_EQUITY_VOLUME", "0"))
    min_option_volume: int = int(os.getenv("MIN_OPTION_VOLUME", "1"))
    fee_per_order: float = float(os.getenv("FEE_PER_ORDER", "20"))
    # Adjustable aggregate levy estimate, not a claim about current statutory rates.
    buy_cost_bps: float = float(os.getenv("BUY_COST_BPS", "10"))
    sell_cost_bps: float = float(os.getenv("SELL_COST_BPS", "20"))
    breakout_buffer_ticks: int = int(os.getenv("BREAKOUT_BUFFER_TICKS", "0"))
    confirmation_ticks: int = int(os.getenv("BREAKOUT_CONFIRMATION_TICKS", "1"))
    poll_seconds: float = float(os.getenv("POLL_SECONDS", "15"))
    stream_cycle_seconds: float = float(os.getenv("STREAM_CYCLE_SECONDS", "1"))
    use_websocket: bool = flag("USE_WEBSOCKET", True)
    ws_max_keys: int = int(os.getenv("WS_MAX_KEYS", "1500"))
    max_quote_age: int = int(os.getenv("MAX_QUOTE_AGE_SECONDS", "30"))
    no_entries_after: time = clock("NO_NEW_ENTRIES_AFTER", "15:20")
    eod_exit_at: time = clock("EOD_EXIT_AT", "15:20")
    holidays: frozenset = frozenset(x.strip() for x in os.getenv("MARKET_HOLIDAYS", "").split(",") if x.strip())
    data_dir: Path = Path(os.getenv("DATA_DIR", "./data"))

    def __post_init__(self):
        from math import isfinite
        for key, value in asdict(self).items():
            if isinstance(value, (int, float)) and (not isfinite(value) or value < 0):
                raise ValueError(f"{key} must be finite and non-negative")
        if min(self.capital, self.stop_points, self.target_points, self.threshold_pct,
               self.poll_seconds, self.stream_cycle_seconds, self.max_quote_age) <= 0:
            raise ValueError("Capital, premium distances, threshold and intervals must be positive")
        if self.confirmation_ticks < 1 or not 1 <= self.ws_max_keys <= 2000:
            raise ValueError("Confirmation ticks >= 1; WS_MAX_KEYS must be 1..2000")
        if not time(9, 15) < self.eod_exit_at < time(15, 30):
            raise ValueError("EOD_EXIT_AT must be inside regular NSE hours")
        if not time(9, 15) < self.no_entries_after <= self.eod_exit_at:
            raise ValueError("NO_NEW_ENTRIES_AFTER must be after open and <= EOD_EXIT_AT")

    def db_path(self, mode):
        if mode not in {"live", "demo", "replay"}:
            raise ValueError("Mode must be live, demo or replay")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        return self.data_dir / f"{mode}_paper.sqlite3"


DEFAULTS = Settings()
