"""Read-only audit of actual V4 fills, stops, latency and protected services."""
import bootstrap
import argparse,json,hashlib,sqlite3,subprocess
from pathlib import Path
from datetime import datetime
from settings import IST
from v3_config import V3_DEFAULTS
from v3_execution import D,fill,stop_level
from reporting import read_trades,comparison


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--day',default=datetime.now(IST).date().isoformat())
    parser.add_argument('--protected-manifest',type=Path);parser.add_argument('--output',type=Path);a=parser.parse_args()
    state=bootstrap.STATE;health=json.loads((state/'health.json').read_text());activation=json.loads((state/'activation.json').read_text())
    bootstrap.verify()
    prod=Path('/opt/upstox-momentum')
    for name,want in json.loads((bootstrap.ROOT/'baseline_manifest.json').read_text()).items():
        assert hashlib.sha256((prod/name).read_bytes()).hexdigest()==want,'Production strategy source changed: '+name
    if a.protected_manifest:
        for name,want in json.loads(a.protected_manifest.read_text()).items():
            assert hashlib.sha256(Path(name).read_bytes()).hexdigest()==want,'Protected source changed: '+name
    services={}
    for unit,want in activation['protected_pids'].items():
        pid=subprocess.check_output(['systemctl','show',unit,'-p','MainPID','--value'],text=True).strip()
        assert pid==want,'Protected service PID changed: '+unit
        services[unit]=pid
    with sqlite3.connect((state/'v4_live.sqlite3').resolve().as_uri()+'?mode=ro',uri=True) as db:
        db.row_factory=sqlite3.Row
        assert db.execute('PRAGMA quick_check').fetchone()[0]=='ok'
        trades=[dict(r) for r in db.execute('SELECT * FROM trades WHERE day=? AND quarantined_at IS NULL',(a.day,))]
        checked=0
        for t in trades:
            setup=db.execute('SELECT lot FROM setups WHERE day=? AND underlying_key=?',(a.day,t['underlying_key'])).fetchone()
            assert t['qty']==setup['lot']
            assert D(t['initial_sl'])==stop_level(t['entry_price'],t['tick'])[1]
            records=[dict(r) for r in db.execute('SELECT * FROM fills WHERE trade_id=?',(t['id'],))]
            assert len([r for r in records if r['side']=='buy'])==1
            assert len([r for r in records if r['side']=='sell'])==int(bool(t['exit_at']))
            for r in records:
                quote=json.loads(r['quote_payload']);assert quote['source'] in ['upstox_websocket_v3','upstox_rest_v3']
                execution=fill(quote,t['qty'],r['side'],t['tick'],V3_DEFAULTS)
                assert execution and abs(execution['observed_vwap']-D(r['observed_vwap']))<D('.000001')
                assert abs(execution['price']-D(r['price']))<D('.000001');checked+=1
            last=D('0')
            for row in db.execute('SELECT * FROM trailing_updates WHERE trade_id=? ORDER BY premium_ms',(t['id'],)):
                stop=D(row['effective_sl']);assert stop>=last and stop==stop_level(row['highest_premium'],t['tick'])[1];last=stop
        assert db.execute('SELECT COUNT(*) FROM observations').fetchone()[0]==0,'Raw capture leaked into the critical ledger'
    with sqlite3.connect((state/'telemetry.sqlite3').resolve().as_uri()+'?mode=ro',uri=True) as db:
        risks=[json.loads(p) for p, in db.execute("SELECT payload FROM records WHERE kind='risk'")]
        risks=[r for r in risks if r.get('run_id')==health['run_id']]
        samples=[json.loads(p) for p, in db.execute("SELECT payload FROM records WHERE kind='health'")]
        samples=[r for r in samples if r.get('run_id')==health['run_id']]
        starts={r['trade_id']:r['capture_started_wall_ns'] for p, in db.execute("SELECT payload FROM records WHERE kind='position_started'") for r in [json.loads(p)]}
    live=[r for r in risks if r.get('receipt_wall_ns') and r.get('trade_id') in starts and r['receipt_wall_ns']>=starts[r['trade_id']]]
    def percentiles(key,cohort=risks):
        values=sorted(float(r[key]) for r in cohort if r.get(key) is not None)
        return {name:values[int((len(values)-1)*p)] if values else None for name,p in [('median',.5),('p95',.95),('p99',.99),('maximum',1)]}
    v3=read_trades(prod/'data/v3_live.sqlite3',a.day);v4=read_trades(state/'v4_live.sqlite3',a.day)
    paired=comparison(v3,v4,activation['activated_at'])
    report=dict(checked_at=datetime.now(IST).isoformat(),activated_at=activation['activated_at'],day=a.day,
        health={k:health.get(k) for k in ['status','feed_state','worker_pid','scans','active_positions','cpu_percent_one_core','memory_mib','free_disk_gib','archive_bytes','queue_overflows','recording_drops','scan_buffer_drops','error']},
        protected_services_unchanged=services,protected_source_unchanged=True,order_book_fills_verified=checked,
        trades=[{k:t.get(k) for k in ['symbol','kind','option_symbol','qty','entry_at','entry_price','highest_premium','trailing_sl','exit_at','exit_price','exit_reason','net_pnl']} for t in trades],
        risk_events=len(risks),recorded_breaches=sum(bool(r.get('breached')) for r in risks),
        latency_ms={k:percentiles(k) for k in ['receipt_to_decision_ms','queue_ms','processing_ms','commit_ms','broker_to_receipt_ms']},
        active_feed_events=len(live),active_feed_receipt_to_decision_ms=percentiles('receipt_to_decision_ms',live),
        resource_samples=len(samples),sampled_max_cpu_percent_one_core=max([r['cpu_percent_one_core'] for r in samples] or [0]),
        sampled_max_ram_mib=max([r['memory_mib'] for r in samples] or [0]),comparison=paired.astype(object).where(paired.notna(),None).to_dict('records'),
        comparison_counts=paired['match'].value_counts().to_dict() if not paired.empty else {},
        note='Real market paper fills. Mid-session start, independent feeds and entry differences prevent attributing P&L differences to speed alone.')
    if a.output:a.output.write_text(json.dumps(report,indent=2,default=str))
    print(json.dumps(report,default=str),flush=True)


if __name__=='__main__':main()
