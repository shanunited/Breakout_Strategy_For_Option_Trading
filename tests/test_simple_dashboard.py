"""Acceptance tests for the three-page UI and honest incomplete accounting."""
from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
import ast

from streamlit.testing.v1 import AppTest

import v3_config
from dashboard_data import compact_trades, totals, trade_status, detailed_day, reconciliation
from scripts.generate_v3_replay import generate
from settings import IST
from v3_candle_backtest import write_json
from v3_store import connect
from v3_worker import replay


def trade(symbol='ALPHA',entry='2026-11-09T10:00:00+05:30',net='100.00',closed=True):
    return dict(symbol=symbol,kind='CE',entry_at=entry,entry_price='10',exit_at='2026-11-09T10:10:00+05:30' if closed else None,
                exit_price='12' if closed else None,exit_reason='TRAILING_SL_EXIT' if closed else None,
                net_pnl=net if closed else None,net_unrealized=None,safety_status='COMPLETED' if closed else 'UNRESOLVED_EOD')


def live_fixture(tmp_path,monkeypatch):
    cfg=replace(v3_config.V3_DEFAULTS,data_dir=tmp_path)
    monkeypatch.setattr(v3_config,'V3_DEFAULTS',cfg)
    replay(generate(tmp_path/'fixture.jsonl'),cfg)
    source=connect(cfg.db_path('replay'));target=connect(cfg.db_path('live'))
    source.backup(target);source.close()
    target.execute("UPDATE sessions SET mode='live'")
    day=target.execute('SELECT day FROM sessions').fetchone()[0]
    target.commit();target.close()
    return cfg,day


def test_realized_and_win_rate_exclude_unresolved_and_missing_values():
    trades=[trade(net='100'),trade('LOSS',net='-20'),trade('EVEN',net='0'),trade('UNKNOWN',closed=False)]
    result=totals(trades)
    assert result['realized']==80 and result['completed']==3 and result['unknown']==1
    assert result['wins']==1 and result['losses']==1
    assert result['win_rate']==100/3
    trades[1]['net_pnl']=None
    result=totals(trades)
    assert result['realized'] is None and result['eligible']==2 and result['win_rate']==50


def test_compact_table_has_exact_six_columns_newest_first_and_no_fake_exit():
    result=compact_trades([trade(),trade('LATER',entry='2026-11-09T11:00:00+05:30',closed=False)])
    assert list(result[0])==['Stock','Entry','Entry Reason','Exit','Exit Reason','Net P&L']
    assert result[0]['Stock']=='LATER CE'
    assert result[0]['Exit']=='Unresolved' and result[0]['Net P&L']=='Not available'
    assert result[1]['Entry Reason']=='CE premium high retest'
    assert result[1]['Exit Reason']=='5% trailing stop'


def test_overview_exact_metrics_table_and_no_synthetic_leak(tmp_path,monkeypatch):
    cfg=replace(v3_config.V3_DEFAULTS,data_dir=tmp_path)
    monkeypatch.setattr(v3_config,'V3_DEFAULTS',cfg)
    replay(generate(tmp_path/'fixture.jsonl'),cfg)
    at=AppTest.from_file(Path('app.py').resolve(),default_timeout=45).run()
    assert not at.exception
    assert [m.label for m in at.metric]==['Peak capital used','Realized Net P&L','Profit %','Completed Trades','Win Rate']
    assert at.metric[0].value=='Not available'
    assert len(at.dataframe)==1 and at.dataframe[0].value.empty
    assert not at.segmented_control and not at.tabs
    pages=[n for n in ast.walk(ast.parse(Path('app.py').read_text())) if isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and n.func.attr=='Page']
    assert [next(k.value.value for k in p.keywords if k.arg=='title') for p in pages]==['Overview','Backtest Results','Detailed Report']


def test_overview_matches_ledger_filters_and_unresolved_warning(tmp_path,monkeypatch):
    cfg,day=live_fixture(tmp_path,monkeypatch)
    db=connect(cfg.db_path('live'))
    db.execute("UPDATE trades SET exit_at=NULL,exit_price=NULL,net_pnl=NULL,net_unrealized=NULL,safety_status='UNRESOLVED_EOD' WHERE id=(SELECT id FROM trades LIMIT 1)")
    db.commit();db.close()
    at=AppTest.from_file(Path('app.py').resolve(),default_timeout=45).run()
    at.selectbox(key='overview_day').set_value(day).run()
    assert not at.exception
    data=detailed_day(cfg.db_path('live'),day);expected=totals(data['trades'])
    metrics={m.label:m.value for m in at.metric}
    assert len(at.metric)==5 and metrics['Completed Trades']==str(expected['completed'])
    assert metrics['Realized Net P&L']==f"₹{expected['realized']:,.2f}"
    assert len(at.warning)==1 and 'Complete daily P&L is unavailable' in at.warning[0].value
    assert at.dataframe[0].value.shape==(8,6)
    at.selectbox(key='overview_status').set_value('Unresolved').run()
    assert len(at.dataframe[0].value)==1
    assert at.dataframe[0].value.iloc[0]['Exit']=='Unresolved'
    at.text_input(key='overview_search').set_value('DOES NOT EXIST').run()
    assert at.dataframe[0].value.empty


def test_all_three_pages_advanced_sections_archive_and_exports(tmp_path,monkeypatch):
    cfg,day=live_fixture(tmp_path,monkeypatch)
    at=AppTest.from_file(Path('app.py').resolve(),default_timeout=45).run()
    at.switch_page('backtest_page.py').run()
    assert not at.exception and any('No saved historical' in i.value for i in at.info)
    at.switch_page('detailed_page.py').run()
    at.selectbox(key='report_day').set_value(day).run()
    assert not at.exception
    labels=[e.label for e in at.expander]
    assert all(any(s in label for label in labels) for s in ['Trade Details','Performance Analytics','Market Scanner','Execution Timeline','System Health','Historical Backtest Diagnostics','Archive and Downloads','V2 historical archive'])
    assert len(at.get('download_button'))>=8
    at.selectbox(key='report_source').set_value('Synthetic test replay').run()
    assert not at.exception and 'SYNTHETIC' in at.warning[0].value


def test_backtest_scenarios_separate_and_never_counted_as_live(tmp_path,monkeypatch):
    from test_daily_history import report
    cfg=replace(v3_config.V3_DEFAULTS,data_dir=tmp_path)
    monkeypatch.setattr(v3_config,'V3_DEFAULTS',cfg)
    value=report()
    for i,path in enumerate(['CLOSE_ONLY','HIGH_FIRST','LOW_FIRST'],1):
        value['scenarios'][path]['estimated_daily_net']=str(i*100)
    value['trades']=[dict(trade(),scenario=p,entry_candle='2026-11-06T10:00:00+05:30',exit_candle='2026-11-06T10:10:00+05:30') for p in value['scenarios']]
    write_json(tmp_path/'v3_historical'/value['day']/'1m/results.json',value)
    at=AppTest.from_file(Path('app.py').resolve(),default_timeout=45).run()
    assert next(m for m in at.metric if m.label=='Realized Net P&L').value=='Not available'
    at.switch_page('backtest_page.py').run()
    for i,path in enumerate(['CLOSE_ONLY','HIGH_FIRST','LOW_FIRST'],1):
        at.selectbox(key='backtest_scenario').set_value(path).run()
        assert not at.exception
        assert at.metric[0].value==f'₹{i*100:,.2f}'
        assert len(at.dataframe[0].value)==1 and len(at.dataframe[0].value.columns)==6
