"""V3 unit/integration fixtures are explicitly synthetic and use isolated ledgers."""
from dataclasses import replace
from datetime import datetime,timedelta,time
import json
import pytest
from settings import IST
from v3_config import V3Settings
from v3_store import connect,rows,import_legacy_locks
from v3_engine import RetestEngine,qualification,fresh,select_option
from v3_execution import D,stop_level,fill
from v3_analytics import summary

START=datetime(2026,11,3,10,0,tzinfo=IST)
EQ='NSE_EQ|TEST';CE='NSE_FO|TESTCE';PE='NSE_FO|TESTPE'


def quote(key,price,now,tick='.05',lot=150,previous=100,opening=100):
    tick=D(tick);price=D(price)
    return dict(key=key,ltp=float(price),high=99999,open=opening,prev_close=previous,
        session_ms=int(now.replace(hour=0,minute=0,second=0,microsecond=0).timestamp()*1000),
        last_trade_ms=int(now.timestamp()*1000),quote_ms=int(now.timestamp()*1000),volume=100000,
        source='SYNTHETIC_REPLAY',bids=[dict(price=float(max(tick,price-tick)),qty=lot)],
        asks=[dict(price=float(price),qty=lot)])


class Market:
    def __init__(self,tick='.05',lot=150):
        self.now=START;self.tick=tick;self.lot=lot;self.price=100;self.spot=104
        self.previous=100;self.opening=100;self.omit=set();self.transform=lambda q:q
        self.eq={EQ:'TEST'}
        self.options={EQ:{k:[dict(key=CE if k=='CE' else PE,symbol='TEST '+k,underlying_key=EQ,
            type=k,strike=105,expiry='2026-11-23',lot=lot,tick=float(tick),weekly=False)] for k in ['CE','PE']}}
    def universe(self,day):return self.eq,self.options
    def quotes(self,keys):
        return {key:self.transform(quote(key,self.spot if key.startswith('NSE_EQ') else self.price,self.now,
            self.tick,self.lot,self.previous,self.opening)) for key in keys if key not in self.omit}


class Harness:
    def __init__(self,tmp_path,tick='.05',lot=150,**config):
        self.c=V3Settings(data_dir=tmp_path,fee_per_order=0,buy_cost_bps=0,sell_cost_bps=0,**config)
        self.db=connect(self.c.db_path('replay'));self.market=Market(tick,lot)
        self.engine=RetestEngine(self.db,self.market,self.c,'replay');self.step=0
    def run(self,price,spot=None,now=None):
        self.market.now=now or START+timedelta(seconds=self.step);self.step+=1
        self.market.price=price
        if spot is not None:self.market.spot=spot
        self.engine.cycle(self.market.now)
    @property
    def trades(self):return rows(self.db,'SELECT * FROM trades ORDER BY entry_at')
    @property
    def setup(self):return dict(self.db.execute('SELECT * FROM setups WHERE underlying_key=?',(EQ,)).fetchone())


@pytest.fixture
def h(tmp_path):
    h=Harness(tmp_path)
    yield h
    h.db.close()


@pytest.mark.parametrize('price,previous,opening,kind,ref',[
    (103,100,103,'CE','PREVIOUS_CLOSE'),(103,103,100,'CE','SESSION_OPEN'),
    (97,100,97,'PE','PREVIOUS_CLOSE'),(97,97,100,'PE','SESSION_OPEN'),
    (103,100,100,'CE','PREVIOUS_CLOSE+SESSION_OPEN'),(100,100,100,None,''),
    (103,100,110,'CONFLICT','CONTRADICTORY_REFERENCES')])
def test_dual_reference_qualification(price,previous,opening,kind,ref):
    out=qualification(price,previous,opening)
    assert out[0]==kind and out[3]==ref


@pytest.mark.parametrize('sequence',[[100,90,100],[95,85,95],[100,99.95,100],[70,74,71,74]])
@pytest.mark.parametrize('kind',['CE','PE'])
def test_ce_and_pe_high_retest_equality_is_a_buy(h,sequence,kind):
    h.market.spot=104 if kind=='CE' else 96
    for value in sequence:h.run(value)
    assert len(h.trades)==1
    assert h.trades[0]['kind']==kind and h.trades[0]['qty']==150
    assert D(h.trades[0]['entry_price'])==D(sequence[-1])
    assert D(h.setup['reference_high'])==D(max(sequence))
    assert h.db.execute("SELECT COUNT(*) FROM fills WHERE side='buy'").fetchone()[0]==1


@pytest.mark.parametrize('seq',[[100,100,100],[100,101,102],[100,99.99,100]])
def test_no_pullback_or_subtick_never_enters(h,seq):
    for value in seq:h.run(value)
    assert not h.trades


def test_qualification_locks_atm_and_ignores_earlier_high(h):
    h.run(900,spot=100)
    h.run(95,spot=104)
    assert h.setup['option_key']==CE and D(h.setup['pre_entry_high'])==95
    h.market.options[EQ]['CE'].append(dict(h.market.options[EQ]['CE'][0],key='NSE_FO|NEW',strike=140))
    h.run(90,spot=140);h.run(95,spot=99)
    assert h.setup['option_key']==CE
    assert len(h.trades)==1 and D(h.trades[0]['entry_price'])==95


def test_earlier_option_ltt_cannot_establish_postqualification_high(h):
    def older(q):
        if q['key'].startswith('NSE_FO'):q['last_trade_ms']-=1000
        return q
    h.market.transform=older;h.run(100)
    assert h.setup['pre_entry_high'] is None


def test_conflict_waits_for_first_unambiguous_observation(h):
    h.market.previous=100;h.market.opening=110
    h.run(100,spot=103)
    assert h.setup['state']=='CONFLICT' and not h.setup['option_key']
    h.run(100,spot=114)
    assert h.setup['kind']=='CE' and h.setup['option_key']==CE


def test_trailing_immediate_never_falls_no_fixed_target(h):
    for p in [100,90,100]:h.run(p)
    assert D(h.trades[0]['initial_sl'])==95
    for value,stop in [(110,104.5),(125,118.75),(140,133),(138,133),(135,133)]:
        h.run(value)
        assert D(h.trades[0]['trailing_sl'])==D(stop)
        assert D(h.setup['current_ltp'])==D(value)
        assert not h.trades[0]['exit_at']
    h.run(133)
    trade=h.trades[0]
    assert trade['exit_reason']=='TRAILING_SL_EXIT'
    assert D(trade['exit_price'])==D('132.95') and D(trade['gross_pnl'])>5*trade['qty']
    h.run(150);h.run(130);h.run(150)
    assert len(h.trades)==1
    assert h.db.execute("SELECT COUNT(*) FROM fills WHERE side='sell'").fetchone()[0]==1


def test_low_premium_tick_stops(tmp_path):
    h=Harness(tmp_path,tick='.01')
    for value in [1.1,1.09,1.1]:h.run(value)
    assert len(h.trades)==1 and D(h.trades[0]['initial_sl'])==D('1.04')
    for p,sl in [(1.2,1.14),(1.3,1.23),(1.4,1.33)]:
        h.run(p);assert D(h.trades[0]['trailing_sl'])==D(sl)
    h.run(1.33)
    assert D(h.trades[0]['exit_price'])==D('1.32')
    assert stop_level('.01','.01')[1]==D('.01')
    h.db.close()


def test_stop_signal_uses_ltp_not_wide_bid(h):
    for p in [100,90,100]:h.run(p)
    h.market.transform=lambda q:dict(q,bids=[{'price':70,'qty':150}]) if q['key']==CE else q
    h.run(102)
    assert not h.trades[0]['exit_at']
    h.run(80)
    assert D(h.trades[0]['exit_price'])==70  # actual bid, never clamped to stop


def test_missing_bid_keeps_exit_pending_then_fills(h):
    for p in [100,90,100]:h.run(p)
    h.market.transform=lambda q:dict(q,bids=[]) if q['key']==CE else q
    h.run(94)
    assert not h.trades[0]['exit_at'] and h.trades[0]['pending_exit']=='TRAILING_SL_EXIT'
    assert h.trades[0]['net_unrealized'] is None
    h.market.transform=lambda q:q;h.run(98)
    assert h.trades[0]['exit_reason']=='TRAILING_SL_EXIT'


def test_gap_fill_and_costs_reconcile(tmp_path):
    h=Harness(tmp_path);h.c=replace(h.c,fee_per_order=20,buy_cost_bps=10,sell_cost_bps=20)
    h.engine=RetestEngine(h.db,h.market,h.c,'replay')
    for p in [100,90,100,80]:h.run(p)
    t=h.trades[0]
    assert D(t['exit_price'])==D('79.95')
    assert D(t['net_pnl'])==D(t['gross_pnl'])-D(t['entry_fee'])-D(t['exit_fee'])
    assert summary(h.db,START.date().isoformat())['net']==float(D(t['net_pnl']))
    h.db.close()


def test_unlimited_capital_multiple_stocks_and_one_lot(tmp_path):
    h=Harness(tmp_path,lot=5000)
    h.market.eq['NSE_EQ|SECOND']='SECOND'
    h.market.options['NSE_EQ|SECOND']={k:[dict(v[0],key=v[0]['key']+'SECOND')] for k,v in h.market.options[EQ].items()}
    for p in [100,90,100]:h.run(p)
    assert len(h.trades)==2 and all(t['qty']==5000 for t in h.trades)
    state=summary(h.db,START.date().isoformat())
    assert state['gross_purchases']==1000000 and state['open_count']==2
    assert state['capital_limit']=='UNLIMITED' and 'remaining' not in state
    h.db.close()


def test_restart_and_duplicate_quotes_cannot_duplicate_entry(h):
    h.run(100);h.run(90)
    h.engine=RetestEngine(h.db,h.market,h.c,'replay')
    h.run(100)
    h.run(100,now=h.market.now)
    assert len(h.trades)==1
    h.run(110)
    h.engine=RetestEngine(h.db,h.market,h.c,'replay')
    assert D(h.trades[0]['trailing_sl'])==D('104.5')
    h.run(104)
    assert h.trades[0]['exit_reason']=='TRAILING_SL_EXIT'


def test_stale_feed_marks_unknown_without_inventing_exit(h):
    for p in [100,90,100]:h.run(p)
    h.market.omit={CE};h.run(90)
    assert not h.trades[0]['exit_at'] and h.trades[0]['net_unrealized'] is None
    assert summary(h.db,START.date().isoformat())['net'] is None
    h.market.omit=set();h.run(94)
    assert h.trades[0]['exit_reason']=='TRAILING_SL_EXIT'


def test_eod_and_missing_eod_quotes(h):
    for p in [100,90,100]:h.run(p)
    h.run(110,now=START.replace(hour=15,minute=20))
    assert h.trades[0]['exit_reason']=='EOD_EXIT'


def test_no_exit_without_market_session(h):
    for p in [100,90,100]:h.run(p)
    h.run(90,now=START.replace(hour=16))
    assert not h.trades[0]['exit_at'] and h.trades[0]['safety_status']=='UNRESOLVED_EOD'


def test_regular_open_required_not_preopen_indicative(h):
    h.market.transform=lambda q:dict(q,session_ms=0)
    h.run(100)
    assert not h.setup['kind'] and not h.trades


def test_live_engine_rejects_synthetic_quotes(h):
    h.engine=RetestEngine(h.db,h.market,h.c,'live')
    with pytest.raises(ValueError,match='authenticated Upstox'):h.run(100)


def test_executed_ask_sets_initial_stop_and_vwap_can_be_between_ticks(h):
    def book(q):
        if q['key']==CE:q['asks']=[dict(price=100.05,qty=75),dict(price=100.1,qty=75)]
        return q
    h.market.transform=book
    for p in [100,90,100]:h.run(p)
    t=h.trades[0]
    assert D(t['entry_price'])==D('100.075')
    assert D(t['initial_theoretical_sl'])==D('95.07125')
    assert D(t['initial_sl'])==D('95.05')
    assert D(t['highest_premium'])==D('100.075')


def test_wide_spread_retest_waits_until_book_is_executable(h):
    h.run(100);h.run(90)
    h.market.transform=lambda q:dict(q,bids=[dict(price=90,qty=150)]) if q['key']==CE else q
    h.run(100)
    assert not h.trades and 'wide spread' in h.setup['status_detail']
    assert h.setup['state']=='RETEST_TRIGGERED'
    h.market.transform=lambda q:q;h.run(100)
    assert len(h.trades)==1


def test_out_of_order_and_stale_option_values_cannot_create_pullback(h):
    h.run(100)
    def older(q):
        if q['key']==CE:q['last_trade_ms']-=2000
        return q
    h.market.transform=older;h.run(90)
    assert h.setup['reference_high'] is None
    h.market.transform=lambda q:dict(q,last_trade_ms=q['last_trade_ms']-60000) if q['key']==CE else q
    h.run(90)
    assert h.setup['reference_high'] is None
    h.market.transform=lambda q:q;h.run(90);h.run(100)
    assert len(h.trades)==1


def test_real_sqlite_reopen_preserves_armed_setup_and_trailing_stop(h):
    h.run(100);h.run(90)
    path=h.c.db_path('replay');h.db.close();h.db=connect(path)
    h.engine=RetestEngine(h.db,h.market,h.c,'replay')
    h.run(100);h.run(125)
    h.db.close();h.db=connect(path);h.engine=RetestEngine(h.db,h.market,h.c,'replay')
    assert D(h.trades[0]['trailing_sl'])==D('118.75')
    h.run(118.75)
    assert len(h.trades)==1 and h.trades[0]['exit_reason']=='TRAILING_SL_EXIT'


def test_no_retest_fill_after_entry_cutoff(h):
    h.run(100);h.run(90)
    h.run(100,now=START.replace(hour=15,minute=15))
    assert not h.trades and h.setup['status_detail']=='ENTRY WINDOW CLOSED'


def test_no_executable_quote_at_eod_remains_unresolved(h):
    for p in [100,90,100]:h.run(p)
    h.market.omit={CE}
    h.run(90,now=START.replace(hour=15,minute=20))
    assert not h.trades[0]['exit_at'] and h.trades[0]['safety_status']=='UNRESOLVED_EOD'
    assert h.trades[0]['pending_exit']=='EOD_EXIT'
    assert summary(h.db,START.date().isoformat())['net'] is None


def test_next_session_resets_eligibility_but_one_entry_per_day(h):
    for p in [100,90,100,94]:h.run(p)
    next_day=START+timedelta(days=1)
    for i,p in enumerate([100,90,100]):h.run(p,now=next_day+timedelta(seconds=i))
    assert len(h.trades)==2 and {t['day'] for t in h.trades}=={'2026-11-03','2026-11-04'}


def test_prior_unresolved_position_uses_documented_safety_exit(h):
    for p in [100,90,100]:h.run(p)
    h.run(110,now=START+timedelta(days=1))
    assert h.trades[0]['exit_reason']=='SYSTEM_SAFETY_EXIT'
    assert h.trades[0]['net_pnl'] is not None


def test_legacy_filled_stock_is_locked_for_day(h):
    h.db.execute('INSERT INTO legacy_entry_locks VALUES(?,?,?)',(START.date().isoformat(),EQ,42));h.db.commit()
    for p in [100,90,100]:h.run(p)
    assert not h.trades and h.setup['state']=='COMPLETED_FOR_DAY'


def test_decimal_atm_tie_uses_lower_strike(h):
    base=h.market.options[EQ]['CE'][0]
    result=select_option({'CE':[dict(base,strike=100.1),dict(base,key='NSE_FO|HIGH',strike=100.3)]},'100.2','2026-11-03','CE')
    assert result['strike']==100.1


def test_buffered_observations_are_sequential_and_peak_exposure_is_not_lost(h):
    h.run(100)
    def batch(q):
        if q['key']==CE:
            q['ticks']=[quote(CE,p,START+timedelta(seconds=i)) for i,p in [(1,90),(2,100),(3,140),(4,133)]]
        return q
    h.market.transform=batch;h.run(133,now=START+timedelta(seconds=5))
    t=h.trades[0]
    assert t['exit_at'] and D(t['highest_premium'])==140 and D(t['trailing_sl'])==133
    assert summary(h.db,START.date().isoformat())['peak_deployed']==15000
    assert summary(h.db,START.date().isoformat())['open_count']==0


def test_adverse_slippage_is_explicit_and_not_double_counted(tmp_path):
    h=Harness(tmp_path,slippage_ticks=1)
    for p in [100,90,100,90]:h.run(p)
    t=h.trades[0]
    assert D(t['entry_price'])==D('100.05') and D(t['exit_price'])==D('89.9')
    assert D(t['net_pnl'])==(D('89.9')-D('100.05'))*150
    assert summary(h.db,START.date().isoformat())['extra_slippage']==15
    h.db.close()


def test_official_special_session_and_holiday(h):
    from schedule import official_schedule
    day=START.date();opening=START.replace(hour=18,minute=0);closing=opening+timedelta(hours=1)
    timings=[dict(exchange=e,start_time=int(opening.timestamp()*1000),end_time=int(closing.timestamp()*1000)) for e in ['NSE','NFO']]
    schedule=official_schedule(day,timings,[])
    assert schedule.contains(opening) and schedule.cutoff(h.c.eod_exit_at).strftime('%H:%M')=='18:50'
    assert official_schedule(day,timings,[dict(date=day.isoformat(),closed_exchanges=['NFO'])]) is None
    h.market.schedule=lambda day:schedule
    for i,p in enumerate([100,90,100]):h.run(p,now=opening+timedelta(seconds=i+1))
    assert len(h.trades)==1
    h.run(110,now=opening.replace(minute=50))
    assert h.trades[0]['exit_reason']=='EOD_EXIT'


def test_missing_token_and_order_paths_are_blocked():
    from provider import UpstoxProvider,MarketDataError
    with pytest.raises(RuntimeError,match='missing'):UpstoxProvider(access_token='')
    p=UpstoxProvider(access_token='TEST_ONLY_NOT_REAL')
    try:
        for path in ['/v2/order/place','/v3/order/place','/v2/order/cancel']:
            with pytest.raises(MarketDataError,match='Read-only'):p.request('https://api.upstox.com'+path)
    finally:p.close()


def test_replay_checkpoint_idempotence_and_no_live_writes(tmp_path):
    from scripts.generate_v3_replay import generate
    from v3_worker import replay
    path=tmp_path/'synthetic.jsonl';generate(path)
    cfg=V3Settings(data_dir=tmp_path)
    first=replay(path,cfg);second=replay(path,cfg)
    assert first==second and not cfg.db_path('live').exists()
    day='2026-11-03'
    assert first[day]['open_count']==0 and first[day]['gross_purchases']>200000
    assert first[day]['peak_deployed']==494500
    db=connect(cfg.db_path('replay'))
    assert db.execute("SELECT COUNT(*) FROM fills WHERE side='buy'").fetchone()[0]==8
    assert db.execute("SELECT COUNT(*) FROM fills WHERE side='sell'").fetchone()[0]==8
    db.close()


def test_frame_from_future_is_not_read_early(h):
    h.run(100);h.run(90)
    future=int((h.market.now+timedelta(minutes=5)).timestamp()*1000)
    h.market.transform=lambda q:dict(q,last_trade_ms=future,quote_ms=future) if q['key']==CE else q
    h.run(100)
    assert not h.trades


def test_conflicting_duplicate_ltt_cannot_fake_a_retest(h):
    h.run(100);h.run(90);h.run(91)
    previous=h.market.now
    h.market.transform=lambda q:dict(q,last_trade_ms=int(previous.timestamp()*1000)) if q['key']==CE else q
    h.run(100)
    assert not h.trades and 'duplicate' in h.setup['status_detail']


def test_new_depth_can_fill_an_already_observed_retest_without_new_ltp(h):
    h.run(100);h.run(90)
    h.market.transform=lambda q:dict(q,asks=[]) if q['key']==CE else q
    h.run(100)
    assert not h.trades and h.setup['state']=='RETEST_TRIGGERED'
    previous=h.market.now
    h.market.transform=lambda q:dict(q,last_trade_ms=int(previous.timestamp()*1000)) if q['key']==CE else q
    h.run(100)
    assert len(h.trades)==1


def test_invalid_metadata_never_defaults_to_a_universal_tick(h):
    base=h.market.options[EQ]['CE'][0]
    assert select_option({'CE':[dict(base,tick=0)]},104,'2026-11-03','CE') is None
    assert select_option({'CE':[{k:v for k,v in base.items() if k!='tick'}]},104,'2026-11-03','CE') is None


def test_no_confirmed_regular_volume_means_no_qualification(h):
    h.market.transform=lambda q:dict(q,volume=0)
    h.run(100)
    assert not h.setup['kind'] and not h.trades


def test_late_qualifier_locks_contract_for_audit_but_cannot_enter(h):
    now=START.replace(hour=15,minute=16)
    for i,p in enumerate([100,90,100]):h.run(p,now=now+timedelta(seconds=i))
    assert h.setup['option_key']==CE and h.setup['reference_high'] is not None
    assert not h.trades


def test_option_observation_must_follow_the_qualification_confirmation(h):
    def delayed_equity(q):
        if q['key']==EQ:q['quote_ms']+=500
        return q
    h.market.transform=delayed_equity;h.run(100)
    assert h.setup['pre_entry_high'] is None
    assert h.setup['qualification_ms']==int(START.timestamp()*1000)+500


def test_incomplete_marks_flag_coverage_as_partial(h):
    for p in [100,90,100]:h.run(p)
    h.market.omit={CE};h.run(90)
    assert summary(h.db,START.date().isoformat())['coverage_incomplete']


def test_quarantine_preserves_entry_and_allows_new_trade_in_same_stock(h):
    for price in [100, 90, 100]:
        h.run(price)
    original = h.trades[0]
    next_day = START + timedelta(days=1)
    h.db.execute(
        "UPDATE trades SET quarantined_at=?, safety_status='QUARANTINED' WHERE id=?",
        (next_day.isoformat(), original['id']),
    )
    h.db.commit()
    for seconds, price in enumerate([100, 90, 100]):
        h.run(price, now=next_day + timedelta(seconds=seconds))
    assert len(h.trades) == 2
    assert h.trades[0]['safety_status'] == 'QUARANTINED'
    assert h.trades[0]['exit_at'] is None
    assert h.trades[1]['day'] == next_day.date().isoformat()
