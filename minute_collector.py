"""Record actual completed Upstox minute candles independently of paper execution.

The live worker owns all selections and fills. This process only reads its ledger
and writes a separate research archive; backfilled candles never trigger trades.
"""
import argparse
from contextlib import closing
from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
import signal
import sqlite3
import threading
import math
import time
from filelock import FileLock, Timeout
from engine import quote_fresh
from market_report import day_candles
from provider import UpstoxProvider
from security import safe_error
from settings import DEFAULTS, IST

LOG = logging.getLogger('minute_collector')
SCHEMA = '''
CREATE TABLE IF NOT EXISTS instruments (
 day TEXT NOT NULL, instrument_key TEXT NOT NULL, symbol TEXT NOT NULL,
 underlying_key TEXT NOT NULL, asset TEXT NOT NULL, kind TEXT,
 option_symbol TEXT, expiry TEXT, lot INTEGER,
 first_tracked_at TEXT NOT NULL, last_selected_at TEXT NOT NULL,
 PRIMARY KEY(day,instrument_key));
CREATE TABLE IF NOT EXISTS candles (
 day TEXT NOT NULL, instrument_key TEXT NOT NULL, timestamp TEXT NOT NULL,
 open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL,
 volume INTEGER NOT NULL, oi INTEGER NOT NULL, source TEXT NOT NULL,
 collected_at TEXT NOT NULL, backfilled INTEGER NOT NULL,
 PRIMARY KEY(day,instrument_key,timestamp));
CREATE TABLE IF NOT EXISTS selections (
 day TEXT NOT NULL, underlying_key TEXT NOT NULL, symbol TEXT NOT NULL,
 option_key TEXT NOT NULL, option_symbol TEXT NOT NULL, kind TEXT NOT NULL,
 change_pct REAL, eligible_now INTEGER, quote_at TEXT, checked_at TEXT NOT NULL,
 PRIMARY KEY(day,underlying_key));
CREATE TABLE IF NOT EXISTS coverage (
 day TEXT NOT NULL, instrument_key TEXT NOT NULL, checked_at TEXT NOT NULL,
 candle_count INTEGER NOT NULL, latest_candle TEXT, last_error TEXT NOT NULL,
 PRIMARY KEY(day,instrument_key));
CREATE TABLE IF NOT EXISTS heartbeat (
 id INTEGER PRIMARY KEY CHECK(id=1), day TEXT NOT NULL, timestamp TEXT NOT NULL,
 state TEXT NOT NULL, last_error TEXT NOT NULL DEFAULT '', completed_at TEXT);
'''


def archive_path(config=DEFAULTS):
    return config.data_dir / getattr(config,'minute_archive_name','minute_market.sqlite3')


def connect_archive(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=20)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('PRAGMA synchronous=FULL')
    db.executescript(SCHEMA)
    return db


def heartbeat(db, now, state, error='', completed=False):
    db.execute('''INSERT INTO heartbeat(id,day,timestamp,state,last_error,completed_at)
        VALUES(1,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET day=excluded.day,
        timestamp=excluded.timestamp,state=excluded.state,last_error=excluded.last_error,
        completed_at=CASE WHEN excluded.completed_at IS NOT NULL THEN excluded.completed_at
          WHEN heartbeat.day=excluded.day THEN heartbeat.completed_at ELSE NULL END''',
        (now.date().isoformat(), now.isoformat(), state, error[:800], now.isoformat() if completed else None))
    db.commit()


def sync_selections(db, ledger_path, now, config=DEFAULTS):
    """Read existing live selections, including contracts with open positions."""
    day, ts = now.date().isoformat(), now.isoformat()
    if not Path(ledger_path).exists():
        return 0
    with closing(sqlite3.connect(Path(ledger_path).resolve().as_uri()+'?mode=ro', uri=True, timeout=10)) as live:
        live.row_factory = sqlite3.Row
        signals = [dict(r) for r in live.execute('SELECT * FROM signals WHERE day=?', (day,))]
        positions = [dict(r) for r in live.execute('SELECT * FROM trades WHERE exit_at IS NULL')]
        v3=live.execute("SELECT 1 FROM sqlite_master WHERE name='market_stocks' AND type='table'").fetchone()
        for row in signals:
            latest = (live.execute('SELECT payload FROM market_stocks WHERE day=? AND instrument_key=?',
                                   (day,row['underlying_key'])).fetchone() if v3 else
                      live.execute('''SELECT payload FROM observations WHERE day=? AND instrument_key=?
                ORDER BY trade_ms DESC LIMIT 1''', (day, row['underlying_key'])).fetchone())
            quote = json.loads(latest[0]) if latest else {}
            previous = quote.get('prev_close', 0)
            pct = 100*(quote['ltp']/previous-1) if previous and quote.get('ltp') else None
            fresh = quote_fresh(quote, now, config.max_quote_age)
            eligible = int(abs(pct) >= config.threshold_pct) if fresh and pct is not None else None
            stamp = datetime.fromtimestamp(quote['last_trade_ms']/1000, IST).isoformat() if quote.get('last_trade_ms') else None
            db.execute('''INSERT OR REPLACE INTO selections VALUES(?,?,?,?,?,?,?,?,?,?)''',
                (day, row['underlying_key'], row['symbol'], row['option_key'], row['option_symbol'],
                 row['kind'], pct, eligible, stamp, ts))
        for row in signals + positions:
            for key, asset in [(row['underlying_key'], 'STOCK'), (row['option_key'], 'OPTION')]:
                db.execute('''INSERT INTO instruments VALUES(?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(day,instrument_key) DO UPDATE SET last_selected_at=excluded.last_selected_at''',
                    (day, key, row['symbol'], row['underlying_key'], asset, row['kind'],
                     row['option_symbol'], row['expiry'], row.get('lot', row.get('qty')), ts, ts))
    db.commit()
    return len(signals)


def save_candles(db, key, rows, now, schedule=None):
    """Never interpolate bars; exclude the forming minute and invalid API rows."""
    day = now.date()
    instrument = db.execute('SELECT first_tracked_at FROM instruments WHERE day=? AND instrument_key=?',
                            (day.isoformat(), key)).fetchone()
    first = datetime.fromisoformat(instrument[0]) if instrument else now
    records = []
    for row in day_candles(rows, day, schedule):
        stamp = datetime.fromisoformat(row['timestamp'])
        if stamp + timedelta(minutes=1) > now:
            continue
        records.append((day.isoformat(), key, row['timestamp'], row['open'], row['high'],
                        row['low'], row['close'], row['volume'], row.get('oi', 0),
                        row['source'], now.isoformat(), int(stamp + timedelta(minutes=1) <= first)))
    db.executemany('''INSERT INTO candles VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(day,instrument_key,timestamp) DO UPDATE SET open=excluded.open,
        high=excluded.high,low=excluded.low,close=excluded.close,volume=excluded.volume,
        oi=excluded.oi,source=excluded.source,collected_at=excluded.collected_at''', records)
    db.commit()


def collect_once(db, provider, config=DEFAULTS, now=None):
    fixed_time = now is not None
    now = now or datetime.now(IST)
    day = now.date().isoformat()
    schedule = provider.schedule(now.date())
    if not schedule or now < schedule.opened:
        heartbeat(db, now, 'WAITING_FOR_SESSION')
        return {'state': 'WAITING_FOR_SESSION'}
    sync_selections(db, config.db_path('live'), now, config)
    keys = [r[0] for r in db.execute('SELECT instrument_key FROM instruments WHERE day=?', (day,))]
    if not keys:
        heartbeat(db, now, 'WAITING_FOR_SELECTIONS')
        return {'state': 'WAITING_FOR_SELECTIONS'}
    heartbeat(db, now, 'COLLECTING')
    errors = []
    for key in keys:
        checked = now if fixed_time else datetime.now(IST)
        error = ''
        try:
            rows = provider.candles(key, now.date(), interval=1)
            save_candles(db, key, rows, checked, schedule)
        except Exception as exc:
            error = safe_error(exc, getattr(provider, 'token', ''))
            errors.append(key+': '+error)
        count, latest = db.execute('SELECT COUNT(*),MAX(timestamp) FROM candles WHERE day=? AND instrument_key=?',
                                   (day, key)).fetchone()
        db.execute('INSERT OR REPLACE INTO coverage VALUES(?,?,?,?,?,?)',
                   (day, key, checked.isoformat(), count, latest, error))
        db.commit()
        heartbeat(db, checked, 'COLLECTING', '; '.join(errors[:3]))
    finished = now if fixed_time else datetime.now(IST)
    state = 'PARTIAL' if errors else ('SESSION_ARCHIVED' if finished >= schedule.closed+timedelta(minutes=2) else 'RECORDING')
    heartbeat(db, finished, state, '; '.join(errors[:3]), completed=True)
    return {'state': state, 'instruments': len(keys), 'errors': len(errors)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--once', action='store_true')
    parser.add_argument('--strategy',choices=['v3','legacy'],default='v3')
    args = parser.parse_args()
    from v3_config import V3_DEFAULTS
    config=V3_DEFAULTS if args.strategy=='v3' else DEFAULTS
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    stop = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stop.set())
    path = archive_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with FileLock(str(path)+'.collector.lock').acquire(timeout=0), closing(connect_archive(path)) as db:
            provider = None
            try:
                while not stop.is_set():
                    result={}
                    try:
                        provider = provider or UpstoxProvider(config=config)
                        prior = db.execute('SELECT day,state FROM heartbeat WHERE id=1').fetchone()
                        now = datetime.now(IST)
                        if not args.once and prior and prior['day']==now.date().isoformat() and prior['state']=='SESSION_ARCHIVED':
                            stop.wait(30)
                            continue
                        result = collect_once(db, provider,config)
                        LOG.info('%s', result)
                        if args.once:
                            return int(result.get('errors', 0)>0)
                    except Exception as exc:
                        message = safe_error(exc, getattr(provider, 'token', ''))
                        db.rollback()
                        heartbeat(db, datetime.now(IST), 'ERROR', message)
                        LOG.error('%s', message)
                        if args.once:
                            return 1
                    # Fetch shortly after the next minute closes; no blocking of execution.
                    now = datetime.now(IST)
                    delay = 62-now.second-now.microsecond/1e6
                    # Each call returns all one-minute bars. At full-universe
                    # scale, polling every contract each minute exceeds the
                    # documented 2,000 calls/30min. Reserve 500 calls for other
                    # consumers; archive cadence may lag, execution never waits.
                    instruments=result.get('instruments',0) if 'result' in locals() else 0
                    delay=max(2,delay,math.ceil(instruments*1800/1500))
                    LOG.info('Next native-candle refresh in %.0fs; live tick execution is independent',delay)
                    deadline=time.monotonic()+delay
                    while not stop.is_set() and time.monotonic()<deadline:
                        stop.wait(min(30,max(0,deadline-time.monotonic())))
                        if not stop.is_set() and result.get('state') in {'RECORDING','PARTIAL'}:
                            heartbeat(db,datetime.now(IST),'WAITING_NEXT_REFRESH')
            finally:
                if provider:
                    provider.close()
    except Timeout:
        LOG.error('A minute collector already owns this archive')
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
