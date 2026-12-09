"""Read-only deployment verification; never prints credentials or account data."""
from pathlib import Path
import json
import sqlite3

from streamlit.testing.v1 import AppTest

root = Path('/opt/upstox-momentum')
for name in ['v3_live.sqlite3', 'live_paper.sqlite3']:
    with sqlite3.connect('file:'+str(root/'data'/name)+'?mode=ro', uri=True) as db:
        print(name, 'trades/open', db.execute('SELECT COUNT(*),SUM(exit_at IS NULL) FROM trades').fetchone(), flush=True)
        if name == 'v3_live.sqlite3':
            db.row_factory = sqlite3.Row
            print('heartbeat', json.dumps(dict(db.execute('SELECT * FROM heartbeat').fetchone())), flush=True)
at = AppTest.from_file(root/'app.py', default_timeout=90).run()
assert not at.exception, at.exception
at.switch_page('historical_dashboard.py').run()
assert not at.exception, at.exception
assert set(at.selectbox(key='history_day').options) >= {'2026-11-05', '2026-11-06'}
for day, value in [('2026-11-05', '₹-31,747.43'), ('2026-11-06', '₹-8,511.70')]:
    at.selectbox(key='history_day').set_value(day).run()
    assert not at.exception, at.exception
    assert next(m.value for m in at.metric if m.label == 'Estimated net') == value
for view in ['Trades', 'Eligibility', 'Timeline', 'Coverage and assumptions']:
    at.segmented_control(key='history_view').set_value(view).run()
    assert not at.exception, at.exception
print('VM_PRODUCTION_HISTORY_UI_OK', flush=True)
status=json.loads((root/'data/v3_historical/recorder.json').read_text())
print('recorder', status['status'], status.get('last_error', ''), flush=True)
