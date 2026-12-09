"""Integration tests run the complete strategy against deterministic market data."""
from dataclasses import replace
from datetime import datetime, timedelta, time
import json
import sqlite3
import pytest
from engine import PaperEngine, connect, choose_option, quote_fresh
from execution import sim_fill, costs
from persistence import SCHEMA, session_config
from provider import DemoProvider
from risk import metrics
from settings import Settings, IST
from legacy_worker import process_once, replay

DAY='2026-10-26'
START=datetime(2026,10,26,10,0,tzinfo=IST)
CE='NSE_FO|SIM_ALPHACE'
PE='NSE_FO|SIM_BETAPE'


class Market(DemoProvider):
    def __init__(self):
        super().__init__(0,START)
        self.transform=lambda q:q
        self.disconnected=False
        self.omit=set()

    def quotes(self,keys):
        if self.disconnected:
            raise ConnectionError('mock market feed disconnected')
        result=super().quotes(keys)
        return {k:self.transform(q) for k,q in result.items() if k not in self.omit}


class Harness:
    def __init__(self,tmp_path,**settings):
        self.config=Settings(data_dir=tmp_path,**settings)
        self.path=self.config.db_path('replay')
        self.db=connect(self.path)
        self.market=Market()
        self.engine=PaperEngine(self.db,self.market,self.config,'replay')
        self.now=START

    def cycle(self,step,now=None):
        self.now=now or START+timedelta(seconds=step*15)
        self.market.now,self.market.step=self.now,step
        self.engine.cycle(self.now)

    @property
    def trades(self):
        return [dict(r) for r in self.db.execute('SELECT * FROM trades ORDER BY id')]

    @property
    def state(self):
        return metrics(self.trades,self.config)

    def close(self):
        self.db.close()


@pytest.fixture
def h(tmp_path):
    result=Harness(tmp_path)
    yield result
    result.close()


def test_ce_pe_one_lot_charges_pnl_and_budget(h):
    for step in range(4): h.cycle(step)
    a,b=h.trades
    assert {a['kind'],b['kind']}=={'CE','PE'}
    assert all(t['qty']==100 and t['sl']==t['entry_price']-5 and t['tp']==t['entry_price']+5 for t in h.trades)
    assert {t['exit_reason'] for t in h.trades}=={'STOP_LOSS','TARGET'}
    assert h.state['spent']==pytest.approx(18498.44)
    assert h.state['realized']==pytest.approx(-195.2)
    assert h.state['available']==pytest.approx(199804.8)
    assert h.state['remaining']==pytest.approx(181501.56)
    assert h.state['deployed']==0
    assert h.state['wins']==h.state['losses']==1
    assert h.state['win_rate']==50
    assert h.db.execute('SELECT COUNT(*) FROM paper_orders').fetchone()[0]==4
    for t in h.trades:
        assert t['realized_pnl']==pytest.approx(t['gross_pnl']-t['entry_fee']-t['exit_fee'])


def test_equality_is_not_breakout_and_no_lookahead(h):
    h.cycle(0)
    def equal(q):
        if q['key']==CE:
            q['ltp'],q['high']=101,101
        if q['key']==PE:
            q['ltp'],q['high']=81,81
        return q
    h.market.transform=equal
    h.cycle(1)
    assert h.trades==[]
    h.market.transform=lambda q:q
    h.cycle(2)
    assert len(h.trades)==1
    assert h.trades[0]['breakout_high']==101
    assert h.trades[0]['entry_price']==108.2


def test_two_lakh_including_entry_fees(tmp_path):
    h=Harness(tmp_path,fee_per_order=1,buy_cost_bps=0,sell_cost_bps=0)
    try:
        def expensive(q):
            if q['key']==CE:
                price=1998 if h.market.step==0 else 1999.8
                q.update(ltp=price,high=1999 if h.market.step==0 else price,
                         asks=[{'price':2000,'qty':100}],bids=[{'price':1999.5,'qty':100}])
            return q
        h.market.transform=expensive
        h.market.omit.add(PE)
        h.cycle(0); h.cycle(1)
        assert not h.trades
        assert h.db.execute('SELECT reason FROM rejections WHERE underlying_key=? ORDER BY id DESC',('NSE_EQ|DEMOA',)).fetchone()[0]=='Rejected — capital limit'
    finally: h.close()


def test_budget_does_not_recycle_but_policy_can(tmp_path):
    def execute(folder,recycle):
        h=Harness(folder,capital=11000,recycle_capital=recycle,fee_per_order=0,buy_cost_bps=0,sell_cost_bps=0)
        try:
            h.market.omit.add(PE)
            h.cycle(0);h.cycle(1);h.cycle(2)
            h.market.omit.clear()
            h.cycle(3)
            def pe_break(q):
                if q['key']==PE:
                    q.update(ltp=84,high=84,asks=[{'price':84.2,'qty':100}],bids=[{'price':83.9,'qty':100}])
                return q
            h.market.transform=pe_break
            h.cycle(4)
            return len(h.trades),h.state
        finally:h.close()
    count,state=execute(tmp_path/'no',False)
    assert count==1 and state['spent']<11000
    count,state=execute(tmp_path/'yes',True)
    assert count==2 and state['spent']>11000 and state['deployed']<11000


def test_no_duplicate_after_restart(h):
    h.cycle(0);h.cycle(1)
    assert len(h.trades)==2
    h.db.close()
    h.db=connect(h.path)
    h.engine=PaperEngine(h.db,h.market,h.config,'replay')
    for step in range(2,6):h.cycle(step)
    assert len(h.trades)==2
    assert h.db.execute('SELECT COUNT(*) FROM paper_orders').fetchone()[0]==4


@pytest.mark.parametrize('problem',['missing','stale','spread','depth','nan','high'])
def test_invalid_option_data_never_fills(h,problem):
    h.cycle(0)
    if problem=='missing': h.market.omit={CE,PE}
    def bad(q):
        if q['key'].startswith('NSE_FO'):
            if problem=='stale':q['last_trade_ms']-=90000
            elif problem=='spread':q['asks']=[{'price':q['ltp']*2,'qty':10000}]
            elif problem=='depth':q['asks']=[{'price':q['ltp'],'qty':99}]
            elif problem=='nan':q['ltp']=float('nan')
            elif problem=='high':q['high']=0
        return q
    h.market.transform=bad
    if problem=='nan':
        # Non-finite data is rejected by the observation boundary, atomically.
        with pytest.raises(ValueError):h.cycle(1)
    else:h.cycle(1)
    assert not h.trades


def test_stale_stock_and_repeated_tick_cannot_enter(h):
    h.cycle(0)
    def old(q):
        if q['key'].startswith('NSE_EQ'): q['last_trade_ms']-=90000
        return q
    h.market.transform=old
    h.cycle(1)
    assert not h.trades
    h.market.transform=lambda q:q
    h.market.step=1;h.market.now=START
    h.engine.cycle(START)  # same last trade timestamp is not a second event
    assert not h.trades


def test_disconnection_clears_marks_and_recovery(h):
    h.cycle(0);h.cycle(1)
    h.market.disconnected=True
    ok,msg=process_once('replay',h.config,h.market,h.db,START+timedelta(seconds=30))
    assert not ok and 'disconnected' in msg
    assert len(h.trades)==2 and all(t['mark_pnl'] is None for t in h.trades)
    assert h.db.execute('SELECT state FROM heartbeat').fetchone()[0]=='ERROR'
    h.market.disconnected=False
    h.cycle(3)
    assert all(t['exit_at'] for t in h.trades)


def test_eod_closes_and_never_enters_at_cutoff(h):
    h.cycle(0);h.cycle(1)
    h.cycle(1,datetime(2026,10,26,15,20,tzinfo=IST))
    assert {t['exit_reason'] for t in h.trades}=={'EOD_SQUARE_OFF'}
    assert h.state['deployed']==0
    summary=json.loads(h.db.execute('SELECT payload FROM daily_summaries').fetchone()[0])
    assert summary['status']=='COMPLETE' and summary['open_count']==0
    assert (h.config.data_dir/'summaries/replay'/f'{DAY}.json').exists()


def test_missing_eod_bid_is_unresolved_and_blocks_new_session(h):
    h.cycle(0);h.cycle(1)
    def no_bid(q):
        if q['key'].startswith('NSE_FO'):q['bids']=[]
        return q
    h.market.transform=no_bid
    h.cycle(1,datetime(2026,10,26,15,20,tzinfo=IST))
    h.cycle(1,datetime(2026,10,26,15,31,tzinfo=IST))
    assert all(t['exit_at'] is None and t['safety_status']=='UNRESOLVED_EOD' for t in h.trades)
    h.cycle(0,datetime(2026,10,27,10,0,tzinfo=IST))
    h.cycle(1,datetime(2026,10,27,10,0,15,tzinfo=IST))
    assert len(h.trades)==2
    h.market.transform=lambda q:q
    h.cycle(2,datetime(2026,10,27,10,0,30,tzinfo=IST))
    assert all(t['exit_reason']=='SYSTEM_SAFETY' for t in h.trades[:2])


def test_daily_reset_keeps_history(h):
    for i in range(4):h.cycle(i)
    h.cycle(0,datetime(2026,10,27,10,0,tzinfo=IST))
    h.cycle(1,datetime(2026,10,27,10,0,15,tzinfo=IST))
    assert len(h.trades)==4
    assert h.db.execute('SELECT COUNT(*) FROM sessions').fetchone()[0]==2
    assert {t['day'] for t in h.trades}=={DAY,'2026-10-27'}


def test_ambiguous_interval_stop_first_actual_bid(h):
    h.cycle(0);h.cycle(1)
    ce=next(t for t in h.trades if t['kind']=='CE')
    def ambiguous(q):
        if q['key']==CE:
            q.update(ltp=100,high=110,interval_low=90,interval_high=115,
                     interval_from_ms=ce['last_quote_ms'],bids=[{'price':99.8,'qty':100}])
            evidence=dict(q,ltp=96,bids=[{'price':95.8,'qty':100}])
            q['interval_quotes']=[evidence]
        return q
    h.market.transform=ambiguous
    h.cycle(2)
    trade=next(t for t in h.trades if t['kind']=='CE')
    assert trade['exit_reason']=='STOP_LOSS' and trade['ambiguous']==1
    assert trade['exit_price']==95.8  # worst observed bid, never an invented stop fill


def test_ambiguous_without_stop_depth_is_unresolved(h):
    h.cycle(0);h.cycle(1)
    ce=next(t for t in h.trades if t['kind']=='CE')
    def ambiguous(q):
        if q['key']==CE:
            q.update(ltp=103,high=115,interval_low=90,interval_high=115,
                     interval_from_ms=ce['last_quote_ms'],bids=[{'price':102.8,'qty':100}])
        return q
    h.market.transform=ambiguous
    h.cycle(2)
    trade=next(t for t in h.trades if t['kind']=='CE')
    assert not trade['exit_at'] and trade['ambiguous']==1
    assert trade['safety_status']=='AMBIGUOUS_NO_STOP_BID'


def test_full_session_range_cannot_trigger_false_exit(h):
    h.cycle(0);h.cycle(1)
    def session_range(q):
        if q['key']==CE:
            q.update(ltp=103,high=200,low=1,bids=[{'price':102.9,'qty':100}])
        return q
    h.market.transform=session_range
    h.cycle(2)
    assert next(t for t in h.trades if t['kind']=='CE')['exit_at'] is None


def test_gap_stop_uses_executable_bid(h):
    h.cycle(0);h.cycle(1)
    def gap(q):
        if q['key']==CE:q.update(ltp=80,bids=[{'price':79,'qty':100}])
        return q
    h.market.transform=gap
    h.cycle(2)
    trade=next(t for t in h.trades if t['kind']=='CE')
    assert trade['exit_reason']=='STOP_LOSS' and trade['exit_price']==79
    assert trade['gross_pnl']<-500


def test_target_requires_executable_bid(h):
    h.cycle(0);h.cycle(1)
    def target(q):
        if q['key']==CE:q.update(ltp=108,high=108,bids=[{'price':106.9,'qty':100}])
        return q
    h.market.transform=target
    h.cycle(2)
    assert next(t for t in h.trades if t['kind']=='CE')['exit_at'] is None


def test_confirmation_uses_original_reference(tmp_path):
    h=Harness(tmp_path,confirmation_ticks=2)
    try:
        h.cycle(0);h.cycle(1)
        assert not h.trades
        h.cycle(2)
        assert len(h.trades)==1 and h.trades[0]['kind']=='CE'
        assert h.trades[0]['breakout_high']==101
    finally:h.close()


def test_optional_guardrails(tmp_path):
    h=Harness(tmp_path,max_open=1,max_trades=1)
    try:
        h.cycle(0);h.cycle(1)
        assert len(h.trades)==1
        assert h.db.execute("SELECT COUNT(*) FROM rejections WHERE reason LIKE '%limit%'").fetchone()[0]>=1
    finally:h.close()


def test_session_config_is_immutable_and_historical_metrics(h):
    h.cycle(0)
    changed=replace(h.config,capital=300000)
    assert session_config(h.db,DAY,changed).capital==200000
    h.engine=PaperEngine(h.db,h.market,changed,'replay')
    with pytest.raises(RuntimeError,match='Session configuration changed'):h.cycle(1)
    assert not h.trades


def test_legacy_database_migration(tmp_path):
    path=tmp_path/'old.sqlite3'
    db=sqlite3.connect(path);db.executescript(SCHEMA);db.close()
    db=connect(path)
    assert 'ambiguous' in {r[1] for r in db.execute('PRAGMA table_info(trades)')}
    assert db.execute('PRAGMA user_version').fetchone()[0]==2
    db.close()


def test_depth_vwap_and_spread_slippage(h):
    def walk(q):
        if q['key']==CE:q['asks']=[{'price':q['ltp']+.1,'qty':50},{'price':q['ltp']+.3,'qty':50}]
        return q
    h.market.transform=walk
    h.cycle(0);h.cycle(1)
    trade=next(t for t in h.trades if t['kind']=='CE')
    assert trade['entry_price']==102.2
    assert trade['entry_slippage']==10
    assert trade['entry_spread']>0
    assert trade['entry_fee']==costs(h.config,102.2,100,'buy')


def test_only_monthly_nearest_unexpired_atm():
    monthly=[dict(expiry='2026-10-29',lot=125,strike=x,weekly=False) for x in [95,100,105]]
    weekly=dict(expiry='2026-10-27',lot=100,strike=100,weekly=True)
    xs={'CE':monthly+[weekly,dict(expiry='2026-09-30',lot=100,strike=100)]}
    assert choose_option(xs,102,DAY,'CE')==monthly[1]
    assert choose_option(xs,102,'2026-11-01','CE') is None


def test_replay_timestamp_order_and_restart_safe(tmp_path):
    cfg=Settings(data_dir=tmp_path)
    p=tmp_path/'ticks.jsonl'
    frames=[]
    for i in range(4):
        now=START+timedelta(seconds=i*15)
        market=DemoProvider(i,now)
        frames.append(dict(timestamp=now.isoformat(),synthetic=True,equities=market.eq,options=market.options,
                           quotes=market.quotes(list(market.eq)+[CE,PE])))
    p.write_text('\n'.join(json.dumps(f) for f in frames),encoding='utf-8')
    assert replay(p,cfg)==4
    assert replay(p,cfg)==4
    db=connect(cfg.db_path('replay'))
    assert db.execute('SELECT COUNT(*) FROM trades').fetchone()[0]==2
    db.close()
    p.write_text(json.dumps(frames[1])+'\n'+json.dumps(frames[0]),encoding='utf-8')
    with pytest.raises(ValueError,match='strictly increasing'):replay(p,replace(cfg,data_dir=tmp_path/'bad'))


def test_no_order_placement_code():
    from pathlib import Path
    for name in ('provider.py','feed.py','worker.py','engine.py','execution.py'):
        source=Path(name).read_text(encoding='utf-8-sig')
        assert '/order/place' not in source and 'OrderApi(' not in source


def test_daily_loss_limit_blocks_new_stock_in_complete_session(tmp_path):
    cfg=Settings(data_dir=tmp_path,max_daily_loss=100)
    replay('examples/synthetic_session.jsonl',cfg)
    db=connect(cfg.db_path('replay'))
    try:
        assert db.execute('SELECT COUNT(*) FROM trades').fetchone()[0]==2
        assert db.execute("SELECT COUNT(*) FROM rejections WHERE reason='Rejected — daily loss limit'").fetchone()[0]==1
    finally:db.close()


def test_stop_trigger_latches_until_bid_depth_returns(h):
    h.cycle(0);h.cycle(1)
    def missing(q):
        if q['key']==CE:q.update(ltp=90,bids=[])
        return q
    h.market.transform=missing
    h.cycle(2)
    ce=next(t for t in h.trades if t['kind']=='CE')
    assert not ce['exit_at'] and ce['pending_exit']=='STOP_LOSS'
    def recovered(q):
        if q['key']==CE:q.update(ltp=100,bids=[{'price':99.8,'qty':100}])
        return q
    h.market.transform=recovered
    h.cycle(3)
    ce=next(t for t in h.trades if t['kind']=='CE')
    assert ce['exit_reason']=='STOP_LOSS' and ce['exit_price']==99.8


def test_optional_reentry_stays_one_lot(tmp_path):
    h=Harness(tmp_path,one_entry_per_stock=False)
    try:
        for i in range(4):h.cycle(i)
        def new_breakout(q):
            if q['key']==CE:q.update(ltp=110,high=110,asks=[{'price':110.2,'qty':100}],bids=[{'price':109.9,'qty':100}])
            return q
        h.market.transform=new_breakout
        h.cycle(4)
        ce=[t for t in h.trades if t['kind']=='CE']
        assert len(ce)==2 and all(t['qty']==100 for t in ce)
    finally:h.close()
