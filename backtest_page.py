"""Historical models stay separate from the recorded live paper ledger."""
import streamlit as st

from daily_history import catalogue, read_result, complete
from dashboard_data import money, totals
from dashboard_widgets import compact_table, filters, page_header, pnl_metric
from v3_config import V3_DEFAULTS

SCENARIOS={'HIGH_FIRST':'High First','LOW_FIRST':'Low First','CLOSE_ONLY':'Close Only'}
EXPLANATIONS={'HIGH_FIRST':'Assumes each candle moves from open to high, then low, then close.',
              'LOW_FIRST':'Assumes each candle moves from open to low, then high, then close.',
              'CLOSE_ONLY':'Uses only the closing price of each completed candle.'}
page_header('Historical Strategy Results','These trades are simulated using historical market prices. They are not verified live paper trades.',
            'SIMULATED FILLS · ESTIMATED RESULTS',':material/history:','orange')


@st.cache_data(ttl=20,max_entries=32,show_spinner=False)
def index(root):return catalogue(root)


@st.cache_data(ttl=20,max_entries=32,show_spinner=False)
def load(path,modified):return read_result(path)


@st.fragment(run_every='30s')
def results():
    root=V3_DEFAULTS.data_dir/'v3_historical'
    records,errors=index(str(root))
    if errors:st.warning('Some reports could not be read. See Historical Backtest Diagnostics in Detailed Report.')
    if not records:st.info('No saved historical results yet. The recorder publishes them after market close.');return
    with st.container(horizontal=True,key='filter_bar_scenario'):
        day=st.selectbox('Trading date',[r['day'] for r in records],key='backtest_day')
        scenario=st.selectbox('Backtest scenario',list(SCENARIOS),format_func=SCENARIOS.get,index=2,key='backtest_scenario')
    st.caption(EXPLANATIONS[scenario]+' Scenarios are alternatives; their P&L is never added together.')
    path=root/day/'1m/results.json'
    data=load(str(path),path.stat().st_mtime_ns)
    state=data['scenarios'][scenario]
    trades=[dict(t,result_type='HISTORICAL_OHLC_MODEL') for t in data['trades'] if t['scenario']==scenario]
    stats=totals(trades)
    kpi=st.columns(4)
    with kpi[0]:pnl_metric('Estimated Net P&L',state['estimated_daily_net'],money(state['estimated_daily_net']))
    kpi[1].metric('Simulated Trades',state['entries'],border=True)
    kpi[2].metric('Estimated Win Rate',f"{stats['win_rate']:.1f}%" if stats['win_rate'] is not None else 'Not available',border=True)
    kpi[3].metric('Estimated Charges',money(state['estimated_charges']),border=True)
    warnings=['Intraminute order and executable liquidity are unknown; results depend on the selected scenario.']
    if not complete(data):warnings.append('This report has missing data or unresolved simulated exits; complete results may be unavailable.')
    if state['trades_with_missing_candle_gaps']:warnings.append(f"{state['trades_with_missing_candle_gaps']} simulated trades span missing or zero-volume candle intervals.")
    if data['intrabar_only_stocks']:warnings.append(f"{data['intrabar_only_stocks']} stocks touched the threshold only within a candle and are excluded from close-confirmed qualification.")
    st.warning(' '.join(warnings))
    st.subheader('Simulated trades',anchor=False)
    selected=filters(trades,'backtest')
    compact_table(selected)
    st.caption('Prices are simulated premiums. Entry/exit order within a candle is a modeling assumption; advanced details and exports are in Detailed Report.')


results()
