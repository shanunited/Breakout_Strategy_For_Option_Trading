"""Three simple read-only pages over the unchanged trading system."""
import streamlit as st
st.set_page_config(page_title='Momentum Retest | Paper Trading',page_icon=':material/monitoring:',layout='wide')
from dashboard_widgets import apply_theme, sidebar_brand
from settings import IST
from v3_config import V3_DEFAULTS
apply_theme()
with st.sidebar:sidebar_brand(V3_DEFAULTS.data_dir/'v3_live.sqlite3',IST)
st.navigation([
    st.Page('overview_page.py',title='Overview',icon=':material/dashboard:',default=True),
    st.Page('backtest_page.py',title='Backtest Results',icon=':material/query_stats:',url_path='daily-backtests'),
    st.Page('detailed_page.py',title='Detailed Report',icon=':material/description:',url_path='detailed-report'),
]).run()
