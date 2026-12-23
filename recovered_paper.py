"""Read-only display of archived paper-trade reconstructions."""
import json

import streamlit as st

from dashboard_data import money


@st.cache_data(ttl=20, show_spinner=False)
def load_recovery(path):
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding='utf-8'))


def show_recovery(report, live_count):
    st.subheader('Reconstructed paper trades')
    st.caption(
        f'{live_count} live paper entries recorded. These estimates use completed '
        'one-minute Upstox candles. Prices include modeled costs and do not establish executable fills.'
    )
    summary = report['summary']
    trades = report['trades']
    with st.container(horizontal=True):
        st.metric('Estimated entries', summary['entries'], border=True)
        st.metric('Modeled exits', summary['closed'], border=True)
        st.metric('Unresolved exits', summary['unresolved'], border=True)
        st.metric('Estimated net on closed trades', money(summary['estimated_realized_net']), border=True)
    st.warning(
        f"{report['missing_options']} selected option contracts had no candles. "
        f"{summary['trades_with_missing_candle_gaps']} modeled trades span candle gaps."
    )
    st.dataframe([
        {
            'Contract': trade['option_symbol'],
            'Quantity': trade['qty'],
            'Entry candle (IST)': trade['entry_candle'],
            'Estimated entry': money(trade['entry_price']),
            'Exit candle (IST)': trade['exit_candle'],
            'Estimated exit': money(trade['exit_price']),
            'Exit reason': trade['exit_reason'] or 'Unresolved',
            'Estimated net P&L': money(trade['net_pnl']),
            'Last bid reference': money(trade['exit_reference']['price']) if 'exit_reference' in trade else None,
            'Last bid time (IST)': trade.get('exit_reference', {}).get('observed_at'),
        }
        for trade in trades
    ], hide_index=True, width='stretch')
    if summary['unresolved']:
        st.caption('Last bid references are earlier observations. They are excluded from exit and P&L totals.')


def show_quarantine(report):
    st.subheader('Quarantined December 1 positions')
    st.caption('The worker no longer manages these two positions. Last bid references are earlier observations.')
    st.dataframe([
        {
            'Contract': trade['option_symbol'],
            'Quantity': trade['qty'],
            'Recorded entry (IST)': trade['entry_at'],
            'Recorded entry': money(trade['entry_price']),
            'Last bid reference': money(trade['last_bid']),
            'Last bid time (IST)': trade['bid_at'],
        }
        for trade in report['trades']
    ], hide_index=True, width='stretch')
