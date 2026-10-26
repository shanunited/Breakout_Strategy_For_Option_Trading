"""Headless production UI tests use isolated, explicitly mocked temp databases."""
from dataclasses import replace
from pathlib import Path
import sqlite3
from streamlit.testing.v1 import AppTest
import settings
from worker import replay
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
    at=AppTest.from_file(Path('app.py').resolve(),default_timeout=30).run()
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
    at=AppTest.from_file(Path('app.py').resolve(),default_timeout=30).run()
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
