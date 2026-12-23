"""Read-only comparisons; unknown V3 local latencies remain unknown."""
import json,sqlite3
from pathlib import Path
import pandas as pd

def read_trades(path,day):
    if not Path(path).exists():return []
    with sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True) as c:
        c.row_factory=sqlite3.Row
        trades=[dict(r) for r in c.execute('SELECT * FROM trades WHERE day=? AND quarantined_at IS NULL',(day,))]
        triggers={r['trade_id']:r['happened_at'] for r in c.execute("SELECT trade_id,happened_at FROM state_events WHERE day=? AND event='TRAILING_SL_TRIGGERED'",(day,))}
        setups={r['underlying_key']:dict(r) for r in c.execute('SELECT * FROM setups WHERE day=?',(day,))}
        for t in trades:
            t['stop_trigger_source_at']=triggers.get(t['id'])
            setup=setups.get(t['underlying_key'],{})
            for name in ['qualified_at','qualification_price','qualification_reference','previous_close','session_open','reference_high']:
                t[name]=setup.get(name)
        return trades
def metrics(trades):
    closed=[t for t in trades if t.get('exit_at')];known=[t for t in closed if t.get('net_pnl') is not None]
    pnl=[float(t['net_pnl']) for t in known];wins=[p for p in pnl if p>0];loss=[p for p in pnl if p<0]
    return dict(entries=len(trades),completed=len(closed),net=sum(pnl) if len(known)==len(closed) else None,
                win_rate=100*len(wins)/len(known) if known else None,unresolved=len(trades)-len(closed))
def comparison(v3,v4,activation_at=None):
    def keyed(rows):return {(t['day'],t['underlying_key'],t['kind'],t['option_key']):t for t in rows}
    a,b=keyed(v3),keyed(v4);out=[]
    for key in sorted(set(a)|set(b)):
        x,y=a.get(key),b.get(key)
        row=dict(stock=(x or y)['symbol'],contract=(x or y)['option_symbol'],match='Matched' if x and y else 'V3 only' if x else 'V4 only')
        if x and y:
            changed=[f for f in ['qualified_at','qualification_price','qualification_reference','reference_high','entry_at','entry_price','qty'] if str(x.get(f))!=str(y.get(f))]
            note='Different '+', '.join(changed) if changed else 'Same recorded entry conditions'
        elif x and activation_at and x['entry_at']<activation_at:
            note='V3 entry predates this V4 run; outside paired coverage'
        elif any(t['underlying_key']==(x or y)['underlying_key'] for t in (v4 if x else v3)):
            note='Different locked contract; not a matched exit experiment'
        else:note='No matching entry; inspect qualification, start time and feed coverage'
        row['Entry / coverage note']=note
        for label,t in [('V3',x),('V4',y)]:
            for field in ['qualified_at','qualification_price','qualification_reference','reference_high','qty','entry_at','entry_price','highest_premium','trailing_sl','stop_trigger_source_at','exit_at','exit_price','exit_reason','net_pnl']:
                row[label+' '+field]=t.get(field) if t else None
        row['Net difference']=float(y['net_pnl'])-float(x['net_pnl']) if x and y and x.get('exit_at') and y.get('exit_at') and x.get('net_pnl') is not None and y.get('net_pnl') is not None else None
        out.append(row)
    return pd.DataFrame(out)

def coverage(path,day):
    if not Path(path).exists():return {}
    with sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=2) as c:
        c.row_factory=sqlite3.Row
        heartbeat=c.execute('SELECT * FROM heartbeat WHERE id=1').fetchone()
        return dict(heartbeat=dict(heartbeat) if heartbeat else {},
            stock_quality=dict(c.execute('SELECT quality,COUNT(*) FROM market_stocks WHERE day=? GROUP BY quality',(day,)).fetchall()),
            setup_states=dict(c.execute('SELECT state,COUNT(*) FROM setups WHERE day=? GROUP BY state',(day,)).fetchall()),
            qualified=c.execute('SELECT COUNT(*) FROM setups WHERE day=? AND kind IS NOT NULL',(day,)).fetchone()[0],
            quarantined=c.execute('SELECT COUNT(*) FROM trades WHERE day=? AND quarantined_at IS NOT NULL',(day,)).fetchone()[0])
def telemetry(path,kind,day):
    if not Path(path).exists():return pd.DataFrame()
    from datetime import datetime,timedelta
    from zoneinfo import ZoneInfo
    start=datetime.fromisoformat(day).replace(tzinfo=ZoneInfo('Asia/Kolkata'))
    first=int(start.timestamp()*1e9);last=int((start+timedelta(days=1)).timestamp()*1e9)
    with sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=2) as c:
        rows=c.execute('SELECT payload FROM records WHERE kind=? AND wall_ns>=? AND wall_ns<? ORDER BY id DESC LIMIT 30000',(kind,first,last)).fetchall()
        starts={r['trade_id']:r['capture_started_wall_ns'] for p, in c.execute("SELECT payload FROM records WHERE kind='position_started' AND wall_ns>=? AND wall_ns<?",(first,last)) for r in [json.loads(p)]} if kind=='risk' else {}
    data=[json.loads(r[0]) for r in rows]
    if kind=='risk':
        for r in data:
            began=starts.get(r.get('trade_id'));receipt=r.get('receipt_wall_ns')
            r['arrival_phase']='active_feed' if began and receipt and receipt>=began else 'pre_entry_cache' if began and receipt else 'unknown'
    # Source time is the market-session date, not the time the dashboard was opened.
    data=[r for r in data if (r.get('source_ms') and datetime.fromtimestamp(r['source_ms']/1000,ZoneInfo('Asia/Kolkata')).date().isoformat()==day)
          or (not r.get('source_ms') and r.get('timestamp','').startswith(day))]
    return pd.DataFrame(data)
def movements(frame):
    if frame.empty:return pd.DataFrame()
    rows=[]
    for key,g in frame.groupby('key'):
        g=g.dropna(subset=['receipt_ns']).sort_values('receipt_ns').drop_duplicates(['trade_ms','ltp'])
        ts=g.receipt_ns.to_numpy()/1e6;price=g.ltp.to_numpy(dtype=float)
        for horizon in [100,250,500,1000,2000,5000]:
            up=[];down=[];pairs=0
            for i in range(len(g)):
                end=int(ts.searchsorted(ts[i]+horizon,side='right'))
                future=price[i+1:end]
                if not len(future) or price[i]<=0:continue
                moves=100*(future/price[i]-1);up.append(max(0.,float(max(moves))));down.append(min(0.,float(min(moves))));pairs+=1
            if pairs:rows.append(dict(instrument=key,window_ms=horizon,observed_starts=pairs,max_up_pct=max(up),max_down_pct=min(down),
                **{f'at_least_{n}pct':sum(max(abs(a),abs(b))>=n for a,b in zip(up,down)) for n in [1,2,3,5]}))
    return pd.DataFrame(rows)
