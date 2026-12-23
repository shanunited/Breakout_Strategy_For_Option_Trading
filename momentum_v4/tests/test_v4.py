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
def test_identical_ordered_observations_match_production_rules(tmp_path,prices,spot):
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


def send_quotes(feed,keys,stamp,price=100):
    from google.protobuf.json_format import ParseDict
    from upstox_client.feeder.proto import MarketDataFeedV3_pb2
    data={'type':'live_feed','currentTs':str(stamp),'feeds':{key:{'fullFeed':{'marketFF':{
        'ltpc':{'ltp':price,'ltt':str(stamp),'cp':99},'vtt':'1','marketLevel':{
        'bidAskQuote':[{'bidP':price-.05,'bidQ':'150','askP':price,'askQ':'150'}]}}}} for key in keys}}
    feed.on_message(None,ParseDict(data,MarketDataFeedV3_pb2.FeedResponse()).SerializeToString())


def test_record_only_does_not_accumulate_scanner_history():
    f=PriorityFeed(None,1500,Records(),buffer_scans=False)
    keys=['NSE_EQ|'+str(i) for i in range(218)]
    stamp=int(START.timestamp()*1000)
    for i in range(100):send_quotes(f,keys,stamp+i)
    assert len(f.cache)==218 and f.pending_count==0 and not f.pending
    assert f.counters['updates']==21800 and not f.recorder.items


def test_scanner_buffers_have_a_global_memory_bound_and_explicit_drops():
    f=PriorityFeed(None,1500,Records());keys=['NSE_EQ|'+str(i) for i in range(218)]
    stamp=int(START.timestamp()*1000)
    for i in range(60):send_quotes(f,keys,stamp+i)
    assert f.pending_count==8192 and sum(map(len,f.pending.values()))==8192
    assert f.counters['scan_buffer_drops']==218*60-8192 and f.overflow
    f.state='CONNECTED'
    # Use the fixture timestamp as current time for the inherited freshness check.
    f.quotes(keys,10**10)
    assert f.pending_count==0


def test_active_ticks_use_only_priority_queue_not_duplicate_scanner_buffer():
    f=PriorityFeed(None,1500,Records());f.active=frozenset([CE]);stamp=int(START.timestamp()*1000)
    for i in range(100):send_quotes(f,[CE],stamp+i)
    assert f.risk.qsize()==100 and f.pending_count==0 and not f.pending


def test_periodic_scan_cannot_skip_queued_high_then_breach(tmp_path):
    h=opened(tmp_path);feed=PriorityFeed(None,1500,Records());h.market.stream=feed;h.engine.refresh_active()
    at=START+timedelta(seconds=3);high=quote(CE,110,at);drop=quote(CE,103,at+timedelta(milliseconds=100))
    feed.offer(CE,high);feed.offer(CE,drop)
    h.engine.option(CE,drop,at+timedelta(milliseconds=100),False,h.engine.actual_cutoff)
    assert float(h.trades[0]['highest_premium'])==100 and not h.trades[0]['exit_at']
    h.engine.active_update(feed.risk.get(),at)
    h.engine.active_update(feed.risk.get(),at+timedelta(milliseconds=100))
    assert h.trades[0]['trailing_sl']=='104.50' and h.trades[0]['exit_price']=='102.95'
    risk=[r for k,r in h.engine.recorder.items if k=='risk']
    assert risk[-1]['breached'] and float(risk[-1]['highest_after'])==110
    assert risk[-1]['stop_after']=='104.50' and risk[-1]['trade_id']==h.trades[0]['id']
    assert 'quote' in risk[-1] and '_v4' not in risk[-1]['quote']
    h.db.close()


def test_risk_pump_retries_failed_event_before_later_price():
    import sqlite3
    from runtime import RiskPump
    class Engine:
        def __init__(self):self.db=self;self.calls=[];self.fail=True
        def rollback(self):pass
        def active_update(self,q):
            if self.fail:self.fail=False;raise sqlite3.OperationalError('locked')
            self.calls.append(q['ltp'])
    engine=Engine();feed=PriorityFeed(None,1500,Records());pump=RiskPump(engine,feed)
    feed.offer(CE,quote(CE,94,START));feed.offer(CE,quote(CE,110,START+timedelta(milliseconds=100)))
    with pytest.raises(sqlite3.OperationalError):pump.drain()
    assert pump.retry['ltp']==94 and feed.risk.qsize()==1
    pump.drain();assert engine.calls==[94,110] and pump.retry is None and pump.failures==1


def test_high_frequency_archive_is_only_for_active_positions(tmp_path):
    h=opened(tmp_path)
    assert h.db.execute('SELECT COUNT(*) FROM observations').fetchone()[0]==0
    at=START+timedelta(seconds=3);h.engine.active_update(quote(CE,94,at),at)
    count=len(h.engine.recorder.items)
    h.engine.active_update(quote(CE,110,at+timedelta(milliseconds=100)),at+timedelta(milliseconds=100))
    assert len(h.engine.recorder.items)==count
    assert any(k=='position_started' for k,r in h.engine.recorder.items)
    h.db.close()


def test_active_pending_exit_retries_on_book_only_update(tmp_path):
    h=opened(tmp_path);feed=PriorityFeed(None,1500,Records());h.market.stream=feed;h.engine.refresh_active()
    at=START+timedelta(seconds=3);q=dict(quote(CE,94,at),bids=[])
    h.engine.active_update(q,at);assert h.trades[0]['pending_exit']
    book=quote(CE,94,at);book['quote_ms']+=100
    h.engine.option(CE,book,at+timedelta(milliseconds=100),False,h.engine.actual_cutoff)
    assert h.trades[0]['exit_at'] and h.trades[0]['exit_reason']=='TRAILING_SL_EXIT'
    h.db.close()


def test_comparison_discloses_late_start_and_changed_entry_conditions(tmp_path):
    h=opened(tmp_path);row=h.trades[0]
    result=comparison([row],[],activation_at='2026-11-03T12:00:00+05:30')
    assert 'predates' in result.iloc[0]['Entry / coverage note']
    changed=dict(row,entry_price='101',qualification_reference='SESSION_OPEN')
    result=comparison([row],[changed])
    assert 'entry_price' in result.iloc[0]['Entry / coverage note'] and result.iloc[0]['Net difference'] is None
    h.db.close()


def test_periodic_scanner_is_not_a_high_frequency_recorder(tmp_path):
    h=Harness(tmp_path);h.engine=ActiveEngine(h.db,h.market,h.c,'replay',recorder=Records())
    for price in [100,101,102]:h.run(price)
    assert not h.trades and h.db.execute('SELECT COUNT(*) FROM observations').fetchone()[0]==0
    assert not [r for k,r in h.engine.recorder.items if k=='risk']
    h.db.close()


def test_historical_capture_date_is_filtered_before_display_limit(tmp_path):
    import sqlite3
    from reporting import telemetry
    path=tmp_path/'capture.sqlite3';stamp=int(START.timestamp()*1e9)
    old=json.dumps({'source_ms':stamp//1_000_000,'ltp':100})
    new=json.dumps({'source_ms':stamp//1_000_000+86_400_000,'ltp':110})
    with sqlite3.connect(path) as c:
        c.execute('CREATE TABLE records(id INTEGER PRIMARY KEY,kind TEXT,wall_ns INTEGER,payload TEXT)')
        c.execute('INSERT INTO records(kind,wall_ns,payload) VALUES(?,?,?)',('risk',stamp,old))
        c.executemany('INSERT INTO records(kind,wall_ns,payload) VALUES(?,?,?)',[('risk',stamp+86_400_000_000_000+i,new) for i in range(30001)])
    frame=telemetry(path,'risk',START.date().isoformat())
    assert len(frame)==1 and frame.iloc[0].ltp==100


def test_cached_entry_quote_is_retained_and_labelled_separately(tmp_path):
    import sqlite3
    from reporting import telemetry
    path=tmp_path/'capture.sqlite3';stamp=int(START.timestamp()*1e9)
    rows=[('position_started',stamp,{'trade_id':'one','capture_started_wall_ns':stamp+50_000_000}),
          ('risk',stamp+1,{'trade_id':'one','source_ms':stamp//1_000_000,'receipt_wall_ns':stamp,'ltp':100}),
          ('risk',stamp+2,{'trade_id':'one','source_ms':stamp//1_000_000+100,'receipt_wall_ns':stamp+100_000_000,'ltp':101})]
    with sqlite3.connect(path) as c:
        c.execute('CREATE TABLE records(id INTEGER PRIMARY KEY,kind TEXT,wall_ns INTEGER,payload TEXT)')
        c.executemany('INSERT INTO records(kind,wall_ns,payload) VALUES(?,?,?)',[(k,w,json.dumps(r)) for k,w,r in rows])
    frame=telemetry(path,'risk',START.date().isoformat())
    assert len(frame)==2 and set(frame.arrival_phase)=={'pre_entry_cache','active_feed'}


def test_after_close_discards_only_scan_batches_not_active_risk():
    f=PriorityFeed(None,1500,Records());f.set_scan_session('2026-12-10',True)
    f.active=frozenset([CE]);stamp=int(START.timestamp()*1000)
    send_quotes(f,['NSE_EQ|ONE',CE],stamp)
    assert f.pending_count==1 and f.risk.qsize()==1
    f.set_scan_session('2026-12-10',False)
    for i in range(1,100):send_quotes(f,['NSE_EQ|ONE'],stamp+i)
    assert f.pending_count==0 and not f.pending and f.risk.qsize()==1
    assert 'NSE_EQ|ONE' in f.cache and f.scan_session_drops==0


def test_scan_fault_is_sticky_today_and_resets_only_for_new_day():
    f=PriorityFeed(None,1500,Records());f.set_scan_session('2026-12-10',True)
    f.max_pending=1;stamp=int(START.timestamp()*1000)
    send_quotes(f,['NSE_EQ|ONE'],stamp);send_quotes(f,['NSE_EQ|ONE'],stamp+1)
    assert f.scan_session_drops==1 and f.counters['scan_buffer_drops']==1
    f.set_scan_session('2026-12-10',False);f.set_scan_session('2026-12-10',True)
    assert f.scan_session_drops==1
    f.set_scan_session('2026-12-11',True)
    assert f.scan_session_drops==0 and f.pending_count==0 and f.counters['scan_buffer_drops']==1


def test_new_day_reopens_scan_buffer_without_touching_risk_queue():
    f=PriorityFeed(None,1500,Records());f.set_scan_session('2026-12-10',False)
    f.offer(CE,quote(CE,94,START))
    f.set_scan_session('2026-12-11',True)
    send_quotes(f,['NSE_EQ|ONE'],int(START.timestamp()*1000))
    assert f.pending_count==1 and f.risk.get()['ltp']==94


@pytest.mark.parametrize('value,expected',[('1',1),('0.5',.5),('2',2)])
def test_configurable_free_disk_floor(monkeypatch,value,expected):
    from telemetry import minimum_free_bytes
    monkeypatch.setenv('V4_MIN_FREE_DISK_GIB',value)
    assert minimum_free_bytes()==int(expected*1024**3)


@pytest.mark.parametrize('value',['-1','nan','inf','invalid'])
def test_invalid_free_disk_floor_is_rejected(monkeypatch,value):
    from telemetry import minimum_free_bytes
    monkeypatch.setenv('V4_MIN_FREE_DISK_GIB',value)
    with pytest.raises(ValueError):minimum_free_bytes()


def test_default_free_disk_floor_is_one_gib(monkeypatch):
    from telemetry import minimum_free_bytes
    monkeypatch.delenv('V4_MIN_FREE_DISK_GIB',raising=False)
    assert minimum_free_bytes()==1024**3
