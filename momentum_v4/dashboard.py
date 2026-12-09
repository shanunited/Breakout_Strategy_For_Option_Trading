"""Two-system research dashboard; never writes a trading ledger."""
import bootstrap
from pathlib import Path
from datetime import datetime
import json,os
import streamlit as st
from reporting import read_trades,metrics,comparison,telemetry,movements

st.set_page_config(page_title='Momentum V3 vs V4',layout='wide')
st.title('Momentum V3 vs V4')
st.caption('Real market data · Paper execution only · V4 accelerates active-position monitoring only')
@st.cache_data(ttl=20,max_entries=8,show_spinner=False)
def load_risk(path,day):return telemetry(path,'risk',day)
@st.cache_data(ttl=30,max_entries=4,show_spinner=False)
def movement_report(frame):return movements(frame)
@st.fragment(run_every='10s')
def show():
    from settings import IST
    state=bootstrap.STATE;health_path=state/'health.json'
    h=json.loads(health_path.read_text()) if health_path.exists() else {}
    status=h.get('status','NOT_STARTED')
    if status!='LIVE_PAPER':st.warning('V4: '+status+'. No live V4 trading results are claimed.')
    else:st.success('V4 live paper monitoring enabled')
    day=st.date_input('Trading date',value=datetime.now(IST).date()).isoformat()
    v3=read_trades(os.getenv('V3_READ_ONLY_DB','/opt/upstox-momentum/data/v3_live.sqlite3'),day)
    v4=read_trades(state/'v4_live.sqlite3',day)
    risk=load_risk(str(state/'telemetry.sqlite3'),day)
    for label,trades in [('Production V3',v3),('V4',v4)]:
        stats=metrics(trades);st.subheader(label)
        with st.container(horizontal=True):
            st.metric('Total trades',stats['entries']);st.metric('Net P&L',f"₹{stats['net']:,.2f}" if stats['net'] is not None else 'Unknown')
            st.metric('Win rate',f"{stats['win_rate']:.1f}%" if stats['win_rate'] is not None else 'Unavailable');st.metric('Unresolved',stats['unresolved'])
    st.caption('V3 local exit latency: unavailable in its existing ledger. Separate feeds and different entry conditions can affect results.')
    exits=risk[risk.get('side',[])=='sell'] if not risk.empty and 'side' in risk else risk.iloc[0:0]
    latency=exits['receipt_to_decision_ms'].mean() if not exits.empty and 'receipt_to_decision_ms' in exits else None
    st.metric('V4 average exit-decision latency',f'{latency:.2f} ms' if latency is not None else 'Unavailable')
    if not risk.empty and 'receipt_to_decision_ms' in risk:
        st.dataframe(risk[['receipt_to_decision_ms','queue_ms','processing_ms','commit_ms']].quantile([.5,.95,.99,1]).rename(index={.5:'Median',.95:'P95',.99:'P99',1:'Maximum'}),width='stretch')
    st.subheader('Trade comparison');st.dataframe(comparison(v3,v4),hide_index=True,width='stretch')
    st.subheader('Sub-second observations')
    st.caption('Observed WebSocket updates during active positions; not every exchange trade. Capturing a breach does not prove V3 missed it.')
    st.metric('Verified stop breaches missed by V3','Unavailable — no shared raw V3 event trace')
    if risk.empty:st.info('No active-position event sample is available yet.')
    else:st.dataframe(movement_report(risk),hide_index=True,width='stretch')
    st.subheader('V4 resources and coverage')
    st.json({k:h.get(k) for k in ['timestamp','worker_pid','cpu_percent_one_core','memory_mib','free_disk_gib','state_bytes','queue_size','queue_overflows','recording_drops','recording_error','rest_calls','message_counters','last_message_age_seconds','error','preflight_approved']})
    st.caption('The 50 ms P95 receipt-to-risk-decision target remains unverified until a representative live sample exists. Source timestamps are not local decision timestamps; simulated prices retain the V3 quote-book fill model.')
show()
