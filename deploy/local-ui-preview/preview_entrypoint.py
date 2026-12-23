"""Local-only PR preview wrapper; the branch's tracked application is unchanged."""
import json
import os
from pathlib import Path
import runpy

import streamlit as st

root = Path(__file__).resolve().parent
state = Path(os.environ['UI_PREVIEW_STATE_DIR']).resolve()
manifest = json.loads((state / 'preview-manifest.json').read_text(encoding='utf-8'))
assert Path(os.environ['DATA_DIR']).resolve() == Path(manifest['data_dir']).resolve()

st.set_page_config(page_title='PR #1 · Local UI preview', layout='wide')
st.info(
    f"LOCAL UI PREVIEW | PR #{manifest['pull_request']} / {manifest['branch']} | "
    f"Historical paper ledger: {manifest['ledger_days'][0]} to {manifest['ledger_days'][-1]}. "
    f"Historical backtest reports: {', '.join(manifest['copied_reports'])}. "
    'Isolated saved records; no trading worker or live API is running here.'
)
st.session_state.setdefault('overview_day', manifest['ledger_days'][-1])
st.session_state.setdefault('report_day', manifest['ledger_days'][-1])
st.session_state.setdefault('backtest_day', manifest['copied_reports'][-1])
runpy.run_path(str(root / 'app.py'), run_name='__main__')
