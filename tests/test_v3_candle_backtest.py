"""Causality, execution assumptions, and V3 rule regression for real-candle research."""
from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest

from schedule import regular_schedule
from settings import IST
from v3_candle_backtest import model_stock, plan_session, run_day
from v3_config import V3_DEFAULTS
from v3_execution import D


DAY = date(2026, 11, 5)
START = datetime(2026, 11, 5, 9, 15, tzinfo=IST)
CONTRACT = dict(key='OPTION', symbol='TEST 100 CE', strike=100, expiry='2026-11-23',
                lot=100, tick=.05, type='CE', weekly=False)
CFG = replace(V3_DEFAULTS, fee_per_order=0, buy_cost_bps=0, sell_cost_bps=0)


def bar(minute, o, h=None, l=None, c=None, volume=1000):
    return dict(timestamp=(START+timedelta(minutes=minute)).isoformat(), open=o,
                high=h if h is not None else o, low=l if l is not None else o,
                close=c if c is not None else o, volume=volume, oi=0)


def setup():
    return dict(day=str(DAY), symbol='TEST', underlying_key='STOCK', kind='CE',
                qualified_at=(START+timedelta(minutes=1)).isoformat(),
                qualification_reference='PREVIOUS_CLOSE', contract=CONTRACT)


def run(bars, path='HIGH_FIRST', cost_ticks=0):
    return model_stock(setup(), bars, regular_schedule(DAY), path, CFG, cost_ticks=cost_ticks)


def test_no_prequalification_candle_can_establish_option_high():
    bars = [bar(0, 1000, 1200, 900, 1100), bar(1, 10, 11, 10, 11), bar(2, 12, 13, 12, 13)]
    trade, events, _ = run(bars)
    assert trade['reference_high'] == '11'
    assert D(trade['entry_price']) == 11
    assert all(e['price'] != '1200' for e in events)


def test_equal_high_retest_enters_one_lot_and_trails_without_fixed_target():
    bars = [bar(1, 10, 10, 9.95, 10), bar(2, 19, 20, 19, 19.5)]
    trade, _, _ = run(bars)
    assert D(trade['entry_price']) == 10
    assert trade['qty'] == 100
    assert trade['initial_sl'] == '9.50'
    assert trade['highest_premium'] == '20'
    assert trade['exit_price'] == '19.00'
    assert trade['exit_reason'] == 'TRAILING_SL_EXIT'
    assert 'target' not in trade


def test_same_bar_high_low_order_changes_outcome_is_not_hidden():
    bars = [bar(1, 100, 110, 95, 105), bar(2, 112, 112, 100, 101)]
    high, _, _ = run(bars, 'HIGH_FIRST')
    low, _, _ = run(bars, 'LOW_FIRST')
    assert high['entry_price'] != low['entry_price']
    assert high['net_pnl'] != low['net_pnl']
    assert not high['execution_verified'] and not low['execution_verified']


def test_gap_through_stop_uses_observed_open_not_better_stop_price():
    bars = [bar(1, 10, 10, 9.95, 10), bar(2, 7, 8, 6, 7)]
    trade, _, _ = run(bars)
    assert D(trade['exit_price']) == 7
    assert trade['exit_phase'] == 'OPEN'


def test_zero_volume_cannot_create_fills_and_missing_exit_stays_unresolved():
    bars = [bar(1, 10, 10, 9.95, 10), bar(2, 5, 5, 5, 5, volume=0)]
    trade, _, _ = run(bars)
    assert trade['status'] == 'UNRESOLVED_MISSING_EXIT_CANDLE'
    assert trade['exit_price'] is None and trade['net_pnl'] is None


def test_adverse_allowance_applies_to_both_prices_once():
    bars = [bar(1, 10, 10, 9.95, 10), bar(2, 7, 8, 6, 7)]
    trade, _, _ = run(bars, cost_ticks=2)
    assert trade['entry_price'] == '10.10'
    assert trade['exit_price'] == '6.90'
    assert trade['net_pnl'] == '-320.00'


def test_close_only_ignores_intrabar_high_low_retest():
    bars = [bar(1, 10, 100, 1, 10), bar(2, 10, 110, .5, 10), bar(3, 10, 120, .25, 10)]
    trade, _, _ = run(bars, 'CLOSE_ONLY')
    assert trade is None


def test_eod_and_delayed_eod_use_actual_open_or_remain_unresolved():
    first = bar(1, 10, 10, 9.95, 10)
    cutoff_minutes = 365  # 09:15 + 365 minutes = 15:20.
    trade, _, _ = run([first, bar(cutoff_minutes, 11)])
    assert trade['exit_reason'] == 'EOD_EXIT' and D(trade['exit_price']) == 11
    trade, _, _ = run([first, bar(cutoff_minutes+2, 12)])
    assert trade['exit_reason'] == 'DELAYED_EOD_DATA_GAP'
    assert trade['missing_candle_gaps'] == 1


def test_late_qualified_stock_cannot_enter_after_cutoff():
    late = setup()
    late['qualified_at'] = (START+timedelta(minutes=360)).isoformat()
    trade, _, _ = model_stock(late, [bar(360, 10, 10, 9.95, 10)], regular_schedule(DAY), 'HIGH_FIRST', CFG)
    assert trade is None


def test_completed_stock_close_controls_qualification_and_atm_lock():
    equities = {'STOCK': 'TEST'}
    options = {'STOCK': {'CE': [CONTRACT, dict(CONTRACT, key='OTHER', strike=110)]}}
    stock = {'STOCK': [bar(0, 100, 110, 99, 102), bar(1, 102, 104, 101, 103), bar(2, 110)]}
    daily = {'STOCK': [dict(bar(0, 100), timestamp='2026-11-04T00:00:00+05:30'),
                       dict(bar(0, 10000), timestamp='2026-11-05T00:00:00+05:30')]}
    setups, audit = plan_session(equities, options, stock, daily, DAY, regular_schedule(DAY))
    assert setups[0]['qualified_at'] == (START+timedelta(minutes=2)).isoformat()
    assert setups[0]['qualification_price'] == 103
    assert setups[0]['option_key'] == 'OPTION'
    assert audit[0]['previous_close'] == 100


def test_missing_open_not_replaced_with_later_candle_open():
    stocks = {'STOCK': [bar(1, 104)]}
    daily = {'STOCK': [dict(bar(0, 100), timestamp='2026-11-04T00:00:00+05:30')]}
    setups, audit = plan_session({'STOCK': 'TEST'}, {'STOCK': {'CE': [CONTRACT]}}, stocks,
                                daily, DAY, regular_schedule(DAY))
    assert not setups and audit[0]['status'] == 'MISSING_CONFIRMED_SESSION_OPEN'


def test_intrabar_only_stock_touches_are_disclosed():
    stocks = {'STOCK': [bar(0, 100, 104, 99, 101)]}
    daily = {'STOCK': [dict(bar(0, 100), timestamp='2026-11-04T00:00:00+05:30')]}
    setups, audit = plan_session({'STOCK': 'TEST'}, {'STOCK': {'CE': [CONTRACT]}}, stocks,
                                daily, DAY, regular_schedule(DAY))
    assert not setups and audit[0]['status'] == 'INTRABAR_TOUCH_WITHOUT_CLOSE_CONFIRMATION'


def test_one_entry_even_when_later_candles_offer_another_retest():
    bars = [bar(1, 10, 10, 9.95, 10), bar(2, 9), bar(3, 10, 11, 9, 10)]
    _, events, _ = run(bars)
    assert sum(e['event'] == 'MODEL_RETEST_ENTRY' for e in events) == 1


def test_downside_qualification_locks_put():
    put = dict(CONTRACT, key='PUT', type='PE', symbol='TEST 100 PE')
    stocks = {'STOCK': [bar(0, 100, 100, 96, 96)]}
    daily = {'STOCK': [dict(bar(0, 100), timestamp='2026-11-04T00:00:00+05:30')]}
    setups, _ = plan_session({'STOCK': 'TEST'}, {'STOCK': {'PE': [put]}}, stocks,
                            daily, DAY, regular_schedule(DAY))
    assert setups[0]['kind'] == 'PE' and setups[0]['option_key'] == 'PUT'
