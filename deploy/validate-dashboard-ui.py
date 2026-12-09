"""Validate the three pages against a deployment's actual persisted data."""
from pathlib import Path
import json
import sys

from streamlit.testing.v1 import AppTest

main=Path(sys.argv[1] if len(sys.argv)>1 else '/opt/upstox-momentum/app.py').resolve()
sys.path.insert(0,str(main.parent))
from dashboard_data import dates, live_day, totals, money
from daily_history import catalogue, read_result
from v3_config import V3_DEFAULTS

at=AppTest.from_file(main,default_timeout=120).run()
assert not at.exception,at.exception
assert [m.label for m in at.metric]==['Realized Net P&L','Completed Trades','Win Rate']
assert len(at.dataframe)==1 and len(at.dataframe[0].value.columns)==6
root=V3_DEFAULTS.data_dir
sessions=dates(root/'v3_live.sqlite3')
if sessions:
    day=sessions[0]
    at.selectbox(key='overview_day').set_value(day).run()
    assert not at.exception,at.exception
    expected=totals(live_day(root/'v3_live.sqlite3',day)['trades'])
    assert at.metric[0].value==money(expected['realized'])
    assert at.metric[1].value==str(expected['completed'])
    assert len(at.dataframe[0].value)==len(live_day(root/'v3_live.sqlite3',day)['trades'])
at.switch_page('backtest_page.py').run()
assert not at.exception,at.exception
records,errors=catalogue(root/'v3_historical')
assert not errors,errors
if records:
    hday=records[0]['day'];data=read_result(root/'v3_historical'/hday/'1m/results.json')
    for scenario in ['HIGH_FIRST','LOW_FIRST','CLOSE_ONLY']:
        at.selectbox(key='backtest_scenario').set_value(scenario).run()
        assert not at.exception,at.exception
        assert at.metric[0].value==money(data['scenarios'][scenario]['estimated_daily_net'])
        assert len(at.dataframe[0].value.columns)==6
at.switch_page('detailed_page.py').run()
if sessions:at.selectbox(key='report_day').set_value(sessions[0]).run()
assert not at.exception,at.exception
required=['A. Trade Details','B. Performance Analytics','C. Market Scanner','D. Execution Timeline',
          'E. System Health','F. Historical Backtest Diagnostics','G. Archive and Downloads','V2 historical archive']
assert all(label in [e.label for e in at.expander] for label in required)
assert len(at.get('download_button'))>=8
print(json.dumps(dict(pages_verified=3,overview_kpis=3,compact_columns=6,
    live_metrics_match_ledger=True,scenarios_separate=True,advanced_sections_verified=True,
    export_buttons=len(at.get('download_button')),latest_live_session=sessions[0] if sessions else None,
    historical_dates=[r['day'] for r in records])),flush=True)
