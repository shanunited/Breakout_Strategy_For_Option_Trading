"""V3 has unlimited paper capital, no target, and no fixed rupee stop."""
from dataclasses import dataclass
from datetime import time
from pathlib import Path
import os
from settings import DEFAULTS, IST


@dataclass(frozen=True)
class V3Settings:
    threshold_pct: float = 3.0
    trailing_pct: float = 5.0
    max_spread_pct: float = DEFAULTS.max_spread_pct
    min_option_volume: int = 1
    max_quote_age: int = DEFAULTS.max_quote_age
    fee_per_order: float = DEFAULTS.fee_per_order
    buy_cost_bps: float = DEFAULTS.buy_cost_bps
    sell_cost_bps: float = DEFAULTS.sell_cost_bps
    slippage_ticks: int = int(os.getenv('V3_SLIPPAGE_TICKS','0'))
    no_entries_after: time = time.fromisoformat(os.getenv('V3_ENTRY_CUTOFF','15:15'))
    eod_exit_at: time = time.fromisoformat(os.getenv('V3_EOD_EXIT','15:20'))
    use_websocket: bool = DEFAULTS.use_websocket
    ws_max_keys: int = DEFAULTS.ws_max_keys
    poll_seconds: float = DEFAULTS.poll_seconds
    stream_cycle_seconds: float = DEFAULTS.stream_cycle_seconds
    holidays: frozenset = DEFAULTS.holidays
    data_dir: Path = DEFAULTS.data_dir
    minute_archive_name: str = 'v3_minute_market.sqlite3'
    require_session_open: bool = True
    honor_special_sessions: bool = True
    require_exact_instrument_metadata: bool = True

    def __post_init__(self):
        from math import isfinite
        for name in ['threshold_pct','trailing_pct','max_spread_pct','max_quote_age','fee_per_order',
                     'buy_cost_bps','sell_cost_bps','slippage_ticks','poll_seconds','stream_cycle_seconds']:
            value=getattr(self,name)
            if not isfinite(value) or value<0:raise ValueError(name+' must be finite and non-negative')
        if self.threshold_pct!=3 or self.trailing_pct!=5:
            raise ValueError('V3 specifies a 3% qualification and a 5% trailing stop')
        if not time(9,15)<self.no_entries_after<self.eod_exit_at<time(15,30):
            raise ValueError('V3 entry cutoff must precede square-off inside regular hours')
        if min(self.max_quote_age,self.poll_seconds,self.stream_cycle_seconds)<=0 or not 1<=self.ws_max_keys<=2000:
            raise ValueError('Invalid feed settings')

    def db_path(self,mode):
        if mode not in {'live','replay'}:raise ValueError('V3 mode must be live or replay')
        self.data_dir.mkdir(parents=True,exist_ok=True)
        return self.data_dir/f'v3_{mode}.sqlite3'


V3_DEFAULTS=V3Settings()
