"""Versioned WAL ledger. Earlier strategy ledgers remain unchanged."""
from contextlib import closing
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path
import json
import sqlite3


def dumps(value):
    return json.dumps(value,default=lambda x:str(x),allow_nan=False,sort_keys=True)


SCHEMA='''
CREATE TABLE IF NOT EXISTS sessions(day TEXT PRIMARY KEY,mode TEXT NOT NULL,strategy TEXT NOT NULL,
 started_at TEXT NOT NULL,configuration TEXT NOT NULL,state TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS market_stocks(day TEXT NOT NULL,instrument_key TEXT NOT NULL,symbol TEXT,
 previous_close TEXT,session_open TEXT,ltp TEXT,change_previous TEXT,change_open TEXT,
 observed_at TEXT,last_trade_ms INTEGER NOT NULL,payload TEXT,quality TEXT,
 PRIMARY KEY(day,instrument_key));
CREATE TABLE IF NOT EXISTS setups(day TEXT NOT NULL,underlying_key TEXT NOT NULL,symbol TEXT NOT NULL,
 kind TEXT,qualified_at TEXT,qualification_ms INTEGER,qualification_reference TEXT,qualification_price TEXT,
 previous_close TEXT,session_open TEXT,option_key TEXT,option_symbol TEXT,strike TEXT,expiry TEXT,lot INTEGER,tick TEXT,
 pre_entry_high TEXT,reference_high TEXT,pullback_at TEXT,pullback_price TEXT,
 state TEXT NOT NULL,status_detail TEXT NOT NULL DEFAULT '',current_ltp TEXT,
 last_premium_ms INTEGER NOT NULL DEFAULT 0,last_quote_ms INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL,updated_at TEXT NOT NULL,
 PRIMARY KEY(day,underlying_key));
CREATE VIEW IF NOT EXISTS signals AS SELECT * FROM setups WHERE option_key IS NOT NULL;
CREATE TABLE IF NOT EXISTS trades(id TEXT PRIMARY KEY,day TEXT NOT NULL,underlying_key TEXT NOT NULL,
 symbol TEXT NOT NULL,kind TEXT NOT NULL,option_key TEXT NOT NULL,option_symbol TEXT NOT NULL,
 strike TEXT NOT NULL,expiry TEXT NOT NULL,qty INTEGER NOT NULL,tick TEXT NOT NULL,
 entry_at TEXT NOT NULL,entry_ms INTEGER NOT NULL,entry_price TEXT NOT NULL,entry_fee TEXT NOT NULL,
 initial_sl TEXT NOT NULL,initial_theoretical_sl TEXT NOT NULL,initial_effective_distance_pct TEXT NOT NULL,
 highest_premium TEXT NOT NULL,lowest_premium TEXT NOT NULL,trailing_sl TEXT NOT NULL,
 effective_distance_pct TEXT NOT NULL,current_ltp TEXT,marked_bid TEXT,mark_at TEXT,
 gross_unrealized TEXT,net_unrealized TEXT,safety_status TEXT NOT NULL,pending_exit TEXT,
 last_premium_ms INTEGER NOT NULL,last_quote_ms INTEGER NOT NULL,
 exit_at TEXT,exit_ms INTEGER,exit_price TEXT,exit_fee TEXT,exit_reason TEXT,
 gross_pnl TEXT,net_pnl TEXT,mfe TEXT,mae TEXT,UNIQUE(day,underlying_key));
CREATE TABLE IF NOT EXISTS state_events(id INTEGER PRIMARY KEY,day TEXT NOT NULL,underlying_key TEXT,
 trade_id TEXT,happened_at TEXT NOT NULL,state TEXT,event TEXT NOT NULL,premium TEXT,details TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS event_by_stock ON state_events(day,underlying_key,id);
CREATE TABLE IF NOT EXISTS fills(trade_id TEXT NOT NULL REFERENCES trades(id),side TEXT NOT NULL,
 happened_at TEXT NOT NULL,qty INTEGER NOT NULL,price TEXT NOT NULL,observed_vwap TEXT NOT NULL,
 fee TEXT NOT NULL,spread_cost TEXT NOT NULL,depth_slippage TEXT NOT NULL,extra_slippage TEXT NOT NULL,
 quote_payload TEXT NOT NULL,PRIMARY KEY(trade_id,side));
CREATE TABLE IF NOT EXISTS trailing_updates(trade_id TEXT NOT NULL REFERENCES trades(id),
 happened_at TEXT NOT NULL,premium_ms INTEGER NOT NULL,highest_premium TEXT NOT NULL,
 theoretical_sl TEXT NOT NULL,effective_sl TEXT NOT NULL,effective_distance_pct TEXT NOT NULL,
 PRIMARY KEY(trade_id,premium_ms));
CREATE TABLE IF NOT EXISTS observations(id INTEGER PRIMARY KEY,day TEXT NOT NULL,instrument_key TEXT NOT NULL,
 observed_at TEXT NOT NULL,trade_ms INTEGER NOT NULL,source TEXT NOT NULL,payload TEXT NOT NULL,
 UNIQUE(day,instrument_key,trade_ms,source));
CREATE TABLE IF NOT EXISTS heartbeat(id INTEGER PRIMARY KEY CHECK(id=1),timestamp TEXT,mode TEXT,state TEXT,
 last_error TEXT,universe_size INTEGER,scanned_count INTEGER,requested_keys INTEGER,
 websocket_keys INTEGER,subscription_limit INTEGER,feed_state TEXT);
CREATE TABLE IF NOT EXISTS capital_history(day TEXT NOT NULL,happened_at TEXT NOT NULL,
 deployed TEXT NOT NULL,gross_purchases TEXT NOT NULL,realized TEXT NOT NULL,
 unrealized TEXT,net TEXT,turnover TEXT NOT NULL,unknown_marks INTEGER NOT NULL,
 PRIMARY KEY(day,happened_at));
CREATE TABLE IF NOT EXISTS daily_summaries(day TEXT PRIMARY KEY,updated_at TEXT NOT NULL,payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS legacy_entry_locks(day TEXT NOT NULL,underlying_key TEXT NOT NULL,
 legacy_trade_id INTEGER NOT NULL,PRIMARY KEY(day,underlying_key));
CREATE TABLE IF NOT EXISTS exposure_peak(day TEXT PRIMARY KEY,amount TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS run_metrics(day TEXT PRIMARY KEY,net_peak TEXT,max_drawdown TEXT NOT NULL,
 unknown_samples INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS replay_checkpoint(id INTEGER PRIMARY KEY CHECK(id=1),content_hash TEXT NOT NULL,last_frame_at TEXT NOT NULL);
PRAGMA user_version=3;
'''


def connect(path):
    Path(path).parent.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(path,timeout=20);db.row_factory=sqlite3.Row
    db.execute('PRAGMA journal_mode=WAL');db.execute('PRAGMA synchronous=FULL')
    db.execute('PRAGMA foreign_keys=ON')
    db.executescript(SCHEMA)
    with db:
        db.execute('BEGIN IMMEDIATE')
        columns = {column[1] for column in db.execute('PRAGMA table_info(trades)')}
        if 'quarantined_at' not in columns:
            db.execute('ALTER TABLE trades ADD COLUMN quarantined_at TEXT')
            db.execute('ALTER TABLE trades ADD COLUMN quarantine_reason TEXT')
            db.execute('DROP INDEX IF EXISTS one_v3_open_stock')
            db.execute('''CREATE UNIQUE INDEX one_v3_open_stock ON trades(underlying_key)
                          WHERE exit_at IS NULL AND quarantined_at IS NULL''')
    return db


def rows(db,sql,args=()):return [dict(row) for row in db.execute(sql,args)]


def reader(path):
    db=sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=10)
    db.row_factory=sqlite3.Row
    return db


def save_row(db,table,record,where=None):
    """Table/column names are internal constants, never broker or UI input."""
    encoded={key:str(v) if isinstance(v,Decimal) else v for key,v in record.items()}
    if where:
        db.execute(f'UPDATE {table} SET '+','.join(key+'=?' for key in encoded)+' WHERE '+
                   ' AND '.join(key+'=?' for key in where),tuple(encoded.values())+tuple(where.values()))
    else:
        verb='INSERT OR REPLACE' if table=='capital_history' else 'INSERT'
        db.execute(f'{verb} INTO {table} ('+','.join(encoded)+') VALUES ('+
                   ','.join('?' for _ in encoded)+')',tuple(encoded.values()))


def session(db,day,now,mode,config):
    encoded=dumps(asdict(config))
    prior=db.execute('SELECT configuration FROM sessions WHERE day=?',(day,)).fetchone()
    if prior:
        old=json.loads(prior[0]);new=json.loads(encoded)
        if any(key in new and new[key]!=value for key,value in old.items()):
            raise RuntimeError('V3 session configuration changed; restore its recorded settings')
        if set(new)-set(old):
            db.execute('UPDATE sessions SET configuration=? WHERE day=?',(encoded,day))
            db.execute('''INSERT INTO state_events(day,happened_at,event,details) VALUES(?,?,?,?)''',
                (day,now,'CONFIG_SCHEMA_EXTENDED',dumps(dict(new_fields=sorted(set(new)-set(old))))))
    db.execute('INSERT OR IGNORE INTO sessions VALUES(?,?,?,?,?,?)',
               (day,mode,'V3_RETEST_TRAIL_5_PERCENT',now,encoded,'ACTIVE'))


def import_legacy_locks(db,path):
    if not Path(path).exists():return
    with closing(reader(path)) as old:
        exists=old.execute("SELECT 1 FROM sqlite_master WHERE name='trades'").fetchone()
        if not exists:return
        for row in old.execute('SELECT day,underlying_key,id FROM trades'):
            db.execute('INSERT OR IGNORE INTO legacy_entry_locks VALUES(?,?,?)',tuple(row))
    db.commit()
