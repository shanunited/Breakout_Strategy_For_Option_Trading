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
from minute_collector import archive_path


def live_worker_running():
    path=DEFAULTS.db_path('live')
    if not path.exists():return False
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as db:
            row=db.execute('SELECT timestamp,state FROM heartbeat WHERE id=1').fetchone()
        return bool(row and row[1].startswith('LIVE_PAPER') and
                    0<=(datetime.now(IST)-datetime.fromisoformat(row[0])).total_seconds()<45)
    except (sqlite3.Error,ValueError,TypeError):
        return False

st.set_page_config(page_title='Momentum | Paper trading',page_icon=':material/monitoring:',layout='wide')
st.title('NSE momentum · Market monitor')
st.badge('PAPER TRADING — NO REAL ORDERS',icon=':material/science:',color='blue')
st.info('V2 ARCHIVE · Earlier fixed-point breakout rules and historical research are preserved here. Current retest/trailing-stop trading is on the V3 paper trading page.')

mode='live'
with st.sidebar:
    st.subheader('Market data')
    st.badge('Upstox data only',icon=':material/link:',color='blue')
    workspace=st.segmented_control('Workspace',['Live monitor','Market report','Paper ledger','Candle backtest'],default='Live monitor' if live_worker_running() else 'Market report',required=True,key='workspace')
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


@st.cache_data(ttl=5,max_entries=24,show_spinner=False)
def load_minutes(path,day):
    if not Path(path).exists():return None
    with closing(reader(path)) as db:
        db.execute('BEGIN')
        hb=db.execute('SELECT * FROM heartbeat WHERE id=1').fetchone()
        totals=dict(db.execute('''SELECT COUNT(*) AS bars,MIN(timestamp) AS first_bar,
            MAX(timestamp) AS latest_bar,COALESCE(SUM(backfilled),0) AS backfilled FROM candles WHERE day=?''',(day,)).fetchone())
        instruments=as_rows(db.execute('''SELECT i.*,c.candle_count,c.latest_candle,c.last_error,c.checked_at
            FROM instruments i LEFT JOIN coverage c USING(day,instrument_key)
            WHERE i.day=? ORDER BY i.symbol,i.asset,i.instrument_key''',(day,)))
        selections=as_rows(db.execute('SELECT * FROM selections WHERE day=?',(day,)))
    return dict(heartbeat=dict(hb) if hb else {},totals=totals,instruments=instruments,selections=selections)


@st.cache_data(ttl=5,max_entries=48,show_spinner=False)
def load_minute_series(path,day,key):
    with closing(reader(path)) as db:
        return as_rows(db.execute('SELECT * FROM candles WHERE day=? AND instrument_key=? ORDER BY timestamp',(day,key)))


def live_monitor_view(day,signals,trades,state,hb):
    st.subheader(f'Live paper session · {day}')
    st.caption('The worker evaluates live ticks every second. This page refreshes every 10 seconds. Completed one-minute candles are archived separately and do not trigger retrospective entries.')
    opened=[t for t in trades if not t['exit_at']]
    closed=[t for t in trades if t['exit_at']]
    for col,(label,value) in zip(st.columns(4),[
        ('Open paper positions',len(opened)),('Closed paper trades',len(closed)),
        ('Realized net P&L',money(state['realized']) if closed else 'Not recorded'),
        ('Unrealized net P&L','Unavailable' if state['unknown_marks'] else money(state['unrealized']) if opened else 'No open position')]):
        col.metric(label,value,border=True)
    st.subheader('Current paper trades')
    if opened:
        table(opened,{'symbol':'Stock','option_symbol':'Contract','entry_at':'Entry (IST)','qty':'Lot quantity','entry_price':'Entry ₹','current_ltp':'Last premium ₹','marked_bid':'Executable bid ₹','sl':'Stop ₹','tp':'Target ₹','mark_pnl':'Net unrealized ₹','safety_status':'Status','mark_at':'Marked (IST)'},'Real time paper positions, observed bids, stops, targets and valuations')
    else:
        st.info('No open paper trade. The worker is waiting for an eligible option breakout with fresh prices, sufficient depth and an acceptable spread.')
    if closed:
        st.subheader('Recorded exits today')
        table(closed,{'symbol':'Stock','option_symbol':'Contract','entry_at':'Entry (IST)','exit_at':'Exit (IST)','entry_price':'Entry ₹','exit_price':'Exit ₹','exit_reason':'Exit reason','realized_pnl':'Net P&L ₹'},'Recorded live paper entries and exits for the selected session')
    saved=load_minutes(str(archive_path(DEFAULTS)),day)
    st.subheader('One-minute market archive')
    if not saved:
        st.warning('Minute recorder has not started. Live paper execution runs independently.')
        st.code('python minute_collector.py',language='shell')
    else:
        collector=saved['heartbeat']; totals=saved['totals']
        st.caption(f"Recorder: {collector.get('state','NOT STARTED')} · Last check: {collector.get('timestamp','—')} · Last completed cycle: {collector.get('completed_at') or '—'}")
        if collector.get('last_error'):st.warning('Recorder: '+collector['last_error'])
        if day==datetime.now(IST).date().isoformat():
            try:
                if (datetime.now(IST)-datetime.fromisoformat(collector.get('timestamp',''))).total_seconds()>120:
                    st.warning('Minute recorder heartbeat is stale; the archive may be behind the market.')
            except (ValueError,TypeError):st.warning('No minute recorder heartbeat is available.')
        current=sum(s['eligible_now']==1 for s in saved['selections'])
        for col,(label,value) in zip(st.columns(4),[
            ('Eligible stocks at archive check',current),
            ('Tracked option contracts',sum(i['asset']=='OPTION' for i in saved['instruments'])),
            ('Actual completed minute bars',f"{totals['bars']:,}"),
            ('Latest archived minute (IST)',totals['latest_bar'][11:16] if totals['latest_bar'] else 'Unavailable')]):
            col.metric(label,value,border=True)
        st.caption(f"{totals['backfilled']:,} bars backfilled from Upstox before tracking began. Historical bars are prices, not recorded earlier trades. Missing minutes are left missing. All previously selected contracts remain tracked after an ATM change.")
    monitor_view=st.segmented_control('Live view',['Scanner','Minute prices','Recorder coverage'],default='Scanner',required=True,key='live_monitor_view')
    if monitor_view=='Scanner':
        latest={s['underlying_key']:s for s in saved['selections']} if saved else {}
        rows=[]
        for row in signals:
            selection=latest.get(row['underlying_key'],{})
            rows.append(dict(row,archive_change_pct=selection.get('change_pct'),
                             eligibility={1:'Eligible',0:'Below threshold',None:'Quote unavailable / stale'}.get(selection.get('eligible_now')),
                             equity_quote_at=selection.get('quote_at')))
        table(rows,{'symbol':'Stock','archive_change_pct':'Stock change % at archive check','eligibility':'Stock eligibility at archive check','equity_quote_at':'Stock last trade (IST)','kind':'CE / PE','option_symbol':'Worker selected ATM option','current_ltp':'Option last premium ₹','reference_high':'Prior option day high ₹','lot':'One lot quantity','display_status':'Entry status','updated_at':'Worker option check (IST)'},'Live momentum watchlist with stock eligibility, selected option and reasons for waiting')
    elif saved and monitor_view=='Minute prices':
        instruments=saved['instruments']
        if not instruments:
            st.info('No selected instruments have been archived yet.')
            return
        labels={i['instrument_key']:f"{i['symbol']} · {i['option_symbol'] if i['asset']=='OPTION' else 'Stock'} · {i['instrument_key']}" for i in instruments}
        key=st.selectbox('Archived instrument',list(labels),format_func=labels.get,key='live_minute_instrument')
        rows=load_minute_series(str(archive_path(DEFAULTS)),day,key)
        if rows:
            df=pd.DataFrame(rows)
            df['Time (IST)']=pd.to_datetime(df['timestamp']).dt.strftime('%H:%M')
            st.line_chart(df,x='Time (IST)',y='close',y_label='Price ₹',alt=f'Actual completed Upstox one minute closing prices for {labels[key]}')
            table(rows,{'timestamp':'Minute (IST)','open':'Open','high':'High','low':'Low','close':'Close','volume':'Volume','oi':'Open interest','source':'Source','collected_at':'Retrieved (IST)','backfilled':'Historical backfill'},'Actual Upstox completed one minute OHLCV records')
            st.download_button('Download instrument minute CSV',pd.DataFrame(rows).to_csv(index=False),f'upstox_{day}_{key.replace("|","_")}_1m.csv','text/csv')
        else:st.info('No completed candles returned for this instrument yet.')
    elif saved and monitor_view=='Recorder coverage':
        table(saved['instruments'],{'symbol':'Stock','asset':'Asset','option_symbol':'Selected option','instrument_key':'Instrument','first_tracked_at':'Tracking began (IST)','candle_count':'Completed bars','latest_candle':'Latest minute (IST)','checked_at':'Last API check (IST)','last_error':'Retrieval error'},'Coverage and missing history errors for each tracked stock and option')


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


@st.cache_data(ttl=5,max_entries=24,show_spinner=False)
def load_backtest(path):
    return __import__('json').loads(Path(path).read_text(encoding='utf-8'))


def candle_backtest_view(day):
    st.subheader(f'Historical candle test · {day}')
    directory=DEFAULTS.data_dir/'backtests'/day
    available=[i for i in (1,5,15) if (directory/f'{i}m'/'results.json').exists()]
    if not available:
        st.info('No candle-based backtest is saved for this session.')
        st.code(f'python candle_backtest.py --date {day} --interval 1',language='shell')
        return
    interval=st.selectbox('Historical resolution',available,format_func=lambda i:f'{i}-minute Upstox candles',key='backtest_interval')
    path=directory/f'{interval}m'/'results.json'
    result=load_backtest(str(path))
    summary=result['summary']
    st.warning('CANDLE-MODEL ESTIMATE · These are hypothetical historical trades on actual Upstox prices. Bid/ask liquidity and actual execution prices cannot be verified. These results are separate from the live paper ledger.')
    st.caption(f"Source: {result['source']} · Generated: {result['generated_at']} · {result['stock_candle_count']:,} stock candles / {result['option_candle_count']:,} option candles")
    for col,(label,value) in zip(st.columns(4),[
        ('Intraday eligible stocks',str(summary['intraday_eligible_stock_count'])),
        ('Model trades',str(summary['trade_count'])),
        ('Estimated net P&L',money(summary['estimated_net_pnl']) if summary['estimated_net_pnl'] is not None else 'Unresolved'),
        ('Ambiguous model trades',str(summary['ambiguous_trade_count']))]):
        col.metric(label,value,border=True)
    for col,(label,value) in zip(st.columns(4),[
        ('Model wins / losses',f"{summary['wins']} / {summary['losses']}"),
        ('Purchase capital consumed',money(summary['purchase_spend'])),
        ('Remaining purchase budget',money(summary['remaining_purchase_budget'])),
        ('Estimated total costs',money(summary['estimated_charges']+summary['execution_cost_allowance']))]):
        col.metric(label,value,border=True)
    st.caption(f"One lot per underlying · Budget {money(summary['starting_capital'])} · ±₹5 premium exits · Model liquidation boundary {summary.get('model_eod_cutoff',summary['eod_cutoff'])} IST · Unresolved positions {summary['unresolved_count']}")
    if 'entry_window_eligible_stock_count' in summary:
        st.caption(f"{summary['entry_window_eligible_stock_count']} stocks qualified before the entry cutoff; {summary['intraday_eligible_stock_count']-summary['entry_window_eligible_stock_count']} first qualified afterward and could not enter.")
    for col,(label,value) in zip(st.columns(4),[
        ('Closed model trades',summary['closed_count']),
        ('Closed-trade estimated net P&L',money(summary['known_closed_net_pnl'])),
        ('Closed-trade win rate',f"{summary['win_rate']:.1f}%"),
        ('Unresolved model positions',summary['unresolved_count'])]):
        col.metric(label,value,border=True)
    if summary['unresolved_count']:
        st.warning('The full-session result is incomplete. Some contracts have no positive-volume candle at or after square-off. Zero-volume carried prices are not used as liquidation fills.')
    view=st.segmented_control('Backtest view',['Trades','Eligible stocks','Minute records','Cost sensitivity','Assumptions'],default='Trades',required=True,key='backtest_view')
    if view=='Trades':
        table(result['trades'],{'symbol':'Stock','option_symbol':'Historical ATM option','kind':'Type','qty':'Actual lot quantity','entry_at':'Entry candle (approx.)','entry_price':'Model entry ₹','sl':'Model stop ₹','tp':'Model target ₹','exit_at':'Exit time (approx.)','exit_price':'Model exit ₹','exit_reason':'Model exit reason','gross_pnl':'Model gross P&L ₹','net_pnl':'Model net P&L ₹','ambiguous':'Ambiguous','ambiguity_detail':'Uncertain sequence'},'Hypothetical candle-model trades based on real Upstox historical data')
        if result.get('end_of_day_marks'):
            st.subheader('Unresolved positions: indicative valuation')
            table(result['end_of_day_marks'],{'symbol':'Stock','option_symbol':'Contract','qty':'Quantity','entry_price':'Model entry ₹','last_observed_close':'Last traded close ₹','observed_bar_end':'Last traded bar end (IST)','age_seconds_at_squareoff':'Seconds since price bar ended','indicative_net_if_valued_at_last_trade':'Indicative position net ₹'},'Last observed prices and their age for unresolved model positions; these are valuations, not exit fills')
            indicative=summary.get('indicative_portfolio_net_at_last_observed_prices')
            if indicative is not None:
                st.metric('Indicative portfolio net at last observed trades',money(indicative),border=True)
            st.caption('This includes closed-trade model results and unresolved positions valued at their last available traded close, less modeled exit costs. It is not a completed or realized result.')
        closed=[t for t in result['trades'] if t['exit_at']]
        if closed:
            df=pd.DataFrame(sorted(closed,key=lambda t:t['exit_at']))
            df['Estimated cumulative P&L']=df['net_pnl'].cumsum()
            df['Time (IST)']=pd.to_datetime(df['exit_at']).dt.strftime('%H:%M')
            st.line_chart(df,x='Time (IST)',y='Estimated cumulative P&L',alt='Hypothetical cumulative net result of the historical candle model')
    elif view=='Eligible stocks':
        table(result['by_stock'],{'symbol':'Stock','first_eligible_at':'First eligible (IST)','last_eligible_at':'Last eligible (IST)','eligible_bar_count':'Eligible bar boundaries','eligible_before_entry_cutoff':'Eligible before entry cutoff','closing_change_pct':'Closing change %','closing_eligible':'Also eligible at close','model_status':'Model result','option':'Model traded option','net_pnl':'Model net P&L ₹'},'All stocks that qualified using completed intraday stock candles')
    elif view=='Minute records':
        st.caption('These are original normalized API observations. Eligibility is decided only after the previous stock candle completes. A zero-volume bar may carry an old price and cannot establish a model fill.')
        table(result.get('candle_coverage',[]),{'asset':'Asset','symbol':'Instrument','regular_session_bar_count':'API bars','positive_volume_bar_count':'Bars with trades','zero_volume_bar_count':'Bars without trades','first_bar':'First bar (IST)','last_bar':'Last bar (IST)','last_traded_bar':'Last bar with trades (IST)'},'Downloaded native candle coverage for each stock and option')
        for filename,label in [('stock_candles.csv','Download all stock candles CSV'),('option_candles.csv','Download selected option candles CSV')]:
            raw_file=path.parent/filename
            if raw_file.exists():
                st.download_button(label,raw_file.read_bytes(),f'upstox_{day}_{interval}m_{filename}','text/csv',key='backtest_'+filename)
        eligible_history=result.get('eligibility_history',[])
        if eligible_history:
            selected=st.selectbox('Inspect minute eligibility',sorted({r['symbol'] for r in eligible_history}),key='backtest_eligible_stock')
            table([r for r in eligible_history if r['symbol']==selected],{'eligible_at':'Eligible from (IST)','stock_bar_start':'Completed stock bar start (IST)','known_stock_close':'Known stock close ₹','previous_session_close':'Previous session close ₹','known_change_pct':'Known stock move %','entry_window_open':'Entry window open','kind':'CE / PE','option_symbol':'ATM contract known then','lot':'Lot quantity'},'Minute eligibility and historical ATM selection for the selected stock')
    elif view=='Cost sensitivity':
        table(result['cost_sensitivity'],{'execution_cost_ticks_per_side':'Spread/slippage allowance ticks per side','trade_count':'Trades','unresolved_count':'Unresolved','known_closed_net_pnl':'Closed-only model net ₹','estimated_net_pnl':'Complete model net ₹','indicative_portfolio_net_at_last_observed_prices':'Indicative portfolio valuation ₹','purchase_spend':'Capital consumed ₹','execution_cost_allowance':'Execution allowance ₹'},'Sensitivity of modeled results to assumed execution costs; valuations are separate from completed fills')
    elif view=='Assumptions':
        for item in result['assumptions']:st.markdown('- '+item)
        st.caption('Rejection events: '+str(summary['rejection_counts']))
    if result['stock_data_errors'] or result['option_data_errors']:
        st.warning(f"Incomplete source coverage: {len(result['stock_data_errors'])} stock / {len(result['option_data_errors'])} option instruments unavailable.")
    for name in ('trades','by_stock','rejections','eligibility_history','end_of_day_marks'):
        if result.get(name):
            st.download_button(f'Export model {name.replace("_"," ")} CSV',pd.DataFrame(result[name]).to_csv(index=False),f'candle_model_{day}_{interval}m_{name}.csv','text/csv',key=f'export_backtest_{name}')
    st.download_button('Download model results and assumptions JSON',path.read_text(encoding='utf-8'),f'candle_model_{day}_{interval}m.json','application/json')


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
    if workspace=='Candle backtest':
        candle_backtest_view(day)
        return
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
    if workspace=='Live monitor':
        live_monitor_view(day,signals,trades,state,hb)
        return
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
