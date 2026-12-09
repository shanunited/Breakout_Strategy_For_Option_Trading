"""Deterministic synthetic market paths; never claimed to be actual Upstox data."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from datetime import datetime,timedelta
from decimal import Decimal
import json
from settings import IST


def generate(path,day=None):
    start=day or datetime(2026,11,3,9,15,1,tzinfo=IST)
    cases={
        'SYN_IMMEDIATE':([95,85,95,105,125,140,138,133,130,140],1500,'.05','CE'),
        'SYN_CONTINUE':([95,100,90,100,110,108,104.5,110,100,110],500,'.05','CE'),
        'SYN_GRADUAL':([900,900,900,70,74,71,74,90,85,90],750,'.05','CE'),
        'SYN_PUT':([66,58,66,70,80,76,80,70,80,75],1000,'.05','PE'),
        'SYN_LOW':([1.1,1.09,1.1,1.2,1.3,1.4,1.35,1.33,1.4,1.3],10000,'.01','CE'),
        'SYN_SIDEWAYS':([100,90,100,110,90,100,110,90,100,110],150,'.05','CE'),
        'SYN_WHIPSAW':([100,90,100,94,100,90,100,94,100,90],1000,'.05','CE'),
        'SYN_DATA_GAP':([100,90,100,None,None,90,100,110,90,100],500,'.05','CE'),
        'SYN_EOD':([100,90,100,101,102,103,104,105,105,106],750,'.05','CE')}
    equities={f'NSE_EQ|{name}':name for name in cases};options={}
    for name,(prices,lot,tick,kind) in cases.items():
        stock=f'NSE_EQ|{name}'
        options[stock]={kind:[dict(key=f'NSE_FO|{name}{kind}',symbol=f'{name} 100 {kind} SYNTHETIC',
            underlying_key=stock,strike=100,expiry=(start+timedelta(days=30)).date().isoformat(),lot=lot,tick=float(tick),type=kind,weekly=False)]}
    records=[]
    for step in range(12):
        now=start+timedelta(seconds=step*10) if step<10 else start.replace(hour=15,minute=20 if step==10 else 30,second=0)
        ms=int(now.timestamp()*1000);session_ms=int(start.replace(hour=0,minute=0,second=0).timestamp()*1000)
        quotes={}
        for name,(prices,lot,tick,kind) in cases.items():
            spot=97 if kind=='PE' else (100 if name=='SYN_SIDEWAYS' else min(103,100+step) if name=='SYN_GRADUAL' else 103)
            opening=97 if kind=='PE' else 100 if name in {'SYN_GRADUAL','SYN_SIDEWAYS'} else 103
            def q(key,price):
                p=Decimal(str(price));t=Decimal(tick)
                return dict(key=key,ltp=float(p),prev_close=100,open=opening,high=9999,
                    session_ms=session_ms,last_trade_ms=ms,quote_ms=ms,volume=100000,source='SYNTHETIC_REPLAY',
                    bids=[dict(price=float(p-t),qty=lot)],asks=[dict(price=float(p),qty=lot)])
            quotes[f'NSE_EQ|{name}']=q(f'NSE_EQ|{name}',spot)
            premium=prices[min(step,len(prices)-1)]
            if premium is not None:quotes[f'NSE_FO|{name}{kind}']=q(f'NSE_FO|{name}{kind}',premium)
        record=dict(timestamp=now.isoformat(),synthetic=True,quotes=quotes)
        if step==0:record.update(equities=equities,options=options)
        records.append(record)
    Path(path).parent.mkdir(parents=True,exist_ok=True)
    Path(path).write_text('\n'.join(json.dumps(r,allow_nan=False) for r in records)+'\n',encoding='utf-8')
    return path


if __name__=='__main__':print('Wrote explicitly SYNTHETIC fixture:',generate('examples/v3_synthetic_session.jsonl'))
