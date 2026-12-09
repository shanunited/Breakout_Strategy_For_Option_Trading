"""Live research probe: separate feed + cloned paper engine + read-only watcher.

Never opens the production ledger for writing, never changes production modules
or services, and never sends orders. All timing wrappers apply to this process.
"""
from pathlib import Path
from datetime import datetime
from collections import defaultdict
import argparse
import functools
import hashlib
import json
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time

APP = Path('/opt/upstox-momentum')
os.environ.setdefault('DATA_DIR',str(APP/'data'))
sys.path.insert(0,str(APP))
from settings import IST
from provider import UpstoxProvider,normalize
from feed import V3Feed
from v3_config import V3_DEFAULTS
from v3_engine import RetestEngine
from v3_store import connect
from google.protobuf.json_format import MessageToDict
from upstox_client.feeder.proto import MarketDataFeedV3_pb2


class Probe:
    def __init__(self,out):
        self.out=out;out.mkdir(parents=True,exist_ok=False)
        self.stop=threading.Event();self.lock=threading.RLock()
        self.files={};self.arrivals={};self.watch_pending=[]
        self.action_pending=[];self.symbols={};self.cycle=0
        self.cycle_sums=defaultdict(float);self.cycle_counts=defaultdict(int)
        self.day=datetime.now(IST).date().isoformat()
        self.started_ns=time.time_ns();self.ready_ns=None
        self.errors=[]

    def log(self,stream,item):
        with self.lock:
            if stream not in self.files:self.files[stream]=(self.out/(stream+'.jsonl')).open('a',buffering=65536)
            self.files[stream].write(json.dumps(item,separators=(',',':'),default=str)+'\n')

    def duration(self,name,start):
        ms=(time.perf_counter_ns()-start)/1e6
        self.cycle_sums[name]+=ms;self.cycle_counts[name]+=1
        return ms

    def finish_pending(self):
        now=time.time_ns()
        if self.action_pending:
            actions,self.action_pending=self.action_pending,[]
            for row in actions:self.log('shadow_actions',dict(row,commit_visible_ns=now,cycle=self.cycle))

    def flush(self):
        with self.lock:
            for f in self.files.values():f.flush()

    def close(self):
        self.flush()
        for f in self.files.values():f.close()


class TimedConnection(sqlite3.Connection):
    probe=None
    def execute(self,*args,**kwargs):
        start=time.perf_counter_ns()
        try:return super().execute(*args,**kwargs)
        finally:
            if self.probe:self.probe.duration('sqlite_execute',start)
    def executemany(self,*args,**kwargs):
        start=time.perf_counter_ns()
        try:return super().executemany(*args,**kwargs)
        finally:
            if self.probe:self.probe.duration('sqlite_executemany',start)
    def commit(self):
        start=time.perf_counter_ns()
        result=super().commit()
        if self.probe:
            self.probe.duration('sqlite_commit',start);self.probe.finish_pending()
        return result


class TimedFeed(V3Feed):
    def __init__(self,*args,probe,**kwargs):
        self.probe=probe;super().__init__(*args,**kwargs)
    def on_message(self,ws,payload):
        receive_ns=time.time_ns();begin=time.perf_counter_ns()
        proto=MarketDataFeedV3_pb2.FeedResponse.FromString(payload)
        protobuf_end=time.perf_counter_ns()
        message=MessageToDict(proto);decoded=time.perf_counter_ns()
        stamp=int(message.get('currentTs') or 0)
        snapshots=[]
        with self.lock:
            self.ingest(message)
            ingested=time.perf_counter_ns()
            for key in (message.get('feeds') or {}):
                q=self.cache.get(key)
                if not q or q['quote_ms']!=stamp:continue
                extra=dict(_probe_receive_ns=receive_ns,_probe_decode_done_ns=time.time_ns())
                q.update(extra)
                if self.pending[key] and self.pending[key][-1]['quote_ms']==stamp:self.pending[key][-1].update(extra)
                snapshots.append(dict(key=key,quote_ms=stamp,trade_ms=q['last_trade_ms'],ltp=q['ltp'],
                                      receive_ns=receive_ns,type=message.get('type'),
                                      bid=q['bids'][0] if q['bids'] else None,ask=q['asks'][0] if q['asks'] else None))
        for q in snapshots:
            with self.probe.lock:
                ident=(q['key'],q['quote_ms'],q['trade_ms'])
                self.probe.arrivals.setdefault(ident,receive_ns)
            self.probe.log('arrivals',q)
        self.probe.log('messages',dict(receive_ns=receive_ns,quote_ms=stamp,type=message.get('type'),
                                      instruments=len(snapshots),payload_bytes=len(payload),
                                      protobuf_ms=(protobuf_end-begin)/1e6,dict_ms=(decoded-protobuf_end)/1e6,
                                      ingest_ms=(ingested-decoded)/1e6,callback_work_ms=(time.perf_counter_ns()-begin)/1e6))


class TimedProvider(UpstoxProvider):
    def __init__(self,*args,probe,**kwargs):
        self.probe=probe;super().__init__(*args,**kwargs)
        self.stream=TimedFeed(self.request,self.c.ws_max_keys,probe=probe)
    def request(self,url,params=None):
        from urllib.parse import urlparse
        begin=time.perf_counter_ns();start_ns=time.time_ns();ok=False
        path=urlparse(url).path
        try:
            result=super().request(url,params);ok=True;return result
        finally:
            self.probe.log('rest',dict(start_ns=start_ns,path=path,ok=ok,duration_ms=(time.perf_counter_ns()-begin)/1e6))


class RecordedInputProvider(TimedProvider):
    """Benchmark against current production inputs without a second WebSocket."""
    def __init__(self,*a,**k):
        super().__init__(*a,**k)
        self.stream=None
        self.read_db=sqlite3.connect((APP/'data/v3_live.sqlite3').as_uri()+'?mode=ro',uri=True,timeout=2)
        self.read_db.row_factory=sqlite3.Row
    @property
    def feed_state(self):return 'PRODUCTION_INPUT_REPLAY'
    def set_stream_keys(self,keys):pass
    def quotes(self,keys):
        keys=set(keys);out={}
        for row in self.read_db.execute('SELECT instrument_key,payload FROM market_stocks WHERE day=?',(self.probe.day,)):
            if row['instrument_key'] in keys:
                q=json.loads(row['payload'])
                if q.get('quote_ms'):out[row['instrument_key']]=q
        for key in keys-set(out):
            row=self.read_db.execute('SELECT payload FROM observations WHERE day=? AND instrument_key=? ORDER BY trade_ms DESC LIMIT 1',(self.probe.day,key)).fetchone()
            if row:out[key]=json.loads(row[0])
        now=time.time_ns()
        for q in out.values():q['_probe_input_available_ns']=now
        return out
    def close(self):
        self.read_db.close();super().close()


def rest_sampler(probe):
    provider=UpstoxProvider(config=V3_DEFAULTS)
    c=sqlite3.connect((APP/'data/v3_live.sqlite3').as_uri()+'?mode=ro',uri=True)
    selected=c.execute('SELECT underlying_key,option_key,symbol,option_symbol FROM setups WHERE day=? AND option_key IS NOT NULL ORDER BY CASE WHEN state IN (\'WAITING_FOR_RETEST\',\'RETEST_TRIGGERED\') THEN 0 ELSE 1 END,qualified_at DESC LIMIT 8',(probe.day,)).fetchall()
    keys=list(dict.fromkeys(k for r in selected for k in r[:2]))
    (probe.out/'rest_sample_contracts.json').write_text(json.dumps([dict(underlying_key=r[0],option_key=r[1],symbol=r[2],option_symbol=r[3]) for r in selected],indent=2))
    c.close()
    while not probe.stop.is_set():
        begin=time.perf_counter_ns();start=time.time_ns()
        try:
            raw=provider.request('https://api.upstox.com/v3/market-quote/quotes',{'instrument_key':','.join(keys)})
            end=time.time_ns();elapsed=(time.perf_counter_ns()-begin)/1e6
            for row in (raw or {}).values():
                q=normalize(row)
                probe.log('rest_samples',dict(start_ns=start,return_ns=end,duration_ms=elapsed,key=q['key'],quote_ms=q['quote_ms'],
                    trade_ms=q['last_trade_ms'],ltp=q['ltp'],volume=q['volume'],source=q['source']))
        except Exception as e:
            probe.log('errors',dict(where='rest_sampler',type=type(e).__name__,at_ns=time.time_ns()))
        probe.stop.wait(max(.1,5-(time.perf_counter_ns()-begin)/1e9))
    provider.close()


def wrap_method(cls,name,probe):
    original=getattr(cls,name)
    @functools.wraps(original)
    def wrapped(self,*args,**kwargs):
        begin=time.perf_counter_ns();wall_ns=time.time_ns()
        q=None;key=None
        if name=='stock' and len(args)>=3:key=args[0];q=args[2]
        elif name=='option' and len(args)>=2:key=args[0];q=args[1]
        elif name in ['entry','exit','position','mark'] and len(args)>=2:
            q=args[1];key=q.get('key')
        if q is not None:
            receive=q.get('_probe_receive_ns')
            probe.log('processing',dict(method=name,start_ns=wall_ns,key=key,quote_ms=q.get('quote_ms'),
                                       trade_ms=q.get('last_trade_ms'),receive_ns=receive,cycle=probe.cycle,
                                       source=q.get('source'),ltp=q.get('ltp'),input_available_ns=q.get('_probe_input_available_ns')))
        old=getattr(self,'_probe_action_start',None)
        if name in ['entry','exit']:self._probe_action_start=wall_ns
        try:return original(self,*args,**kwargs)
        finally:
            elapsed=probe.duration('engine_'+name,begin)
            if name in ['entry','exit','position']:
                probe.log('method_times',dict(method=name,start_ns=wall_ns,duration_ms=elapsed,key=key,cycle=probe.cycle))
            self._probe_action_start=old
    setattr(cls,name,wrapped)


def clone_state(probe):
    path=probe.out/'shadow.sqlite3'
    dest=connect(path)
    src=sqlite3.connect((APP/'data/v3_live.sqlite3').as_uri()+'?mode=ro',uri=True)
    src.row_factory=sqlite3.Row
    src.execute('BEGIN')
    tables=[r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    counts={}
    for table in tables:
        if table in ['observations','replay_checkpoint']:continue
        columns=[r[1] for r in src.execute(f'PRAGMA table_info({table})')]
        where=' WHERE day=?' if 'day' in columns and table not in ['trades','sessions','setups'] else ''
        if table=='fills':where=' WHERE trade_id IN (SELECT id FROM trades WHERE day=?)'
        if table=='trailing_updates':where=' WHERE trade_id IN (SELECT id FROM trades WHERE day=?)'
        rows=src.execute(f'SELECT * FROM {table}'+where,(probe.day,) if where else ()).fetchall()
        if rows:
            dest.executemany(f'INSERT OR REPLACE INTO {table} ('+','.join(columns)+') VALUES ('+','.join('?' for _ in columns)+')',[tuple(r) for r in rows])
        counts[table]=len(rows)
    src.rollback();src.close();dest.commit();dest.close()
    db=sqlite3.connect(path,timeout=5,factory=TimedConnection);db.row_factory=sqlite3.Row
    db.execute('PRAGMA journal_mode=WAL');db.execute('PRAGMA synchronous=FULL');db.execute('PRAGMA foreign_keys=ON')
    db.probe=probe
    return db,counts


def watch_production(probe):
    c=sqlite3.connect((APP/'data/v3_live.sqlite3').as_uri()+'?mode=ro',uri=True,timeout=2)
    c.row_factory=sqlite3.Row
    last=c.execute('SELECT max(id) FROM observations').fetchone()[0] or 0
    last_event=c.execute('SELECT max(id) FROM state_events').fetchone()[0] or 0
    seen={(r[0],r[1]) for r in c.execute('SELECT trade_id,side FROM fills')}
    previous_heartbeat=None
    while not probe.stop.is_set():
        begin=time.perf_counter_ns();now=time.time_ns()
        try:
            observations=c.execute('SELECT id,instrument_key,trade_ms,source,payload FROM observations WHERE id>? ORDER BY id',(last,)).fetchall()
            visible=time.time_ns()
            for r in observations:
                last=max(last,r['id']);q=json.loads(r['payload'])
                probe.log('production_observations',dict(id=r['id'],key=r['instrument_key'],quote_ms=q.get('quote_ms'),
                    trade_ms=r['trade_ms'],source=r['source'],visible_ns=visible,ltp=q.get('ltp')))
            fills=c.execute('''SELECT f.trade_id,f.side,f.happened_at,f.price,f.quote_payload,t.symbol,t.entry_price,t.net_pnl,t.exit_reason
                               FROM fills f JOIN trades t ON t.id=f.trade_id WHERE t.day=?''',(probe.day,)).fetchall()
            visible=time.time_ns()
            for r in fills:
                ident=(r['trade_id'],r['side'])
                if ident in seen:continue
                seen.add(ident);q=json.loads(r['quote_payload'])
                probe.log('production_actions',dict(trade_id=r['trade_id'],side=r['side'],symbol=r['symbol'],key=q.get('key'),
                    happened_at=r['happened_at'],quote_ms=q.get('quote_ms'),trade_ms=q.get('last_trade_ms'),
                    visible_ns=visible,price=r['price'],entry_price=r['entry_price'],net_pnl=r['net_pnl'],exit_reason=r['exit_reason']))
            events=c.execute("SELECT id,event,happened_at,details FROM state_events WHERE id>? AND event IN ('DATA_GAP','WORKER_ERROR')",(last_event,)).fetchall()
            if events:
                last_event=max(r['id'] for r in events)
                for r in events:probe.log('production_gaps',dict(r))
            hb=c.execute('SELECT * FROM heartbeat').fetchone()
            if hb and hb['timestamp']!=previous_heartbeat:
                previous_heartbeat=hb['timestamp'];probe.log('production_heartbeat',dict(hb,visible_ns=time.time_ns()))
            probe.log('watcher',dict(start_ns=now,work_ms=(time.perf_counter_ns()-begin)/1e6))
        except Exception as e:
            probe.log('errors',dict(where='production_watcher',type=type(e).__name__,at_ns=time.time_ns()))
        probe.stop.wait(.05)
    c.close()


def resource_sample(probe,pid):
    while not probe.stop.is_set():
        row=dict(at_ns=time.time_ns())
        try:
            row['worker_stat']=(Path('/proc')/str(pid)/'stat').read_text()
            row['probe_stat']=(Path('/proc')/str(os.getpid())/'stat').read_text()
            row['cpu_stat']=Path('/proc/stat').read_text().splitlines()[0]
            row['loadavg']=Path('/proc/loadavg').read_text()
            row['memory']=Path('/proc/meminfo').read_text()
            if probe.cycle%25<5:
                lines=subprocess.run(['ss','-tinp','state','established'],capture_output=True,text=True).stdout.splitlines()
                row['worker_tcp']=[lines[i+1] for i,line in enumerate(lines) if f'pid={pid},' in line and i+1<len(lines)]
        except OSError:pass
        probe.log('resources',row);probe.flush();probe.stop.wait(5)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--seconds',type=int,default=600)
    parser.add_argument('--recorded-inputs',action='store_true')
    parser.add_argument('--out',type=Path,required=True);args=parser.parse_args()
    os.nice(10)
    probe=Probe(args.out)
    import websocket
    original_socket=websocket.WebSocketApp
    def observed_socket(*a,**k):
        on_error=k.get('on_error');on_close=k.get('on_close')
        def error(ws,exc):
            probe.log('socket_events',dict(at_ns=time.time_ns(),event='error',type=type(exc).__name__,http_status=getattr(exc,'status_code',None)))
            if on_error:on_error(ws,exc)
        def close(ws,code,reason):
            probe.log('socket_events',dict(at_ns=time.time_ns(),event='close',code=code))
            if on_close:on_close(ws,code,reason)
        k['on_error']=error;k['on_close']=close
        return original_socket(*a,**k)
    websocket.WebSocketApp=observed_socket
    for sig in [signal.SIGTERM,signal.SIGINT]:signal.signal(sig,lambda *_:probe.stop.set())
    names=['v3_engine.py','v3_worker.py','v3_execution.py','provider.py','feed.py','v3_store.py','app.py','overview_page.py']
    hashes={name:hashlib.sha256((APP/name).read_bytes()).hexdigest() for name in names}
    pid=int(subprocess.run(['systemctl','show','-p','MainPID','--value','upstox-momentum-worker'],capture_output=True,text=True).stdout.strip())
    clock=subprocess.run(['timedatectl','timesync-status'],capture_output=True,text=True).stdout
    begin_cpu=Path('/proc/stat').read_text().splitlines()[0]
    metadata=dict(started_at=datetime.now(IST).isoformat(),started_ns=probe.started_ns,worker_pid=pid,probe_pid=os.getpid(),
                  clock=clock,nice=10,production_hashes=hashes,watch_poll_seconds=.05,configured_cycle_sleep=V3_DEFAULTS.stream_cycle_seconds,
                  method='production input replay + REST samples + read-only production watcher' if args.recorded_inputs else 'separate WebSocket plus cloned-state shadow engine; production SQLite accessed read-only',
                  caveats=['Observer receives a separate connection; production visibility minus observer receipt is a cross-connection proxy',
                           'Production database observer has nominal 50ms polling uncertainty plus measured watcher work',
                           'Shadow computation uses the same modules and current state but a smaller observation/history store',
                           'NSE-to-Upstox internal transit is not directly identifiable from these fields',
                           'Source-stamped ledger entry/exit times are not actual local processing timestamps'])
    (probe.out/'metadata.json').write_text(json.dumps(metadata,indent=2))
    db,counts=clone_state(probe)
    metadata['clone_counts']=counts
    provider=(RecordedInputProvider if args.recorded_inputs else TimedProvider)(config=V3_DEFAULTS,probe=probe)
    for method in ['schedule','universe','quotes']:
        original=getattr(provider,method)
        def factory(orig,name):
            def timed(*a,**k):
                begin=time.perf_counter_ns()
                try:return orig(*a,**k)
                finally:probe.duration('provider_'+name,begin)
            return timed
        setattr(provider,method,factory(original,method))
    for method in ['stock','option','entry','exit','position','mark','snapshot','observe','lock_option','heartbeat']:
        wrap_method(RetestEngine,method,probe)
    orig_persist=RetestEngine.persist_fill
    def persist(self,trade_id,side,q,execution,qty):
        result=orig_persist(self,trade_id,side,q,execution,qty)
        probe.action_pending.append(dict(trade_id=trade_id,side=side,key=q.get('key'),quote_ms=q.get('quote_ms'),
            trade_ms=q.get('last_trade_ms'),receive_ns=q.get('_probe_receive_ns'),signal_attempt_ns=getattr(self,'_probe_action_start',None),
            fill_written_ns=time.time_ns(),price=str(execution['price'])))
        return result
    RetestEngine.persist_fill=persist
    for target,arg in [(watch_production,()),(resource_sample,(pid,))]:
        threading.Thread(target=target,args=(probe,)+arg,daemon=True).start()
    if args.recorded_inputs:threading.Thread(target=rest_sampler,args=(probe,),daemon=True).start()
    provider.universe(datetime.now(IST).date())
    probe.symbols.update(provider._equities)
    for key,sides in provider._options.items():
        for contracts in sides.values():
            for contract in contracts:probe.symbols[contract['key']]=contract['symbol']
    (probe.out/'symbols.json').write_text(json.dumps(probe.symbols))
    engine=RetestEngine(db,provider,V3_DEFAULTS,'live')
    deadline=time.monotonic()+args.seconds
    probe.ready_ns=time.time_ns()
    metadata['ready_ns']=probe.ready_ns
    (probe.out/'metadata.json').write_text(json.dumps(metadata,indent=2))
    print('PROBE_READY',datetime.now(IST).isoformat(),flush=True)
    last_report=time.monotonic()
    try:
        while not probe.stop.is_set() and time.monotonic()<deadline:
            probe.cycle+=1;probe.cycle_sums.clear();probe.cycle_counts.clear()
            start_ns=time.time_ns();start=time.perf_counter_ns();thread_cpu=time.thread_time_ns()
            ok=True
            try:engine.cycle()
            except Exception as e:
                db.rollback();probe.action_pending.clear();ok=False
                probe.log('errors',dict(where='shadow_cycle',type=type(e).__name__,at_ns=time.time_ns()))
            duration=(time.perf_counter_ns()-start)/1e6
            probe.log('cycles',dict(cycle=probe.cycle,start_ns=start_ns,end_ns=time.time_ns(),duration_ms=duration,
                thread_cpu_ms=(time.thread_time_ns()-thread_cpu)/1e6,ok=ok,scanned=engine.scanned,
                universe=engine.universe_size,requested=engine.requested,feed_state=provider.feed_state,
                sums=dict(probe.cycle_sums),counts=dict(probe.cycle_counts)))
            if time.monotonic()-last_report>=30:
                print('PROGRESS',probe.cycle,datetime.now(IST).isoformat(),provider.feed_state,flush=True)
                last_report=time.monotonic()
            probe.stop.wait(V3_DEFAULTS.stream_cycle_seconds)
    finally:
        probe.stop.set();provider.close();db.close();time.sleep(.15)
        metadata.update(finished_at=datetime.now(IST).isoformat(),finished_ns=time.time_ns(),cycles=probe.cycle,
                        source_hashes_unchanged=all(hashlib.sha256((APP/n).read_bytes()).hexdigest()==h for n,h in hashes.items()),
                        worker_pid_after=int(subprocess.run(['systemctl','show','-p','MainPID','--value','upstox-momentum-worker'],capture_output=True,text=True).stdout.strip()),
                        final_clock=subprocess.run(['timedatectl','timesync-status'],capture_output=True,text=True).stdout)
        (probe.out/'metadata.json').write_text(json.dumps(metadata,indent=2));probe.close()
        print('PROBE_FINISHED',json.dumps({k:metadata[k] for k in ['finished_at','cycles','source_hashes_unchanged','worker_pid_after']}),flush=True)


if __name__=='__main__':main()
