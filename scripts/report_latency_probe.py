"""Create a local illustrated latency report from measured artifacts."""
from pathlib import Path
from html import escape
from datetime import datetime
from zoneinfo import ZoneInfo
import json
import sys
import zipfile
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

ROOT=Path(sys.argv[1]).resolve()
A=json.loads((ROOT/'analysis.json').read_text())


def metric(s,k='p50',digits=2):return 'Unavailable' if not s or k not in s else f'{s[k]:,.{digits}f}'
def stamp(ns):return datetime.fromtimestamp(ns/1e9,ZoneInfo('Asia/Kolkata')).isoformat(timespec='milliseconds')
def table(headers,rows):
    return '<div class="table-wrap"><table><thead><tr>'+''.join('<th>'+escape(v)+'</th>' for v in headers)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+str(v)+'</td>' for v in row)+'</tr>' for row in rows)+'</tbody></table></div>'


def main():
    p=A['production']['stocks']['feed_to_visible_ms'];c=A['full_universe_shadow_benchmark'];s=A['stops'];r=A['rest']
    values=[p['p50'],p['p95'],c['engine_stock_per_cycle']['p50'],s['non_exit']['position_method_ms']['p50'],s['exit']['position_method_ms']['p50'],r['call_roundtrip_ms']['p50']]
    labels=['Production source timestamp → visible (median)','Production source timestamp → visible (95th %)',
            'All 218 stock calls / cycle (shadow median)','One option stop update (replay median)',
            'Paper exit method (replay median)','REST request / response (median)']
    fig,ax=plt.subplots(figsize=(12,5.5));colors=['#2f6eac','#2f6eac','#558d6b','#558d6b','#558d6b','#987044']
    ax.barh(labels[::-1],values[::-1],color=colors[::-1]);ax.set_xscale('log');ax.set_xlim(.1,2500)
    ax.set_xlabel('Milliseconds, logarithmic scale; different measurement boundaries')
    ax.set_title('Observed timing on 8 December 2026')
    for i,value in enumerate(values[::-1]):ax.annotate(f'{value:,.2f} ms',(value,i),xytext=(5,0),textcoords='offset points',va='center',fontsize=10)
    fig.tight_layout();fig.savefig(ROOT/'latency_comparison.png',dpi=170,bbox_inches='tight');plt.close(fig)
    source=pd.read_csv(ROOT/'stocks_visibility.csv')
    fig,axes=plt.subplots(1,2,figsize=(12,4.8))
    axes[0].hist(source.feed_to_visible_ms,bins=np.arange(0,1601,50),color='#2f6eac')
    axes[0].axvline(p['p50'],color='#a25a38',linestyle='--',label=f'Median {p["p50"]:.0f} ms')
    axes[0].set(xlabel='Upstox timestamp → first observed database visibility (ms)',ylabel='Latest stock snapshots',title='Production observation delay');axes[0].legend()
    j=json.loads((ROOT/'production_cycle_journal.json').read_text())
    cycles=[(b['time_us']-a['time_us'])/1000 for a,b in zip(j,j[1:]) if a['state'].startswith('LIVE_PAPER') and b['state'].startswith('LIVE_PAPER')]
    axes[1].hist(cycles,bins=np.arange(1000,1501,10),color='#558d6b');axes[1].set(xlabel='Time between completed worker cycles (ms)',ylabel='Cycles',title='Production live cycles since open')
    fig.tight_layout();fig.savefig(ROOT/'timing_distributions.png',dpi=170,bbox_inches='tight');plt.close(fig)
    selected=['AMBER','VOLTAS','POLYCAB','APARINDS','PIDILITIND','KALYANKJIL','MUTHOOTFIN','KARURVYSYA']
    by={x['symbol']:x for x in A['per_instrument'] if x['kind']=='stocks'}
    stock_rows=[]
    for name in selected:
        if name in by:
            d=by[name]['feed_to_visible'];stock_rows.append([name,d['n'],metric(d),metric(d,'p95'),metric(d,'max')])
    option_rows=[]
    for x in A['rest_per_instrument']:
        if x['is_option']:
            age=x['last_trade_age_ms'];option_rows.append([escape(x['symbol']),metric(x['snapshot_to_return_ms']),f'{age["p50"]/1000:.2f}',f'{age["max"]/1000:.2f}'])
    stop_rows=[]
    for x in A['stop_per_stock']:
        stop_rows.append([x['symbol'],x['real_path_updates_per_trial'],metric(x['non_exit_ms'],digits=3),metric(x['exit_ms'],digits=3),metric(x['exit_ms'],'p95',3)])
    first=A['first_logged_live_cycle'];first_time=stamp(first['time_us']*1000)
    prod_rows=[['Source timestamp to committed stock visibility',metric(p),metric(p,'p95'),'Production, latest saved stock snapshots; includes observer delay'],
        ['Completed live-cycle interval',metric(A['production_logged_cycle_interval_ms']),metric(A['production_logged_cycle_interval_ms'],'p95'),'Production journal; one-second sleep included'],
        ['Cycle interval minus configured 1,000 ms sleep',metric(A['production_nonsleep_interval_inference_ms']),metric(A['production_nonsleep_interval_inference_ms'],'p95'),'Inference; includes computation, I/O and scheduler overhead'],
        ['All 218 stock method calls per cycle',metric(c['engine_stock_per_cycle']),metric(c['engine_stock_per_cycle'],'p95'),'Isolated engine replay; inclusive method time'],
        ['Entire isolated engine cycle',metric(c['duration_ms']),metric(c['duration_ms'],'p95'),'Current production snapshots; excludes deliberate sleep'],
        ['One stop/mark update',metric(s['non_exit']['position_method_ms'],digits=3),metric(s['non_exit']['position_method_ms'],'p95',3),'Earlier real trades today, replayed in isolated ledgers'],
        ['Paper exit method',metric(s['exit']['position_method_ms'],digits=3),metric(s['exit']['position_method_ms'],'p95',3),'Replay includes book fill, accounting and SQL writes; before commit'],
        ['Commit after replayed exit',metric(s['exit']['commit_ms']),metric(s['exit']['commit_ms'],'p95'),'Separate measured commit, per quote in benchmark'],
        ['REST full-quote call',metric(r['call_roundtrip_ms']),metric(r['call_roundtrip_ms'],'p95'),'Request to returned/decoded response'],
        ['REST response timestamp to client return',metric(r['response_stamp_to_return_ms']),metric(r['response_stamp_to_return_ms'],'p95'),'Response-generation age; not measured WebSocket one-way latency']]
    action_count=len(A['production_actions']);errors=len(A['errors'])
    details=[]
    def section(title,body):details.append('<section><h2>'+title+'</h2>'+body+'</section>')
    section('Conclusion','''<p>The largest measured avoidable delay is the worker's deliberate one-second wait between batches. The option stop calculation is substantially faster. Prioritize an event-driven risk path and schedule-aware opening wakeup before buying faster hardware.</p><p>These changes can reduce delayed handling; they cannot guarantee profitable trades or fills at a stop price.</p><img src="latency_comparison.png" alt="Timing comparison with boundaries and milliseconds labeled">''')
    section('Scope and measurement boundaries',f'''<p>Diagnostic ready: <strong>{stamp(A['metadata']['ready_ns'])}</strong>. Finished: <strong>{escape(A['metadata'].get('finished_at','still sampling'))}</strong>. Production observations cover {A['production']['stocks']['instruments']} stocks and {p['n']:,} latest stock snapshots after exclusions. A separate REST sample covers eight stocks and their eight selected option contracts.</p><p>Production was accessed read-only. The worker and website were not restarted or edited. Engine benchmarks use the deployed modules and copied state in an isolated research ledger. The first 30 seconds and the separate stop-benchmark disk-load interval are excluded from ongoing performance summaries.</p><p><strong>{action_count} new production fills were observed during the diagnostic window.</strong> If this count is zero, no prospective signal-to-fill latency is claimed. Stop/exit computation timings instead come from eight actual trades recorded earlier today, with ten replay trials each. All eight reproduced their saved exit timestamps and net results exactly.</p><p>The production visibility observer polls nominally every 50 ms. Its work median is {metric(A['watcher_work_ms'])} ms and p95 {metric(A['watcher_work_ms'],'p95')} ms. Source-to-visibility includes delivery, waiting, computation, commit and polling. Stock-table overwrites mean these are the latest saved accepted snapshots; they do not measure every buffered tick.</p>''')
    if A.get('stock_watcher_window_ns'):
        w=A['stock_watcher_window_ns']
        details.append(f'<p>The separate stock-row observer ran from {stamp(w[0])} to {stamp(w[1])}. The main diagnostic ran for approximately 15 minutes; the stock-row sample covers approximately 10 minutes within it.</p>')
    section('Timing results',table(['Measurement','Median ms','95th percentile ms','Boundary / evidence'],prod_rows)+'''<p>Do not add these rows: several are nested, and others measure different paths. The isolated engine uses a smaller observation/history store and a replay of saved production snapshots rather than the original raw stream batch. Instrumentation, nice priority and co-running workloads also affect its durations.</p><p>The production journal interval minus 1,000 ms is a useful estimate of non-sleep loop time, not a direct function timer. It includes network fallback, scheduling, logging and other loop overhead. No broker order acknowledgement is measured because the application performs paper trading.</p>''')
    if action_count:
        action_rows=[]
        for action in A['production_actions']:
            action_rows.append([escape(action['symbol']),action['side'],stamp(action['quote_ms']*1_000_000),
                               stamp(action['visible_ns']),f'{action["feed_to_action_visible_ms"]:.1f}',action['price']])
        section('A prospective production trade during the sample',table(['Stock','Action','Upstox timestamp IST','First committed visibility IST','Difference ms','Paper price INR'],action_rows)+'''<p>These are real production paper fills observed after the probe began. The local time is the observer's first view of the committed record, with roughly 50 ms polling uncertainty plus observer work. It is not the exact instant of the worker's decision.</p>''')
        detail=ROOT/'prospective_trade_detail.json'
        if detail.exists():
            trade=json.loads(detail.read_text())['trade']
            details.append(f'<p>For PREMIERENE: quantity {trade["qty"]}, highest observed premium INR {trade["highest_premium"]}, active stop INR {trade["trailing_sl"]}, recorded exit INR {trade["exit_price"]}, net paper P&amp;L INR {trade["net_pnl"]}. The stop event recorded LTP INR 30.00. Its bid-side fill was INR 30.85. These prices do not establish what an earlier exit would have earned.</p>')
    section('Individual stock observations',table(['Stock','Observed snapshots','Median ms','95th percentile ms','Maximum ms'],stock_rows)+'''<p>These stocks traded in today's paper ledger or were waiting for a retest at selection. Their prices continued to be sampled prospectively. The table measures Upstox message timestamp to first observed committed stock-row visibility, not exact per-stock instruction execution time.</p>''')
    section('Option liquidity versus transport',table(['Selected option','Median response-stamp age ms','Median last-trade age seconds','Maximum last-trade age seconds'],option_rows)+'''<p>A response can arrive quickly while the last trade is minutes old. That difference reflects last-trade inactivity; it is not evidence of minutes of network delay. The current engine requires sufficiently fresh trade and quote timestamps, and its stop is triggered by LTP rather than by the executable bid alone. Infrastructure speed cannot create missing option trades or narrow a spread.</p>''')
    section('Stop and paper-action benchmark',table(['Stock','Real path updates per trial','Median non-exit ms','Median exit-method ms','95th percentile exit-method ms'],stop_rows)+f'''<p>{s['all']['calls']:,} position-method calls in total, including {s['exit']['calls']} exit calls across ten repeats of eight distinct recorded trades. Repeats measure execution cost; they are not additional independent market trades. Entry/exit prices were not generated. The observed bid books were used, and each original exit reconciled.</p><p>These replay measurements do not establish the live receive-to-action delay for those earlier trades. Existing trade timestamps are source timestamps, not local decision timestamps.</p>''')
    section('Opening and running cadence',f'''<p>The first completed LIVE_PAPER cycle in today's journal was <strong>{first_time}</strong>, approximately 30.8 seconds after the normal 09:15 opening. The code sleeps 30 seconds in MARKET_CLOSED state, so the opening can occur while the worker is asleep; instrument loading and connection setup add startup work.</p><p>Since the first live cycle, the median logged cadence is {metric(A['morning_cycle_interval_ms'])} ms and the maximum is {metric(A['morning_cycle_interval_ms'],'max')} ms. There were {A['journal_intervals_over_2s']} intervals over two seconds and {A['journal_intervals_over_5s']} over five seconds among consecutive live-state journal entries. Pre-open closed-market sleeps are excluded.</p><img src="timing_distributions.png" alt="Production visibility-delay and completed-cycle interval distributions">''')
    cpu=A['resources']
    section('Network, clock and shared VM',f'''<p>The VM is in Oracle Cloud <strong>ap-mumbai-1</strong>, shape VM.Standard.A1.Flex, with two CPU cores and approximately 12 GB RAM. Initial available memory was approximately 8.7 GB. NTP was synchronized and initially reported an offset of −38 microseconds; Upstox's source-clock error remains unknown.</p><p>The existing WebSocket TCP RTT was approximately 13.6 ms at the initial check and 22.5 ms at a later check. Across sampled worker HTTPS connections, observed TCP RTT ranged from {metric(cpu['tcp_rtt_ms_mixed_worker_connections'],'min')} to {metric(cpu['tcp_rtt_ms_mixed_worker_connections'],'max')} ms. RTT is a round trip, not NSE-to-Upstox timing or a direct one-way measurement.</p><p>Worker CPU during the valid sample had a median {metric(cpu['worker_percent_one_core'])}% of one core. The main diagnostic used median {metric(cpu['probe_percent_one_core'])}% of one core, plus the passive stock watcher. Whole-VM busy CPU median was {metric(cpu['system_busy_percent'])}% across both cores. A separate five-second sample found the OI collector (upstox-collector.service, /opt/upstox-oi-dashboard) using about 71% of one core and momentum about 8.75%. No other service was changed.</p><p>New diagnostic WebSocket handshakes returned HTTP 403 while the production socket remained connected. Connection/account authorization limits and current-token behavior need investigation. A 403 alone does not establish the cause, so the diagnostic did not disconnect the working feed or keep trying to replace it.</p>''')
    section('Recommended changes, in order',table(['Priority','Change','Expected benefit / limit'],[
        ['1','Wake the risk-processing path when an option update arrives; replace the fixed one-second idle wait','Remove up to roughly one second of application waiting. Target receipt-to-risk-decision below 50 ms as a future acceptance test, not an already measured improvement.'],
        ['2','Wake exactly for market open and warm instruments/calendar/auth before 09:15','Address the observed approximately 31-second first-completed-cycle delay.'],
        ['3','Process active positions promptly; move slow REST retrieval and report work out of that critical path','A REST timeout/retry should not hold TSL evaluation behind an unrelated data request. Preserve causal setup rules and every stop-relevant update.'],
        ['4','Record receive, decode, enqueue/dequeue, decision and commit timestamps using wall and monotonic clocks','Enable exact production queue and decision latency instead of source-time/visibility proxies.'],
        ['5','Reserve CPU for risk processing or separate the busy OI collector onto another VM','Reduce contention tails. Hardware alone will not remove the explicit one-second sleep. Validate priority/affinity on actual load before deployment.'],
        ['6','Keep critical trade/stop records durable; move repetitive reporting snapshots off the critical path','Commit and snapshot work contributes milliseconds. Do not weaken durability merely to improve a benchmark.'],
        ['7','Investigate the spare-connection HTTP 403 before relying on a fresh reconnect','Confirm account connection headroom and authorization; retain one authoritative feed owner where practical.'],
        ['Separate strategy research','Review entry liquidity and LTP-only protection for contracts with old prints','This changes execution/strategy behavior and requires prospective tests; fast infrastructure alone does not address stale last trades.']]))
    section('What is not directly observable','''<p>NSE-to-Upstox ingestion and internal processing cannot be separated from this API's fields. The refused spare connection prevented an independent WebSocket receipt measurement. The working production process did not already store local receive/decode/dequeue/decision times; therefore pure WebSocket wire delay and exact production tick-to-decision latency remain unmeasured.</p><p>A future temporary timing trace should store: source tick time, local receive wall/monotonic time, decode completion, enqueue, dequeue, signal start/end, stop evaluation, paper action, transaction commit and outcome. Preserve per-instrument sequence, high-water marks, trigger events, pending exits and single ownership of trade state.</p>''')
    section('Evidence and integrity',f'''<p>Production worker PID at start: {A['metadata']['worker_pid']}; at finish: {A['metadata'].get('worker_pid_after','pending')}. Checked production source hashes unchanged: {A['metadata'].get('source_hashes_unchanged','pending')}. Probe errors in the valid run: {errors}. All outputs are research artifacts; the website, strategy configuration and production ledger were not edited.</p><p>Raw JSONL timings, per-instrument CSVs, copied real stop paths and journal timestamps accompany the report. They contain market/research data and no private .env contents, token or SSH key.</p><p>Official field definitions: <a href="https://upstox.com/developer/api-documentation/v3/get-market-data-feed/">Upstox Market Data Feed V3</a> and <a href="https://upstox.com/developer/api-documentation/get-full-market-quote-v3/">Full Market Quotes V3</a>.</p>''')
    css='''body{font:16px/1.65 system-ui,Segoe UI,sans-serif;color:#203145;background:#f5f7f9;margin:0}main{max-width:1120px;margin:auto;padding:36px 24px}h1{font-size:34px;line-height:1.2;color:#173b57}h2{font-size:23px;color:#173b57}section{background:white;padding:24px;border:1px solid #dce3e9;border-radius:7px;margin:24px 0}table{border-collapse:collapse;width:100%;font-size:13px}th,td{padding:10px;border-bottom:1px solid #dce3e9;vertical-align:top;text-align:left}th{background:#e9f0f5}img{width:100%;height:auto}a{color:#145f91}pre{white-space:pre-wrap}.table-wrap{overflow-x:auto}@media(max-width:600px){main{padding:20px 10px}section{padding:14px}h1{font-size:27px}th,td{padding:7px}}@media print{body{background:white}main{padding:0}section{border:0;padding:0;margin:20px 0}h2{break-after:avoid}tr,img{break-inside:avoid}}'''
    doc='<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Measured Upstox momentum latency — 8 December 2026</title><style>'+css+'</style></head><body><main><h1>Measured latency of the momentum paper-trading system</h1><p>8 December 2026 · Mumbai VM · All displayed times are IST · Website unchanged</p>'+''.join(details)+'</main></body></html>'
    (ROOT/'latency_report.html').write_text(doc,encoding='utf-8')
    print(json.dumps(dict(report=str(ROOT/'latency_report.html'),sections=sum(x.startswith('<section>') for x in details))))


if __name__=='__main__':main()
