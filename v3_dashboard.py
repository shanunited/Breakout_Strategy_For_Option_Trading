"""Read-only V3 dashboard; market decisions run in the independent worker."""
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import pandas as pd
import streamlit as st
from settings import IST
from v3_config import V3_DEFAULTS
from v3_store import reader,rows
from v3_analytics import summary

st.title('Momentum retest · V3')
st.badge('PAPER TRADING · CAPITAL UNLIMITED',icon=':material/science:',color='blue')
with st.sidebar:
    st.subheader('V3 strategy')
    selected=st.segmented_control('Data source',['Live Upstox','Synthetic replay'],default='Live Upstox',required=True,key='v3_source')
    st.markdown('**Qualify:** stock ±3% vs previous close **or** regular open.  \n**Lock:** nearest monthly ATM CE / PE, one lot.  \n**Enter:** option high → pull back ≥1 tick → retest that high.  \n**Exit:** 5% trailing premium stop; no fixed target.')
    st.caption(f'Regular-session defaults: entries stop {V3_DEFAULTS.no_entries_after:%H:%M} IST · square-off {V3_DEFAULTS.eod_exit_at:%H:%M} IST.')
    st.caption('Conflicting references wait for the first later unambiguous observation. A filled stock cannot re-enter that day.')
    st.caption('The worker runs without this browser. Prices and execution details are read from its persisted ledger.')
mode='live' if selected=='Live Upstox' else 'replay'
if mode=='replay':
    st.warning('SYNTHETIC REPLAY · Generated test prices and hypothetical outcomes. These are not market-data paper results.')


def rupees(value):return 'Unavailable' if value is None else f'₹{float(value):,.2f}'


def frame(data):
    df=pd.DataFrame(data)
    for key in ['previous_close','session_open','ltp','change_previous','change_open','current_ltp','pre_entry_high',
                'reference_high','strike','tick','entry_price','initial_sl','trailing_sl','highest_premium','lowest_premium',
                'marked_bid','gross_unrealized','net_unrealized','exit_price','entry_fee','exit_fee','gross_pnl','net_pnl',
                'mfe','mae','effective_distance_pct','initial_effective_distance_pct','deployed','gross_purchases',
                'realized','unrealized','net','turnover','premium']:
        if key in df:df[key]=pd.to_numeric(df[key],errors='coerce')
    return df


def table(data,columns,alt):
    if not data:st.info('No recorded rows for this selection.');return
    df=frame(data);keys=[k for k in columns if k in df]
    st.dataframe(df[keys].rename(columns=columns),hide_index=True,alt=alt)


@st.cache_data(ttl=3,max_entries=32,show_spinner=False)
def load(path,day):
    with closing(reader(path)) as db:
        db.execute('BEGIN')
        hb=db.execute('SELECT * FROM heartbeat WHERE id=1').fetchone()
        session=db.execute('SELECT * FROM sessions WHERE day=?',(day,)).fetchone()
        scanner=rows(db,'''SELECT m.*,s.kind,s.qualified_at,s.qualification_reference,s.qualification_price,
            s.option_key,s.option_symbol,s.lot,s.tick,s.pre_entry_high,s.pullback_at,s.pullback_price,
            s.reference_high,s.state,s.status_detail,s.current_ltp FROM market_stocks m
            LEFT JOIN setups s ON s.day=m.day AND s.underlying_key=m.instrument_key
            WHERE m.day=? ORDER BY s.qualified_at IS NULL,m.symbol''',(day,))
        trades=rows(db,'''SELECT t.*,COALESCE(SUM(CAST(f.spread_cost AS REAL)),0) AS trade_spread,
            COALESCE(SUM(CAST(f.depth_slippage AS REAL)),0) AS trade_depth_slippage,
            COALESCE(SUM(CAST(f.extra_slippage AS REAL)),0) AS trade_extra_slippage
            FROM trades t LEFT JOIN fills f ON f.trade_id=t.id WHERE t.day=? GROUP BY t.id ORDER BY t.entry_at''',(day,))
        history=rows(db,'SELECT * FROM capital_history WHERE day=? ORDER BY happened_at',(day,))
        daily=[json.loads(r[0]) for r in db.execute('SELECT payload FROM daily_summaries ORDER BY day')]
        quality=rows(db,"SELECT * FROM state_events WHERE day=? AND event IN ('DATA_QUALITY','WORKER_ERROR','DATA_GAP','EXIT_PENDING_NO_BID','EXIT_LIQUIDITY_WARNING') ORDER BY id DESC LIMIT 300",(day,))
        locks=db.execute('SELECT COUNT(*) FROM legacy_entry_locks WHERE day=?',(day,)).fetchone()[0]
        state=summary(db,day)
    return dict(heartbeat=dict(hb) if hb else {},session=dict(session) if session else None,
                scanner=scanner,trades=trades,history=history,daily=daily,quality=quality,metrics=state,legacy_locks=locks)


@st.cache_data(ttl=3,max_entries=32,show_spinner=False)
def timeline(path,day,key):
    with closing(reader(path)) as db:
        return rows(db,'SELECT * FROM state_events WHERE day=? AND underlying_key=? ORDER BY happened_at,id',(day,key))


def time_series(df):
    df=df.copy()
    df['Time (IST)']=pd.to_datetime(df['happened_at'],format='mixed',utc=True).dt.tz_convert(IST)
    return df


@st.fragment(run_every='5s')
def dashboard():
    path=V3_DEFAULTS.db_path(mode)
    if not path.exists():
        st.info('No V3 records yet. Start the independent paper worker or run the explicitly synthetic replay.')
        st.code('python worker.py --mode '+mode,language='shell');return
    with closing(reader(path)) as db:
        dates=[r[0] for r in db.execute('SELECT day FROM sessions ORDER BY day DESC')]
    today=datetime.now(IST).date().isoformat()
    choices=([today]+[d for d in dates if d!=today]) if mode=='live' else dates
    if not choices:st.info('No synthetic sessions have been recorded.');return
    day=st.selectbox('Trading date (IST)',choices,key='v3_day_'+mode)
    data=load(str(path),day);state=data['metrics'];hb=data['heartbeat']
    st.caption(f"Worker: {hb.get('state','NOT STARTED')} · Last cycle: {hb.get('timestamp','—')} · Fresh stock coverage: {hb.get('scanned_count',0)}/{hb.get('universe_size',0)}")
    st.caption(f"WebSocket subscribed: {hb.get('websocket_keys',0)} · Requested keys: {hb.get('requested_keys',0)} · Configured socket limit: {hb.get('subscription_limit',0)}. Additional/unavailable keys use rate-limited REST; stale observations do not qualify.")
    if hb.get('last_error'):st.error(hb['last_error'])
    if mode=='live':
        try:
            if (datetime.now(IST)-datetime.fromisoformat(hb['timestamp'])).total_seconds()>45:
                st.warning('The worker heartbeat is stale. This page cannot establish current monitoring.')
        except (KeyError,ValueError,TypeError):st.warning('No valid live worker heartbeat is recorded.')
    if data['session']:
        st.caption(f"V3 session began: {data['session']['started_at']} · Recorded status: {data['session']['state']}")
        calendar=next((d for d in data['daily'] if d['day']==day),{})
        if calendar.get('session_open'):
            st.caption(f"Confirmed exchange window: {calendar['session_open']} to {calendar['session_close']} · Effective entry cutoff: {calendar.get('effective_entry_cutoff')} · Exit cutoff: {calendar.get('effective_exit_cutoff')}")
    else:st.info('No V3 trading session has been recorded for this date. Earlier strategy results are available in the V2 archive.')
    if data['legacy_locks']:st.info(f"{data['legacy_locks']} stock(s) already had a legacy paper entry today and cannot receive another V3 entry.")
    if hb.get('requested_keys',0)>hb.get('subscription_limit',1500):st.warning('Requested subscriptions exceed this socket limit. REST fallback has lower temporal coverage; this is not complete streaming coverage.')
    if state['unknown_marks']:st.warning(f"{state['unknown_marks']} open valuation(s) unavailable. Complete unrealized and daily net P&L are withheld.")
    if state['coverage_incomplete']:st.warning(f"Coverage has {state['observation_gap_events']} recorded observation gap(s) and {state['drawdown_unknown_samples']} incomplete valuation sample(s). Results use observed fills; unknown spans cannot be reconstructed.")
    for entries in [
        [('Gross daily purchases',state['gross_purchases']),('Currently deployed',state['deployed']),('Peak deployed',state['peak_deployed']),('Total turnover',state['turnover'])],
        [('Gross daily P&L',state['gross_net']),('Net daily P&L',state['net']),('Realized net P&L',state['realized']),('Unrealized net P&L',state['unrealized'])]]:
        for col,(label,value) in zip(st.columns(4),entries):col.metric(label,rupees(value),border=True)
    for col,(label,value) in zip(st.columns(4),[
        ('Open / completed',f"{state['open_count']} / {state['closed_count']}"),('Winning / losing',f"{state['wins']} / {state['losses']}"),
        ('Closed-trade win rate',f"{state['win_rate']:.1f}%"),('Booked charges',rupees(state['charges']))]):col.metric(label,value,border=True)
    view=st.segmented_control('V3 view',['Scanner','Positions','Analytics','Timeline','History'],default='Scanner',required=True,key='v3_view')
    trades=data['trades'];opened=[t for t in trades if not t['exit_at']];closed=[t for t in trades if t['exit_at']]
    if view=='Scanner':
        term=st.text_input('Find stock',key='v3_find').strip().upper()
        scanner=[dict(r,pullback_observed=bool(r['pullback_at'])) for r in data['scanner'] if not term or term in r['symbol'].upper()]
        table(scanner,{'symbol':'Stock','previous_close':'Previous close ₹','session_open':'Regular open ₹','ltp':'Stock LTP ₹',
            'change_previous':'Change vs previous %','change_open':'Change vs open %','kind':'Direction','qualification_reference':'Qualified by',
            'qualified_at':'Qualification (IST)','option_symbol':'Locked ATM contract','current_ltp':'Option LTP ₹','pre_entry_high':'Post-qualification high ₹',
            'pullback_observed':'Pullback observed','reference_high':'Frozen retest reference ₹','state':'Trading state','status_detail':'Data / execution status','quality':'Stock quote quality','observed_at':'Stock last traded (IST)'},
            'Live full-universe stock scanner, dual qualification, locked options and premium retest states')
    elif view=='Positions':
        st.subheader('Open paper positions')
        enriched=[dict(t,capital_invested=float(t['entry_price'])*t['qty'],sl_moved=float(t['trailing_sl'])-float(t['initial_sl'])) for t in opened]
        table(enriched,{'symbol':'Stock','kind':'CE / PE','strike':'Strike','expiry':'Expiry','qty':'Actual lot quantity','entry_at':'Entry (IST)',
            'entry_price':'Executed entry ₹','current_ltp':'Current premium ₹','highest_premium':'Highest post-entry premium ₹','initial_sl':'Initial effective SL ₹',
            'trailing_sl':'Current trailing SL ₹','sl_moved':'Stop moved ₹','effective_distance_pct':'Effective stop distance %',
            'capital_invested':'Premium invested ₹','gross_unrealized':'Gross unrealized ₹','net_unrealized':'Net unrealized ₹','safety_status':'Safety status','mark_at':'Last valuation (IST)'},
            'Open one-lot paper positions and their immediately active monotonic percentage trailing stops')
        st.subheader('Completed paper trades')
        table(closed,{'symbol':'Stock','option_symbol':'Contract','entry_at':'Entry (IST)','exit_at':'Exit (IST)','qty':'Quantity','entry_price':'Entry ₹','exit_price':'Exit ₹',
            'initial_sl':'Initial SL ₹','trailing_sl':'Final trailing SL ₹','highest_premium':'Highest observed premium ₹','mfe':'Max favorable per unit ₹','mae':'Max adverse per unit ₹',
            'exit_reason':'Exit reason','gross_pnl':'Gross P&L ₹','entry_fee':'Buy charges ₹','exit_fee':'Sell charges ₹',
            'trade_spread':'Spread attribution ₹','trade_depth_slippage':'Depth slippage ₹','trade_extra_slippage':'Extra slippage ₹','net_pnl':'Net P&L ₹'},
            'Completed paper trades with trailing stops, excursions and charges')
        st.caption(f"Spread attribution {rupees(state['spread_cost'])}; depth slippage {rupees(state['depth_slippage'])}; additional configured slippage {rupees(state['extra_slippage'])}. These are already included in executed prices and are not deducted twice.")
    elif view=='Analytics':
        for col,(label,value) in zip(st.columns(4),[
            ('Average net winning trade',rupees(state['average_win'])),('Average net losing trade',rupees(state['average_loss'])),
            ('Closed net profit factor',f"{state['profit_factor']:.2f}" if state['profit_factor'] is not None else 'Undefined'),
            ('Maximum observed drawdown',rupees(state['maximum_observed_drawdown']))]):col.metric(label,value,border=True)
        st.caption(f"{state['profit_factor_note']} · Drawdown uses recorded complete valuations and resets across unknown spans ({state['drawdown_unknown_samples']} samples). No returns use an infinite capital denominator.")
        st.caption(f"Average holding time: {state['average_holding_seconds'] if state['average_holding_seconds'] is not None else 'Unavailable'} seconds · Largest captured premium move: ₹{state['largest_captured_premium_move']:.2f} per unit.")
        if closed:
            df=frame(closed).sort_values('exit_at');df['Cumulative closed net P&L']=df['net_pnl'].cumsum()
            df['Exit (IST)']=pd.to_datetime(df['exit_at'],format='mixed',utc=True).dt.tz_convert(IST)
            st.line_chart(df,x='Exit (IST)',y='Cumulative closed net P&L',alt='Cumulative realized net paper P&L after costs')
            grouped=df.groupby('symbol',as_index=False)['net_pnl'].sum()
            st.bar_chart(grouped,x='symbol',y='net_pnl',alt='Closed net paper profit or loss by stock')
            table(df.groupby('kind',as_index=False).agg(Trades=('net_pnl','count'),Net=('net_pnl','sum')).to_dict('records'),
                  {'kind':'CE / PE','Trades':'Closed trades','Net':'Net P&L ₹'},'Call versus put closed-trade performance')
            trail=df[df['exit_reason']=='TRAILING_SL_EXIT']
            if not trail.empty:
                buckets=pd.cut(trail['net_pnl'],bins=min(10,max(1,len(trail)))).value_counts(sort=False)
                dist=pd.DataFrame({'Net outcome interval':buckets.index.astype(str),'Exits':buckets.values})
                st.bar_chart(dist,x='Net outcome interval',y='Exits',alt='Distribution of realized trailing-stop exit outcomes')
        else:st.info('No completed V3 paper trades for this session.')
        if data['history']:
            history=time_series(frame(data['history']))
            st.line_chart(history,x='Time (IST)',y=['realized','unrealized','net'],alt='Intraday realized, unrealized and total known net paper P&L')
            st.line_chart(history,x='Time (IST)',y=['deployed','gross_purchases'],alt='Simultaneous deployed premium and cumulative gross purchases over the session')
    elif view=='Timeline':
        names={r['instrument_key']:r['symbol'] for r in data['scanner']}
        if names:
            key=st.selectbox('Stock timeline',list(names),format_func=names.get,key='v3_timeline_stock')
            events=timeline(str(path),day,key)
            table(events,{'happened_at':'Time (IST)','state':'State','event':'Event','premium':'Observed premium ₹','details':'Recorded details'},'Complete chronological stock, retest, fill and trailing stop event timeline')
            if events:st.download_button('Export stock timeline CSV',pd.DataFrame(events).assign(trading_mode=state['mode'],synthetic=state['synthetic']).to_csv(index=False),f'v3_{mode}_{day}_{names[key]}_timeline.csv','text/csv')
        st.subheader('Recent data-quality events')
        table(data['quality'],{'happened_at':'Time (IST)','underlying_key':'Instrument','event':'Event','details':'Details'},'Recent stale feed, liquidity, buffer gap and pending exit audit events')
    elif view=='History':
        table(data['daily'],{'day':'Date','status':'Status','trade_count':'Entries','open_count':'Open','closed_count':'Completed','gross_purchases':'Gross purchases ₹',
            'peak_deployed':'Peak deployed ₹','turnover':'Turnover ₹','realized':'Realized net ₹','unrealized':'Unrealized net ₹','net':'Complete net ₹','unknown_marks':'Unknown valuations'},
            'Persistent daily V3 performance summaries, with incomplete values explicitly withheld')
    for name in ['scanner','trades','history']:
        if data[name]:st.download_button('Export '+name+' CSV',pd.DataFrame(data[name]).assign(trading_mode=state['mode'],synthetic=state['synthetic']).to_csv(index=False),f'v3_{mode}_{day}_{name}.csv','text/csv',key='v3_export_'+name)
    st.download_button('Download session metrics JSON',json.dumps(state,indent=2),f'v3_{mode}_{day}_metrics.json','application/json')
    minute_path=V3_DEFAULTS.data_dir/V3_DEFAULTS.minute_archive_name
    if mode=='live' and minute_path.exists():
        with closing(reader(minute_path)) as db:
            count,latest=db.execute('SELECT COUNT(*),MAX(timestamp) FROM candles WHERE day=?',(day,)).fetchone()
            ch=db.execute('SELECT * FROM heartbeat WHERE id=1').fetchone()
        st.caption(f"Separate native minute archive: {count:,} completed API bars · latest {latest or 'Unavailable'} · recorder {ch['state'] if ch else 'NOT STARTED'}.")
    st.caption('Refreshes every 5 seconds. Theoretical stops are rounded down to the contract tick; at the minimum tick they are clamped to one tick and the effective distance is recorded. Fill averages may be between ticks because they are depth-weighted averages.')


dashboard()
