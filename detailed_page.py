"""One scrollable report over persisted records; no trading or write APIs."""
from contextlib import closing
from datetime import datetime
import json

import pandas as pd
import streamlit as st

from daily_history import catalogue, read_result
from dashboard_data import archive, dates, detailed_day, money, number, reconciliation, totals, trade_details
from dashboard_widgets import download, json_download, page_header, table
from settings import IST
from v3_config import V3_DEFAULTS
from v3_store import reader

page_header('Detailed Report','Trade records, performance, market data, diagnostics, and downloads in one place.',
            'READ-ONLY RECORDS',':material/lock:','gray')


@st.cache_data(ttl=10,max_entries=16,show_spinner=False)
def load(path,day):return detailed_day(path,day)


@st.cache_data(ttl=30,max_entries=16,show_spinner=False)
def history_index(root):return catalogue(root)


@st.cache_data(ttl=30,max_entries=16,show_spinner=False)
def historical(path,modified):return read_result(path)


@st.cache_data(ttl=30,max_entries=12,show_spinner=False)
def archived(path,day):return archive(path,day)


def numeric(records,columns):
    df=pd.DataFrame(records)
    for col in columns:
        if col in df:df[col]=pd.to_numeric(df[col],errors='coerce')
    return df


def report():
    root=V3_DEFAULTS.data_dir
    with st.container(horizontal=True,key='filter_bar'):
        source=st.selectbox('Report source',['Live paper ledger','Synthetic test replay'],key='report_source')
        day_slot=st.empty()
    synthetic=source=='Synthetic test replay'
    if synthetic:st.warning('SYNTHETIC TEST REPLAY · Generated test prices; these are not live market results.')
    path=root/('v3_replay.sqlite3' if synthetic else 'v3_live.sqlite3')
    choices=list(dict.fromkeys([datetime.now(IST).date().isoformat()]+dates(path)))
    day=day_slot.selectbox('Report date',choices,key='report_day')
    data=load(str(path),day);state=data['metrics'];stats=totals(data['trades'],recorded=bool(data['session']))
    with st.expander('A. Trade Details',icon=':material/receipt_long:'):
        st.caption('Blank fields were not recorded. No missing exit or valuation is inferred.')
        table(trade_details(data),'Full paper trade details including contract, prices, stops, charges and reasons')
        if stats['unknown']:st.warning(f"{stats['unknown']} trade(s) have unresolved execution or valuation data.")
        table(data['trails'],'Every saved trailing-stop update')
        table(data['fills'],'Original buy and sell fills with execution cost attribution')
        table(data['trades'],'Original trade ledger including favorable and adverse excursions')
    with st.expander('B. Performance Analytics',icon=':material/insights:'):
        st.caption(f"Realized net: {money(stats['realized'])} · Winners: {stats['wins']} · Losers: {stats['losses']} · Eligible completed trades: {stats['eligible']}. Unresolved trades are excluded.")
        daily=numeric(data['daily'],['realized','net','gross_purchases','deployed','peak_deployed','turnover','unrealized'])
        if not daily.empty:
            st.line_chart(daily,x='day',y='realized',alt='Daily realized net paper profit or loss')
            daily['Cumulative realized net']=daily['realized'].cumsum(skipna=False)
            st.line_chart(daily,x='day',y='Cumulative realized net',alt='Cumulative recorded realized net with unknown spans preserved')
            table(data['daily'],'Daily historical paper performance and incomplete valuations')
        closed=[t for t in data['trades'] if t.get('exit_at') and number(t.get('net_pnl')) is not None]
        if closed:
            df=numeric(closed,['net_pnl'])
            grouped=df.groupby('kind',as_index=False).agg(Trades=('net_pnl','count'),Net=('net_pnl','sum'))
            table(grouped.to_dict('records'),'Call versus put completed-trade performance')
            holding=(pd.to_datetime(df['exit_at'],format='mixed',utc=True)-pd.to_datetime(df['entry_at'],format='mixed',utc=True)).dt.total_seconds()
            table([{'Average completed trade':money(df['net_pnl'].mean()),'Average holding seconds':round(holding.mean(),1)}],'Average trade performance and holding duration')
        table([{k:state.get(k) for k in ['deployed','peak_deployed','gross_purchases','turnover','average_win','average_loss',
            'maximum_observed_drawdown','drawdown_unknown_samples','average_holding_seconds','profit_factor',
            'largest_captured_premium_move','spread_cost','depth_slippage','extra_slippage']}],'Capital deployed, costs and observed drawdown')
        if data['history']:
            h=numeric(data['history'],['realized','unrealized','net','deployed','gross_purchases'])
            h['Time']=pd.to_datetime(h['happened_at'],format='mixed',utc=True).dt.tz_convert(IST)
            h=h.set_index('Time')[['realized','unrealized','net','deployed','gross_purchases']].resample('1min').last(skipna=False).reset_index()
            st.line_chart(h,x='Time',y=['realized','unrealized','net'],alt='Recorded realized and marked results with gaps left unknown')
            st.line_chart(h,x='Time',y=['deployed','gross_purchases'],alt='Deployed premium and cumulative purchases')
        st.caption('Observed drawdown resets across unknown spans and can understate true drawdown. Cost attribution is included in fill prices and is never deducted twice.')
    with st.expander('C. Market Scanner',icon=':material/radar:'):
        term=st.text_input('Find scanner stock',key='report_scanner_search').upper().strip()
        labels={'symbol':'Stock','previous_close':'Previous close','session_open':"Today's open",'ltp':'Stock price',
                'change_previous':'Change vs previous close %','change_open':'Change vs open %','qualification_reference':'Qualification reason',
                'qualified_at':'Qualification time','option_symbol':'Locked ATM option','current_ltp':'Option premium',
                'pre_entry_high':'Post-qualification high','reference_high':'Reference high','pullback_at':'Pullback time',
                'state':'Entry status','status_detail':'Execution status','quality':'Data quality'}
        table([{label:s.get(key) for key,label in labels.items()} for s in data['scanner'] if not term or term in s['symbol'].upper()],
              'Full technical scanner, qualification and locked option state')
        st.caption(f"{data['locks']} earlier-strategy entry lock(s) apply. Direction and contract selection cannot be changed by this dashboard.")
    with st.expander('D. Execution Timeline',icon=':material/timeline:'):
        symbols={s['underlying_key']:s['symbol'] for s in data['setups']}
        if symbols:
            key=st.selectbox('Stock timeline',list(symbols),format_func=symbols.get,key='report_timeline_stock')
            events=[e for e in data['events'] if e['underlying_key']==key]
            table(events,'Chronological qualification, pullback, retest, entry, stop and exit transitions')
            download(events,f'v3_{day}_{symbols[key]}_timeline.csv','report_timeline_csv')
        else:st.info('No state transitions are saved for this date.')
    with st.expander('E. System Health',icon=':material/monitor_heart:'):
        hb=data['heartbeat'];last=hb.get('timestamp');error=hb.get('last_error') or ''
        try:age=(datetime.now(IST)-datetime.fromisoformat(last)).total_seconds()
        except (TypeError,ValueError):age=None
        auth='Rejected in recorded error' if any(x in error.lower() for x in ['401','403','authentication','token']) else 'Not independently verified; no rejection in the latest worker error'
        calendar=next((s for s in data['daily'] if s['day']==day),{})
        health=[{'Check':'Market / worker state','Recorded value':hb.get('state','Not recorded')},
                {'Check':'Worker running','Recorded value':'Recent heartbeat' if age is not None and age<=90 else 'No recent heartbeat; running status unconfirmed'},
                {'Check':'Last worker cycle','Recorded value':last},
                {'Check':'Upstox connection','Recorded value':hb.get('feed_state','Not recorded')},
                {'Check':'Token validity','Recorded value':auth},
                {'Check':'WebSocket subscribed / requested','Recorded value':f"{hb.get('websocket_keys','Unknown')} / {hb.get('requested_keys','Unknown')}"},
                {'Check':'Fresh stock feed coverage','Recorded value':f"{hb.get('scanned_count','Unknown')} / {hb.get('universe_size','Unknown')}"},
                {'Check':'Selected session last fresh observation','Recorded value':data['observation']},
                {'Check':'Session window','Recorded value':f"{calendar.get('session_open','Unknown')} to {calendar.get('session_close','Unknown')}"},
                {'Check':'Gaps / incomplete valuations','Recorded value':f"{state.get('observation_gap_events','Unknown')} / {state.get('drawdown_unknown_samples','Unknown')}"}]
        table(health,'Worker, market, authentication, feed and observation health without secrets')
        if error:st.error(error)
        st.caption('An old successful request does not establish future credential validity. Market-closed coverage counts alone do not indicate an outage.')
        table(data['quality'],'Feed errors, missing data, liquidity warnings and gaps')
        st.write('Unresolved or open positions across all dates')
        table(data['unresolved'],'Affected open positions and their recorded safety statuses')
        st.caption('Missing fresh quotes or executable bids can prevent an observed exit or valuation. Inspect safety statuses and gap events for the affected positions; no retrospective exit is invented.')
        problems=reconciliation(data)
        if problems:st.warning(f'{len(problems)} trade(s) require reconciliation.');table(problems,'Execution reconciliation failures')
        else:st.caption('No reconciliation failures found in the selected recorded trades.')
        recorder=root/'v3_historical/recorder.json'
        if recorder.exists():st.json(json.loads(recorder.read_text()),expanded=False)
        minute=root/V3_DEFAULTS.minute_archive_name
        if minute.exists():
            with closing(reader(minute)) as db:
                coverage=[dict(r) for r in db.execute('SELECT * FROM coverage WHERE day=? ORDER BY instrument_key',(day,))]
                beat=db.execute('SELECT * FROM heartbeat WHERE id=1').fetchone()
                table([dict(beat)] if beat else [],'Minute collector heartbeat')
                table(coverage,'Minute archive retrieval coverage and errors')
    with st.expander('F. Historical Backtest Diagnostics',icon=':material/query_stats:'):
        records,errors=history_index(str(root/'v3_historical'))
        if errors:st.warning('; '.join(errors))
        if records:
            hday=st.selectbox('Historical report date',[r['day'] for r in records],key='report_historical_day')
            hpath=root/'v3_historical'/hday/'1m/results.json'
            saved=historical(str(hpath),hpath.stat().st_mtime_ns)
            table([dict(Scenario=name,**values) for name,values in saved['scenarios'].items()],'Separate scenario outcomes; never summed together')
            for assumption in saved['assumptions']:st.markdown('- '+assumption)
            table(saved['coverage'],'Missing candles, positive-volume bars, incomplete simulated exits and data coverage')
            st.json(saved['download_errors'],expanded=False)
            st.caption(f"Metadata fetched: {saved.get('metadata_fetched_on','Not recorded')}. Current snapshots are not certified point-in-time instrument metadata.")
            hs=st.selectbox('Historical diagnostic scenario',['CLOSE_ONLY','HIGH_FIRST','LOW_FIRST'],key='report_historical_scenario')
            table([t for t in saved['trades'] if t['scenario']==hs],'Complete historical model trades and execution cost assumptions')
            table([e for e in saved['events'] if e['scenario']==hs],'Historical model event diagnostics')
            table(saved['eligibility'],'Historical qualification and intrabar-only exclusions')
            for name in ['trades','events','eligibility','coverage']:download(saved[name],f'v3_{hday}_historical_{name}.csv','report_hist_'+name)
            json_download(saved,f'v3_{hday}_historical.json','report_hist_json')
        else:st.info('No historical backtest reports are saved yet.')
    with st.expander('G. Archive and Downloads',icon=':material/download:'):
        st.write('V3 exports · '+('synthetic test replay' if synthetic else 'live paper ledger'))
        label={'trading_mode':'SYNTHETIC_REPLAY' if synthetic else 'LIVE_MARKET_PAPER','synthetic':synthetic}
        for name in ['trades','setups','events','history','fills','trails','daily']:
            download([dict(r,**label) for r in data[name]],f'v3_{day}_{name}.csv','report_export_'+name)
        json_download(dict(data,**label),f'v3_{day}_daily_report.json','report_export_json')
        with st.expander('Saved minute prices'):
            sources={name:p for name,p in {'V3 minute archive':root/V3_DEFAULTS.minute_archive_name,
                                          'V2 minute archive':root/'minute_market.sqlite3'}.items() if p.exists()}
            if sources:
                selected=st.selectbox('Minute archive',list(sources),key='archive_minute_source')
                with closing(reader(sources[selected])) as db:
                    minute_days=[r[0] for r in db.execute('SELECT DISTINCT day FROM candles ORDER BY day DESC')]
                    if minute_days:
                        mday=st.selectbox('Minute price date',minute_days,key='archive_minute_day')
                        keys={r[0]:r[1] for r in db.execute('SELECT instrument_key,COALESCE(option_symbol,symbol,instrument_key) FROM instruments WHERE day=?',(mday,))}
                        available=[r[0] for r in db.execute('SELECT DISTINCT instrument_key FROM candles WHERE day=? ORDER BY instrument_key',(mday,))]
                        instrument=st.selectbox('Stock or option',available,format_func=lambda k:keys.get(k,k),key='archive_minute_instrument')
                        candles=[dict(r) for r in db.execute('SELECT * FROM candles WHERE day=? AND instrument_key=? ORDER BY timestamp',(mday,instrument))]
                        table(candles,'Actual saved one-minute stock or option OHLCV; no interpolation')
                        st.line_chart(pd.DataFrame(candles),x='timestamp',y=['open','high','low','close'],alt='Recorded one-minute prices')
                        download(candles,f'{mday}_actual_minute_prices.csv','archive_minute_csv')
            else:st.info('No native minute archives are available.')
        with st.expander('V2 historical archive'):
            st.caption('Earlier fixed-point breakout strategy. These preserved records do not describe V3 rules.')
            legacy=root/'live_paper.sqlite3';legacy_dates=dates(legacy)
            if legacy_dates:
                aday=st.selectbox('V2 archive date',legacy_dates,key='archive_day')
                saved=archived(str(legacy),aday)
                kind=st.selectbox('V2 archive records',list(saved),key='archive_table')
                table(saved[kind],'Original earlier-strategy records for the selected date')
                download(saved[kind],f'v2_{aday}_{kind}.csv','archive_csv')
                json_download(saved,f'v2_{aday}_archive.json','archive_json')
                market=root/'market_reports'/f'{aday}.json'
                if market.exists():
                    market_data=json.loads(market.read_text())
                    st.json(market_data,expanded=False)
                    json_download(market_data,f'v2_{aday}_market_report.json','archive_market')
            else:st.info('No V2 ledger is available in this installation.')
            old=sorted((root/'backtests').glob('*/**/results.json'),reverse=True)
            if old:
                pick=st.selectbox('V2 historical candle report',[p.relative_to(root/'backtests').as_posix() for p in old],key='archive_backtest')
                saved=json.loads((root/'backtests'/pick).read_text())
                st.json(saved,expanded=False)
                json_download(saved,'v2_historical_report.json','archive_backtest_json')
                for name in ['trades','by_stock','rejections','eligibility_history','capital_history','end_of_day_marks','candle_coverage']:
                    if name in saved:download(saved[name],f'v2_historical_{name}.csv','archive_backtest_'+name)
        st.caption('Read-only persisted records. No dashboard action places broker orders or changes strategy settings.')


report()
