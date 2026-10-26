"""Generate explicitly SYNTHETIC quotes, with CE/PE outcomes and a third EOD exit."""
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from settings import IST
from provider import DemoProvider

start=datetime(2026,10,26,9,16,tzinfo=IST)
frames=[]
for step in range(7):
    now=start+timedelta(seconds=step*15) if step<6 else datetime(2026,10,26,15,20,tzinfo=IST)
    provider=DemoProvider(step,now)
    keys=list(provider.eq)+[o['key'] for sides in provider.options.values() for opts in sides.values() for o in opts]
    quotes=provider.quotes(keys)
    if step>=4:
        equity=quotes['NSE_EQ|DEMOC']
        equity.update(ltp=104,pct=4,high=104)
        price=[100,102,103][step-4]
        quotes['NSE_FO|SIM_GAMMACE']=dict(key='NSE_FO|SIM_GAMMACE',ltp=price,high=max(101,price),
            volume=200000,prev_close=90,pct=100*(price-90)/90,
            last_trade_ms=int(now.timestamp()*1000),quote_ms=int(now.timestamp()*1000),source='SYNTHETIC',
            bids=[{'price':price-.1,'qty':10000}],asks=[{'price':price+.2,'qty':10000}])
    frame=dict(timestamp=now.isoformat(),synthetic=True,quotes=quotes)
    if step==0:frame.update(equities=provider.eq,options=provider.options)
    frames.append(frame)
out=Path(__file__).resolve().parents[1]/'examples/synthetic_session.jsonl'
out.write_text('\n'.join(json.dumps(f) for f in frames)+'\n',encoding='utf-8')
print(f'Wrote {len(frames)} SYNTHETIC frames to {out}')
