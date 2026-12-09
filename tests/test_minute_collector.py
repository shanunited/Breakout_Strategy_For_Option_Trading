"""Fixtures here are synthetic; collection never writes into the live ledger."""
from dataclasses import replace
from datetime import datetime, timedelta
import json
import sqlite3
import pytest
from settings import DEFAULTS, IST
from persistence import connect
from minute_collector import connect_archive, collect_once, save_candles, sync_selections
from schedule import regular_schedule


NOW = datetime(2026,10,27,11,2,5,tzinfo=IST)


def candle(stamp, close=102):
    return dict(timestamp=stamp.isoformat(),open=100,high=105,low=99,close=close,
                volume=1000,oi=250,source='TEST_ONLY_MOCK')


def ledger(config, now=NOW):
    db=connect(config.db_path('live'))
    day=now.date().isoformat()
    db.execute('''INSERT INTO signals(day,underlying_key,symbol,option_key,option_symbol,
        kind,expiry,strike,lot,reference_high,created_at,updated_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',
        (day,'NSE_EQ|TEST','TEST','NSE_FO|TESTCE','TEST CE','CE',day,100,50,105,now.isoformat(),now.isoformat()))
    stamp=int(now.timestamp()*1000)
    quote=dict(ltp=104,prev_close=100,last_trade_ms=stamp,quote_ms=stamp)
    db.execute('''INSERT INTO observations(day,instrument_key,observed_at,trade_ms,source,payload)
        VALUES(?,?,?,?,?,?)''',(day,'NSE_EQ|TEST',now.isoformat(),stamp,'TEST_ONLY_MOCK',json.dumps(quote)))
    db.commit();db.close()


class Candles:
    token='PRIVATE_TEST_TOKEN'
    def __init__(self, fail=False):self.fail=fail
    def schedule(self, day):return regular_schedule(day)
    def candles(self, key, day, interval):
        assert interval==1
        if self.fail and key.startswith('NSE_FO'):
            raise RuntimeError('Upstox data unavailable')
        return [candle(NOW.replace(minute=0,second=0)),
                candle(NOW.replace(minute=1,second=0)),
                candle(NOW.replace(minute=2,second=0))]


def test_completed_bars_dedup_corrections_and_no_interpolation(tmp_path):
    db=connect_archive(tmp_path/'minutes.sqlite3')
    rows=[candle(NOW.replace(minute=0,second=0)),candle(NOW.replace(minute=2,second=0))]
    save_candles(db,'TEST',rows,NOW)
    assert db.execute('SELECT COUNT(*) FROM candles').fetchone()[0]==1
    assert db.execute('SELECT timestamp FROM candles').fetchone()[0][11:16]=='11:00'
    rows[0]['close']=103
    save_candles(db,'TEST',rows,NOW)
    assert db.execute('SELECT COUNT(*),MAX(close) FROM candles').fetchone()[:]==(1,103)
    assert not db.execute("SELECT 1 FROM candles WHERE timestamp LIKE '%11:01:%'").fetchone()
    db.close()


def test_archive_is_separate_and_backfills_do_not_create_trades(tmp_path):
    cfg=replace(DEFAULTS,data_dir=tmp_path)
    ledger(cfg)
    db=connect_archive(tmp_path/'minutes.sqlite3')
    result=collect_once(db,Candles(),cfg,NOW)
    assert result==dict(state='RECORDING',instruments=2,errors=0)
    assert db.execute('SELECT COUNT(*),SUM(backfilled) FROM candles').fetchone()[:]==(4,4)
    selection=dict(db.execute('SELECT * FROM selections').fetchone())
    assert selection['eligible_now']==1 and selection['change_pct']==pytest.approx(4)
    # Subsequent completed minutes are recorded as observed after tracking began.
    collect_once(db,Candles(),cfg,NOW+timedelta(minutes=1))
    assert db.execute('SELECT COUNT(*),SUM(backfilled) FROM candles').fetchone()[:]==(6,4)
    with sqlite3.connect(cfg.db_path('live')) as live:
        assert live.execute('SELECT COUNT(*) FROM trades').fetchone()[0]==0
        assert live.execute('SELECT COUNT(*) FROM paper_orders').fetchone()[0]==0
        live.execute("UPDATE signals SET option_key='NSE_FO|NEW',option_symbol='NEW CE'")
    sync_selections(db,cfg.db_path('live'),NOW+timedelta(minutes=2),cfg)
    assert db.execute("SELECT COUNT(*) FROM instruments WHERE asset='OPTION'").fetchone()[0]==2
    db.close()


def test_partial_failure_remains_visible_and_recovers(tmp_path):
    cfg=replace(DEFAULTS,data_dir=tmp_path)
    ledger(cfg)
    db=connect_archive(tmp_path/'minutes.sqlite3')
    assert collect_once(db,Candles(fail=True),cfg,NOW)['state']=='PARTIAL'
    assert db.execute("SELECT last_error FROM coverage WHERE instrument_key='NSE_FO|TESTCE'").fetchone()[0]
    assert collect_once(db,Candles(),cfg,NOW)['state']=='RECORDING'
    assert db.execute("SELECT last_error FROM coverage WHERE instrument_key='NSE_FO|TESTCE'").fetchone()[0]==''
    db.close()


def test_stale_underlying_is_unknown_and_before_open_does_not_fetch(tmp_path):
    cfg=replace(DEFAULTS,data_dir=tmp_path)
    ledger(cfg)
    db=connect_archive(tmp_path/'minutes.sqlite3')
    collect_once(db,Candles(),cfg,NOW+timedelta(minutes=2))
    assert db.execute('SELECT eligible_now FROM selections').fetchone()[0] is None
    assert collect_once(db,Candles(fail=True),cfg,NOW.replace(hour=9,minute=0))['state']=='WAITING_FOR_SESSION'
    db.close()


def test_invalid_candle_is_not_silently_saved(tmp_path):
    db=connect_archive(tmp_path/'minutes.sqlite3')
    bad=candle(NOW.replace(minute=0,second=0));bad['high']=90
    with pytest.raises(ValueError,match='OHLC'):
        save_candles(db,'TEST',[bad],NOW)
    assert db.execute('SELECT COUNT(*) FROM candles').fetchone()[0]==0
    db.close()
