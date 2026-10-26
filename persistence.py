"""SQLite WAL persistence and additive migration of the original project schema."""
import sqlite3
import json
from pathlib import Path
from dataclasses import asdict, replace

SCHEMA = """
CREATE TABLE IF NOT EXISTS signals (
 day TEXT NOT NULL, underlying_key TEXT NOT NULL, symbol TEXT NOT NULL,
 option_key TEXT NOT NULL, option_symbol TEXT NOT NULL, kind TEXT NOT NULL,
 expiry TEXT NOT NULL, strike REAL NOT NULL, lot INTEGER NOT NULL,
 reference_high REAL NOT NULL, prev_trade_ms INTEGER NOT NULL DEFAULT 0,
 current_ltp REAL, spot_change_pct REAL, status TEXT NOT NULL DEFAULT 'ARMED',
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 PRIMARY KEY(day, underlying_key)
);
CREATE TABLE IF NOT EXISTS trades (
 id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL,
 underlying_key TEXT NOT NULL, symbol TEXT NOT NULL, option_key TEXT NOT NULL,
 option_symbol TEXT NOT NULL, kind TEXT NOT NULL, expiry TEXT NOT NULL,
 strike REAL NOT NULL, qty INTEGER NOT NULL, breakout_high REAL NOT NULL,
 entry_at TEXT NOT NULL, entry_price REAL NOT NULL, entry_spend REAL NOT NULL,
 sl REAL NOT NULL, tp REAL NOT NULL, entry_fee REAL NOT NULL,
 exit_at TEXT, exit_price REAL, exit_credit REAL, exit_fee REAL,
 exit_reason TEXT, realized_pnl REAL, marked_bid REAL, mark_pnl REAL, mark_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_one_trade_per_stock ON trades(day, underlying_key);
CREATE TABLE IF NOT EXISTS events (
 id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL,
 happened_at TEXT NOT NULL, level TEXT NOT NULL, message TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS heartbeat (
 id INTEGER PRIMARY KEY CHECK(id=1), timestamp TEXT, mode TEXT,
 state TEXT, last_error TEXT, universe_size INTEGER DEFAULT 0,
 scanned_count INTEGER DEFAULT 0, last_tick_duration_ms INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS demo_progress (id INTEGER PRIMARY KEY CHECK(id=1), step INTEGER NOT NULL DEFAULT 0);
INSERT OR IGNORE INTO demo_progress(id,step) VALUES(1,0);
"""

AUDIT_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
 day TEXT PRIMARY KEY, mode TEXT NOT NULL, started_at TEXT NOT NULL,
 configuration TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'ACTIVE');
CREATE TABLE IF NOT EXISTS instruments (
 day TEXT NOT NULL, instrument_key TEXT NOT NULL, metadata TEXT NOT NULL,
 PRIMARY KEY(day,instrument_key));
CREATE TABLE IF NOT EXISTS observations (
 id INTEGER PRIMARY KEY, day TEXT NOT NULL, instrument_key TEXT NOT NULL,
 observed_at TEXT NOT NULL, trade_ms INTEGER NOT NULL, source TEXT NOT NULL,
 payload TEXT NOT NULL, UNIQUE(day,instrument_key,trade_ms,source));
CREATE TABLE IF NOT EXISTS entry_signals (
 id INTEGER PRIMARY KEY, day TEXT NOT NULL, underlying_key TEXT NOT NULL,
 option_key TEXT NOT NULL, happened_at TEXT NOT NULL, reference_high REAL NOT NULL,
 price REAL NOT NULL, trade_ms INTEGER NOT NULL, decision TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS paper_orders (
 id INTEGER PRIMARY KEY, trade_id INTEGER NOT NULL REFERENCES trades(id),
 happened_at TEXT NOT NULL, side TEXT NOT NULL CHECK(side IN ('buy','sell')),
 qty INTEGER NOT NULL, fill_price REAL NOT NULL, charges REAL NOT NULL,
 spread_cost REAL NOT NULL, depth_slippage REAL NOT NULL, quote_payload TEXT NOT NULL,
 UNIQUE(trade_id,side));
CREATE TABLE IF NOT EXISTS rejections (
 id INTEGER PRIMARY KEY, day TEXT NOT NULL, underlying_key TEXT NOT NULL,
 happened_at TEXT NOT NULL, reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS capital_history (
 day TEXT NOT NULL, happened_at TEXT NOT NULL, spent REAL NOT NULL,
 deployed REAL NOT NULL, available REAL NOT NULL, realized REAL NOT NULL,
 PRIMARY KEY(day,happened_at));
CREATE TABLE IF NOT EXISTS daily_summaries (
 day TEXT PRIMARY KEY, updated_at TEXT NOT NULL, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS market_reports (
 day TEXT PRIMARY KEY, fetched_at TEXT NOT NULL, status TEXT NOT NULL,
 payload TEXT, last_error TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_trades_open ON trades(exit_at,day);
CREATE INDEX IF NOT EXISTS idx_observation_key ON observations(day,instrument_key,trade_ms);
"""


def connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=20)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA + AUDIT_SCHEMA)
    additions = {
        'signals': {'tick': 'REAL NOT NULL DEFAULT 0.05', 'display_status': "TEXT NOT NULL DEFAULT 'Watching'",
                    'confirm_count': 'INTEGER NOT NULL DEFAULT 0', 'confirm_high': 'REAL'},
        'trades': {'entry_ltp': 'REAL', 'entry_spread': 'REAL DEFAULT 0', 'entry_slippage': 'REAL DEFAULT 0',
                   'exit_spread': 'REAL DEFAULT 0', 'exit_slippage': 'REAL DEFAULT 0',
                   'gross_pnl': 'REAL', 'ambiguous': 'INTEGER NOT NULL DEFAULT 0',
                   'safety_status': "TEXT NOT NULL DEFAULT 'OPEN'", 'last_quote_ms': 'INTEGER DEFAULT 0',
                   'pending_exit': 'TEXT', 'current_ltp': 'REAL'},
    }
    for table, cols in additions.items():
        existing = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
        for name, definition in cols.items():
            if name not in existing:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
    # Single-entry default is now enforced transactionally; optional re-entry remains one lot.
    db.execute("DROP INDEX IF EXISTS idx_one_trade_per_stock")
    duplicates=db.execute('SELECT 1 FROM trades WHERE exit_at IS NULL GROUP BY underlying_key HAVING COUNT(*)>1 LIMIT 1').fetchone()
    if not duplicates:
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_one_open_stock ON trades(underlying_key) WHERE exit_at IS NULL")
    else:
        # Original versions could carry multiple sessions of one underlying. Preserve
        # every record; the engine blocks new entries until overdue trades are resolved.
        db.execute("UPDATE trades SET safety_status='LEGACY_DUPLICATE_OPEN' WHERE exit_at IS NULL")
    db.execute("PRAGMA user_version=2")
    db.commit()
    return db


def as_rows(cursor):
    return [dict(row) for row in cursor.fetchall()]


def session_config(db, day, default):
    row = db.execute("SELECT configuration FROM sessions WHERE day=?", (day,)).fetchone()
    if not row:
        return default
    config = json.loads(row[0])
    # Values used in accounting retain the session's original assumptions.
    names = ('capital', 'recycle_capital', 'fee_per_order', 'buy_cost_bps', 'sell_cost_bps')
    return replace(default, **{k: config[k] for k in names})


def ensure_session(db, day, ts, mode, config):
    serialized = json.dumps(asdict(config), default=str, sort_keys=True)
    db.execute("INSERT OR IGNORE INTO sessions(day,mode,started_at,configuration) VALUES(?,?,?,?)",
               (day, mode, ts, serialized))
    prior = json.loads(db.execute("SELECT configuration FROM sessions WHERE day=?", (day,)).fetchone()[0])
    for key in ('capital', 'recycle_capital', 'one_entry_per_stock', 'stop_points', 'target_points',
                'fee_per_order', 'buy_cost_bps', 'sell_cost_bps'):
        if prior[key] != getattr(config, key):
            raise RuntimeError(f"Session configuration changed: {key}; use the original value until the next session")


def record_observations(db, day, ts, quotes):
    db.executemany("""INSERT OR IGNORE INTO observations
        (day,instrument_key,observed_at,trade_ms,source,payload) VALUES(?,?,?,?,?,?)""",
        [(day, key, ts, int(q.get('last_trade_ms') or 0), q.get('source', 'unknown'),
          json.dumps(q, allow_nan=False)) for key, q in quotes.items()])


def get_dashboard(db, day):
    signals = as_rows(db.execute("SELECT * FROM signals WHERE day=? ORDER BY updated_at DESC", (day,)))
    trades = as_rows(db.execute("SELECT * FROM trades WHERE day=? ORDER BY id DESC", (day,)))
    events = as_rows(db.execute("SELECT * FROM events WHERE day=? ORDER BY id DESC LIMIT 100", (day,)))
    days = as_rows(db.execute("""SELECT day,COUNT(*) AS trade_count,
       SUM(CASE WHEN exit_at IS NOT NULL THEN 1 ELSE 0 END) AS closed_count,
       ROUND(SUM(entry_spend),2) AS deployed, ROUND(COALESCE(SUM(realized_pnl),0),2) AS realized,
       ROUND(COALESCE(SUM(CASE WHEN exit_at IS NULL THEN mark_pnl ELSE 0 END),0),2) AS unrealized
       FROM trades GROUP BY day ORDER BY day"""))
    hb = db.execute("SELECT * FROM heartbeat WHERE id=1").fetchone()
    return signals, trades, events, days, dict(hb) if hb else {}
