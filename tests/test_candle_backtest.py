"""Tests for causal OHLC approximations; mocked data never enters production records."""
from datetime import date, datetime, timedelta, time
from dataclasses import replace
import pytest
from candle_backtest import run_model, build_plan, breakout_price, write_results
from settings import Settings, IST

DAY=date(2026,10,26)
START=datetime(2026,10,26,9,15,tzinfo=IST)


def bar(offset,open=100,high=101,low=99,close=100,volume=10000):
    return dict(timestamp=(START+timedelta(minutes=offset)).isoformat(),open=open,high=high,low=low,
                close=close,volume=volume,oi=0,source='TEST_FIXTURE')


def case(tmp_path,kind='CE',capital=200000,lot=100):
    cfg=Settings(data_dir=tmp_path,capital=capital,fee_per_order=0,buy_cost_bps=0,sell_cost_bps=0)
    stock=dict(key='NSE_EQ|MOCK',symbol='MOCK',prev_close=100,pct=4 if kind=='CE' else -4)
    spot=104 if kind=='CE' else 96
    eq={stock['key']:[bar(i,spot,spot+1,spot-1,spot) for i in [0,5,10,15,20]]}
    contract=dict(key='NSE_FO|MOCK'+kind,symbol='MOCK '+kind,strike=100,lot=lot,tick=.05,expiry='2026-10-27',type=kind,weekly=False)
    options={stock['key']:{kind:[contract]}}
    quotes={contract['key']:[bar(0,99,100,98,99),bar(5,100,101,99,100),bar(10,101,102,100,101.5),bar(15,102,107,101,106)]}
    return cfg,[stock],eq,options,quotes


def run(data,interval=5,ticks=0):
    cfg,stocks,eq,opts,quotes=data
    return run_model(stocks,eq,opts,quotes,DAY,interval,cfg,ticks)


@pytest.mark.parametrize('kind',['CE','PE'])
def test_one_lot_strict_breakout_and_target(tmp_path,kind):
    result=run(case(tmp_path,kind))
    trade=result['trades'][0]
    assert trade['kind']==kind and trade['qty']==100
    assert trade['entry_price']==101.05 and trade['reference_high']==101
    assert trade['sl']==96.05 and trade['tp']==106.05
    assert trade['exit_reason']=='TARGET' and trade['gross_pnl']==500
    assert result['summary']['estimated_net_pnl']==500
    assert not result['summary']['verified_execution']


def test_equal_high_and_missing_quotes_cannot_enter(tmp_path):
    data=case(tmp_path)
    quotes=data[4]
    key=next(iter(quotes))
    quotes[key]=[bar(i,100,101,99,100) for i in [0,5,10,15]]
    assert not run(data)['trades']
    quotes.clear()
    assert not run(data)['trades']


def test_future_high_does_not_change_prior_entry(tmp_path):
    data=case(tmp_path)
    first=run(data)['trades'][0]['entry_price']
    next(iter(data[4].values())).append(bar(30,200,1000,190,900))
    assert run(data)['trades'][0]['entry_price']==first


def test_current_stock_candle_cannot_qualify_current_option_bar(tmp_path):
    cfg,stocks,eq,options,quotes=case(tmp_path)
    eq[stocks[0]['key']][0]=bar(0,100,104,99,100)
    # It becomes eligible at the close of 09:20 bar, only known at 09:25.
    plan,required,eligible=build_plan(stocks,eq,options,DAY,5,cfg)
    assert not plan[START+timedelta(minutes=5)]
    assert plan[START+timedelta(minutes=10)]
    data=(cfg,stocks,eq,options,quotes)
    # Re-arming at 09:25 prevents using that whole candle as an already-armed entry.
    assert run(data)['trades'][0]['entry_at']>=(START+timedelta(minutes=15)).isoformat()


def test_atm_selection_uses_previous_completed_stock_close(tmp_path):
    cfg,stocks,eq,options,quotes=case(tmp_path)
    base=options[stocks[0]['key']]['CE'][0]
    options[stocks[0]['key']]['CE']=[dict(base,strike=x,key=f'NSE_FO|{x}') for x in [100,105,120]]
    eq[stocks[0]['key']][2]=bar(10,119,120,118,119)
    plan,_,_=build_plan(stocks,eq,options,DAY,5,cfg)
    assert plan[START+timedelta(minutes=10)][0]['contract']['strike']==105
    assert plan[START+timedelta(minutes=15)][0]['contract']['strike']==120


def test_ambiguous_both_hit_stop_first(tmp_path):
    data=case(tmp_path)
    rows=next(iter(data[4].values()))
    rows[2]=bar(10,101,110,90,105)
    trade=run(data)['trades'][0]
    assert trade['exit_reason']=='STOP' and trade['gross_pnl']==-500
    assert trade['ambiguous']


def test_entry_bar_low_may_precede_entry_is_flagged(tmp_path):
    data=case(tmp_path)
    next(iter(data[4].values()))[2]=bar(10,100,102,95,101)
    trade=run(data)['trades'][0]
    assert trade['ambiguous'] and trade['exit_reason']=='STOP'
    assert 'may precede' in trade['ambiguity_detail']


def test_stop_gap_at_observed_open(tmp_path):
    data=case(tmp_path)
    next(iter(data[4].values()))[3]=bar(15,90,94,89,92)
    trade=run(data)['trades'][0]
    assert trade['exit_price']==90 and trade['exit_reason']=='STOP_GAP'
    assert trade['gross_pnl']<-500


def test_budget_fees_and_execution_allowance_count_before_entry(tmp_path):
    data=case(tmp_path,capital=10105)
    assert run(data)['summary']['trade_count']==1
    result=run(data,ticks=2)
    assert result['summary']['trade_count']==0
    assert result['summary']['rejection_counts']['CAPITAL_LIMIT']>=1


def test_daily_stock_duplicate_prevention(tmp_path):
    data=case(tmp_path)
    next(iter(data[4].values())).extend([bar(20,107,110,106,109),bar(25,109,115,108,114)])
    assert run(data)['summary']['trade_count']==1


def test_eod_observed_open_or_unresolved(tmp_path):
    data=case(tmp_path)
    rows=next(iter(data[4].values()))
    rows[3]=bar(15,102,104,100,103)
    result=run(data)
    assert result['summary']['unresolved_count']==1
    assert result['summary']['estimated_net_pnl'] is None
    rows.append(bar(365,103,104,102,103.5)) # 15:20
    result=run(data)
    assert result['trades'][0]['exit_reason']=='EOD'
    assert result['trades'][0]['exit_price']==103
    assert result['summary']['unresolved_count']==0


def test_cost_attribution_not_subtracted_twice(tmp_path):
    cfg,stocks,eq,options,quotes=case(tmp_path)
    cfg=replace(cfg,fee_per_order=20,buy_cost_bps=10,sell_cost_bps=20)
    result=run_model(stocks,eq,options,quotes,DAY,5,cfg,2)
    t=result['trades'][0]
    assert t['gross_pnl']==500
    assert t['net_pnl']==pytest.approx(500-t['entry_fee']-t['exit_fee']-20)
    assert t['entry_execution_allowance']==t['exit_execution_allowance']==10
    assert result['summary']['execution_cost_allowance']==20


def test_tick_strictness():
    assert breakout_price(101,.05)==101.05
    assert breakout_price(101.02,.05)==101.05
    assert breakout_price(101,.05,2)==101.15


def test_one_minute_causal_entry_and_exit(tmp_path):
    cfg,stocks,eq,options,quotes=case(tmp_path)
    for rows in [*eq.values(),*quotes.values()]:
        for row in rows:
            offset=int((datetime.fromisoformat(row['timestamp'])-START).total_seconds()/60)
            row['timestamp']=(START+timedelta(minutes=offset//5)).isoformat()
    result=run_model(stocks,eq,options,quotes,DAY,1,cfg,0)
    trade=result['trades'][0]
    assert trade['entry_at']==(START+timedelta(minutes=2)).isoformat()
    assert trade['exit_at']==(START+timedelta(minutes=4)).isoformat()
    assert trade['exit_reason']=='TARGET' and trade['qty']==100
    assert result['summary']['estimated_net_pnl']==500
    assert result['summary']['interval_minutes']==1
    assert result['summary']['model_eod_cutoff']=='15:20:00'


def test_missing_option_bar_does_not_arm_contract(tmp_path):
    data=case(tmp_path)
    key=next(iter(data[4]))
    # Stock first qualifies at 09:20, but this contract has no traded bar then.
    data[4][key]=[bar(0,99,100,98,99),bar(10,101,102,100,101.5),bar(15,102,107,101,106)]
    result=run(data)
    assert result['trades'][0]['entry_at']==(START+timedelta(minutes=15)).isoformat()


def test_first_option_trade_can_arm_without_prior_day_high(tmp_path):
    data=case(tmp_path)
    key=next(iter(data[4]))
    data[4][key]=[bar(5,100,101,99,100),bar(10,101,102,100,101.5),bar(15,102,107,101,106)]
    assert run(data)['trades'][0]['entry_at']==(START+timedelta(minutes=10)).isoformat()


def test_eod_carried_zero_volume_bar_is_only_an_indicative_mark(tmp_path):
    data=case(tmp_path)
    key=next(iter(data[4]))
    data[4][key]=[bar(0,99,100,98,99),bar(5,100,101,99,100),bar(10,101,102,100,101.5),
                  bar(360,103,104,102,103.5),bar(365,103.5,103.5,103.5,103.5,volume=0)]
    result=run(data)
    assert result['summary']['estimated_net_pnl'] is None
    assert result['summary']['unresolved_count']==1
    assert result['end_of_day_marks'][0]['last_observed_close']==103.5
    assert result['summary']['indicative_portfolio_net_at_last_observed_prices']==245
    assert not result['trades'][0]['exit_at']
    assert result['eligibility_history'][0]['eligible_at']==(START+timedelta(minutes=5)).isoformat()


def test_late_qualifier_is_audited_but_cannot_enter(tmp_path):
    data=case(tmp_path)
    key=data[1][0]['key']
    data[2][key]=[bar(365,104,105,103,104)]
    result=run(data)
    assert result['summary']['intraday_eligible_stock_count']==1
    assert result['summary']['entry_window_eligible_stock_count']==0
    assert not result['trades']
    assert result['by_stock'][0]['model_status']=='ENTRY_WINDOW_CLOSED'
    assert not result['eligibility_history'][0]['entry_window_open']


def test_fifteen_minute_model_exits_before_non_aligned_cutoff(tmp_path):
    cfg,stocks,eq,options,quotes=case(tmp_path)
    eq[stocks[0]['key']]=[bar(i,104,105,103,104) for i in [0,15,30,45]]
    key=next(iter(quotes))
    quotes[key]=[bar(0,99,100,98,99),bar(15,100,101,99,100),bar(30,101,102,100,101.5),
                 bar(45,102,104,100,103),bar(360,103,104,102,103)]
    result=run_model(stocks,eq,options,quotes,DAY,15,cfg,0)
    assert result['summary']['model_eod_cutoff']=='15:15:00'
    assert result['trades'][0]['exit_at'].endswith('15:15:00+05:30')
    assert result['trades'][0]['exit_reason']=='EOD'
