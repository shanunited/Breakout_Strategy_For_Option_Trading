"""Simple landing page: only recorded live paper trades, never research/replay."""
from datetime import datetime
import streamlit as st

from dashboard_data import dates, live_day, money, totals
from dashboard_widgets import compact_table, filters, incomplete_warning, page_header, pnl_metric
from settings import IST
from v3_config import V3_DEFAULTS

page_header('Overview','What we bought, why we bought it, and how each completed trade performed.',
            'PAPER TRADING',':material/science:')


@st.cache_data(ttl=5, max_entries=32, show_spinner=False)
def load(path, day):return live_day(path, day)


@st.fragment(run_every='10s')
def overview():
    path=V3_DEFAULTS.data_dir/'v3_live.sqlite3'
    today=datetime.now(IST).date().isoformat()
    choices=list(dict.fromkeys([today]+dates(path)))
    day=st.selectbox('Trading date', choices, key='overview_day')
    data=load(str(path),day)
    if data['session'] and data['session']['mode']!='live':
        st.error('This session is not a live paper ledger. It cannot be shown as live performance.');return
    stats=totals(data['trades'], recorded=bool(data['session'] or data['trades']))
    kpi=st.columns(3)
    with kpi[0]:pnl_metric('Realized Net P&L',stats['realized'],money(stats['realized']))
    kpi[1].metric('Completed Trades',stats['completed'],border=True)
    kpi[2].metric('Win Rate',f"{stats['win_rate']:.1f}%" if stats['win_rate'] is not None else 'Not available',border=True)
    if not data['session'] and not data['trades']:
        st.info('No live paper trades are recorded for this date. Choose a saved trading date to review earlier results.')
    incomplete_warning(stats)
    if stats['eligible']:
        st.caption(f"{stats['wins']} profitable / {stats['eligible']} completed trades with known P&L. Figures include modeled execution prices and charges.")
    st.subheader('Trades',anchor=False)
    selected=filters(data['trades'],'overview')
    compact_table(selected)


overview()
