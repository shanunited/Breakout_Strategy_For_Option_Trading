"""Read-only option-feed/resource check; no strategy or orders are run."""
import bootstrap
import argparse,json,os,resource,shutil,sqlite3,time
from pathlib import Path
from datetime import datetime
from market import BackgroundProvider
from v3_config import V3_DEFAULTS
from settings import IST
from telemetry import minimum_free_bytes


class Summary:
    def __init__(self):self.counts={}
    def emit(self,kind,**data):self.counts[kind]=self.counts.get(kind,0)+1;return True


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--seconds',type=int,default=30);args=parser.parse_args()
    assert 10<=args.seconds<=60
    bootstrap.verify()
    prod=Path(os.getenv('V3_READ_ONLY_DB','/opt/upstox-momentum/data/v3_live.sqlite3'))
    with sqlite3.connect(prod.resolve().as_uri()+'?mode=ro',uri=True) as c:
        keys=[r[0] for r in c.execute('SELECT DISTINCT option_key FROM trades WHERE day=? AND quarantined_at IS NULL ORDER BY exit_at IS NULL DESC LIMIT 5',(datetime.now(IST).date().isoformat(),))]
    assert keys,'No actual production option contracts available for a feed check'
    rec=Summary();provider=BackgroundProvider(V3_DEFAULTS,rec,buffer_scans=False)
    seen={};counts={k:0 for k in keys};new_trades={k:0 for k in keys};decode=[];age=[];previous_trade={}
    began=time.monotonic();cpu=time.process_time()
    try:
        provider.set_stream_keys(keys)
        while time.monotonic()-began<args.seconds:
            with provider.stream.lock:quotes={k:dict(q) for k,q in provider.stream.cache.items() if k in counts}
            for key,q in quotes.items():
                meta=q.get('_v4',{});receipt=meta.get('receipt_ns')
                if not receipt or seen.get(key)==receipt:continue
                seen[key]=receipt;counts[key]+=1
                if not meta.get('initial') and q['last_trade_ms']>previous_trade.get(key,0):new_trades[key]+=1
                previous_trade[key]=q['last_trade_ms']
                decode.append((meta['decode_ns']-receipt)/1e6)
                age.append(meta['receipt_wall_ns']/1e6-q['quote_ms'])
            time.sleep(.02)
        def percentiles(values):
            values=sorted(values)
            return {name:values[min(len(values)-1,int((len(values)-1)*p))] if values else None for name,p in [('median',.5),('p95',.95),('p99',.99),('maximum',1)]}
        result=dict(timestamp=datetime.now(IST).isoformat(),duration_seconds=time.monotonic()-began,feed=provider.feed_state,
            option_quotes_observed=counts,new_trade_observations=new_trades,decode_ms=percentiles(decode),
            broker_stamp_to_receipt_ms=percentiles(age),cpu_percent_one_core=100*(time.process_time()-cpu)/(time.monotonic()-began),
            peak_memory_mib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024,free_disk_gib=shutil.disk_usage(bootstrap.STATE).free/1024**3,
            min_free_disk_gib=minimum_free_bytes()/1024**3,
            pending_scanner_samples=provider.stream.pending_count,feed_events=rec.counts,real_orders=False,
            note='Aggregate feed probe only; polling may miss intermediate updates. Broker-stamp age is not pure network latency.')
        print(json.dumps(result),flush=True)
        if provider.feed_state!='CONNECTED' or not any(new_trades.values()) or result['free_disk_gib']<result['min_free_disk_gib']:raise SystemExit(2)
    finally:provider.close()


if __name__=='__main__':main()
