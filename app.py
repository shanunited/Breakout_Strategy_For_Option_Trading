"""Read-only Streamlit viewer of the independent paper worker's persisted state."""
from datetime import datetime
from contextlib import closing
import os
import sqlite3
from pathlib import Path
import pandas as pd
import streamlit as st
from settings import DEFAULTS, IST, ENV_PATH
from dotenv import dotenv_values
from persistence import get_dashboard, as_rows, session_config
from market_report import read_report
from risk import metrics

st.set_page_config(page_title='Momentum | Paper trading',page_icon=':material/monitoring:',layout='wide')
st.title('NSE momentum · Market monitor')
st.badge('PAPER TRADING — NO REAL ORDERS',icon=':material/science:',color='blue')

mode='live'
with st.sidebar:
    st.subheader('Market data')
    st.badge('Upstox data only',icon=':material/link:',color='blue')
    workspace=st.segmented_control('Workspace',['Market report','Paper ledger'],default='Market report',required=True,key='workspace')
    st.caption('After market close, the report shows actual available quotes and intraday price history. Paper results require recorded executions.')
    st.divider()
    st.subheader('Strategy')
    st.markdown(f'**Stock move:** ±{DEFAULTS.threshold_pct:g}% from previous close  \n'
                f'**Contract:** nearest monthly ATM CE / PE  \n'
                f'**Quantity:** one actual instrument lot  \n'
                f'**Stop / target:** −₹{DEFAULTS.stop_points:g} / +₹{DEFAULTS.target_points:g}  \n'
                f'**Square-off:** {DEFAULTS.eod_exit_at:%H:%M} IST')
    st.caption('The independent worker makes paper decisions even when the browser is closed.')
    st.code(f'python worker.py --mode {mode}',language='shell')
    st.caption('Estimated charges are configurable. Spread and depth slippage are included in fill prices.')


def reader(path):
    connection=sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=10)
    connection.row_factory=sqlite3.Row
    return connection


@st.cache_data(ttl=5,max_entries=48,show_spinner=False)
def load_snapshot(path,day):
    with closing(reader(path)) as db:
        db.execute('BEGIN')
        signals,trades,events,days,heartbeat=get_dashboard(db,day)
        config=session_config(db,day,DEFAULTS)
        state=metrics(trades,config)
        history=as_rows(db.execute('SELECT * FROM capital_history WHERE day=? ORDER BY happened_at',(day,)))
        rejects=as_rows(db.execute('SELECT * FROM rejections WHERE day=? ORDER BY id DESC LIMIT 2000',(day,)))
        unresolved=as_rows(db.execute('SELECT day,symbol,safety_status FROM trades WHERE exit_at IS NULL AND day<?',(day,)))
        summary=db.execute('SELECT payload FROM daily_summaries WHERE day=?',(day,)).fetchone()
    return signals,trades,events,days,heartbeat,state,history,rejects,unresolved,summary[0] if summary else None


def table(rows,columns,alt):
    if not rows:
        st.info('No matching records for this selection.')
        return
    df=pd.DataFrame(rows)
    chosen=[key for key in columns if key in df.columns]
    st.dataframe(df[chosen].rename(columns=columns),hide_index=True,alt=alt)


def money(value):
    return f'₹{value:,.2f}'


@st.cache_data(ttl=5,max_entries=48,show_spinner=False)
def load_report(path,day):
    if not Path(path).exists():
        return None
    with closing(reader(path)) as db:
        exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='market_reports'").fetchone()
        return read_report(db,day) if exists else None


def market_report_view(path,day):
    stored=load_report(str(path),day)
    st.subheader(f'Market report · {day}')
    configured=bool(dotenv_values(ENV_PATH,encoding='utf-8-sig').get('UPSTOX_ACCESS_TOKEN') or os.getenv('UPSTOX_ACCESS_TOKEN'))
    if not configured:
        st.error('The project .env has no saved UPSTOX_ACCESS_TOKEN. Save the token privately in .env. No market figures can be loaded until authentication is configured.')
    if not stored or not stored.get('data'):
        if stored and stored.get('last_error'):
            st.error(stored['last_error'])
        st.info('No verified Upstox report has been downloaded for this date. No generated market data is displayed.')
        st.metric('Today’s verified strategy P&L','Unavailable',border=True)
        st.caption('The live worker automatically imports today’s market report after close once authentication succeeds.')
        return
    if stored['last_error']:
        st.warning('Latest refresh failed: '+stored['last_error']+'. The saved report below is from its displayed fetch time.')
    report=stored['data']
    st.caption(f"Source: Upstox REST V3 · Session: {report['market_session']} · Fetched: {report['fetched_at']} · Quotes belong to {report['day']} IST")
    values=[('F&O stock universe',report['universe_count']),('Today’s stock quotes',report['quoted_count']),
            ('Gainers ≥ 3%',report['gainers_count']),('Losers ≤ −3%',report['losers_count'])]
    for col,(label,value) in zip(st.columns(4),values):col.metric(label,str(value),border=True)
    pnl=report['verified_net_pnl']
    cols=st.columns(3)
    cols[0].metric('Verified recorded paper P&L',money(pnl) if pnl is not None else 'Not recorded',border=True)
    cols[1].metric('Recorded paper trades',str(report['recorded_trade_count']),border=True)
    cols[2].metric('Closing momentum candidates',str(len(report['candidates'])),border=True)
    if pnl is None:
        st.info('A strategy profit/loss result is unavailable for this day. The worker did not record a complete set of executable intraday fills. Closing prices and candles alone cannot establish those fills.')
    st.caption(report['coverage'])
    view=st.segmented_control('Market view',['Momentum shortlist','All F&O stocks','Intraday prices'],default='Momentum shortlist',required=True,key='market_view')
    candidates=report['candidates']
    if view=='Momentum shortlist':
        table(candidates,{'symbol':'Stock','pct':'Change %','ltp':'Stock last ₹','prev_close':'Previous close ₹','kind':'Direction','option_symbol':'Nearest monthly ATM option','lot':'One lot quantity','option_ltp':'Option last ₹','option_high':'Option day high ₹','option_volume':'Option volume','option_trade_at':'Option last traded (IST)','status':'Observation status'},'Actual Upstox closing momentum stock and option observations')
    elif view=='All F&O stocks':
        search=st.text_input('Find stock',key='market_stock_search').strip().upper()
        rows=[r for r in report['stocks'] if not search or search in r['symbol'].upper()]
        table(rows,{'symbol':'Stock','ltp':'Last traded ₹','prev_close':'Previous close ₹','pct':'Change %','open':'Open ₹','high':'High ₹','low':'Low ₹','volume':'Volume','last_trade_at':'Last traded (IST)'},'Actual Upstox stock prices for the selected session')
    elif view=='Intraday prices':
        if candidates:
            selected=st.selectbox('Stock / selected option',[r['symbol'] for r in candidates],key='market_chart_stock')
            candidate=next(r for r in candidates if r['symbol']==selected)
            for column,label in [('stock_candles',selected),('option_candles',candidate['option_symbol'] or 'Option')]:
                st.markdown(f'**{label} · actual 1-minute closing prices**')
                if candidate[column]:
                    df=pd.DataFrame(candidate[column])
                    df['Time (IST)']=pd.to_datetime(df['timestamp']).dt.strftime('%H:%M')
                    st.line_chart(df,x='Time (IST)',y='close',y_label='Premium / price ₹',alt=f'Actual Upstox one minute closing prices for {label}')
                else:st.info('No intraday candles were returned for this instrument on this date.')
        else:st.info('No stocks met the closing momentum threshold in the downloaded quotes.')
    if report['missing_symbols']:
        st.warning(f"{len(report['missing_symbols'])} stocks had no matching-date quotes and were omitted, not assigned a price.")
    if report['warnings']:
        st.warning('Some intraday history is unavailable: '+'; '.join(report['warnings'][:6]))
    st.caption(report['execution_note'])
    st.download_button('Export real stock observations CSV',pd.DataFrame(report['stocks']).to_csv(index=False),f'upstox_stocks_{day}.csv','text/csv')
    st.download_button('Download real market report JSON',__import__('json').dumps(report,ensure_ascii=False,indent=2),f'upstox_market_report_{day}.json','application/json')


@st.fragment(run_every='10s')
def dashboard():
    path=DEFAULTS.db_path(mode)
    if not path.exists():
        st.info('No real Upstox history yet. Start the live worker with the command in the sidebar.')
        if workspace=='Market report':market_report_view(path,datetime.now(IST).date().isoformat())
        return
    with closing(reader(path)) as db:
        if db.execute('PRAGMA user_version').fetchone()[0]<2:
            st.warning('Start the updated worker once to migrate this database before viewing it.')
            return
        has_reports=db.execute("SELECT 1 FROM sqlite_master WHERE name='market_reports' AND type='table'").fetchone()
        query='SELECT day FROM sessions UNION SELECT day FROM trades UNION SELECT day FROM signals'
        if has_reports:query+=' UNION SELECT day FROM market_reports'
        sessions=[r[0] for r in db.execute(query+' ORDER BY day DESC')]
    today=datetime.now(IST).date().isoformat()
    choices=sessions or [today]
    if mode=='live' and today not in choices:choices=[today]+choices
    day=st.selectbox('Trading session (IST)',choices,key=f'day_{mode}')
    signals,trades,events,days,hb,state,history,rejects,unresolved,summary=load_snapshot(str(path),day)
    st.caption(f"{'REPLAY / SYNTHETIC' if mode!='live' else 'UPSTOX PAPER'} · Worker: {hb.get('state','NOT STARTED')} · Last decision: {hb.get('timestamp','—')} · Scanner {hb.get('scanned_count',0)}/{hb.get('universe_size',0)} stocks")
    if hb.get('last_error'):st.error('Worker: '+hb['last_error'])
    if workspace=='Market report':
        market_report_view(path,day)
        return
    if mode=='live':
        try:
            age=(datetime.now(IST)-datetime.fromisoformat(hb.get('timestamp',''))).total_seconds()
            if age>max(30,DEFAULTS.poll_seconds*3):st.warning('Worker heartbeat is stale. Displayed observations may be out of date.')
        except (ValueError,TypeError):st.warning('No live worker heartbeat has been recorded.')
    if unresolved:st.error(f'{len(unresolved)} prior-session position(s) remain unresolved. New entries are blocked until resolved.')
    if any(t['day']<today and not t['exit_at'] for t in trades):
        st.error('This past session still contains unresolved positions. It is not a completed daily result.')
    if state['unknown_marks']:
        st.warning(f"{state['unknown_marks']} position valuation(s) unavailable. Unrealized and net totals below are incomplete known amounts.")
    rows=[
        [('Starting budget',state['starting_budget']),('Purchase capital consumed',state['spent']),('Remaining purchase budget',state['remaining']),('Currently deployed',state['deployed'])],
        [('Available cash',state['available']),('Realized net P&L',state['realized']),('Unrealized net P&L',state['unrealized']),('Net daily P&L',state['net'])],
    ]
    for row in rows:
        for col,(label,value) in zip(st.columns(4),row):
            col.metric(label,'Not recorded' if not trades and 'P&L' in label else money(value),border=True)
    for col,label,value in zip(st.columns(4),['Trades','Winning trades','Losing trades','Win rate'],
                               [state['trade_count'],state['wins'],state['losses'],f"{state['win_rate']:.1f}%"]):
        col.metric(label,value,border=True)
    st.progress(min(1.,state['spent']/state['starting_budget']),text='Cumulative purchases include entry charges. Account metrics cover the whole selected session.')
    cols=st.columns([2,1,2])
    stocks=cols[0].multiselect('Stock filter',sorted({t['symbol'] for t in trades}|{s['symbol'] for s in signals}),key=f'stock_{mode}')
    kind=cols[1].selectbox('Option type',['All','CE','PE'],key=f'kind_{mode}')
    status=cols[2].selectbox('Status',['All','Watching','Open','Closed','Rejected'],key=f'status_{mode}')
    def matches(row):
        if stocks and row['symbol'] not in stocks:return False
        if kind!='All' and row['kind']!=kind:return False
        return True
    selected_trades=[t for t in trades if matches(t)]
    selected_signals=[s for s in signals if matches(s)]
    if status=='Open':
        selected_trades=[t for t in selected_trades if not t['exit_at']]
        selected_signals=[s for s in selected_signals if s['status']=='OPEN']
    elif status=='Closed':
        selected_trades=[t for t in selected_trades if t['exit_at']]
        selected_signals=[s for s in selected_signals if s['status']=='CLOSED']
    elif status=='Watching':
        selected_trades=[]
        selected_signals=[s for s in selected_signals if s['status'] in ('NEW','ARMED')]
    elif status=='Rejected':
        selected_trades=[]
        selected_signals=[s for s in selected_signals if s['display_status'].startswith('Rejected')]
    view=st.segmented_control('View',['Overview','Scanner','Open trades','Closed trades','History','Audit'],default='Overview',key=f'view_{mode}',required=True)
    opened=[t for t in selected_trades if not t['exit_at']]
    closed=[t for t in selected_trades if t['exit_at']]
    if view=='Overview':
        st.caption('Trade charts follow the stock, option and status filters. Capital and historical daily totals cover entire sessions.')
        left,right=st.columns(2)
        with left,st.container(border=True):
            st.subheader('Cumulative realized P&L')
            if closed:
                df=pd.DataFrame(sorted(closed,key=lambda t:t['exit_at']))
                df['Realized net P&L']=df['realized_pnl'].cumsum()
                df['Exit time (IST)']=pd.to_datetime(df['exit_at']).dt.strftime('%H:%M:%S')
                st.line_chart(df,x='Exit time (IST)',y='Realized net P&L',alt='Cumulative realized paper profit and loss after estimated charges')
            else:st.info('No matching closed trades.')
        with right,st.container(border=True):
            st.subheader('P&L by stock')
            if closed:
                df=pd.DataFrame(closed).groupby('symbol',as_index=False)['realized_pnl'].sum().rename(columns={'symbol':'Stock','realized_pnl':'Net P&L'})
                st.bar_chart(df,x='Stock',y='Net P&L',alt='Net realized paper profit and loss by underlying stock')
            else:st.info('No matching closed trades.')
        with st.container(border=True):
            st.subheader('Capital deployment')
            if history:
                df=pd.DataFrame(history).rename(columns={'deployed':'Deployed capital','spent':'Cumulative purchases','available':'Available cash'})
                df['Time (IST)']=pd.to_datetime(df['happened_at']).dt.strftime('%H:%M:%S')
                st.line_chart(df,x='Time (IST)',y=['Deployed capital','Cumulative purchases','Available cash'],alt='Session capital deployed, cumulative purchases, and available cash')
            else:st.info('No capital snapshots yet.')
        left,right=st.columns(2)
        with left,st.container(border=True):
            st.subheader('Trade outcomes')
            if closed:
                df=pd.DataFrame({'Outcome':['Win','Loss','Flat'],'Trades':[sum(t['realized_pnl']>0 for t in closed),sum(t['realized_pnl']<0 for t in closed),sum(t['realized_pnl']==0 for t in closed)]})
                st.bar_chart(df,x='Outcome',y='Trades',alt='Count of winning, losing and flat paper trades')
            else:st.info('No matching closed trades.')
        with right,st.container(border=True):
            st.subheader('Historical daily P&L')
            if days:
                df=pd.DataFrame(days).rename(columns={'day':'Date','realized':'Realized net P&L'})
                st.line_chart(df,x='Date',y='Realized net P&L',alt='Realized paper profit and loss per historical session')
            else:st.info('No historical trades.')
    elif view=='Scanner':
        st.subheader('Momentum stock scanner')
        table(selected_signals,{'symbol':'Stock','spot_change_pct':'Change %','kind':'CE / PE','option_symbol':'Selected option','current_ltp':'Premium ₹','reference_high':'Recorded day high ₹','lot':'One lot quantity','display_status':'Status','updated_at':'Observed at (IST)'},'Momentum scanner with selected options and rejection status')
    elif view=='Open trades':
        table(opened,{'entry_at':'Entry time (IST)','symbol':'Stock','option_symbol':'Contract','kind':'Type','strike':'Strike','expiry':'Expiry','qty':'Actual lot size','entry_price':'Entry ₹','current_ltp':'Current premium ₹','marked_bid':'Executable bid ₹','sl':'Stop ₹','tp':'Target ₹','entry_spend':'Invested capital ₹','mark_pnl':'Unrealized net P&L ₹','safety_status':'Position status','mark_at':'Last mark (IST)'},'Open paper trades with executable bid valuations and premium stops and targets')
    elif view=='Closed trades':
        table(closed,{'entry_at':'Entry time (IST)','exit_at':'Exit time (IST)','symbol':'Stock','option_symbol':'Contract','kind':'Type','entry_price':'Entry ₹','exit_price':'Exit ₹','qty':'Quantity','exit_reason':'Exit reason','gross_pnl':'Gross P&L ₹','entry_fee':'Entry costs ₹','exit_fee':'Exit costs ₹','realized_pnl':'Net P&L ₹','entry_spread':'Entry spread cost ₹','entry_slippage':'Entry depth slippage ₹','exit_spread':'Exit spread cost ₹','exit_slippage':'Exit depth slippage ₹','ambiguous':'Ambiguous'},'Closed paper trades with gross and net results, charges and execution ambiguity')
    elif view=='History':
        table(days,{'day':'Session','trade_count':'Trades','closed_count':'Closed','deployed':'Cumulative entry spend ₹','realized':'Realized net P&L ₹','unrealized':'Known unrealized P&L ₹'},'Historical daily paper trading results')
        if summary:st.download_button('Download session summary JSON',summary,f'paper_summary_{mode}_{day}.json','application/json')
        if trades:st.download_button('Export session trades CSV',pd.DataFrame(trades).to_csv(index=False),f'paper_trades_{mode}_{day}.csv','text/csv')
        if days:st.download_button('Export daily history CSV',pd.DataFrame(days).to_csv(index=False),f'paper_daily_{mode}.csv','text/csv')
    elif view=='Audit':
        st.subheader('Worker events')
        table(events,{'happened_at':'Time (IST)','level':'Level','message':'Event'},'Worker error and paper execution audit events')
        st.subheader('Entry rejections')
        table(rejects,{'happened_at':'Time (IST)','underlying_key':'Underlying','reason':'Reason'},'Persisted entry rejection reasons')
        if rejects:st.download_button('Export rejections CSV',pd.DataFrame(rejects).to_csv(index=False),f'paper_rejections_{mode}_{day}.csv','text/csv')
    st.caption(f"Auto-refresh every 10 seconds · Estimated charges booked: {money(state['charges'])} · Spread and depth slippage are already included in execution prices. Unknown marks remain unresolved.")


dashboard()
