from datetime import date, datetime, timedelta
import json
from pathlib import Path
from dataclasses import replace

from streamlit.testing.v1 import AppTest

from daily_history import catalogue, complete
from daily_recorder import DailyRecorder
from schedule import ExchangeSchedule, SessionSchedule, regular_schedule
from settings import IST
from v3_candle_backtest import write_json
import v3_config

DAY = date(2026, 11, 6)


def report(day=DAY):
    scenario = dict(entries=1, closed=1, unresolved=0, winners=1, losers=0,
                    estimated_gross_pnl='1040', estimated_daily_net='1000', estimated_realized_net='1000',
                    estimated_charges='40', gross_purchases='10000', trades_with_missing_candle_gaps=0)
    return dict(day=str(day), result_type='HISTORICAL_CANDLE_MODEL', strategy='V3_RETEST_TRAIL_5_PERCENT',
                synthetic_prices=False, verified_execution=False, universe=218, stocks_with_data=218,
                qualified_stocks=1, intrabar_only_stocks=0, interval_minutes=1, cost_ticks_per_side=2,
                scenarios={p:dict(scenario) for p in ['HIGH_FIRST', 'LOW_FIRST', 'CLOSE_ONLY']},
                download_errors=dict(stocks={}, daily={}, options={}),
                trades=[dict(day=str(day), scenario='CLOSE_ONLY', symbol='TEST', entry_price='100', exit_price='110', net_pnl='1000')],
                events=[dict(scenario='CLOSE_ONLY', symbol='TEST', event='MODEL_RETEST_ENTRY', price='100')],
                eligibility=[dict(symbol='TEST', status='QUALIFIED')],
                coverage=[dict(scenario='CLOSE_ONLY', symbol='TEST', status='MODEL_CLOSED')],
                assumptions=['Historical estimates; no live executions.'])


class Provider:
    token = ''
    def __init__(self, schedule=regular_schedule(DAY)):
        self.value = schedule
    def schedule(self, day):
        return self.value


def now(hour, minute=0):
    return datetime(2026, 11, 6, hour, minute, tzinfo=IST)


def test_after_close_runs_once_and_survives_recorder_restart(tmp_path):
    calls = []
    def runner(days, root):
        calls.extend(days)
        value = report()
        write_json(root/str(DAY)/'1m/results.json', value)
        return {str(DAY): value}
    recorder = DailyRecorder(tmp_path, DAY)
    recorder.cycle(Provider(), now(15, 44), runner)
    assert not calls
    recorder.cycle(Provider(), now(15, 45), runner)
    assert calls == [DAY]
    DailyRecorder(tmp_path).cycle(Provider(), now(16), runner)
    assert calls == [DAY]


def test_holiday_is_recorded_closed_without_inventing_trades(tmp_path):
    recorder = DailyRecorder(tmp_path, DAY)
    state = recorder.cycle(Provider(None), now(20), lambda *_: (_ for _ in ()).throw(AssertionError()))
    assert state['days'][str(DAY)]['status'] == 'CLOSED'
    assert not list(tmp_path.glob('*/1m/results.json'))


def test_calendar_failure_is_retryable_and_never_treated_as_holiday(tmp_path):
    class Broken:
        token = 'private-test-secret'
        def schedule(self, day):
            raise RuntimeError('failed private-test-secret')
    recorder = DailyRecorder(tmp_path, DAY)
    state = recorder.cycle(Broken(), now(20))
    assert state['days'][str(DAY)]['status'] == 'ERROR'
    assert 'private-test-secret' not in (tmp_path/'recorder.json').read_text()
    assert 'retry_at' in state['days'][str(DAY)]


def test_partial_report_retries_after_backoff(tmp_path):
    calls=[]
    def runner(days, root):
        calls.extend(days)
        value=report();value['download_errors']['stocks']={'MISSING':'Unavailable'}
        write_json(root/str(DAY)/'1m/results.json',value)
        return {str(DAY):value}
    recorder=DailyRecorder(tmp_path,DAY)
    recorder.cycle(Provider(),now(16),runner)
    recorder.cycle(Provider(),now(16,30),runner)
    assert calls==[DAY]
    recorder.cycle(Provider(),now(17),runner)
    assert calls==[DAY,DAY]
    assert recorder.state['days'][str(DAY)]['status']=='PARTIAL'


def test_special_session_waits_for_confirmed_close_not_fixed_clock(tmp_path):
    special=ExchangeSchedule((SessionSchedule(now(18),now(19)),))
    calls=[]
    def runner(days,root):
        calls.extend(days);return {str(DAY):report()}
    recorder=DailyRecorder(tmp_path,DAY)
    recorder.cycle(Provider(special),now(18,45),runner)
    assert not calls
    recorder.cycle(Provider(special),now(19,15),runner)
    assert calls==[DAY]


def test_multiple_missed_days_catch_up_in_chronological_order(tmp_path):
    first=DAY-timedelta(days=1);calls=[]
    class Calendars:
        def schedule(self,day):return regular_schedule(day)
    def runner(days,root):
        calls.extend(days);return {str(days[0]):report(days[0])}
    DailyRecorder(tmp_path,first).cycle(Calendars(),now(20),runner)
    assert calls==[first,DAY]


def test_catalogue_rejects_synthetic_or_misdated_reports(tmp_path):
    value=report();value['synthetic_prices']=True
    write_json(tmp_path/str(DAY)/'1m/results.json',value)
    records,errors=catalogue(tmp_path)
    assert not records and errors
    value=report();value['day']='2026-11-05'
    write_json(tmp_path/str(DAY)/'1m/results.json',value)
    records,errors=catalogue(tmp_path)
    assert not records and errors


def test_unresolved_model_trade_is_partial():
    value=report();value['scenarios']['CLOSE_ONLY']['unresolved']=1
    assert not complete(value)


def test_daily_dashboard_dates_scenarios_details_and_exports(tmp_path,monkeypatch):
    monkeypatch.setattr(v3_config,'V3_DEFAULTS',replace(v3_config.V3_DEFAULTS,data_dir=tmp_path))
    root=tmp_path/'v3_historical'
    for day in [DAY,DAY-timedelta(days=1)]:
        write_json(root/str(day)/'1m/results.json',report(day))
    at=AppTest.from_file(Path('historical_dashboard.py').resolve(),default_timeout=45).run()
    assert not at.exception
    assert at.selectbox(key='history_day').value==str(DAY)
    assert next(m for m in at.metric if m.label=='Estimated net').value=='₹1,000.00'
    for path in ['HIGH_FIRST','LOW_FIRST','CLOSE_ONLY']:
        at.selectbox(key='history_scenario').set_value(path).run()
        assert not at.exception
    for view in ['Eligibility','Timeline','Coverage and assumptions','Trades']:
        at.segmented_control(key='history_view').set_value(view).run()
        assert not at.exception
    at.selectbox(key='history_day').set_value('2026-11-05').run()
    assert not at.exception
    assert len(at.get('download_button'))>=3


def test_daily_dashboard_empty_is_honest(tmp_path,monkeypatch):
    monkeypatch.setattr(v3_config,'V3_DEFAULTS',replace(v3_config.V3_DEFAULTS,data_dir=tmp_path))
    at=AppTest.from_file(Path('historical_dashboard.py').resolve(),default_timeout=45).run()
    assert not at.exception
    assert not at.metric
    assert any('No V3 historical sessions' in i.value for i in at.info)
