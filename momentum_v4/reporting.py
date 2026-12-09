"""Read-only comparisons; unknown V3 local latencies remain unknown."""
import json,sqlite3
from pathlib import Path
import pandas as pd

def read_trades(path,day):
    if not Path(path).exists():return []
    with sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True) as c:
        c.row_factory=sqlite3.Row
        trades=[dict(r) for r in c.execute('SELECT * FROM trades WHERE day=?',(day,))]
        triggers={r['trade_id']:r['happened_at'] for r in c.execute("SELECT trade_id,happened_at FROM state_events WHERE day=? AND event='TRAILING_SL_TRIGGERED'",(day,))}
        for t in trades:t['stop_trigger_source_at']=triggers.get(t['id'])
        return trades
def metrics(trades):
    closed=[t for t in trades if t.get('exit_at')];known=[t for t in closed if t.get('net_pnl') is not None]
    pnl=[float(t['net_pnl']) for t in known];wins=[p for p in pnl if p>0];loss=[p for p in pnl if p<0]
    return dict(entries=len(trades),completed=len(closed),net=sum(pnl) if len(known)==len(closed) else None,
                win_rate=100*len(wins)/len(known) if known else None,unresolved=len(trades)-len(closed))
def comparison(v3,v4):
    def keyed(rows):return {(t['day'],t['underlying_key'],t['kind'],t['option_key']):t for t in rows}
    a,b=keyed(v3),keyed(v4);out=[]
    for key in sorted(set(a)|set(b)):
        x,y=a.get(key),b.get(key)
        row=dict(stock=(x or y)['symbol'],contract=(x or y)['option_symbol'],match='Matched' if x and y else 'V3 only' if x else 'V4 only')
        for label,t in [('V3',x),('V4',y)]:
            for field in ['entry_at','entry_price','highest_premium','trailing_sl','stop_trigger_source_at','exit_at','exit_price','exit_reason','net_pnl']:
                row[label+' '+field]=t.get(field) if t else None
        row['Net difference']=float(y['net_pnl'])-float(x['net_pnl']) if x and y and x.get('net_pnl') is not None and y.get('net_pnl') is not None else None
        out.append(row)
    return pd.DataFrame(out)
def telemetry(path,kind,day):
    if not Path(path).exists():return pd.DataFrame()
    with sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=2) as c:
        rows=c.execute('SELECT payload FROM records WHERE kind=? ORDER BY id DESC LIMIT 30000',(kind,)).fetchall()
    data=[json.loads(r[0]) for r in rows]
    # Source time is the market-session date, not the time the dashboard was opened.
    from datetime import datetime
    from zoneinfo import ZoneInfo
    data=[r for r in data if not r.get('source_ms') or datetime.fromtimestamp(r['source_ms']/1000,ZoneInfo('Asia/Kolkata')).date().isoformat()==day]
    return pd.DataFrame(data)
def movements(frame):
    if frame.empty:return pd.DataFrame()
    rows=[]
    for key,g in frame.groupby('key'):
        g=g.sort_values('receipt_ns').drop_duplicates(['trade_ms','ltp'])
        ts=g.receipt_ns.to_numpy()/1e6;price=g.ltp.to_numpy(dtype=float)
        for horizon in [100,250,500,1000,2000,5000]:
            up=[];down=[];pairs=0
            for i in range(len(g)):
                end=int(ts.searchsorted(ts[i]+horizon,side='right'))
                future=price[i+1:end]
                if not len(future) or price[i]<=0:continue
                moves=100*(future/price[i]-1);up.append(float(max(moves)));down.append(float(min(moves)));pairs+=1
            if pairs:rows.append(dict(instrument=key,window_ms=horizon,observed_starts=pairs,max_up_pct=max(up),max_down_pct=min(down),
                **{f'at_least_{n}pct':sum(max(abs(a),abs(b))>=n for a,b in zip(up,down)) for n in [1,2,3,5]}))
    return pd.DataFrame(rows)
