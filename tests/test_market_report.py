"""Real-data report boundary tests. All mock observations stay in pytest temp dirs."""
from datetime import datetime, time, timedelta
from dataclasses import replace
import pytest
from settings import IST, Settings
from schedule import regular_schedule
from persistence import connect
from market_report import import_session, read_report, day_candles


class ReportProvider:
    token='NOT_A_REAL_TEST_TOKEN'
    def __init__(self,day):
        self.day=day
        self.clock=datetime.combine(day,time(15,29),IST)
        self.ms=int(self.clock.timestamp()*1000)
        self.missing=set()
        self.candle_error=False

    def schedule(self,day):return regular_schedule(day)

    def universe(self,day):
        equities={'NSE_EQ|MOCKA':'MOCK_ALPHA','NSE_EQ|MOCKB':'MOCK_BETA','NSE_EQ|MOCKC':'MOCK_NEUTRAL'}
        contracts={key:{side:[dict(key='NSE_FO|'+name+side,symbol=name+side,expiry=(day+timedelta(days=10)).isoformat(),
                   strike=100,lot=150,tick=.05,type=side,weekly=False)] for side in ('CE','PE')} for key,name in equities.items()}
        return equities,contracts

    def quotes(self,keys):
        result={}
        for key in keys:
            if key in self.missing:continue
            ltp=104 if key=='NSE_EQ|MOCKA' else (96 if key=='NSE_EQ|MOCKB' else 100)
            result[key]=dict(key=key,ltp=ltp,prev_close=100,high=110,low=90,open=100,
                volume=10000,last_trade_ms=self.ms,quote_ms=self.ms,source='upstox_rest_v3',bids=[],asks=[])
        return result

    def candles(self,key,day,unit='minutes',from_day=None):
        if self.candle_error:raise RuntimeError('mock history unavailable')
        return [dict(timestamp=datetime.combine(day,time(9,15),IST).isoformat(),open=100,high=105,low=99,close=104,volume=1000,oi=0,source='upstox_intraday_v3')]


@pytest.fixture
def report_env(tmp_path):
    day=datetime.now(IST).date()
    cfg=Settings(data_dir=tmp_path)
    db=connect(cfg.db_path('live'))
    yield day,cfg,db,ReportProvider(day)
    db.close()


def test_report_real_quotes_after_close_never_fabricates_trades(report_env):
    day,cfg,db,provider=report_env
    result=import_session(provider,day,cfg,db)
    assert result['quoted_count']==3
    assert result['gainers_count']==result['losers_count']==1
    assert {r['kind'] for r in result['candidates']}=={'CE','PE'}
    assert all(r['lot']==150 for r in result['candidates'])
    assert result['verified_net_pnl'] is None and result['pnl_status']=='NOT_RECORDED'
    assert not result['synthetic']
    assert db.execute('SELECT COUNT(*) FROM trades').fetchone()[0]==0
    assert db.execute('SELECT COUNT(*) FROM paper_orders').fetchone()[0]==0
    assert db.execute('SELECT COUNT(*) FROM entry_signals').fetchone()[0]==0
    assert read_report(db,day.isoformat())['status']=='READY'


def test_missing_option_and_candles_are_not_generated(report_env):
    day,cfg,db,provider=report_env
    provider.missing.add('NSE_FO|MOCK_ALPHACE')
    provider.candle_error=True
    report=import_session(provider,day,cfg,db)
    alpha=next(row for row in report['candidates'] if row['symbol']=='MOCK_ALPHA')
    assert alpha['option_ltp'] is None and alpha['option_candles']==[]
    assert report['warnings'] and report['verified_net_pnl'] is None


def test_wrong_date_quotes_cannot_be_todays_report(report_env):
    day,cfg,db,provider=report_env
    provider.ms-=86400000
    with pytest.raises(ValueError,match='no equity quotes belonging'):import_session(provider,day,cfg,db)
    stored=read_report(db,day.isoformat())
    assert stored['status']=='ERROR' and stored['data'] is None


def test_failed_refresh_preserves_actual_saved_report(report_env):
    day,cfg,db,provider=report_env
    import_session(provider,day,cfg,db)
    provider.ms-=86400000
    with pytest.raises(ValueError):import_session(provider,day,cfg,db)
    stored=read_report(db,day.isoformat())
    assert stored['status']=='ERROR' and stored['data']['quoted_count']==3


def test_report_refuses_synthetic_quote_source(report_env):
    day,cfg,db,provider=report_env
    actual=provider.quotes
    def fake(keys):
        result=actual(keys)
        for q in result.values():q['source']='SYNTHETIC'
        return result
    provider.quotes=fake
    with pytest.raises(ValueError,match='actual Upstox'):import_session(provider,day,cfg,db)


def test_candles_exclude_other_day_and_outside_hours(report_env):
    day,cfg,db,provider=report_env
    rows=provider.candles('NSE_EQ|MOCKA',day)
    rows+=[dict(rows[0],timestamp=datetime.combine(day,time(16,0),IST).isoformat())]
    rows+=[dict(rows[0],timestamp=datetime.combine(day-timedelta(days=1),time(10,0),IST).isoformat())]
    assert len(day_candles(rows,day))==1
