"""Two-system research dashboard; never writes a trading ledger."""
import bootstrap
from pathlib import Path
from datetime import datetime
import json,os
import streamlit as st
from reporting import read_trades,metrics,comparison,telemetry,movements,coverage

st.set_page_config(page_title='Momentum V3 vs V4',layout='wide')
st.title('Momentum V3 vs V4')
st.caption('Real market data · Paper execution only · V4 accelerates active-position monitoring only')
@st.cache_data(ttl=20,max_entries=8,show_spinner=False)
def load_risk(path,day):return telemetry(path,'risk',day)
@st.cache_data(ttl=30,max_entries=4,show_spinner=False)
def movement_report(frame):return movements(frame)
@st.cache_data(ttl=10,max_entries=8,show_spinner=False)
def load_day(v3_path,v4_path,day):
    return read_trades(v3_path,day),read_trades(v4_path,day),coverage(v3_path,day),coverage(v4_path,day)
@st.fragment(run_every='10s')
def show():
    from settings import IST
    state=bootstrap.STATE;health_path=state/'health.json'
    h=json.loads(health_path.read_text()) if health_path.exists() else {}
    status=h.get('status','NOT_STARTED')
    if status!='LIVE_PAPER':st.warning('V4: '+status+'. Check feed age, entry gates and unresolved positions below.')
    else:st.success('V4 live paper monitoring enabled')
    day=st.date_input('Trading date',value=datetime.now(IST).date()).isoformat()
    v3,v4,c3,c4=load_day(os.getenv('V3_READ_ONLY_DB','/opt/upstox-momentum/data/v3_live.sqlite3'),str(state/'v4_live.sqlite3'),day)
    activation_path=state/'activation.json'
    activation_at=json.loads(activation_path.read_text()).get('activated_at') if activation_path.exists() else h.get('started_at')
    st.caption('V4 experiment activated '+str(activation_at)+'. Earlier V3 entries are outside paired coverage. Quarantined records are excluded.')
    risk=load_risk(str(state/'telemetry.sqlite3'),day)
    for label,trades in [('Production V3',v3),('V4',v4)]:
        stats=metrics(trades);st.subheader(label)
        with st.container(horizontal=True):
            st.metric('Total trades',stats['entries']);st.metric('Realized net P&L',f"₹{stats['net']:,.2f}" if stats['net'] is not None else 'Unknown')
            st.metric('Win rate',f"{stats['win_rate']:.1f}%" if stats['win_rate'] is not None else 'Unavailable');st.metric('Open positions',stats['unresolved'])
    st.caption('V3 local exit latency: unavailable in its existing ledger. Separate feeds and different entry conditions can affect results.')
    exits=risk[risk.get('side',[])=='sell'] if not risk.empty and 'side' in risk else risk.iloc[0:0]
    latency=exits['receipt_to_decision_ms'].mean() if not exits.empty and 'receipt_to_decision_ms' in exits else None
    st.metric('V4 average exit-decision latency',f'{latency:.2f} ms' if latency is not None else 'Unavailable')
    if not risk.empty and 'receipt_to_decision_ms' in risk:
        st.caption('All accepted observations, including the latest cached quote checked immediately after entry:')
        st.dataframe(risk[['receipt_to_decision_ms','queue_ms','processing_ms','commit_ms']].quantile([.5,.95,.99,1]).rename(index={.5:'Median',.95:'P95',.99:'P99',1:'Maximum'}),width='stretch',alt='All accepted V4 observations latency percentiles including entry-time cached quotes')
        active=risk[risk.arrival_phase=='active_feed']
        if not active.empty:
            st.caption('Quotes received while the V4 position was already active:')
            st.dataframe(active[['receipt_to_decision_ms','queue_ms','processing_ms','commit_ms']].quantile([.5,.95,.99,1]).rename(index={.5:'Median',.95:'P95',.99:'P99',1:'Maximum'}),width='stretch',alt='Latency percentiles for new quotes arriving during active V4 positions')
    st.subheader('Trade comparison');st.dataframe(comparison(v3,v4,activation_at),hide_index=True,width='stretch',alt='V3 and V4 matched and unmatched contracts, entry conditions, exits and realized P&L differences')
    st.subheader('Sub-second observations')
    st.caption('Latest 30,000 accepted active-position observations for this date. Full captured history remains in the bounded archive. Separate feeds and differing entries limit causal comparisons.')
    st.metric('Verified stop breaches missed by V3','Unavailable — no shared raw V3 event trace')
    if risk.empty:st.info('No active-position event sample is available yet.')
    else:
        st.metric('Recorded V4 stop breaches',int(risk['breached'].fillna(False).sum()) if 'breached' in risk else 0)
        st.dataframe(movement_report(risk),hide_index=True,width='stretch',alt='Observed premium movements over 100 to 5000 millisecond intervals')
        columns=[c for c in ['trade_id','key','arrival_phase','trade_ms','source_ms','ltp','highest_after','stop_before','stop_after','breached','exit_price','net_pnl','last_trade_age_at_quote_ms','broker_to_receipt_ms','receipt_to_decision_ms','queue_ms','commit_ms'] if c in risk]
        st.dataframe(risk[columns].tail(100),hide_index=True,width='stretch',alt='Recent V4 active-position prices, premium highs, trailing stops, breaches and processing times')
    st.subheader('Entry and market-data coverage')
    st.json({'Production V3':c3,'V4':c4})
    st.subheader('V4 resources and coverage')
    st.json({k:h.get(k) for k in ['timestamp','worker_pid','cpu_percent_one_core','memory_mib','peak_memory_mib','free_disk_gib','state_bytes','archive_bytes','archive_cap_bytes','queue_size','queue_overflows','scan_buffer_count','scan_buffer_drops','recording_queue_size','recording_drops','recording_error','risk_retry_pending','risk_processing_failures','rest_calls','message_counters','last_message_age_seconds','error','preflight_approved']})
    st.caption('The 50 ms P95 receipt-to-risk-decision target remains unverified until a representative live sample exists. Source timestamps are not local decision timestamps; simulated prices retain the V3 quote-book fill model.')
show()
