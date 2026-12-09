from datetime import timedelta
import copy,json,time,queue
import pytest
from test_baseline import Harness,quote,START,CE,EQ
from engine import ActiveEngine
from market import PriorityFeed,BackgroundProvider
from v3_engine import RetestEngine
from v3_store import connect
from reporting import comparison,movements
import pandas as pd

class Records:
    def __init__(self):self.items=[]
    def emit(self,kind,**data):self.items.append((kind,copy.deepcopy(data)));return True

def opened(tmp_path,lot=150):
    h=Harness(tmp_path,lot=lot);h.engine=ActiveEngine(h.db,h.market,h.c,'replay',recorder=Records())
    for p in [100,90,100]:h.run(p)
    return h

@pytest.mark.parametrize('prices',[[100,90,100,110,108,104],[70,74,71,74,80,75],[100,99.95,100,100,95],[100,101,102,99,102,120,110]])
@pytest.mark.parametrize('spot',[104,96])
def test_identical_ordered_observations_match_frozen_v3(tmp_path,prices,spot):
    a=Harness(tmp_path/'a');b=Harness(tmp_path/'b');b.engine=ActiveEngine(b.db,b.market,b.c,'replay')
    for p in prices:a.run(p,spot=spot);b.run(p,spot=spot)
    assert a.trades==b.trades
    assert a.setup==b.setup
    a.db.close();b.db.close()

def test_fast_drop_recovery_without_scanning(tmp_path):
    h=opened(tmp_path);at=START+timedelta(seconds=2,milliseconds=100)
    q=quote(CE,110,at);q['_v4']=dict(receipt_ns=time.perf_counter_ns(),enqueue_ns=time.perf_counter_ns())
    h.engine.active_update(q,at)
    at+=timedelta(milliseconds=100);h.engine.active_update(quote(CE,103,at),at)
    at+=timedelta(milliseconds=100);h.engine.active_update(quote(CE,112,at),at)
    assert h.trades[0]['exit_price']=='102.95'
    assert h.db.execute("SELECT count(*) FROM fills WHERE side='sell'").fetchone()[0]==1
    assert any(k=='risk' and 'processing_ms' in r for k,r in h.engine.recorder.items)
    h.db.close()

def test_fast_path_cannot_enter_unowned_option(tmp_path):
    h=Harness(tmp_path);h.engine=ActiveEngine(h.db,h.market,h.c,'replay')
    h.run(100);h.run(90)
    assert h.engine.active_update(quote(CE,100,START+timedelta(seconds=2)),START+timedelta(seconds=2)) is None
    assert not h.trades
    h.db.close()

def test_duplicate_and_out_of_order_dont_lower_stop(tmp_path):
    h=opened(tmp_path);at=START+timedelta(seconds=2,milliseconds=100);q=quote(CE,110,at)
    h.engine.active_update(q,at);h.engine.active_update(q,at)
    older=quote(CE,90,at-timedelta(milliseconds=10));h.engine.active_update(older,at)
    assert not h.trades[0]['exit_at'] and h.trades[0]['trailing_sl']=='104.50'
    h.db.close()

def test_missing_depth_pending_exit_and_restart(tmp_path):
    h=opened(tmp_path);at=START+timedelta(seconds=3)
    h.engine.active_update(dict(quote(CE,94,at),bids=[]),at)
    assert h.trades[0]['pending_exit']=='TRAILING_SL_EXIT' and not h.trades[0]['exit_at']
    h.engine=ActiveEngine(h.db,h.market,h.c,'replay');h.engine.active_schedule=__import__('schedule').regular_schedule(at.date(),h.c.holidays);h.engine.actual_cutoff=h.engine.active_schedule.cutoff(h.c.eod_exit_at)
    at+=timedelta(milliseconds=100);h.engine.active_update(quote(CE,98,at),at)
    assert h.trades[0]['exit_reason']=='TRAILING_SL_EXIT'
    h.engine.active_update(quote(CE,98,at),at)
    assert h.db.execute("SELECT count(*) FROM fills WHERE side='sell'").fetchone()[0]==1
    h.db.close()

def test_priority_classification_book_updates_and_overflow():
    f=PriorityFeed(None,1500,Records(),capacity=2);f.active=frozenset([CE]);at=START
    f.offer(CE,quote(CE,100,at))
    book=quote(CE,100,at);book['quote_ms']+=20;book['bids'][0]['price']=50
    f.offer(CE,book)
    assert f.risk.qsize()==1 and f.counters['book_only']==1
    f.offer(CE,quote(CE,90,at+timedelta(milliseconds=50)))
    f.offer(CE,quote(CE,110,at+timedelta(milliseconds=100)))
    assert f.overflow_count==1
    assert [f.risk.get()['ltp'],f.risk.get()['ltp']]==[100,90]

def test_same_ltt_changed_price_is_conflict_not_trade():
    f=PriorityFeed(None,1500,Records());f.offer(CE,quote(CE,100,START))
    q=quote(CE,90,START);q['quote_ms']+=10;f.offer(CE,q)
    assert f.risk.qsize()==1 and f.counters['conflicting_trade']==1

def test_volume_not_used_as_event_trigger():
    f=PriorityFeed(None,1500,Records());q=quote(CE,100,START);f.offer(CE,q)
    q=dict(q,quote_ms=q['quote_ms']+10,volume=0);f.offer(CE,q)
    assert f.risk.qsize()==1

def test_many_positions_interleaved_fast_updates(tmp_path):
    h=Harness(tmp_path);h.market.eq['NSE_EQ|SECOND']='SECOND'
    h.market.options['NSE_EQ|SECOND']={k:[dict(v[0],key=v[0]['key']+'SECOND')] for k,v in h.market.options[EQ].items()}
    h.engine=ActiveEngine(h.db,h.market,h.c,'replay')
    for price in [100,90,100]:h.run(price)
    at=START+timedelta(seconds=3)
    for t in h.trades:h.engine.active_update(quote(t['option_key'],94,at),at)
    assert len(h.trades)==2 and all(t['exit_at'] for t in h.trades)
    h.db.close()

def test_clock_squareoff_signal_survives_absent_ticks(tmp_path):
    h=opened(tmp_path);h.market.omit={CE};h.run(100,now=START.replace(hour=15,minute=20))
    assert h.trades[0]['pending_exit']=='EOD_EXIT' and not h.trades[0]['exit_at']
    h.market.omit=set();h.run(100,now=START.replace(hour=15,minute=20,second=1))
    assert h.trades[0]['exit_reason']=='EOD_EXIT'
    h.db.close()

def test_entry_gate_cannot_disable_existing_risk_exit(tmp_path):
    h=opened(tmp_path);h.engine.enabled=lambda:False;at=START+timedelta(seconds=3)
    h.engine.active_update(quote(CE,94,at),at)
    assert h.trades[0]['exit_at']
    h.db.close()

def test_unmatched_comparison_explicit(tmp_path):
    h=opened(tmp_path);result=comparison(h.trades,[])
    assert result.iloc[0]['match']=='V3 only';h.db.close()

def test_subsecond_analysis_uses_observed_receipts():
    f=pd.DataFrame([dict(key=CE,receipt_ns=1_000_000_000,trade_ms=1,ltp=100),dict(key=CE,receipt_ns=1_100_000_000,trade_ms=2,ltp=94),dict(key=CE,receipt_ns=1_200_000_000,trade_ms=3,ltp=101)])
    r=movements(f);row=r[r.window_ms==250].iloc[0]
    assert row.max_down_pct==pytest.approx(-6) and row['at_least_5pct']==2

def test_priority_removed_after_exit(tmp_path):
    h=opened(tmp_path);f=PriorityFeed(None,1500,Records());h.market.stream=f;h.engine.refresh_active()
    assert CE in f.active
    at=START+timedelta(seconds=3);h.engine.active_update(quote(CE,94,at),at)
    assert CE not in f.active;h.db.close()

def test_stale_active_event_cannot_exit(tmp_path):
    h=opened(tmp_path);at=START+timedelta(seconds=3)
    h.engine.active_update(quote(CE,90,at),at+timedelta(seconds=31))
    assert not h.trades[0]['exit_at'];h.db.close()

def test_contention_rolls_back_then_retries(tmp_path):
    import sqlite3
    h=opened(tmp_path);h.db.execute('PRAGMA busy_timeout=10')
    lock=sqlite3.connect(h.c.db_path('replay'));lock.execute('BEGIN IMMEDIATE')
    at=START+timedelta(seconds=3)
    with pytest.raises(sqlite3.OperationalError):h.engine.active_update(quote(CE,94,at),at)
    lock.rollback();lock.close();assert not h.trades[0]['exit_at']
    h.engine.active_update(quote(CE,94,at),at);assert h.trades[0]['exit_at'];h.db.close()

def test_opening_burst_queue_is_bounded_and_ordered():
    f=PriorityFeed(None,1500,Records(),capacity=128)
    for i in range(1000):f.offer(CE,quote(CE,100+i*.05,START+timedelta(milliseconds=i)))
    assert f.risk.qsize()==128 and f.overflow_count==872
    times=[f.risk.get()['last_trade_ms'] for _ in range(128)]
    assert times==sorted(times)

def test_protobuf_decode_and_reconnect_snapshot():
    from google.protobuf.json_format import ParseDict
    from upstox_client.feeder.proto import MarketDataFeedV3_pb2
    f=PriorityFeed(None,1500,Records());f.active=frozenset([CE])
    def send(stamp,ltt,price,kind='live_feed'):
        data={'type':kind,'currentTs':str(stamp),'feeds':{CE:{'fullFeed':{'marketFF':{'ltpc':{'ltp':price,'ltt':str(ltt),'cp':99},'vtt':'1','marketLevel':{'bidAskQuote':[{'bidP':price-.05,'bidQ':'150','askP':price,'askQ':'150'}]}}}}}}
        f.on_message(None,ParseDict(data,MarketDataFeedV3_pb2.FeedResponse()).SerializeToString())
    stamp=int(START.timestamp()*1000);send(stamp,stamp,100,'initial_feed');send(stamp+100,stamp+100,94)
    assert f.epoch==1 and f.risk.qsize()==2
    send(stamp+200,stamp+100,94)
    assert f.risk.qsize()==2 and f.counters['book_only']==1
    send(stamp+300,stamp+100,94,'initial_feed')
    assert f.epoch==2
