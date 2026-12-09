"""Headless production UI tests use isolated, explicitly mocked temp databases."""
from dataclasses import replace
from pathlib import Path
import sqlite3
from streamlit.testing.v1 import AppTest
import settings
from legacy_worker import replay
from persistence import connect
from market_report import import_session
from test_market_report import ReportProvider
from datetime import datetime


def test_production_ui_never_falls_back_to_generated_data(tmp_path,monkeypatch):
    cfg=replace(settings.DEFAULTS,data_dir=tmp_path)
    monkeypatch.setattr(settings,'DEFAULTS',cfg)
    monkeypatch.delenv('UPSTOX_ACCESS_TOKEN',raising=False)
    empty=tmp_path/'empty.env';empty.write_text('')
    monkeypatch.setattr(settings,'ENV_PATH',empty)
    # Old replay history exists, but the production UI never opens that database.
    replay(Path('examples/synthetic_session.jsonl'),cfg)
    at=AppTest.from_file(Path('legacy_app.py').resolve(),default_timeout=30).run()
    assert not at.exception
    assert not at.radio
    assert at.error
    assert at.metric[0].value=='Unavailable'
    assert not at.dataframe
    assert all('SIM_ALPHA' not in text.value for text in at.markdown)


def test_real_report_views_and_price_paths(tmp_path,monkeypatch):
    cfg=replace(settings.DEFAULTS,data_dir=tmp_path)
    monkeypatch.setattr(settings,'DEFAULTS',cfg)
    provider=ReportProvider(datetime.now(settings.IST).date())
    db=connect(cfg.db_path('live'))
    report=import_session(provider,provider.day,cfg,db)
    db.close()
    at=AppTest.from_file(Path('legacy_app.py').resolve(),default_timeout=30).run()
    assert not at.exception
    assert next(m for m in at.metric if m.label=='Verified recorded paper P&L').value=='Not recorded'
    assert len(at.dataframe[0].value)==2
    at.segmented_control(key='market_view').set_value('All F&O stocks').run()
    assert not at.exception and len(at.dataframe[0].value)==3
    at.text_input(key='market_stock_search').set_value('BETA').run()
    assert len(at.dataframe[0].value)==1
    at.segmented_control(key='market_view').set_value('Intraday prices').run()
    assert not at.exception
    at.segmented_control(key='workspace').set_value('Paper ledger').run()
    assert not at.exception
    for view in ['Scanner','Open trades','Closed trades','History','Audit','Overview']:
        at.segmented_control(key='view_live').set_value(view).run()
        assert not at.exception
    db=sqlite3.connect(cfg.db_path('live'))
    assert db.execute('SELECT COUNT(*) FROM trades').fetchone()[0]==0
    db.close()


def test_candle_backtest_ui_is_separate_from_live_ledger(tmp_path,monkeypatch):
    from test_candle_backtest import case
    from candle_backtest import run_model,write_results,ASSUMPTIONS
    from datetime import timedelta
    cfg=replace(settings.DEFAULTS,data_dir=tmp_path)
    monkeypatch.setattr(settings,'DEFAULTS',cfg)
    day=datetime.now(settings.IST).date()
    provider=ReportProvider(day)
    db=connect(cfg.db_path('live'))
    import_session(provider,day,cfg,db)
    db.close()
    local_cfg,stocks,eq,options,quotes=case(tmp_path)
    for values in [*eq.values(),*quotes.values()]:
        for row in values:
            old=datetime.fromisoformat(row['timestamp'])
            row['timestamp']=datetime.combine(day,old.timetz()).isoformat()
    for sides in options.values():
        for contracts in sides.values():
            for contract in contracts:contract['expiry']=(day+timedelta(days=10)).isoformat()
    result=run_model(stocks,eq,options,quotes,day,5,local_cfg,0)
    result.update(source='TEST_ONLY_MOCK_CANDLES',generated_at=datetime.now(settings.IST).isoformat(),
                  stock_candle_count=5,option_candle_count=4,stock_data_errors={},option_data_errors={},
                  assumptions=ASSUMPTIONS,cost_sensitivity=[result['summary']])
    write_results(result,tmp_path/'backtests'/day.isoformat()/'5m')
    for rows in [*eq.values(),*quotes.values()]:
        for row in rows:
            old=datetime.fromisoformat(row['timestamp'])
            start=datetime.combine(day,datetime.min.time(),settings.IST).replace(hour=9,minute=15)
            offset=int((old-start).total_seconds()/60)
            row['timestamp']=(start+timedelta(minutes=offset//5)).isoformat()
    minute_result=run_model(stocks,eq,options,quotes,day,1,local_cfg,0)
    minute_result.update({key:result[key] for key in ['source','generated_at','stock_candle_count','option_candle_count',
                                                    'stock_data_errors','option_data_errors','assumptions']})
    minute_result['cost_sensitivity']=[minute_result['summary']]
    write_results(minute_result,tmp_path/'backtests'/day.isoformat()/'1m')
    at=AppTest.from_file(Path('legacy_app.py').resolve(),default_timeout=30).run()
    at.segmented_control(key='workspace').set_value('Candle backtest').run()
    assert not at.exception
    assert at.selectbox(key='backtest_interval').value==1
    assert at.warning and 'ESTIMATE' in at.warning[0].value
    assert next(m for m in at.metric if m.label=='Model trades').value=='1'
    for view in ['Eligible stocks','Minute records','Cost sensitivity','Assumptions','Trades']:
        at.segmented_control(key='backtest_view').set_value(view).run()
        assert not at.exception
    db=sqlite3.connect(cfg.db_path('live'))
    assert db.execute('SELECT COUNT(*) FROM trades').fetchone()[0]==0
    db.close()


def test_live_monitor_and_archive_views(tmp_path,monkeypatch):
    from test_minute_collector import ledger,Candles,NOW
    from minute_collector import connect_archive,archive_path,collect_once
    cfg=replace(settings.DEFAULTS,data_dir=tmp_path)
    monkeypatch.setattr(settings,'DEFAULTS',cfg)
    ledger(cfg)
    archive=connect_archive(archive_path(cfg))
    collect_once(archive,Candles(),cfg,NOW)
    archive.close()
    at=AppTest.from_file(Path('legacy_app.py').resolve(),default_timeout=30).run()
    at.segmented_control(key='workspace').set_value('Live monitor').run()
    at.selectbox(key='day_live').set_value(NOW.date().isoformat()).run()
    assert not at.exception
    assert next(m for m in at.metric if m.label=='Actual completed minute bars').value=='4'
    assert next(m for m in at.metric if m.label=='Open paper positions').value=='0'
    for view in ['Minute prices','Recorder coverage','Scanner']:
        at.segmented_control(key='live_monitor_view').set_value(view).run()
        assert not at.exception
    with sqlite3.connect(cfg.db_path('live')) as live:
        assert live.execute('SELECT COUNT(*) FROM trades').fetchone()[0]==0
