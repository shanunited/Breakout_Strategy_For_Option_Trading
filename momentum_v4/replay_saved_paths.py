"""Offline equivalence test on saved actual-feed paths; never a live engine."""
import bootstrap
from pathlib import Path
from datetime import datetime
from types import SimpleNamespace
import argparse,json,tempfile,time
from settings import IST
from v3_config import V3_DEFAULTS
from v3_engine import RetestEngine
from v3_store import connect
from schedule import regular_schedule
from engine import ActiveEngine

def replay(item,cls,path):
    trade=dict(item['trade']);entry=item['entry_quote'];db=connect(path)
    # The existing setup is needed only for the exit state transition.
    db.execute('INSERT INTO setups(day,underlying_key,symbol,state,created_at,updated_at,kind,option_key) VALUES(?,?,?,?,?,?,?,?)',
               (trade['day'],trade['underlying_key'],trade['symbol'],'TRAILING_STOP_ACTIVE',trade['entry_at'],trade['entry_at'],trade['kind'],trade['option_key']))
    for k in ['exit_at','exit_ms','exit_price','exit_fee','exit_reason','gross_pnl','net_pnl','pending_exit','quarantined_at','quarantine_reason']:
        if k in trade:trade[k]=None
    trade.update(highest_premium=trade['entry_price'],lowest_premium=trade['entry_price'],trailing_sl=trade['initial_sl'],current_ltp=str(entry['ltp']),last_premium_ms=entry['last_trade_ms'],last_quote_ms=trade['entry_ms'],safety_status='TRAILING_STOP_ACTIVE')
    db.execute('INSERT INTO trades ('+','.join(trade)+') VALUES ('+','.join('?' for _ in trade)+')',list(trade.values()));db.commit()
    engine=cls(db,None,V3_DEFAULTS,'live');times=[]
    for q in item['path']:
        before=db.execute('SELECT * FROM trades WHERE id=?',(trade['id'],)).fetchone()
        if before['exit_at']:break
        now=datetime.fromtimestamp(q['quote_ms']/1000,IST);engine.active_schedule=regular_schedule(now.date());engine.actual_cutoff=engine.active_schedule.cutoff(V3_DEFAULTS.eod_exit_at)
        start=time.perf_counter_ns()
        if cls is ActiveEngine:engine.active_update(q,now)
        else:engine.option(q['key'],q,now,False,engine.actual_cutoff);db.commit()
        times.append((time.perf_counter_ns()-start)/1e6)
    result=dict(db.execute('SELECT * FROM trades WHERE id=?',(trade['id'],)).fetchone());db.close()
    return result,times

def main():
    parser=argparse.ArgumentParser();parser.add_argument('paths',type=Path);parser.add_argument('--output',type=Path,required=True);a=parser.parse_args()
    results=[]
    with tempfile.TemporaryDirectory() as temp:
        for i,path in enumerate(sorted(a.paths.glob('stop_path_*.json'))):
            item=json.loads(path.read_text());v3,_=replay(item,RetestEngine,Path(temp)/f'v3_{i}.db');v4,timing=replay(item,ActiveEngine,Path(temp)/f'v4_{i}.db')
            fields=['exit_ms','exit_price','net_pnl','highest_premium','trailing_sl','exit_reason']
            assert all(v3[k]==v4[k] for k in fields),(path.name,v3,v4)
            assert v3['exit_ms']==item['trade']['exit_ms'] and v3['exit_price']==item['trade']['exit_price'],path.name
            results.append(dict(stock=v4['symbol'],updates=len(timing),equivalent=True,exit_price=v4['exit_price'],exit_ms=v4['exit_ms']))
    assert results,'No recorded event paths available'
    a.output.write_text(json.dumps(dict(source='actual-feed saved paths; offline replay',trades=results),indent=2));print(json.dumps(results))
if __name__=='__main__':main()
