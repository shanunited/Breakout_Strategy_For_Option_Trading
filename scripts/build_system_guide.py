"""Build a printable explanation from the read-only VM inspection."""
from pathlib import Path
import json
from html import escape
import hashlib
import zipfile
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'artifacts/system_guide_2026-12-07'
DATA = json.loads((OUT/'inspection.json').read_text(encoding='utf-8-sig'))


def diagrams():
    fig,ax=plt.subplots(figsize=(13,10))
    ax.set(xlim=(0,13),ylim=(0,10));ax.axis('off')
    palette={'external':'#e6f0fa','process':'#eaf4ed','storage':'#fff1d9','web':'#ece8f7'}
    def box(x,y,title,sub,kind='process',w=3.35,h=1.10):
        ax.add_patch(FancyBboxPatch((x-w/2,y-h/2),w,h,boxstyle='round,pad=0.06,rounding_size=0.10',facecolor=palette[kind],edgecolor='#576979',linewidth=1))
        ax.text(x,y+.22,title,ha='center',va='center',fontsize=12,fontweight='bold',color='#173047')
        ax.text(x,y-.18,sub,ha='center',va='center',fontsize=10,color='#24394b',linespacing=1.4)
    def arrow(a,b,label=None):
        ax.add_patch(FancyArrowPatch(a,b,arrowstyle='-|>',mutation_scale=13,color='#526578',linewidth=1.3))
        if label:ax.text((a[0]+b[0])/2,(a[1]+b[1])/2+.13,label,ha='center',fontsize=9,color='#33485b',bbox=dict(facecolor='white',edgecolor='none',pad=1))
    box(2.25,8.60,'Upstox market data','Instrument master, live quotes\nand historical candles','external')
    box(6.50,8.60,'Data adapter','provider.py + feed.py\nREST and full-mode WebSocket')
    box(10.75,8.60,'Paper worker','v3_engine.py + v3_execution.py\nScan, retest, fills, 5% trail')
    arrow((3.98,8.60),(4.77,8.60));arrow((8.23,8.60),(9.02,8.60))
    box(10.75,6.15,'Live paper ledger','v3_live.sqlite3\nTrades, depth, events, stops','storage')
    arrow((10.75,8.00),(10.75,6.76),'persists')
    box(6.50,6.15,'Minute collector','minute_collector.py\nReads locked stock / option keys')
    box(2.25,6.15,'Minute archive','v3_minute_market.sqlite3\nCompleted OHLCV candles','storage')
    arrow((9.02,6.15),(8.23,6.15),'reads');arrow((4.77,6.15),(3.98,6.15),'writes')
    box(6.50,3.70,'Daily backtest recorder','daily_recorder.py\nRuns after close + 15 minutes')
    box(2.25,3.70,'Historical research files','v3_historical / date / 1m\nThree separate scenarios','storage')
    arrow((4.77,3.70),(3.98,3.70),'writes')
    box(10.75,3.70,'Streamlit dashboard','Overview, Backtest Results,\nDetailed Report; reads saved data','web')
    arrow((10.75,5.54),(10.75,4.31),'reads')
    arrow((6.50,7.99),(6.50,6.76),'candles')
    ax.plot([5.20,4.52,4.52,6.50],[8.00,8.00,4.65,4.65],color='#526578',linewidth=1.2)
    arrow((6.50,4.65),(6.50,4.31))
    ax.text(4.40,5.0,'REST candles',rotation=90,va='center',ha='right',fontsize=9,color='#33485b')
    box(10.75,1.30,'Nginx / HTTPS','Public :443 to Streamlit :8502','web')
    arrow((10.75,3.10),(10.75,1.91))
    box(6.50,1.30,'Your browser','momentum.abhijeetgosavi.in','external')
    arrow((9.02,1.30),(8.23,1.30))
    ax.text(.5,1.65,'The dashboard also reads the minute archive,\nhistorical research and labeled recovery files.\n\nAll entries and exits are PAPER trades.',fontsize=10,color='#24394b',va='top',linespacing=1.5)
    fig.suptitle('Upstox Momentum Retest V3 — deployed architecture',fontsize=17,fontweight='bold',y=.98)
    fig.text(.5,.025,'Verified on 7 December 2026 | Ubuntu VM 132.226.187.222 | Four independent systemd services',ha='center',fontsize=10,color='#526578')
    fig.tight_layout(rect=(0,.04,1,.96))
    for suffix in ['png','svg']:fig.savefig(OUT/f'architecture.{suffix}',dpi=180,bbox_inches='tight')
    plt.close(fig)
    fig,ax=plt.subplots(figsize=(11,10));ax.set(xlim=(0,11),ylim=(0,10));ax.axis('off')
    stages=[('Scan stock','At least +3%: CE; at most -3%: PE\nEither previous close or session open; conflicts wait'),
            ('Lock one contract','Nearest unexpired monthly ATM option\nPersist direction, strike, expiry, lot and tick'),
            ('Observe premium high','Only option trades observed after qualification\nExample premium rises from 100 to 105'),
            ('Detect pullback and freeze high','A decline of at least one contract tick\nReference remains 105 while premium falls to 103'),
            ('Wait for retest and paper buy','Later premium reaches 105 or higher\nBuy one lot using executable ask depth'),
            ('Manage trailing stop','Stop starts at 95% of executed entry\nNew highs raise the stop; it never moves down'),
            ('Paper exit and complete','LTP triggers stop; sell using available bid depth\nOr square off at the session cutoff; no re-entry')]
    for i,(title,sub) in enumerate(stages):
        y=9.1-i*1.28
        ax.add_patch(FancyBboxPatch((1.35,y-.46),8.3,.92,boxstyle='round,pad=0.05,rounding_size=.10',facecolor='#eaf4ed' if i not in [1,6] else '#e6f0fa',edgecolor='#576979',linewidth=1))
        ax.text(1.65,y+.16,str(i+1)+'. '+title,fontsize=12,fontweight='bold',color='#173047',va='center')
        ax.text(1.65,y-.19,sub,fontsize=10,color='#24394b',va='center',linespacing=1.3)
        if i<6:ax.add_patch(FancyArrowPatch((5.5,y-.50),(5.5,y-.78),arrowstyle='-|>',mutation_scale=13,color='#526578',linewidth=1.3))
    fig.suptitle('How one stock becomes one paper trade',fontsize=17,fontweight='bold',y=.98)
    fig.text(.5,.025,'Illustrative prices | Data gaps, invalid quotes and insufficient depth can delay or prevent a fill.',ha='center',fontsize=10,color='#526578')
    fig.tight_layout(rect=(0,.04,1,.96))
    for suffix in ['png','svg']:fig.savefig(OUT/f'trade_lifecycle.{suffix}',dpi=180,bbox_inches='tight')
    plt.close(fig)


def table(headers,rows):
    return '<div class="table-wrap"><table><thead><tr>'+''.join('<th>'+escape(h)+'</th>' for h in headers)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+str(v)+'</td>' for v in row)+'</tr>' for row in rows)+'</tbody></table></div>'


def guide():
    parts=[]
    def section(id,title,body):parts.append((id,title,body))
    section('purpose','What we built','''<p>This Python application observes real NSE stock and stock-option prices from Upstox, applies a deterministic momentum/retest strategy, simulates buying and selling options, persists its decisions and shows the results on a website. The current strategy is V3.</p><p><strong>Live refers to the market-data source. Entries, exits and P&amp;L remain paper simulations.</strong> The worker has no broker-order client. Its HTTP gateway permits only allowlisted market-data GET endpoints.</p><p>Four independent processes run on the Ubuntu VM. Closing the website or switching off the laptop does not stop these VM services. Market access still depends on the VM, credentials, network and Upstox remaining available.</p><img src="architecture.png" alt="Upstox, data adapter, paper worker, ledgers, collectors, dashboard, Nginx and browser">''')
    section('current','What is deployed now',table(['Item','Verified value'],[
        ['Checked',escape(DATA['checked_at'])],['VM','ubuntu@132.226.187.222; hostname vnic-oi'],
        ['Application','<code>/opt/upstox-momentum</code>'],['Website','<a href="https://momentum.abhijeetgosavi.in/">momentum.abhijeetgosavi.in</a>'],
        ['Runtime','Python 3.12.3; Streamlit 1.66.1; SQLite 3.45.1'],['Deployment','Native virtual environment, systemd and Nginx; Docker is an alternative'],
        ['Worker','MARKET_CLOSED at inspection; all four services active and boot-enabled'],
        ['Ledger','848 entries across 20 dates; 846 closed; 2 quarantined without recorded exits'],
        ['Observations',f'{DATA["observation_count"]:,} processed snapshots'],['HTTP health','Local and public /_stcore/health returned HTTP 200 / ok']])+
        '<p>PHOENIXLTD and GODFRYPHLP have unresolved December 1 entries, quarantined on December 4 by an operator action. They retain missing exits; the current engine excludes them from active management and the prior-position entry block.</p><p>Old deployment documentation describes HTTP /momentum. The inspected production service uses HTTPS at the domain root, with no Streamlit baseUrlPath argument. Five inspected VM files differ from the laptop: v3_engine.py, v3_store.py, overview_page.py, dashboard_data.py and recovered_paper.py. This guide follows the VM.</p>')
    section('stack','Technology and process boundaries',table(['Layer','Responsibility','Files'],[
        ['Python strategy','Deterministic persisted trade lifecycle; no AI model in trade decisions','v3_engine.py'],
        ['HTTP market data','requests.Session, token, retries, endpoint allowlist, throttling','provider.py'],
        ['Streaming','websocket-client and the official SDK Protobuf schema','feed.py'],
        ['Money and fills','Decimal, ticks, ask/bid depth VWAP, estimated fees','v3_execution.py'],
        ['Storage','SQLite WAL, transactions, FULL synchronous mode, constraints','v3_store.py'],
        ['Reporting','Pandas and Decimal accounting over saved records','v3_analytics.py; dashboard_data.py'],
        ['Website','Native Streamlit pages, cached reads and timed fragments','app.py and page modules'],
        ['Hosting','systemd processes; Nginx HTTPS and WebSocket proxy','Service units and Nginx configuration']])+
        '<p>The deployment has no separate React frontend or message broker. SQLite/files connect background jobs with reporting. A FileLock prevents duplicate workers against the same local ledger. Separate ledger copies on different machines can still diverge if both run workers.</p>')
    section('data','How market data enters the system','''<p><strong>Instrument discovery.</strong> provider.py downloads the public NSE JSON master each trading date. It finds monthly equity-underlying CE/PE contracts, rejects invalid metadata and maps them to cash equities. The universe is dynamic. Instrument keys, strike, expiry, actual lot and tick size identify each contract.</p><p><strong>Calendar.</strong> schedule.py uses NSE/NFO timing and holiday data, overlapping trading windows, shortened sessions and special sessions.</p><p><strong>WebSocket.</strong> feed.py obtains an authorized URL, validates its host, connects with TLS verification and subscribes in full mode. Binary Protobuf becomes a shared normalized quote dictionary. Stocks, locked options and active positions are subscribed. The configured ceiling is 1,500 keys; this is the app setting, not a statement about every API plan.</p><p><strong>REST fallback.</strong> Missing/stale stream data, subscriptions beyond the ceiling, and stocks without confirmed daily OHLC can use REST full quotes. Requests batch up to 500 keys. The cache avoids repeating a request for the same missing key within the configured 15-second polling interval.</p><p><strong>Ordering.</strong> A bounded deque stores 2,000 updates per instrument; overflow becomes a gap event. The worker sorts accepted observations by trade time and resolves ties deterministically. Its normal successful open-market loop delay is one second; actual processing latency also includes network and scheduling time.</p><p><strong>Failures.</strong> Errors, retries/backoff, reconnects and resubscriptions are explicit. The provider limiter is local to one provider/process. It cannot account for all other services/apps sharing account limits.</p>'''+table(['Quote field','Meaning'],[
        ['key','Upstox instrument identifier'],['ltp','Last traded stock or option price'],['prev_close / open / session_ms','Previous close and confirmed session-open reference'],
        ['quote_ms','WebSocket message time or REST response-generation time'],['last_trade_ms','Time of the instrument\'s last trade'],
        ['bids / asks','Supplied depth prices and quantities'],['volume / source','Reported volume and provenance']])+
        '<p>These timestamps do not prove when an individual bid/ask last changed. The original app does not persist a complete separate receive/decision-time latency trail. Current freshness allows 30 seconds for both timestamps relative to the worker clock, with a two-second future-clock tolerance. The proposed one-second print rule has not been activated.</p>')
    section('selection','How the stock and option are selected','''<pre>Change from close = 100 × (stock LTP / previous close − 1)
Change from open  = 100 × (stock LTP / regular-session open − 1)</pre><p>A CE setup qualifies if either return is at least +3%. A PE setup qualifies if either is at most −3%. If the references simultaneously imply both directions, record a conflict and wait. The first unambiguous direction remains locked for the session.</p><p>Select the earliest suitable unexpired monthly expiry and the strike nearest to the stock price at qualification. Equal-distance ties choose the lower strike. Persist option key, direction, strike, expiry, lot and tick. Subsequent stock moves do not switch the contract.</p><p>A bearish setup buys a put. Both CE and PE entries require the chosen option premium to rise, pull back and retest. For example, previous close 1,000, open 1,020 and stock LTP 1,035 qualify a CE from the +3.5% close return even though the open return is only about +1.47%.</p>''')
    section('entry','How the retest entry works','''<img src="trade_lifecycle.png" alt="Trade lifecycle from stock qualification to option retest, entry, trailing stop and exit"><p>The option's published day high is deliberately ignored. Track only accepted option trades after qualification confirmation. For an illustrative premium sequence 100 → 103 → 105 → 103 → 105, the first decline of at least one actual tick freezes 105 as the reference. A later equal-or-higher trade at 105 triggers an entry attempt. A continually rising premium cannot enter without a pullback.</p><p>The current decline requirement is one tick. No percentage pullback, 15-second wait or breakout buffer from the research is active. An illiquid entry attempt can retry while the retest remains valid; a price fade returns it to waiting.</p>'''+table(['Gate','Current rule'],[
        ['Time','New entries end at 15:15 IST in a regular session'],['Data','Current-day, valid, chronological, fresh observations; positive option volume'],
        ['Spread','At most 2% of the bid/ask midpoint'],['Depth','One full lot executable on both sides'],['Size','Exactly one actual exchange lot'],
        ['Frequency','One filled entry per underlying/day'],['Capital','Unlimited virtual capital; multiple stocks may be open'],
        ['Earlier exposure','Earlier unresolved active positions block new entries; quarantined rows excluded']])+
        '<p>Deterministic trade IDs and uniqueness constraints protect against duplicate filled entries after retries/restarts. Failed attempts do not consume the filled daily entry. Imported V2 same-day locks prevent duplicate trading after a strategy handover.</p>')
    section('fills','Paper execution and costs','''<p>A buy consumes the lowest asks upward; a sell consumes the highest bids downward until one full lot is covered. The quantity-weighted average becomes the observed fill. Insufficient depth leaves no fill rather than an invented partial execution.</p><p>Illustration: buying 125 shares with 50 offered at 100 and 75 at 100.20 gives an average of 100.12. The stop starts from executed 100.12. This example explains the calculation and is not a recorded trade.</p><p>Spread cost, depth slippage and optional adverse tick slippage are attributed separately. Spread/depth already enter the fill price and are not subtracted twice. Live extra slippage is currently zero ticks; the historical model applies a separate two-tick-per-side allowance.</p>'''+table(['Estimated charge','Current live value'],[
        ['Flat charge','INR 20 per side'],['Buy turnover allowance','10 bps = 0.10%'],['Sell turnover allowance','20 bps = 0.20%'],['Extra adverse execution ticks','0']])+
        '''<pre>Gross P&amp;L = (sell fill − buy fill) × quantity
Net P&amp;L   = gross P&amp;L − estimated buy fee − estimated sell fee</pre><p>Fees are configurable estimates, not contract-note reconciled statutory charges. Visible depth does not establish a real fill: queue priority, disappearing orders, cancellation, market impact and broker acceptance are not modeled.</p>''')
    section('exit','The 5% trailing exit','''<p>Highest post-entry premium begins at the executed buy price. Each accepted later chronological option trade can raise it:</p><pre>High           = max(previous high, new option LTP)
Candidate stop = floor-to-contract-tick(high × 0.95)
Active stop    = max(previous stop, candidate stop, one tick)</pre>'''+table(['Highest premium, illustrative','Active 5% stop'],[['100','95.00'],['110','104.50'],['120','114.00'],['125','118.75']])+
        '<p>The percentage remains 5%; the rupee stop rises and never falls. Decimal arithmetic handles financial comparisons. Downward tick rounding can make the effective distance slightly larger than 5%.</p><p>Option LTP triggers the stop; a low bid alone does not. The engine then sells at executable bid depth. An insufficient/stale book leaves an exit pending; a rebound does not cancel the signal. A wide spread creates an exit warning rather than preventing an executable risk exit.</p><p>A trigger is not a guaranteed fill price. The previously audited MPHASIS trade on November 5 entered at 82.85 with stop 78.70. After a recorded roughly 52-minute interruption, observed LTP was 73.75 and executable bid 72.95, producing about −11.95% before charges.</p><p>There is no fixed profit target. The proposed progressive 1% tightening schedules remain research alternatives. The inspected running rule remains a constant 5% width.</p>')
    section('session','A trading day and restart behavior',table(['When','Behavior'],[
        ['Startup','Load private configuration, acquire file lock, reopen persisted state, connect provider'],
        ['Before open / holidays','Check the actual calendar; wait without qualifying on stale/pre-open prices'],
        ['During session','Scan, lock contracts, observe retests, enter once and manage active stops'],
        ['15:15 regular session','End new entries'],['15:20 regular session','Persist square-off signals and attempt observed executable exits'],
        ['Missing closing data','Retain pending/unresolved exposure instead of inventing a closing fill'],
        ['Next valid session','SYSTEM_SAFETY_EXIT resolves earlier active exposure before new entries; quarantines excluded'],
        ['Official close +15 minutes','Historical recorder runs/catches up; normally 15:45 IST'],
        ['Closed market','Worker waits about 30 seconds between cycles; recorder continues checking']])+
        '<p>Special/shortened sessions use calendar-derived cutoffs. When a special session starts after configured deadlines, closing moves to ten minutes before final close and entries stop five minutes earlier. Session configuration is persisted; conflicting edits within an existing session raise an error.</p><p>Restart reloads setups, trades, highs, stops and pending exits. It cannot recover an unseen path or retrospectively execute a missed stop. Worker exceptions roll back incomplete transactions, flag unavailable valuations and record an error/heartbeat. Network reads are kept outside long SQLite write transactions.</p>')
    section('storage','Exactly what is stored',table(['Path under /opt/upstox-momentum','Purpose'],[
        ['data/v3_live.sqlite3','Live-feed V3 paper ledger'],['data/v3_replay.sqlite3','Synthetic V3 test ledger'],
        ['data/v3_minute_market.sqlite3','Completed native minute candles'],['data/v3_historical/raw/','Cached real API candles'],
        ['data/v3_historical/YYYY-MM-DD/1m/','Dated model reports and exports'],['data/v3_historical/recorder.json','Durable catch-up and retry state'],
        ['data/v3_recovered/YYYY-MM-DD.json','Labeled recovery models or quarantine references'],['data/live_paper.sqlite3','Earlier V2 archive'],
        ['backups/ and research/','Deployment snapshots and isolated research inputs']])+
        table(['Live table / view','Contents'],[
        ['sessions','Date, mode, recorded configuration, state'],['market_stocks','Latest stock references, percentage changes, timestamps, quality, payload'],
        ['setups / signals view','Qualification, option lock, high, pullback, frozen reference, state'],
        ['trades','Entry, quantity, initial/current stop, high/low, marks, exit, fees, P&amp;L, quarantine'],
        ['fills','Buy/sell fill, cost attribution and full normalized quote_payload'],['observations','Processed quote payloads with timestamps and source'],
        ['state_events','State transitions, qualification, stop triggers, gap/error and operational events'],
        ['trailing_updates','High watermark, theoretical/effective stop and timestamp'],
        ['heartbeat','Worker clock, state, errors, scan/subscription counts, feed state'],
        ['capital_history','Observed deployment, purchases, turnover, P&amp;L valuations'],['daily_summaries','Saved daily reporting snapshot'],
        ['exposure_peak / run_metrics','Peak deployment and reporting metrics'],['legacy_entry_locks','Prior V2 date/stock entries'],
        ['replay_checkpoint','Synthetic dataset hash and processed frame checkpoint']])+
        '<p>Bid/ask prices and quantities are stored in normalized payloads, including each entry/exit snapshot. Observation uniqueness is (day, instrument, last-trade timestamp, source). Book changes sharing the same trade timestamp may collapse into one observation. The store provides an execution audit trail rather than a lossless order-book tape.</p><p>SQLite WAL supports concurrent readers while the worker writes. FULL synchronous mode, transactions, deterministic IDs and uniqueness constraints protect consistency. Online snapshots use SQLite backup facilities; blindly copying an active database without its WAL can miss recent data.</p>')
    section('history','Minute recording, backtesting and recovery','''<p><strong>Minute collector.</strong> minute_collector.py reads selections and active contracts from the ledger, requests real completed one-minute candles for stocks/options and writes its separate archive. It excludes forming bars, retains volume/OI/source, flags earlier-than-tracking bars as backfill and records coverage. Refresh cadence scales with contract count and quota. One-minute granularity does not mean every contract is downloaded once each minute.</p>
<p><strong>Daily recorder.</strong> daily_recorder.py checks every minute and processes dates from a persisted start date. After official close +15 minutes it invokes v3_candle_backtest.py. Complete reports become RECORDED, holidays CLOSED, incomplete reports PARTIAL, failures ERROR. Partial reports retry after about an hour; exceptions after about 15 minutes. Restart resumes from recorder.json and cached valid reports.</p>
<p><strong>Historical model.</strong> Raw candles, dated contract metadata and official schedules are cached. Stocks qualify on completed candle closes; intrabar-only threshold touches are disclosed separately. Locked monthly contracts then run three distinct option paths:</p>'''+table(['Scenario','Assumed observation sequence'],[
        ['HIGH_FIRST','Open to high to low to close'],['LOW_FIRST','Open to low to high to close'],['CLOSE_ONLY','Completed candle closing prices only']])+
        '<p>The first two assume intraminute order; they are not guaranteed profit bounds. Candles cannot establish historical bid/ask depth, exact seconds or queue execution. Models use a default adverse two-tick allowance on each side plus estimated charges. Missing/zero-volume data stays explicit. Missing exits stay unresolved.</p><p>Reports include results.json, trades.csv, events.csv, eligibility.csv and coverage.csv. The catalogue preserves date history. Scenario profits must never be added together or combined with the live ledger as extra trades.</p><p><strong>Recovery display.</strong> recovered_paper.py shows December 3/4 candle reconstructions and December 1 quarantine references from separate JSON. These estimates do not establish live executable fills. Earlier bid references stay references and do not become invented completed exits.</p>')
    section('dashboard','What the dashboard does',table(['Page','Current deployed behavior'],[
        ['Overview','Date; peak capital; realized net P&amp;L; profit %; completed trades; win rate; entry/exit/reasons/P&amp;L table; labeled recovery or quarantine records when present'],
        ['Backtest Results','Date and one scenario; estimated net, entries, win rate, charges, model table and coverage warnings'],
        ['Detailed Report','Trade details; performance; scanner; timeline; health; historical diagnostics; minute prices; downloads; V2 archive; selected synthetic replay']])+
        '<p>app.py declares three navigation pages. Overview refreshes its fragment every 10 seconds and caches reads for five seconds. Backtest Results refreshes every 30 seconds. Closing a browser does not stop the independent worker.</p><p>Current profit % = realized net P&amp;L / peak simultaneous entry-premium deployment x100. Peak includes carried positions until exit or quarantine and excludes charges. This is a deployment ratio. Unlimited paper capital means it is not a conventional return on fixed account equity.</p><p>Win rate uses completed trades with known P&amp;L. Unknown values remain unavailable rather than zero. Realized net does not establish closure of unresolved positions. Current recovery additions mean Overview may show visibly labeled estimates for dates with recovery JSON.</p>')
    section('hosting','How the website is hosted','''<pre>Browser -> HTTPS :443 -> Nginx -> http://127.0.0.1:8502 -> Streamlit
Old http://132.226.187.222/momentum/ -> redirect to HTTPS domain</pre><p>Nginx handles the certificate and HTTP-to-HTTPS redirect, then forwards requests including WebSocket upgrades. The inspected Streamlit service listens on 0.0.0.0:8502. Public access uses the domain; this audit did not retest direct external port 8502 access.</p>'''+table(['systemd unit','Command from /opt/upstox-momentum'],[
        ['upstox-momentum-worker','<code>.venv/bin/python -u worker.py --mode live</code>'],
        ['upstox-momentum-dashboard','<code>.venv/bin/python -m streamlit run app.py --server.address 0.0.0.0 --server.port 8502 --server.headless true --browser.gatherUsageStats false</code>'],
        ['upstox-momentum-collector','<code>.venv/bin/python -u minute_collector.py --strategy v3</code>'],
        ['upstox-momentum-recorder','<code>.venv/bin/python -u daily_recorder.py</code>']])+
        '<p>All four run as ubuntu, are enabled at boot and use Restart=always. Auto-restart handles process termination; it does not repair missing quotes, expired credentials or stalled application progress. The inspected private .env has mode 600; application directory mode 700.</p><p>Docker and Windows start/stop scripts are alternative operating paths. The active VM uses native services. Earlier migration disabled local recording to avoid duplicates; this audit did not recheck the Windows scheduled task.</p>')
    section('files','Where each behavior lives',table(['File','Responsibility'],[
        ['worker.py','Entry point dispatching to V3'],['v3_worker.py','Live loop, replay, lock, signals, exports'],
        ['v3_config.py','Current V3 rules/feed settings'],['settings.py','Environment loading, IST, shared defaults and V2 settings'],
        ['provider.py','Read-only REST, instruments, normalized quotes, candles, calendar'],['feed.py','Streaming, Protobuf, queues, reconnects'],
        ['schedule.py','Exchange windows and cutoffs'],['v3_engine.py','Qualification, contract lock, retest, position management, quarantine exclusions'],
        ['v3_execution.py','Decimal prices, fills, ticks, spread, fees'],['v3_store.py','Schema, constraints, persistence, quarantine migration'],
        ['v3_analytics.py','Detailed accounting and daily summaries'],['minute_collector.py','Native candle archive'],
        ['v3_candle_backtest.py','Historical downloader/cache and three scenarios'],['daily_recorder.py / daily_history.py','Scheduling, catch-up, catalogue, validation'],
        ['app.py / *_page.py','Three dashboard pages'],['dashboard_data.py / dashboard_widgets.py','Read projections, totals, controls, tables'],
        ['recovered_paper.py','Recovery/quarantine display'],['legacy_app.py / legacy_worker.py / engine.py','Earlier V2 archive/implementation'],
        ['scripts/ / deploy/ / tests/','Operations/research tools, deployment assets, tests']])+
        '<p>Old STOP_POINTS, TARGET_POINTS and PAPER_CAPITAL variables are V2 settings. Current V3 files and session configuration determine active behavior. Some comments and README statements predate later recovery/dashboard changes.</p>')
    section('operations','How to inspect and maintain it',r'''<p>The key used successfully in this session:</p><pre>ssh -i "C:\Users\shant\Downloads\ssh-key-2026-10-05.key" ubuntu@132.226.187.222</pre><p>Read-only checks inside the VM:</p><pre>cd /opt/upstox-momentum
sudo systemctl status upstox-momentum-worker upstox-momentum-dashboard upstox-momentum-collector upstox-momentum-recorder --no-pager
sudo journalctl -u upstox-momentum-worker -n 50 --no-pager
curl http://127.0.0.1:8502/_stcore/health
curl https://momentum.abhijeetgosavi.in/_stcore/health</pre><p>Detailed Report / System Health exposes heartbeat, feed, errors, pending exits and archive coverage. HTTP health and trading-ledger health are separate checks.</p><p>The token is loaded from private .env. Renewal is an operator task; no automatic OAuth refresh flow is implemented here. Long-lived worker/collector providers can require a controlled restart after credentials change. Restarting only the dashboard does not refresh their providers.</p><p>Keep one authoritative live deployment. Before migration or code deployment, retain consistent SQLite snapshots, source and report provenance. Backups exist, but this task did not establish a scheduled backup policy or execute a new database backup job.</p>''')
    partial=[k for k,v in DATA['recorder']['days'].items() if v['status']=='PARTIAL']
    section('research','Tests and strategy research','''<p>The tests cover both qualification references, conflicts, contract locking, causal retest ordering, duplicate protection, ticks, realistic depth fills, monotonic stops, stale/out-of-order data, gaps, EOD, calendars, restarts, replay isolation and network restrictions. Earlier revision evidence records 181 passing tests. This documentation audit does not claim a new full-suite result for later VM edits.</p><p>Synthetic replay requires synthetic=true frames and uses its own database/hash checkpoint. Synthetic profit tests implementation behavior. Historical models use actual candles with assumed execution/order. Saved-quote exit research fixes original paper entries and evaluates alternate exits only along recorded paths.</p><p>The November exit research used 311 same-day trades through November 12, excluding 16 overnight safety exits. Its return distribution is not the distribution of today's larger 848-entry ledger. Progressive 1% trails hurt profits in that sample; those alternatives were not installed.</p><p>At inspection the recorder was RETRY_PENDING with these partial dates: '''+escape(', '.join(partial))+'''. A month of elapsed operation does not guarantee a month of complete continuous observations. Late starts, gaps, unresolved positions, special sessions and recovery estimates affect comparability.</p>''')
    section('limits','Known limits','''<ul><li>Stops are evaluated by the paper engine. No broker-held protective order exists; monitoring gaps can enlarge losses.</li><li>Thirty-second freshness and a 2% spread cap do not establish strong liquidity. ALKEM showed a fresh last trade with one lot at the best bid and ask.</li><li>Snapshots omit some book-only updates and do not provide every option's complete post-exit path for arbitrary wider-stop research.</li><li>OHLC models cannot verify precise retest/stop order or historical executable depth.</li><li>Unlimited capital and varying lot sizes mean currency P&amp;L is not a fixed-capital portfolio backtest.</li><li>Quarantine removes an unresolved record from active management without creating an economic exit or known P&amp;L.</li><li>A single VM and SQLite form a single-host design; auto-restart does not provide high availability.</li><li>Provider rate limiters are per instance and cannot observe other apps' account usage.</li><li>HTTPS supplies transport security. This audit did not establish a separate dashboard user-login layer.</li><li>Service uptime, HTTP health, feed status, candle completeness and resolved positions are distinct checks.</li></ul><p>This work inspected production and generated local documentation. Live strategy code, dashboard code, services and trading records were not changed.</p>''')
    section('sources','Evidence and references','''<p>The deployed-source inspection is dated December 7, 2026. inspection.json contains inspected source, hashes, non-secret session settings, service properties and ledger status. Private .env contents and SSH key contents are excluded.</p><ul><li><a href="https://upstox.com/developer/api-documentation/v3/get-market-data-feed/">Upstox Market Data Feed V3</a></li><li><a href="https://upstox.com/developer/api-documentation/get-full-market-quote-v3/">Upstox Full Market Quotes V3</a></li><li><a href="https://upstox.com/developer/api-documentation/instruments/">Upstox instrument files</a></li></ul>''')
    nav=''.join(f'<a href="#{i}">{escape(t)}</a>' for i,t,b in parts)
    body=''.join(f'<section id="{i}"><h2>{escape(t)}</h2>{b}</section>' for i,t,b in parts)
    css='''body{font:16px/1.65 system-ui,-apple-system,Segoe UI,sans-serif;margin:0;color:#203145;background:#f7f8fa}main{max-width:1080px;margin:auto;padding:42px 28px}h1{font-size:36px;line-height:1.2;color:#122e47}h2{font-size:25px;line-height:1.3;margin-top:0;color:#163c58}p{margin:12px 0}header p{color:#526578}nav{display:flex;flex-wrap:wrap;gap:8px;margin:28px 0}nav a{padding:6px 12px;background:#e5edf3;border-radius:5px;font-size:14px}a{color:#145f91;text-decoration:none}a:hover{text-decoration:underline}section{margin:28px 0;padding:28px;background:white;border:1px solid #dde3e9;border-radius:8px}table{border-collapse:collapse;width:100%;font-size:14px;margin:16px 0}th,td{padding:11px 12px;text-align:left;vertical-align:top;border-bottom:1px solid #dde3e9}th{background:#eaf0f5}tr:last-child td{border-bottom:0}td:first-child{width:27%}code,pre{font:13px/1.6 ui-monospace,Consolas,monospace}code{overflow-wrap:anywhere}pre{background:#f0f3f6;padding:16px;white-space:pre-wrap;overflow-wrap:anywhere;border-radius:5px}img{max-width:100%;height:auto}li{margin:8px 0}.table-wrap{overflow-x:auto}footer{color:#526578;font-size:13px}@media(max-width:600px){main{padding:22px 12px}section{padding:18px 14px}h1{font-size:28px}h2{font-size:22px}th,td{padding:8px}td:first-child{width:auto}}@media print{body{background:white}main{max-width:none;padding:0}nav{display:none}section{padding:0;border:0;margin:24px 0}h2{break-after:avoid}tr,img,pre{break-inside:avoid}a{color:inherit}img{max-height:24cm;object-fit:contain}}'''
    document=f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Upstox Momentum Retest V3 system guide</title><style>{css}</style></head><body><main><header><h1>How the Momentum Retest system is built</h1><p>A detailed guide to the deployed Upstox V3 paper-trading application. Verified December 7, 2026. All times are IST.</p></header><nav aria-label="Guide contents">{nav}</nav>{body}<footer>Architecture drawings explain software flow; they are not screenshots of exchange execution.</footer></main></body></html>'
    (OUT/'system_guide.html').write_text(document,encoding='utf-8')
    return len(parts)


def main():
    diagrams();sections=guide()
    checks=dict(sections=sections,live_trade_entries=sum(r['trades'] for r in DATA['trade_counts']),inspected_source_files=len(DATA['files']),source_snapshot_hashes=DATA['hashes'],no_live_writes=True,guide_sha256=hashlib.sha256((OUT/'system_guide.html').read_bytes()).hexdigest())
    (OUT/'validation.json').write_text(json.dumps(checks,indent=2))
    bundle=OUT.parent/'momentum_system_guide_2026-12-07.zip'
    with zipfile.ZipFile(bundle,'w',zipfile.ZIP_DEFLATED) as z:
        for name in ['system_guide.html','architecture.png','architecture.svg','trade_lifecycle.png','trade_lifecycle.svg','inspection.json','validation.json']:z.write(OUT/name,name)
    print(json.dumps(dict(sections=sections,guide=str(OUT/'system_guide.html'),bundle=str(bundle),bundle_bytes=bundle.stat().st_size)))


if __name__=='__main__':main()
