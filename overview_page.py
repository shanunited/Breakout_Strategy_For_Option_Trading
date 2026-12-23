"""Simple landing page: only recorded live paper trades, never research/replay."""
from datetime import datetime
import streamlit as st

from dashboard_data import dates, live_day, money, peak_capital, totals
from dashboard_widgets import compact_table, filters, incomplete_warning
from recovered_paper import load_recovery, show_quarantine, show_recovery
from settings import IST
from v3_config import V3_DEFAULTS

st.title('Overview')
st.badge('PAPER TRADING', icon=':material/science:', color='blue')
st.caption('What we bought, why we bought it, and how each completed trade performed.')


@st.cache_data(ttl=5, max_entries=32, show_spinner=False)
def load(path, day):return live_day(path, day)


@st.fragment(run_every='10s')
def overview():
    path=V3_DEFAULTS.data_dir/'v3_live.sqlite3'
    today=datetime.now(IST).date().isoformat()
    choices=list(dict.fromkeys([today]+dates(path)))
    day=st.selectbox('Trading date', choices, key='overview_day')
    data=load(str(path),day)
    recovery = load_recovery(V3_DEFAULTS.data_dir / 'v3_recovered' / f'{day}.json')
    if recovery and recovery['kind'] == 'CANDLE_RECONSTRUCTION':
        show_recovery(recovery, len(data['trades']))
        if not data['trades']:
            return
    elif recovery and recovery['kind'] == 'QUARANTINED_REFERENCES':
        show_quarantine(recovery)
    if data['session'] and data['session']['mode']!='live':
        st.error('This session is not a live paper ledger. It cannot be shown as live performance.');return
    stats=totals(data['trades'], recorded=bool(data['session'] or data['trades']))
    peak = peak_capital(path, day)
    recorded = bool(data['session'] or data['trades'])
    profit_pct = stats['realized'] / peak * 100 if recorded and stats['realized'] is not None and peak is not None and peak > 0 else None
    with st.container(horizontal=True):
        st.metric('Peak capital used', money(peak) if recorded or peak else 'Not available', border=True,
                  help='Highest combined entry value of paper positions open at once on this date, including positions carried over from earlier days. Excludes charges. Simultaneous entries are counted before exits.')
        st.metric('Realized Net P&L',money(stats['realized']),border=True)
        st.metric('Profit %', f'{profit_pct:.2f}%' if profit_pct is not None else 'Not available', border=True,
                  help='Realized net P&L divided by peak capital used, multiplied by 100.')
        st.metric('Completed Trades',stats['completed'],border=True)
        st.metric('Win Rate',f"{stats['win_rate']:.1f}%" if stats['win_rate'] is not None else 'Not available',border=True)
    if not data['session'] and not data['trades']:
        st.info('No live paper trades are recorded for this date. Choose a saved trading date to review earlier results.')
    incomplete_warning(stats)
    if stats['eligible']:
        st.caption(f"{stats['wins']} profitable / {stats['eligible']} completed trades with known P&L. Figures include modeled execution prices and charges.")
    selected=filters(data['trades'],'overview')
    compact_table(selected)


overview()
