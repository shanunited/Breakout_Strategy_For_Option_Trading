"""Distribution of recorded same-day paper exits; research artifacts only."""
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import csv
import hashlib
import json
import sqlite3

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

ROOT = Path('artifacts/tightening_tsl_2026-11-12')
OUT = ROOT/'return_distribution'


def main():
    OUT.mkdir(exist_ok=True)
    snapshot = ROOT/'live_snapshot.sqlite3'
    before = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    db = sqlite3.connect(snapshot.resolve().as_uri()+'?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    trades = []
    for r in db.execute('SELECT * FROM trades WHERE exit_at IS NOT NULL AND substr(exit_at,1,10)=day ORDER BY day,entry_at'):
        entry, exit_price = Decimal(r['entry_price']), Decimal(r['exit_price'])
        gross = (exit_price/entry-1)*100
        net = Decimal(r['net_pnl'])/(entry*r['qty'])*100
        trades.append(dict(id=r['id'],day=r['day'],symbol=r['symbol'],kind=r['kind'],
                           option_symbol=r['option_symbol'],qty=r['qty'],entry_at=r['entry_at'],
                           exit_at=r['exit_at'],entry_price=str(entry),exit_price=str(exit_price),
                           net_pnl=r['net_pnl'],gross_return_pct=str(gross),net_return_pct=str(net),
                           gross_bucket=int(gross.quantize(Decimal(1),rounding=ROUND_HALF_UP)),
                           net_bucket=int(net.quantize(Decimal(1),rounding=ROUND_HALF_UP))))
    db.close()
    gross_counts = Counter(t['gross_bucket'] for t in trades)
    net_counts = Counter(t['net_bucket'] for t in trades)
    lo, hi = min(min(gross_counts),min(net_counts)), max(max(gross_counts),max(net_counts))
    rows = [dict(return_pct=k,gross_trade_count=gross_counts[k],net_trade_count=net_counts[k],
                 gross_share_pct=round(100*gross_counts[k]/len(trades),2),
                 net_share_pct=round(100*net_counts[k]/len(trades),2)) for k in range(lo,hi+1)]
    for name, records in [('trade_return_buckets.csv',rows),('individual_trade_returns.csv',trades)]:
        with (OUT/name).open('w',newline='',encoding='utf-8') as handle:
            writer=csv.DictWriter(handle,fieldnames=list(records[0]))
            writer.writeheader();writer.writerows(records)
    assert sum(gross_counts.values())==sum(net_counts.values())==len(trades)==311
    fig, ax=plt.subplots(figsize=(13,5.5))
    x=[r['return_pct'] for r in rows]
    ax.bar([k-.2 for k in x],[gross_counts[k] for k in x],width=.4,label='Option price return, before charges',color='#3779b4')
    ax.bar([k+.2 for k in x],[net_counts[k] for k in x],width=.4,label='Return after estimated charges',color='#e8953f')
    ax.set(xlabel='Entry-to-exit return, rounded to nearest whole percentage',ylabel='Number of trades',
           title='311 recorded same-day paper trades — 4–12 November 2026')
    ax.axvline(0,color='#555',linewidth=.7)
    ax.set_xticks(list(range(-12,51,2)));ax.legend();fig.tight_layout()
    fig.savefig(OUT/'return_distribution.png',dpi=170);plt.close(fig)
    text='''# Recorded trade return distribution

311 closed same-day actual-feed PAPER trades on 4, 5, 6, 8, 9, 11 and 12 November 2026.
Uses the unchanged live 5% trailing strategy's recorded entries and exits, not the
alternative exit simulations. Excludes 16 overnight safety exits.

Gross option return = 100 × (exit price − entry price) / entry price.
Net return = 100 × net paper P&L / (entry price × quantity).
The denominator is option premium paid, not initial stop risk or account capital.
Fees use the app's estimated charges. Round nearest whole percentage, with exact
half values away from zero. Thus −4.6% maps to −5%, and +4.6% maps to +5%.
The 0% bucket includes small profits and losses, not just exact breakeven trades.
These are final exit returns, not every percentage touched while a trade was open.

| Rounded return | Trades before charges | Trades after estimated charges |
|---|---:|---:|
'''
    for r in rows:
        text+=f"| {r['return_pct']:+d}% | {r['gross_trade_count']} | {r['net_trade_count']} |\n"
    text+='| **Total** | **311** | **311** |\n'
    text+='\nReturns below −5% can occur because fills use the recorded available bid, and prices can gap through the stop.\n'
    (OUT/'REPORT.md').write_text(text,encoding='utf-8')
    assert hashlib.sha256(snapshot.read_bytes()).hexdigest()==before
    (OUT/'validation.json').write_text(json.dumps(dict(n=len(trades),gross_counts_sum=sum(gross_counts.values()),
        net_counts_sum=sum(net_counts.values()),snapshot_sha256=before,snapshot_unchanged=True,
        rounding='ROUND_HALF_UP',all_integer_buckets_included=[lo,hi]),indent=2))
    print(json.dumps(dict(trades=len(trades),gross_counts=sorted(gross_counts.items()),
                          net_counts=sorted(net_counts.items()))))


if __name__=='__main__':main()
