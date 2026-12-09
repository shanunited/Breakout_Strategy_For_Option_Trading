"""Censored-path exit research on saved live-feed quotes and exact fill books.

No observations after the original exit are assumed. Only same-day trades are
compared. Entries are held fixed; earlier exits do not permit re-entry.
"""
from pathlib import Path
import json
import sqlite3
import sys
from types import SimpleNamespace

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import pandas as pd
from v3_execution import D,fill,stop_level,money,tick_round

ROOT=Path('artifacts/quant_research_2026-11-10')


def simulate(trade,quotes,entry_book,config,policy):
    entry=D(trade['entry_price']);qty=trade['qty'];tick=D(trade['tick'])
    high=entry;stop=D(trade['initial_sl']);last_premium=entry_book['last_trade_ms'];last_quote=trade['entry_ms']
    previous_ltp=D(entry_book['ltp']);pending=False;armed=False
    for q in quotes:
        when=q['quote_ms'];premium_ms=q['last_trade_ms'];ltp=D(q['ltp'])
        if when<=last_quote or premium_ms<last_premium:continue
        if premium_ms==last_premium and ltp!=previous_ltp:continue
        if not -2<=(when-premium_ms)/1000<=30:continue
        if abs(ltp-tick_round(ltp,tick))>tick*D('.000001'):continue
        new=premium_ms>last_premium and premium_ms>trade['entry_ms']
        if new:
            high=max(high,ltp)
            if policy=='trail_3pct':candidate=max(tick,tick_round(high*D('.97'),tick))
            elif policy=='trail_4pct':candidate=max(tick,tick_round(high*D('.96'),tick))
            else:candidate=stop_level(high,tick)[1]
            stop=max(stop,candidate)
            if ltp<=stop:pending=True
            if high>=entry*D('1.03'):armed=True
            if policy=='target_10pct' and ltp>=entry*D('1.10'):pending=True
        execution=fill(q,qty,'sell',tick,config)
        net=money((execution['price']-entry)*qty-D(trade['entry_fee'])-execution['fee']) if execution else None
        if policy=='breakeven_after_3pct' and armed and net is not None and net<=0:pending=True
        if policy=='time_5min_no_3pct_progress' and when-trade['entry_ms']>=300000 and high<entry*D('1.03') and net is not None and net<=0:pending=True
        # Original EOD signal has time priority; force only at its observed exit.
        if trade['exit_reason']=='EOD_EXIT' and when==trade['exit_ms']:pending=True
        if pending and execution:
            return dict(exit_ms=when,exit_price=float(execution['price']),net=float(net),observed_quotes_used=True)
        previous_ltp=ltp;last_premium=max(last_premium,premium_ms);last_quote=when
    return None


def main():
    db=sqlite3.connect('file:'+(ROOT/'live_snapshot.sqlite3').as_posix()+'?mode=ro',uri=True);db.row_factory=sqlite3.Row
    cfg={r['day']:SimpleNamespace(**json.loads(r['configuration'])) for r in db.execute("SELECT * FROM sessions WHERE mode='live'")}
    fills={(r['trade_id'],r['side']):json.loads(r['quote_payload']) for r in db.execute('SELECT * FROM fills')}
    observed={}
    for r in db.execute('SELECT day,instrument_key,payload FROM observations'):
        observed.setdefault((r['day'],r['instrument_key']),[]).append(json.loads(r['payload']))
    rows=[]
    for r in db.execute('SELECT * FROM trades ORDER BY day,entry_at'):
        t=dict(r)
        if not t['exit_at'] or t['day']!=t['exit_at'][:10]:continue
        quotes={q['quote_ms']:q for q in observed.get((t['day'],t['option_key']),[]) if t['entry_ms']<q['quote_ms']<=t['exit_ms']}
        # The actual fill snapshot supersedes an earlier book sharing this stamp.
        quotes[t['exit_ms']]=fills[(t['id'],'sell')]
        path=[quotes[k] for k in sorted(quotes)]
        base=simulate(t,path,fills[(t['id'],'buy')],cfg[t['day']],'baseline')
        matched=bool(base and abs(base['net']-float(t['net_pnl']))<.02 and base['exit_ms']==t['exit_ms'])
        row=dict(id=t['id'],day=t['day'],symbol=t['symbol'],kind=t['kind'],baseline_net=float(t['net_pnl']),
                 baseline_reproduced=matched,quote_count=len(path),baseline_replay_net=base['net'] if base else None)
        for policy in ['trail_3pct','trail_4pct','breakeven_after_3pct','time_5min_no_3pct_progress','target_10pct']:
            outcome=simulate(t,path,fills[(t['id'],'buy')],cfg[t['day']],policy)
            row[policy]=outcome['net'] if outcome else None
            row[policy+'_earlier']=bool(outcome and outcome['exit_ms']<t['exit_ms'])
        rows.append(row)
    frame=pd.DataFrame(rows);frame.to_csv(ROOT/'exit_replay.csv',index=False)
    matched=frame[frame.baseline_reproduced]
    results=dict(same_day_trades=len(frame),baseline_reproduced=len(matched),baseline_failed=frame[~frame.baseline_reproduced].to_dict('records'),policies={})
    for policy in ['baseline_net','trail_3pct','trail_4pct','breakeven_after_3pct','time_5min_no_3pct_progress','target_10pct']:
        valid=matched[matched[policy].notna()]
        results['policies'][policy]=dict(n=len(valid),net=round(valid[policy].sum(),2),
            delta_vs_recorded=round((valid[policy]-valid.baseline_net).sum(),2),
            earlier=int(valid[policy+'_earlier'].sum()) if policy!='baseline_net' else 0,
            by_day={d:dict(n=len(f),net=round(f[policy].sum(),2),delta=round((f[policy]-f.baseline_net).sum(),2)) for d,f in valid.groupby('day')})
    (ROOT/'exit_replay_summary.json').write_text(json.dumps(results,indent=2))
    print(json.dumps(results),flush=True)


if __name__=='__main__':main()
