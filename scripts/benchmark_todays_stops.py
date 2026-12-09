"""Replay today's saved real-feed option paths to benchmark actual stop code.

Each benchmark uses a fresh isolated ledger; production is opened read-only.
"""
from pathlib import Path
from datetime import datetime,time as clock_time
import sys
import json
import sqlite3
import time
import os
from types import SimpleNamespace

APP=Path('/opt/upstox-momentum')
os.environ.setdefault('DATA_DIR',str(APP/'data'))
sys.path.insert(0,str(APP))
from settings import IST
from v3_engine import RetestEngine
from v3_store import connect
from v3_execution import D


def main():
    os.nice(15)
    out=Path(sys.argv[1])
    c=sqlite3.connect((APP/'data/v3_live.sqlite3').as_uri()+'?mode=ro',uri=True);c.row_factory=sqlite3.Row
    day=datetime.now(IST).date().isoformat()
    selected=[dict(r) for r in c.execute('SELECT * FROM trades WHERE day=? AND exit_at IS NOT NULL ORDER BY entry_at DESC LIMIT 8',(day,))]
    original_config=json.loads(c.execute('SELECT configuration FROM sessions WHERE day=?',(day,)).fetchone()[0])
    config=SimpleNamespace(**original_config)
    rows=[]
    for t in selected:
        setup=dict(c.execute('SELECT * FROM setups WHERE day=? AND underlying_key=?',(day,t['underlying_key'])).fetchone())
        buy=dict(c.execute('SELECT * FROM fills WHERE trade_id=? AND side=?',(t['id'],'buy')).fetchone())
        sell=json.loads(c.execute('SELECT quote_payload FROM fills WHERE trade_id=? AND side=?',(t['id'],'sell')).fetchone()[0])
        entry_book=json.loads(buy['quote_payload'])
        quotes={}
        for r in c.execute('SELECT payload FROM observations WHERE day=? AND instrument_key=?',(day,t['option_key'])):
            q=json.loads(r[0])
            if t['entry_ms']<q['quote_ms']<=t['exit_ms']:quotes[q['quote_ms']]=q
        quotes[t['exit_ms']]=sell
        path=[quotes[k] for k in sorted(quotes)]
        path_file=out/('stop_path_'+t['symbol']+'.json')
        path_file.write_text(json.dumps(dict(trade=t,entry_quote=entry_book,path=path)))
        for trial in range(10):
            dbpath=out/f'stop_benchmark_{t["symbol"]}_{trial}.sqlite3'
            db=connect(dbpath)
            def put(table,row):
                db.execute(f'INSERT INTO {table} ('+','.join(row)+') VALUES ('+','.join('?' for _ in row)+')',list(row.values()))
            base=dict(t)
            for key in ['exit_at','exit_ms','exit_price','exit_fee','exit_reason','gross_pnl','net_pnl','pending_exit','quarantined_at','quarantine_reason']:
                if key in base:base[key]=None
            base.update(highest_premium=t['entry_price'],lowest_premium=t['entry_price'],trailing_sl=t['initial_sl'],
                        current_ltp=str(entry_book['ltp']),last_premium_ms=entry_book['last_trade_ms'],last_quote_ms=t['entry_ms'],
                        safety_status='TRAILING_STOP_ACTIVE',mfe='0',mae='0')
            setup.update(state='TRAILING_STOP_ACTIVE',status_detail='')
            put('setups',setup);put('trades',base);put('fills',buy);db.commit()
            engine=RetestEngine(db,None,config,'live')
            for q in path:
                trade=dict(db.execute('SELECT * FROM trades WHERE id=?',(t['id'],)).fetchone())
                if trade['exit_at']:break
                now=datetime.fromtimestamp(q['quote_ms']/1000,IST)
                start=time.perf_counter_ns();cpu=time.thread_time_ns()
                engine.position(trade,q,now,datetime.combine(now.date(),clock_time(15,20),IST))
                end=time.perf_counter_ns()
                exited=db.execute('SELECT exit_at FROM trades WHERE id=?',(t['id'],)).fetchone()[0] is not None
                before_commit=time.perf_counter_ns();db.commit();after_commit=time.perf_counter_ns()
                rows.append(dict(symbol=t['symbol'],trial=trial,quote_ms=q['quote_ms'],exit=exited,
                                 position_method_ms=(end-start)/1e6,thread_cpu_ms=(time.thread_time_ns()-cpu)/1e6,
                                 commit_ms=(after_commit-before_commit)/1e6))
            replay=dict(db.execute('SELECT * FROM trades WHERE id=?',(t['id'],)).fetchone())
            assert replay['exit_ms']==t['exit_ms'] and D(replay['net_pnl'])==D(t['net_pnl']), (t['symbol'],trial)
            db.close()
            # Only disposable, individually named benchmark DBs are removed.
            for suffix in ['', '-wal','-shm']:
                file=Path(str(dbpath)+suffix)
                if file.exists():file.unlink()
    c.close()
    with (out/'stop_benchmark.jsonl').open('w') as f:
        for row in rows:f.write(json.dumps(row)+'\n')
    print(json.dumps(dict(trades=len(selected),trials=10,position_calls=len(rows),all_replayed_exits_exact=True)))


if __name__=='__main__':main()
