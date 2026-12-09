"""Saved V3 real-candle research, kept visibly separate from live paper fills."""
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path

import pandas as pd
import streamlit as st

from daily_history import catalogue, complete, read_result
from settings import IST
from v3_config import V3_DEFAULTS
from v3_store import reader

LABELS = {'CLOSE_ONLY': 'Completed closes only', 'HIGH_FIRST': 'High before low', 'LOW_FIRST': 'Low before high'}
ROOT = V3_DEFAULTS.data_dir / 'v3_historical'

st.title('Daily backtests')
st.badge('REAL MARKET CANDLES · HISTORICAL ESTIMATES', color='orange')
st.caption('Saved every trading day after market close. Browse previous sessions, stock signals, and modeled entries and exits.')
st.warning('These are historical model estimates. They do not replace live paper trades. One-minute candles cannot establish the order of trades within a minute or executable bid/ask liquidity.')


def rupees(value):
    return 'Unknown' if value is None else f'₹{float(value):,.2f}'


@st.cache_data(ttl=20, max_entries=32, show_spinner=False)
def index(root):
    return catalogue(root)


@st.cache_data(ttl=20, max_entries=32, show_spinner=False)
def result(path, modified):
    return read_result(path)


def table(records, caption):
    df = pd.DataFrame(records)
    for key in ['entry_price', 'exit_price', 'entry_fee', 'exit_fee', 'net_pnl', 'gross_pnl',
                'reference_high', 'highest_premium', 'initial_sl', 'trailing_sl', 'qualification_price',
                'change_previous', 'change_open', 'previous_close', 'session_open', 'price']:
        if key in df:
            df[key] = pd.to_numeric(df[key], errors='coerce')
    st.dataframe(df, hide_index=True, width='stretch', alt=caption)


def export(label, records, name, key):
    st.download_button(label, pd.DataFrame(records).to_csv(index=False).encode('utf-8-sig'), name,
                       mime='text/csv', key=key)


@st.fragment(run_every='30s')
def history():
    status_path = ROOT / 'recorder.json'
    if status_path.exists():
        try:
            status = json.loads(status_path.read_text(encoding='utf-8'))
            st.caption(f"Daily recorder: {status.get('status', 'Unknown')} · Last update: {status.get('heartbeat', 'Unknown')} · Automatic recording: 15 minutes after the confirmed session closes.")
            age = (datetime.now(IST)-datetime.fromisoformat(status['heartbeat'])).total_seconds()
            if age > 180:
                st.warning('No recent recorder update. Automatic recording needs the local system running, internet access, and valid Upstox credentials.')
            if status.get('last_error'):
                st.error(status['last_error'])
            pending = [dict(day=day, **item) for day, item in status.get('days', {}).items() if item['status'] in ('ERROR', 'PARTIAL', 'WAITING_FOR_CLOSE')]
            if pending:
                with st.expander('Pending recordings and retries'):
                    table(pending, 'Sessions awaiting recording or retry')
        except (OSError, ValueError, KeyError, TypeError):
            st.warning('Recorder status is temporarily unavailable.')
    else:
        st.info('Automatic recorder has not reported yet. Existing saved results are available below.')
    records, errors = index(str(ROOT))
    if errors:
        st.error('Some saved reports could not be read: '+', '.join(errors))
    if not records:
        st.info('No V3 historical sessions are saved yet. The daily recorder will publish them after market close.')
        return
    scenario = st.selectbox('Replay scenario', list(LABELS), format_func=LABELS.get, key='history_scenario')
    st.caption('High/low scenarios assume different paths through each candle; they are not guaranteed profit bounds. Completed closes only uses the last price of each completed minute.')
    overview = []
    for record in records:
        s = record['scenarios'][scenario]
        overview.append(dict(Date=record['day'], Scenario=LABELS[scenario],
                             Stocks=record['universe'], Qualified=record['qualified_stocks'],
                             Entries=s['entries'], Exits=s['closed'], Unresolved=s['unresolved'],
                             **{'Estimated net ₹': float(s['estimated_daily_net']) if s['estimated_daily_net'] is not None else None},
                             **{'Report status': 'Saved' if complete(record) else 'Partial'}))
    st.subheader('Saved daily results')
    table(overview, 'Historical results by session for the selected scenario')
    export('Download daily results', overview, 'v3_daily_historical_results.csv', 'history_daily_export')
    chart = pd.DataFrame(overview).sort_values('Date')
    st.line_chart(chart, x='Date', y='Estimated net ₹', alt='Estimated historical net result by trading date')
    day = st.selectbox('Session date (IST)', [r['day'] for r in records], key='history_day')
    path = ROOT / day / '1m' / 'results.json'
    try:
        data = result(str(path), path.stat().st_mtime_ns)
    except (OSError, ValueError, KeyError, TypeError):
        st.error('This session report is temporarily unavailable.'); return
    state = data['scenarios'][scenario]
    with st.container(horizontal=True):
        st.metric('Model entries', state['entries'], border=True)
        st.metric('Model exits', state['closed'], border=True)
        st.metric('Estimated net', rupees(state['estimated_daily_net']), border=True)
        st.metric('Unresolved model trades', state['unresolved'], border=True)
    st.caption(f"{data['interval_minutes']}-minute candles · {data['qualified_stocks']} close-confirmed qualifiers · {data['intrabar_only_stocks']} intrabar-only stock touches excluded · Adverse allowance: {data['cost_ticks_per_side']} contract ticks per side plus estimated charges.")
    if not complete(data):
        st.warning('This historical report is partial. Check missing data and unresolved model trades before using its totals.')
    gaps = state['trades_with_missing_candle_gaps']
    if gaps:
        st.warning(f'{gaps} modeled trades span minutes without a positive-volume option candle. Those intervals may hide an earlier retest or stop.')
    comparison = [dict(Scenario=label, Entries=data['scenarios'][key]['entries'], Exits=data['scenarios'][key]['closed'],
                       **{'Estimated net ₹': float(data['scenarios'][key]['estimated_daily_net']) if data['scenarios'][key]['estimated_daily_net'] is not None else None}) for key, label in LABELS.items()]
    with st.expander('Compare all three scenarios'):
        table(comparison, 'Alternative intraminute path scenarios for this session')
    live_path = V3_DEFAULTS.data_dir / 'v3_live.sqlite3'
    if live_path.exists():
        with closing(reader(live_path)) as db:
            live = db.execute('SELECT payload FROM daily_summaries WHERE day=?', (day,)).fetchone()
        if live:
            live = json.loads(live[0])
            st.info(f"Live paper ledger (separate): {live['trade_count']} entries, {live['closed_count']} exits, {live['open_count']} unresolved. Recorded closed-trade net: {rupees(live['realized'])}. Full daily net: {rupees(live['net'])}.")
    view = st.segmented_control('Session details', ['Trades', 'Eligibility', 'Timeline', 'Coverage and assumptions'],
                                default='Trades', required=True, key='history_view')
    if view == 'Trades':
        trades = [t for t in data['trades'] if t['scenario'] == scenario]
        stock = st.selectbox('Stock', ['All stocks']+sorted({t['symbol'] for t in trades}), key='history_stock')
        selected = trades if stock == 'All stocks' else [t for t in trades if t['symbol'] == stock]
        st.caption('Entry/exit timestamps identify the candle start. A CLOSE phase is known one minute later; HIGH/LOW phase ordering is assumed.')
        table(selected, 'Historical model entries, exits, trailing stops, and estimated profit by stock')
        export('Download entry and exit CSV', selected, f'v3_{day}_{scenario}_trades.csv', 'history_trade_export')
    elif view == 'Eligibility':
        table(data['eligibility'], 'Every stock and its close-confirmed historical qualification status')
        export('Download eligibility CSV', data['eligibility'], f'v3_{day}_eligibility.csv', 'history_eligibility_export')
    elif view == 'Timeline':
        events = [e for e in data['events'] if e['scenario'] == scenario]
        stocks = sorted({e['symbol'] for e in events})
        if stocks:
            stock = st.selectbox('Inspect stock', stocks, key='history_timeline_stock')
            selected = [e for e in events if e['symbol'] == stock]
            table(selected, 'Historical pullback, retest, stop and exit events for the selected stock')
            export('Download timeline CSV', selected, f'v3_{day}_{scenario}_{stock}_timeline.csv', 'history_timeline_export')
    else:
        table([c for c in data['coverage'] if c['scenario'] == scenario], 'Available option candles and gaps by stock')
        for assumption in data['assumptions']:
            st.markdown('- '+assumption)
        if any(data['download_errors'].values()):
            st.json(data['download_errors'])
    st.download_button('Download full session JSON', json.dumps(data, indent=2), f'v3_{day}_historical_model.json',
                       mime='application/json', key='history_json_export')


history()
