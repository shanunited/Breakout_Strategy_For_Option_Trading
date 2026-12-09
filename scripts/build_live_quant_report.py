"""Build reproducible research artifacts from the immutable ledger snapshot."""
from pathlib import Path
import hashlib
import json
import sys
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from scripts.analyse_live_quant import stats

ROOT=Path('artifacts/quant_research_2026-11-10')
analysis=json.loads((ROOT/'analysis.json').read_text())
exits=json.loads((ROOT/'exit_replay_summary.json').read_text())
df=pd.read_csv(ROOT/'trade_diagnostics.csv');same=df[~df.overnight]
keep=(same.entry_print_age_s<=1)&(same.actual_pullback_pct>=.5)&(same.observed_pullback_to_entry_s>=15)
candidate=same[keep];skipped=same[~keep]
assert len(same)==191 and exits['baseline_reproduced']==191 and not exits['baseline_failed']
assert round(df.net_pnl.sum(),2)==99777.47
assert round(same.net_pnl.sum(),2)==52207.14
assert round(candidate.net_pnl.sum(),2)==56319.87
byday=[]
for day,part in same.groupby('day'):
    selected=candidate[candidate.day==day]
    byday.append(dict(day=day,baseline_n=len(part),baseline_net=round(part.net_pnl.sum(),2),
                      candidate_n=len(selected),candidate_net=round(selected.net_pnl.sum(),2),
                      delta=round(selected.net_pnl.sum()-part.net_pnl.sum(),2)))
summary=dict(rule='Entry print age <=1 second; maximum observed pullback >=0.5%; observed pullback-to-retest wait >=15 seconds',
    baseline=stats(same),candidate=stats(candidate),skipped=stats(skipped),by_day=byday,
    same_day_no_recorded_worker_gap=stats(candidate[~candidate.recorded_worker_gap]),
    excluding_special_session=stats(candidate[candidate.day!='2026-11-08']),
    retrospective_not_out_of_sample=True,
    interpretation='Skip rejected recorded entries and take no replacement in that stock/day. Retained entries/exits unchanged.',
    fixed_trade_additional_slippage_stress={label:{str(n):round(frame.net_pnl.sum()-2*n*(frame.tick*frame.qty).sum(),2) for n in [0,1,2,3]}
                                          for label,frame in [('baseline',same),('candidate',candidate)]})
(ROOT/'candidate_entry_summary.json').write_text(json.dumps(summary,indent=2,default=lambda x:x.item()))
candidate.to_csv(ROOT/'candidate_retained_entries.csv',index=False);skipped.to_csv(ROOT/'candidate_skipped_entries.csv',index=False)
pd.DataFrame(byday).to_csv(ROOT/'daily_candidate_comparison.csv',index=False)
plt.rcParams.update({'font.size':10,'axes.spines.top':False,'axes.spines.right':False})
fig,axes=plt.subplots(1,2,figsize=(14,5.3),layout='constrained')
labels=['5% trail (recorded)','4% trail','3% trail','Cost break-even after +3%','5-min no-progress exit','+10% profit cap']
keys=['baseline_net','trail_4pct','trail_3pct','breakeven_after_3pct','time_5min_no_3pct_progress','target_10pct']
vals=[exits['policies'][k]['net']/1000 for k in keys]
axes[0].barh(labels,vals,color=['#16846c' if i==0 else '#be4444' if v<0 else '#5e81b5' for i,v in enumerate(vals)])
axes[0].invert_yaxis();axes[0].axvline(0,color='#555',lw=.8);axes[0].set_xlabel("Net P&L, INR thousands")
axes[0].set_title('Earlier-exit replays on saved executable books')
for i,v in enumerate(vals):axes[0].text(v+(1 if v>=0 else -1),i,f'{v:,.1f}',va='center',ha='left' if v>=0 else 'right')
axes[0].set_xlim(min(vals)-10,max(vals)+11)
x=np.arange(len(byday));base=[v['baseline_net']/1000 for v in byday];cand=[v['candidate_net']/1000 for v in byday]
axes[1].bar(x-.18,base,.36,label='Recorded same-session trades',color='#5e81b5')
axes[1].bar(x+.18,cand,.36,label='Entry-filter cohort',color='#16846c')
axes[1].set_xticks(x,[v['day'][5:]+(' *' if v['day']=='2026-11-08' else '') for v in byday])
axes[1].set_ylabel('Net P&L, INR thousands');axes[1].axhline(0,color='#555',lw=.8)
axes[1].set_title('Candidate helps on 3 of 5 dates; still exploratory');axes[1].legend(fontsize=8)
fig.suptitle('Live-paper research: preserve the winning tail, investigate entry quality',fontsize=14)
fig.supxlabel('191 same-session trades, 4–9 Nov 2026. * Special session. Retrospective models; no future profitability claim.',fontsize=9)
fig.savefig(ROOT/'research_comparison.png',dpi=180)
print('Plot and candidate artifacts written',flush=True)
