"""Research the immutable actual-feed PAPER ledger; no broker or live writes."""
from pathlib import Path
from datetime import datetime
from types import SimpleNamespace
from decimal import Decimal
import json
import sqlite3
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd

from v3_execution import D,fill,fees,stop_level,money

ROOT=Path('artifacts/quant_research_2026-11-10')
DB=ROOT/'live_snapshot.sqlite3'


def stats(df):
    win=df[df.net_pnl>0].net_pnl;loss=df[df.net_pnl<0].net_pnl
    return dict(n=len(df),net=round(df.net_pnl.sum(),2),gross=round(df.gross_pnl.sum(),2),
        fees=round(df.charges.sum(),2),win_rate=round(100*(df.net_pnl>0).mean(),2) if len(df) else None,
        mean=round(df.net_pnl.mean(),2) if len(df) else None,
        median=round(df.net_pnl.median(),2) if len(df) else None,
        avg_win=round(win.mean(),2) if len(win) else None,avg_loss=round(loss.mean(),2) if len(loss) else None,
        profit_factor=round(win.sum()/-loss.sum(),3) if len(loss) else None,
        net_R_mean=round(df.net_R.mean(),4) if len(df) else None)


def main():
    db=sqlite3.connect('file:'+DB.as_posix()+'?mode=ro',uri=True);db.row_factory=sqlite3.Row
    sessions={r['day']:dict(r,configuration=json.loads(r['configuration'])) for r in db.execute("SELECT * FROM sessions WHERE mode='live'")}
    setups={(r['day'],r['underlying_key']):dict(r) for r in db.execute('SELECT * FROM setups')}
    fills={(r['trade_id'],r['side']):dict(r,quote=json.loads(r['quote_payload'])) for r in db.execute('SELECT * FROM fills')}
    gaps=[]
    for r in db.execute("SELECT day,happened_at,details FROM state_events WHERE event='DATA_GAP'"):
        v=json.loads(r['details']);gaps.append((v['from_at'],v['to_at']))
    observations={}
    for r in db.execute('SELECT day,instrument_key,payload FROM observations'):
        q=json.loads(r['payload']);observations.setdefault((r['day'],r['instrument_key']),[]).append(q)
    enriched=[]
    for raw in db.execute('SELECT * FROM trades ORDER BY day,entry_at'):
        t=dict(raw)
        if t['day'] not in sessions:continue
        if t['exit_at'] is None:continue
        cfg=SimpleNamespace(**sessions[t['day']]['configuration'])
        s=setups[(t['day'],t['underlying_key'])];q=fills[(t['id'],'buy')]['quote'];sell=fills[(t['id'],'sell')]['quote']
        for k in ['entry_price','exit_price','entry_fee','exit_fee','initial_sl','highest_premium','lowest_premium','trailing_sl','gross_pnl','net_pnl','mfe','mae','tick']:
            t[k]=float(t[k])
        bids=sorted([x for x in q['bids'] if x['price']>0 and x['qty']>0],key=lambda x:-x['price'])
        asks=sorted([x for x in q['asks'] if x['price']>0 and x['qty']>0],key=lambda x:x['price'])
        bid,ask=bids[0]['price'],asks[0]['price'];spread=ask-bid
        risk=(t['entry_price']-t['initial_sl'])*t['qty']
        sell_now=fill(q,t['qty'],'sell',t['tick'],cfg)
        friction=(D(t['entry_price'])-sell_now['price'])*t['qty']+D(t['entry_fee'])+sell_now['fee'] if sell_now else None
        when=datetime.fromisoformat(t['entry_at']);exit_when=datetime.fromisoformat(t['exit_at'])
        q_when=datetime.fromisoformat(s['qualified_at']);pull=datetime.fromisoformat(s['pullback_at'])
        pc=100*(float(s['qualification_price'])/float(s['previous_close'])-1)
        op=100*(float(s['qualification_price'])/float(s['session_open'])-1)
        direction=1 if t['kind']=='CE' else -1
        pull_depth=float(s['reference_high'])-float(s['pullback_price'])
        pull_ms=int(pull.timestamp()*1000)
        history=observations.get((t['day'],t['option_key']),[])
        detected=[o['quote_ms'] for o in history if o['last_trade_ms']==pull_ms and abs(float(o['ltp'])-float(s['pullback_price']))<1e-6 and o['quote_ms']>=s['qualification_ms']]
        detection_ms=min(detected) if detected else None
        pre=[o for o in history if o['last_trade_ms']>=pull_ms and o['quote_ms']<=q['quote_ms'] and (detection_ms is None or o['quote_ms']>=detection_ms)]
        actual_min=min([float(o['ltp']) for o in pre]+[float(s['pullback_price'])])
        actual_depth=float(s['reference_high'])-actual_min
        t.update(overnight=when.date()!=exit_when.date(),charges=t['entry_fee']+t['exit_fee'],
            risk_cash=risk,notional=t['entry_price']*t['qty'],net_R=t['net_pnl']/risk,
            return_pct=100*t['net_pnl']/(t['entry_price']*t['qty']),hold_seconds=(exit_when-when).total_seconds(),
            entry_minute=when.hour*60+when.minute,qualification_to_entry_s=(when-q_when).total_seconds(),
            pullback_to_entry_s=(when-pull).total_seconds(),qualification_reference=s['qualification_reference'],
            observed_pullback_to_entry_s=(q['quote_ms']-detection_ms)/1000 if detection_ms is not None else None,
            signed_pc=direction*pc,signed_open=direction*op,opposed_open=direction*op<=0,
            spread=spread,spread_pct=100*spread/((bid+ask)/2),spread_R=spread*t['qty']/risk,
            friction_cash=float(friction) if friction is not None else None,
            friction_R=float(friction)/risk if friction is not None else None,
            top_bid_lots=bids[0]['qty']/t['qty'],top_ask_lots=asks[0]['qty']/t['qty'],
            all_bid_lots=sum(x['qty'] for x in bids)/t['qty'],all_ask_lots=sum(x['qty'] for x in asks)/t['qty'],
            entry_print_age_s=(q['quote_ms']-q['last_trade_ms'])/1000,
            quote_source=q['source'],pullback_depth=pull_depth,pullback_ticks=pull_depth/t['tick'],
            pullback_spreads=pull_depth/spread if spread>0 else None,
            pullback_pct=100*pull_depth/float(s['reference_high']),
            actual_pullback_pct=100*actual_depth/float(s['reference_high']),actual_pullback_spreads=actual_depth/spread if spread>0 else None,
            preentry_observations=len(pre),
            high_overshoot_pct=100*(q['ltp']/float(s['reference_high'])-1),
            mfe_pct=100*t['mfe']/t['entry_price'],mae_pct=100*t['mae']/t['entry_price'],
            recorded_worker_gap=any(t['entry_at']<end and t['exit_at']>start for start,end in gaps))
        enriched.append(t)
    df=pd.DataFrame(enriched)
    df['cohort']=np.where(df.overnight,'OVERNIGHT_SAFETY',np.where(df.recorded_worker_gap,'SAME_DAY_WITH_WORKER_GAP','SAME_DAY_NO_WORKER_GAP'))
    df.to_csv(ROOT/'trade_diagnostics.csv',index=False)
    groups={}
    for name in ['day','kind','cohort','qualification_reference','opposed_open','exit_reason']:
        groups[name]={str(key):stats(frame) for key,frame in df.groupby(name)}
    same=df[~df.overnight].copy();clean=df[df.cohort=='SAME_DAY_NO_WORKER_GAP'].copy()
    bins={'spread_pct':[0,.25,.5,1,2,100], 'friction_R':[0,.1,.2,.3,.5,10],
          'pullback_spreads':[0,.5,1,2,5,10000], 'pullback_pct':[0,.1,.25,.5,1,100],
          'pullback_to_entry_s':[0,1,5,15,30,60,300,100000],
          'entry_print_age_s':[-1,.5,2,5,15,31], 'hold_seconds':[0,10,30,60,300,900,100000],
          'entry_minute':[0,585,630,720,810,870,916], 'entry_price':[0,5,10,25,50,100,10000],
          'risk_cash':[0,500,1000,1500,2000,100000]}
    for name,edges in bins.items():
        same['bucket']=pd.cut(same[name],bins=edges,include_lowest=True)
        groups['same_day_'+name]={str(k):stats(f) for k,f in same.groupby('bucket',observed=True)}
    policies={
        'baseline':pd.Series(True,index=same.index),
        'spread_le_0.5pct':same.spread_pct<=.5,
        'spread_le_1pct':same.spread_pct<=1,
        'friction_le_0.2R':same.friction_R<=.2,
        'friction_le_0.3R':same.friction_R<=.3,
        'pullback_ge_1_entry_spread':same.pullback_spreads>=1,
        'pullback_ge_2_entry_spreads':same.pullback_spreads>=2,
        'pullback_ge_0.5pct':same.pullback_pct>=.5,
        'actual_pullback_ge_0.5pct':same.actual_pullback_pct>=.5,
        'actual_pullback_ge_1pct':same.actual_pullback_pct>=1,
        'actual_pullback_ge_1_entry_spread':same.actual_pullback_spreads>=1,
        'actual_pullback_ge_2_entry_spreads':same.actual_pullback_spreads>=2,
        'actual_pullback_ge_0.5pct_and_age_15s':(same.actual_pullback_pct>=.5)&(same.pullback_to_entry_s>=15),
        'actual_pullback_ge_0.5pct_and_observed_wait_15s':(same.actual_pullback_pct>=.5)&(same.observed_pullback_to_entry_s>=15),
        'pullback_age_ge_15s':same.pullback_to_entry_s>=15,
        'pullback_age_ge_30s':same.pullback_to_entry_s>=30,
        'both_references_directionally_positive':~same.opposed_open & (same.signed_pc>0),
        'both_references_ge_3pct':(same.signed_open>=3-1e-8)&(same.signed_pc>=3-1e-8),
        'entry_after_0930':same.entry_minute>=570,
        'entry_after_0945':same.entry_minute>=585,
        'entry_before_1430':same.entry_minute<870,
        'risk_cash_le_1500':same.risk_cash<=1500,
    }
    policy_results={}
    for name,mask in policies.items():
        selected=same[mask]
        policy_results[name]=dict(stats=stats(selected),by_day={str(k):stats(f) for k,f in selected.groupby('day')},
                                   excluded=stats(same[~mask]))
    winners=same[same.net_pnl>0];losers=same[same.net_pnl<0]
    concentration={str(n):dict(top_net=round(same.nlargest(n,'net_pnl').net_pnl.sum(),2),net_without=round(same.drop(same.nlargest(n,'net_pnl').index).net_pnl.sum(),2)) for n in [1,3,5,10]}
    summary=dict(all=stats(df),same_day=stats(same),same_day_no_worker_gap=stats(clean),groups=groups,
        policies=policy_results,concentration=concentration,
        distributions=same[['hold_seconds','spread_pct','friction_R','risk_cash','pullback_ticks','pullback_spreads','pullback_pct','pullback_to_entry_s','mfe_pct','entry_print_age_s']].describe(percentiles=[.1,.25,.5,.75,.9,.95]).to_dict(),
        losses_gross_positive=int(((same.net_pnl<0)&(same.gross_pnl>0)).sum()),
        losers_mfe_ge_3pct=int((losers.mfe_pct>=3).sum()),losers_mfe_ge_5pct=int((losers.mfe_pct>=5).sum()),
        losers_mfe_ge_8pct=int((losers.mfe_pct>=8).sum()),losers=int(len(losers)),
        losers_no_positive_mfe=int((losers.mfe_pct<=0).sum()),
        losses_beyond_1R=int((same.net_R<-1).sum()),losses_beyond_1_5R=int((same.net_R<-1.5).sum()),
        all_sources=df.quote_source.value_counts().to_dict(),days=len(sessions),sessions=[dict(day=k,started_at=v['started_at']) for k,v in sessions.items()])
    (ROOT/'analysis.json').write_text(json.dumps(summary,indent=2,default=str,allow_nan=False))
    print(json.dumps({k:v for k,v in summary.items() if k not in ['policies','distributions','groups']},default=str),flush=True)
    for name,value in policy_results.items():print('POLICY',name,json.dumps(value['stats']),flush=True)
    print('COHORTS',json.dumps(groups['cohort']),flush=True)
    print('SIDES',json.dumps({str(k):stats(f) for k,f in same.groupby('kind')}),flush=True)
    print('MICRO',json.dumps({k:groups['same_day_'+k] for k in ['friction_R','pullback_pct','entry_minute']}),flush=True)


if __name__=='__main__':main()
