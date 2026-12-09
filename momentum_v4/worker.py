"""Independent V4 worker. --paper requires explicit local preflight approval."""
import bootstrap
import argparse,signal,threading,time,queue,json,os,shutil,resource
from datetime import datetime
from pathlib import Path
from filelock import FileLock
from settings import IST
from v3_config import V3_DEFAULTS
from v3_store import connect
from engine import ActiveEngine
from market import BackgroundProvider
from telemetry import Recorder,atomic_json

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--paper',action='store_true');parser.add_argument('--once',action='store_true');args=parser.parse_args()
    hashes=bootstrap.verify();state=bootstrap.STATE;state.mkdir(parents=True,exist_ok=True)
    stop=threading.Event()
    for sig in [signal.SIGTERM,signal.SIGINT]:signal.signal(sig,lambda *_:stop.set())
    approved=os.getenv('V4_FEED_RESOURCE_APPROVED','false').lower()=='true'
    with FileLock(str(state/'worker.lock')).acquire(timeout=0):
        db=connect(state/'v4_live.sqlite3');rec=Recorder(state/'telemetry.sqlite3');provider=BackgroundProvider(V3_DEFAULTS,rec)
        def monitoring():return args.paper and approved and provider.feed_state=='CONNECTED' and provider.stream.last_message>0 and time.monotonic()-provider.stream.last_message<=V3_DEFAULTS.max_quote_age
        def healthy():return monitoring() and not provider.stream.overflow_count and not rec.error and not rec.dropped and shutil.disk_usage(state).free>=8*1024**3
        engine=ActiveEngine(db,provider,V3_DEFAULTS,'live',recorder=rec,enabled=healthy)
        scans=0;next_scan=0;last_health=0;last_recorded_health=0;error='';previous_cpu=time.process_time();previous_wall=time.monotonic()
        try:
            while not stop.is_set():
                now=time.monotonic()
                try:
                    # Both methods below only read warmed metadata. REST runs in its own thread.
                    equities,_=provider.universe(datetime.now(IST).date())
                    keys=set(equities)|{r[0] for r in db.execute('SELECT option_key FROM setups WHERE option_key IS NOT NULL AND day=?',(datetime.now(IST).date().isoformat(),))}|engine.refresh_active()
                    provider.set_stream_keys(keys)
                    if monitoring() or (args.paper and approved and engine.refresh_active()):
                        for _ in range(64):
                            try:q=provider.stream.risk.get_nowait()
                            except queue.Empty:break
                            engine.active_update(q)
                        if now>=next_scan:
                            began=time.perf_counter_ns();engine.cycle();engine.refresh_active();scans+=1
                            rec.emit('scan',duration_ms=(time.perf_counter_ns()-began)/1e6,universe=len(equities))
                            next_scan=time.monotonic()+V3_DEFAULTS.stream_cycle_seconds
                    error=''
                except Exception as exc:
                    db.rollback();error=type(exc).__name__
                if now-last_health>=2:
                    elapsed=max(.001,time.monotonic()-previous_wall);cpu=100*(time.process_time()-previous_cpu)/elapsed
                    previous_cpu=time.process_time();previous_wall=time.monotonic()
                    status='LIVE_PAPER' if healthy() else 'FEED_BLOCKED_HTTP_'+str(provider.stream.closed_http) if provider.stream.closed_http else 'RECORD_ONLY' if provider.feed_state=='CONNECTED' else 'WAITING_FOR_FEED'
                    if args.paper and approved and not healthy() and engine.refresh_active():status='DEGRADED_RISK_MONITORING'
                    current=dict(timestamp=datetime.now(IST).isoformat(),status=status,feed_state=provider.feed_state,
                        paper_requested=args.paper,preflight_approved=approved,error=error or provider.errors,worker_pid=os.getpid(),
                        cpu_percent_one_core=cpu,memory_mib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024,
                        free_disk_gib=shutil.disk_usage(state).free/1024**3,queue_size=provider.stream.risk.qsize(),queue_overflows=provider.stream.overflow_count,
                        recording_drops=rec.dropped,recording_error=rec.error,rest_calls=provider.rest_calls,
                        message_counters=dict(provider.stream.counters),last_message_age_seconds=time.monotonic()-provider.stream.last_message if provider.stream.last_message else None,
                        scans=scans,baseline_hashes=hashes,configured_scan_seconds=V3_DEFAULTS.stream_cycle_seconds,
                        active_positions=len(engine.refresh_active()),state_bytes=sum(p.stat().st_size for p in state.glob('*.sqlite3*')))
                    atomic_json(state/'health.json',current)
                    if now-last_recorded_health>=10:
                        rec.emit('health',**{k:v for k,v in current.items() if k!='baseline_hashes'});last_recorded_health=now
                    last_health=now
                if args.once:break
                # Risk wake is event-driven; timeout also services wall-clock deadlines.
                if monitoring():
                    try:engine.active_update(provider.stream.risk.get(timeout=max(.001,min(.05,next_scan-time.monotonic()))))
                    except queue.Empty:pass
                else:stop.wait(.2)
        finally:
            provider.close();db.close();rec.close()
            atomic_json(state/'stopped.json',dict(timestamp=datetime.now(IST).isoformat(),pid=os.getpid()))

if __name__=='__main__':main()
