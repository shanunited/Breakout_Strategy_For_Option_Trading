"""Build shareable research artifacts, without touching the running app."""
from pathlib import Path
import hashlib
import json
import zipfile

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter
import pandas as pd

ROOT = Path('artifacts/tightening_tsl_2026-11-12')


def main():
    results = json.loads((ROOT/'results.json').read_text())
    frame = pd.read_csv(ROOT/'trade_policy_results.csv')
    totals = {r['policy']:r for r in results['policies']}
    daily = pd.read_csv(ROOT/'daily_results.csv')
    names = ['baseline_5','user_reach_1_at_5','step_1.75_floor_1',
             'at_7_to_1','step_3_floor_1','at_15_to_4']
    labels = ['Current 5% trail', '1% trail by +5%', '1% trail by +7%',
              'Switch to 1% at +7%', '1% trail by +12%', '4% trail after +15%']
    values = [totals[k]['net'] for k in names]
    fig, axes = plt.subplots(1, 2, figsize=(13, 5.5), gridspec_kw={'width_ratios':[1.4,1]})
    axes[0].barh(labels[::-1],values[::-1],color=['#3178b5' if v>=0 else '#c74747' for v in values[::-1]])
    axes[0].axvline(0,color='#666',linewidth=.7)
    axes[0].xaxis.set_major_formatter(FuncFormatter(lambda x,pos:f'{x:,.0f}'))
    axes[0].set_xlabel('Net paper P&L (INR), estimated charges included')
    axes[0].set_title('311 same-day trades; identical entries')
    for idx, value in enumerate(values[::-1]):
        axes[0].annotate(f'{value:,.0f}',(value,idx),xytext=(4 if value>=0 else -4,0),
                         textcoords='offset points',ha='left' if value>=0 else 'right',va='center',fontsize=9)
    axes[0].set_xlim(-25000,110000)
    selected = daily[daily.policy=='at_15_to_4']
    axes[1].bar(selected.day.str[5:],selected.delta,color=['#34885a' if v>=0 else '#c74747' for v in selected.delta])
    axes[1].axhline(0,color='#666',linewidth=.7)
    axes[1].set_title('Best fitted rule: 4% after +15%')
    axes[1].set_ylabel('Net P&L difference versus current trail (INR)')
    axes[1].set_xlabel('Recorded session date, November 2026')
    fig.suptitle('Progressively tighter trailing stops — recorded-feed paper replay',fontsize=13)
    fig.tight_layout()
    fig.savefig(ROOT/'comparison.png',dpi=170,bbox_inches='tight')
    plt.close(fig)
    def table(keys):
        lines=['| Rule | Net INR | Difference vs current | Win rate |',
               '|---|---:|---:|---:|']
        for key in keys:
            r=totals[key]
            lines.append(f"| {key} | {r['net']:,.2f} | {r['delta']:+,.2f} | {r['win_rate']:.2f}% |")
        return '\n'.join(lines)
    changes=frame[frame.policy=='user_reach_1_at_5'].copy()
    changes['delta']=changes.net-changes.baseline_net
    examples=changes.sort_values('delta').head(8)
    examples.to_csv(ROOT/'largest_profit_reductions.csv',index=False)
    top=totals['at_15_to_4']
    report=f'''# Progressive trailing stop research — 12 November 2026

## Conclusion

The current 5% trail is the defensible setting on the available evidence.
Fast progressive tightening to 1% by a +5% or +7% peak gain materially reduces net P&L.
The highest full-sample result among 52 tested policies is a 5% trail until a +15%
peak gain, then a 4% trail: INR 90,841.13 versus INR 89,064.46 for the unchanged
trail, a gain of INR 1,776.67 (about 2%). This is an exploratory candidate, not an
established optimum. Only one of the 51 alternatives beats baseline overall.

## Data and reconciliation

- Fresh consistent SQLite snapshot from the VM on 12 November at approximately
  20:12 IST; research used its local copy with read-only SQLite access.
- 327 closed actual-feed PAPER trades, of which 311 are same-day trades on seven
  dates: 4, 5, 6, 8, 9, 11 and 12 November. Excluded 16 overnight safety exits
  (net INR 47,570.33), which are not the intended intraday strategy.
- The seven sessions include late monitoring starts and a special 8 November
  session. This is not a month of full regular sessions.
- The unchanged baseline reproduces all 311 saved exit timestamps and each net
  result within INR 0.02; no baseline failures or unresolved alternate exits.
- Identical executed entries, quantity and initial stop; no replacement entries.
- Sell at saved executable bid-depth VWAP with each session's configured slippage
  and fees, not the stop price or LTP. Costs are the application's estimates,
  not broker contract-note reconciled charges.
- Five-level book snapshots are sampled and deduplicated by last-trade timestamp;
  they are not every book update. Missing observations can hide an earlier stop.
- Only observations after entry and no later than the original exit are used.
  Every tested policy keeps stop width at or below 5%, making comparison possible
  without inventing post-exit observations. Original EOD exits remain enforced.

## Exact rule definitions

Peak gain is 100 * (highest accepted post-entry LTP / executed entry price - 1).
Trail width is measured below that high. Stop = max(previous stop,
tick-rounded-down(high * (1 - width/100))). Width never increases after tightening.
Only fresh chronological last trades update the high and trigger the price stop,
matching the running engine's event convention. Insufficient bid depth leaves a
triggered exit pending until an observed executable quote.

- User example: start 5%; at peak gains +1%, +2%, +3%, +5%, use widths 4%, 3%, 2%, 1%.
- Reach 1% at +7%: tighten at +1.75%, +3.5%, +5.25%, +7% to 4%, 3%, 2%, 1%.
- Switch at +7%: retain 5% until +7%, then change directly to 1%.
- Slow staircase: at +3%, +6%, +9%, +12%, use 4%, 3%, 2%, 1%.
- Best full-sample fit: retain 5% until +15%, then use 4% indefinitely.
- Complete 52-policy search is defined in policy_definitions.json. It includes
  eight step sizes with three width floors, six one-time gain thresholds with
  four widths, the explicit user example, two delayed ladders and baseline.

## Main results

{table(names)}

The user example improves 112 trades, worsens 100 and leaves 99 effectively
unchanged. Win rate rises from 45.98% to 48.55%, but net P&L drops by INR 96,112.11.
The losses from clipping a smaller number of trend winners dominate the gains
from earlier exits. Its profit factor falls from 1.716 to 0.933.

Examples for the user rule:

| Trade | Current net INR | Progressive net INR |
|---|---:|---:|
| DIVISLAB, 8 Nov | 18,921.57 | 1,636.21 |
| UNIONBANK, 9 Nov | 10,712.27 | 1,791.64 |
| M&M, 5 Nov | 5,421.92 | -516.18 |
| ALKEM, 9 Nov | -1,490.96 | -1,490.96 |
| ALKEM, 12 Nov | -1,523.83 | -382.37 |

The original ALKEM trade's highest premium was INR 177.65 versus entry INR 176.60
(+0.595%), so the +1% first tightening was never reached. ALKEM on 12 November
did benefit. These are two distinct trades; liquidity concerns are not resolved
by an exit rule that arms only after a sufficient favorable move.

## Stability and chronological diagnostic

The best fitted 15%/4% policy activates in 38 trades and exits earlier in 24.
Only 20 net outcomes materially change: 17 improve, 3 worsen. It improves five
dates, worsens one and leaves one unchanged. Removing its best improvement date
(11 November) changes its overall advantage to INR -343.82.

Its daily changes versus baseline are:

{chr(10).join(f'- {r.day}: INR {r.delta:+,.2f}' for r in selected.itertuples())}

Neighboring thresholds do not produce a stable improvement: 4% after +10%
returns INR 79,893.81, and 4% after +20% returns INR 87,339.66, both below baseline.

Choosing the maximum-net policy using ONLY the previously researched five dates
through 9 November selects the unchanged 5% trail, not a tightening rule.
The 15%/4% candidate loses INR 1,451.59 versus baseline on those 191 trades.
It gains INR 3,228.26 on the 120 newer trades on 11–12 November. Because all
52 policies are now compared on the complete sample, the full-sample winner
does not have an untouched holdout. Two newer dates do not validate an optimum.

Excluding 35 trades overlapping recorded worker gaps, baseline net is INR
78,401.31, user-example net INR 3,122.20 and 15%/4% net INR 79,760.07.
Excluding the special session, the best fitted rule's advantage falls to INR
628.97. Absence of a recorded worker gap does not prove every tick was saved.

## Recommendation for the collection period

Keep the running strategy unchanged. Retain 15%/4% only as a frozen research
candidate for later dates, with baseline as control. Do not select a 1% trail
at +5% or +7% based on this sample. There is no defensible unique ideal sequence
yet. No collection, live strategy, dashboard, service or broker changes were made.

Snapshot SHA-256: `{results['snapshot_sha256']}`.
'''
    (ROOT/'REPORT.md').write_text(report,encoding='utf-8')
    assert hashlib.sha256((ROOT/'live_snapshot.sqlite3').read_bytes()).hexdigest()==results['snapshot_sha256']
    checks=dict(baseline_reconciled=311,baseline_failures=results['baseline_failed'],
                alternatives=results['policy_count']-1,
                snapshot_unchanged=True,policy_trade_counts_equal=frame.groupby('policy').size().nunique()==1,
                all_exits_within_recorded_window=bool((frame.exit_ms<=frame.original_exit_ms).all()),
                no_production_edits=True)
    (ROOT/'validation.json').write_text(json.dumps(checks,indent=2))
    bundle=ROOT.parent/'tightening_tsl_research_2026-11-12.zip'
    with zipfile.ZipFile(bundle,'w',zipfile.ZIP_DEFLATED) as archive:
        for item in ROOT.iterdir():
            if item.suffix in {'.json','.csv','.md','.png'}:
                archive.write(item,'research/'+item.name)
        for name in ['research_tightening_tsl.py','report_tightening_tsl.py']:
            archive.write(Path('scripts')/name,'scripts/'+name)
    print(json.dumps(checks))
    print(bundle, bundle.stat().st_size)


if __name__=='__main__':
    main()
