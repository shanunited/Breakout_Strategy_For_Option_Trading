"""Summarize measured timings; never label source age as pure wire latency."""
from pathlib import Path
from datetime import datetime
import argparse
import json
import re
import os
import numpy as np
import pandas as pd


def read(root,name):
    path=root/(name+'.jsonl')
    if not path.exists():return []
    out=[]
    with path.open() as f:
        for line in f:
            try:out.append(json.loads(line))
            except json.JSONDecodeError:pass
    return out


def stats(values):
    a=np.asarray(list(values),dtype=float);a=a[np.isfinite(a)]
    if not len(a):return dict(n=0)
    return dict(n=len(a),min=round(float(a.min()),4),p50=round(float(np.quantile(a,.5)),4),
                p95=round(float(np.quantile(a,.95)),4),p99=round(float(np.quantile(a,.99)),4),
                max=round(float(a.max()),4),mean=round(float(a.mean()),4))


def main():
    parser=argparse.ArgumentParser();parser.add_argument('root',type=Path);args=parser.parse_args()
    root=args.root;meta=json.loads((root/'metadata.json').read_text())
    start=meta['ready_ns']+30_000_000_000
    end=meta.get('finished_ns',2**63-1)
    paths=list(root.glob('stop_path_*.json'))
    bench_file=root/'stop_benchmark.jsonl'
    bench_start=min((p.stat().st_mtime_ns for p in paths),default=0)
    bench_end=bench_file.stat().st_mtime_ns if bench_file.exists() else 0
    # Preserve remotely recorded benchmark timing when analyzing copied artifacts.
    timing=root/'benchmark_window.json'
    if timing.exists():
        b=json.loads(timing.read_text());bench_start=b['start_ns'];bench_end=b['end_ns']
    else:timing.write_text(json.dumps(dict(start_ns=bench_start,end_ns=bench_end)))
    def eligible(t):return start<=t<=end and not (bench_start<=t<=bench_end)
    symbols=json.loads((root/'symbols.json').read_text())
    cycles=read(root,'cycles')
    filtered=[r for r in cycles if r['ok'] and eligible(r['start_ns'])]
    core={}
    for field in ['duration_ms','thread_cpu_ms']:
        core[field]=stats(r[field] for r in filtered)
    for field in ['engine_stock','engine_option','engine_snapshot','engine_heartbeat','sqlite_execute','sqlite_commit','provider_quotes']:
        core[field+'_per_cycle']=stats(r['sums'].get(field,0) for r in filtered)
    core['stocks_per_cycle']=stats(r['counts'].get('engine_stock',0) for r in filtered)
    core['options_per_cycle']=stats(r['counts'].get('engine_option',0) for r in filtered)
    per_stock=[]
    stocks=read(root,'production_stock_marks')
    for source,values in [('stocks',stocks),('option_observations',read(root,'production_observations'))]:
        values=[r for r in values if r.get('quote_ms') and eligible(r['visible_ns'])]
        frame=pd.DataFrame(values)
        if not len(frame):continue
        frame['feed_to_visible_ms']=frame.visible_ns/1e6-frame.quote_ms
        frame['last_trade_age_ms']=frame.visible_ns/1e6-frame.trade_ms
        frame['symbol']=frame.key.map(symbols)
        frame.to_csv(root/(source+'_visibility.csv'),index=False)
        for key,part in frame.groupby('key'):
            per_stock.append(dict(kind=source,key=key,symbol=symbols.get(key,key),
                feed_to_visible=stats(part.feed_to_visible_ms),last_trade_age=stats(part.last_trade_age_ms),
                negative_age_count=int((part.feed_to_visible_ms<0).sum())))
    stocks_flat=pd.json_normalize(per_stock)
    if len(stocks_flat):stocks_flat.to_csv(root/'per_instrument_visibility.csv',index=False)
    production={}
    for kind in ['stocks','option_observations']:
        file=root/(kind+'_visibility.csv')
        if file.exists():
            f=pd.read_csv(file);production[kind]=dict(instruments=f.key.nunique(),
                feed_to_visible_ms=stats(f.feed_to_visible_ms),last_trade_age_ms=stats(f.last_trade_age_ms))
    watcher=read(root,'watcher')+read(root,'stock_watcher_work')
    watcher_work=stats(r['work_ms'] for r in watcher if eligible(r['start_ns']))
    hb=read(root,'production_heartbeat')
    hb=[r for r in hb if eligible(r['visible_ns'])]
    hb_intervals=stats((hb[i]['visible_ns']-hb[i-1]['visible_ns'])/1e6 for i in range(1,len(hb))
                       if hb[i]['visible_ns']-hb[i-1]['visible_ns']<10_000_000_000)
    rest=read(root,'rest_samples');rest=[r for r in rest if eligible(r['return_ns'])]
    rest_by=[]
    if rest:
        rf=pd.DataFrame(rest);rf['snapshot_to_return_ms']=rf.return_ns/1e6-rf.quote_ms
        rf['last_trade_age_ms']=rf.return_ns/1e6-rf.trade_ms
        rf['symbol']=rf.key.map(symbols);rf.to_csv(root/'rest_timing_samples.csv',index=False)
        for key,part in rf.groupby('key'):
            rest_by.append(dict(key=key,symbol=symbols.get(key,key),is_option=key.startswith('NSE_FO|'),
                snapshot_to_return_ms=stats(part.snapshot_to_return_ms),last_trade_age_ms=stats(part.last_trade_age_ms)))
        pd.json_normalize(rest_by).to_csv(root/'rest_per_instrument.csv',index=False)
        rest_summary=dict(calls=rf.start_ns.nunique(),samples=len(rf),
                          call_roundtrip_ms=stats(rf.drop_duplicates('start_ns').duration_ms),
                          response_stamp_to_return_ms=stats(rf.snapshot_to_return_ms))
    else:rest_summary={}
    resources=read(root,'resources');cpu=[];probe_cpu=[];busy=[];steal=[];iowait=[];tcp=[]
    hz=os.sysconf('SC_CLK_TCK') if hasattr(os,'sysconf') else 100
    for a,b in zip(resources,resources[1:]):
        dt=(b['at_ns']-a['at_ns'])/1e9
        if not eligible(a['at_ns']) or not eligible(b['at_ns']) or dt<=0:continue
        for field,dest in [('worker_stat',cpu),('probe_stat',probe_cpu)]:
            if field not in a or field not in b:continue
            def ticks(text):
                items=text.split(') ',1)[1].split();return int(items[11])+int(items[12])
            dest.append(100*(ticks(b[field])-ticks(a[field]))/hz/dt)
        ca=np.array([float(x) for x in a['cpu_stat'].split()[1:9]])
        cb=np.array([float(x) for x in b['cpu_stat'].split()[1:9]])
        dif=cb-ca;total=dif.sum()
        if total>0:
            busy.append(100*(total-dif[3]-dif[4])/total);steal.append(100*dif[7]/total);iowait.append(100*dif[4]/total)
    for r in resources:
        for line in r.get('worker_tcp',[]):
            match=re.search(r'\brtt:([0-9.]+)/',line)
            if match:tcp.append(float(match.group(1)))
    stop_rows=read(root,'stop_benchmark');bf=pd.DataFrame(stop_rows)
    stop_summary={};stop_per=[]
    if len(bf):
        for label,part in [('all',bf),('non_exit',bf[~bf.exit]),('exit',bf[bf.exit])]:
            stop_summary[label]=dict(calls=len(part),position_method_ms=stats(part.position_method_ms),commit_ms=stats(part.commit_ms))
        for sym,part in bf.groupby('symbol'):
            stop_per.append(dict(symbol=sym,real_path_updates_per_trial=len(part)//10,
                non_exit_ms=stats(part[~part.exit].position_method_ms),exit_ms=stats(part[part.exit].position_method_ms)))
        bf.to_csv(root/'stop_benchmark.csv',index=False)
    actions=read(root,'production_actions')
    for r in actions:r['feed_to_action_visible_ms']=r['visible_ns']/1e6-r['quote_ms']
    shadow=read(root,'shadow_actions')
    for r in shadow:
        r['signal_to_commit_ms']=(r['commit_visible_ns']-r['signal_attempt_ns'])/1e6 if r.get('signal_attempt_ns') else None
    journal_path=root/'production_cycle_journal.json'
    journal=json.loads(journal_path.read_text()) if journal_path.exists() else []
    jrows=[r for r in journal if eligible(r['time_us']*1000)]
    intervals=[]
    for a,b in zip(jrows,jrows[1:]):
        delta=(b['time_us']-a['time_us'])/1000
        if delta<10000 and a['state'].startswith('LIVE_PAPER') and b['state'].startswith('LIVE_PAPER'):intervals.append(delta)
    morning_intervals=[(b['time_us']-a['time_us'])/1000 for a,b in zip(journal,journal[1:])
                       if a['state'].startswith('LIVE_PAPER') and b['state'].startswith('LIVE_PAPER')]
    first_live=next((r for r in journal if r['state'].startswith('LIVE_PAPER')),None)
    result=dict(metadata=meta,excluded_benchmark_window_ns=[bench_start,bench_end],
        warmup_seconds=30,full_universe_shadow_benchmark=core,
        production=production,production_heartbeat_interval_ms=hb_intervals,
        production_logged_cycle_interval_ms=stats(intervals),
        production_nonsleep_interval_inference_ms=stats(v-1000 for v in intervals),
        morning_cycle_interval_ms=stats(morning_intervals),
        first_logged_live_cycle=first_live,
        journal_intervals_over_2s=sum(v>2000 for v in morning_intervals),
        journal_intervals_over_5s=sum(v>5000 for v in morning_intervals),
        rest=rest_summary,rest_per_instrument=rest_by,per_instrument=per_stock,
        watcher_work_ms=watcher_work,
        resources=dict(worker_percent_one_core=stats(cpu),probe_percent_one_core=stats(probe_cpu),
            system_busy_percent=stats(busy),cpu_steal_percent=stats(steal),cpu_iowait_percent=stats(iowait),tcp_rtt_ms_mixed_worker_connections=stats(tcp)),
        stops=stop_summary,stop_per_stock=stop_per,production_actions=actions,shadow_actions=shadow,
        errors=read(root,'errors'),production_gaps=read(root,'production_gaps'))
    if stocks:
        result['stock_watcher_window_ns']=[min(v['visible_ns'] for v in stocks),max(v['visible_ns'] for v in stocks)]
    (root/'analysis.json').write_text(json.dumps(result,indent=2))
    for k in ['full_universe_shadow_benchmark','production','production_logged_cycle_interval_ms',
              'production_nonsleep_interval_inference_ms','morning_cycle_interval_ms','rest','resources','stops','production_actions']:
        print(k,json.dumps(result[k]))


if __name__=='__main__':main()
