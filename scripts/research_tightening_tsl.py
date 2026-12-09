"""Research only: fixed-entry, recorded-depth, progressively tighter stop replay.

Reads an immutable snapshot; writes research artifacts only. No live configuration,
database, dashboard or broker changes. Stops are never wider than original 5%,
so observations beyond the original exit are unnecessary for these comparisons.
"""
from pathlib import Path
from types import SimpleNamespace
from decimal import Decimal
import gzip
import hashlib
import json
import shutil
import sqlite3
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from v3_execution import D, fill, money, tick_round

ROOT = Path('artifacts/tightening_tsl_2026-11-12')


def policies():
    out = {'baseline_5': []}
    # Thresholds are gain from executed entry; width is percentage below high.
    out['user_reach_1_at_5'] = [(1, 4), (2, 3), (3, 2), (5, 1)]
    for step in [1, 1.5, 1.75, 2, 2.5, 3, 4, 5]:
        for floor in [1, 2, 3]:
            name = f'step_{step:g}_floor_{floor}'
            out[name] = [(step * i, 5 - i) for i in range(1, 6 - floor)]
    for trigger in [3, 5, 7, 10, 15, 20]:
        for width in [1, 2, 3, 4]:
            out[f'at_{trigger}_to_{width}'] = [(trigger, width)]
    out['delayed_3_5_7_10'] = [(3, 4), (5, 3), (7, 2), (10, 1)]
    out['delayed_5_10_15_20'] = [(5, 4), (10, 3), (15, 2), (20, 1)]
    return out


def prepare(t, quotes, entry_book, config):
    last_premium = entry_book['last_trade_ms']
    last_quote = t['entry_ms']
    previous_ltp = D(entry_book['ltp'])
    high = D(t['entry_price'])
    tick = D(t['tick'])
    prepared = []
    for q in quotes:
        when, premium_ms, ltp = q['quote_ms'], q['last_trade_ms'], D(q['ltp'])
        if when <= last_quote or premium_ms < last_premium:
            continue
        if premium_ms == last_premium and ltp != previous_ltp:
            continue
        # Same recorded-feed age convention as previous independently reconciled
        # exit research. Actual receive time was not recorded, so do not invent it.
        if not -2 <= (when - premium_ms) / 1000 <= config.max_quote_age:
            continue
        if abs(ltp - tick_round(ltp, tick)) > tick * D('.000001'):
            continue
        new = premium_ms > last_premium and premium_ms > t['entry_ms']
        if new:
            high = max(high, ltp)
        execution = fill(q, t['qty'], 'sell', tick, config)
        prepared.append((when, ltp, high, new, execution))
        previous_ltp, last_quote = ltp, when
        last_premium = max(last_premium, premium_ms)
    return prepared


def simulate(t, path, schedule):
    entry, tick = D(t['entry_price']), D(t['tick'])
    thresholds = [(entry * (1 + D(g) / 100), D(w)) for g, w in schedule]
    stop, pending, width = D(t['initial_sl']), False, D(5)
    armed = False
    for when, ltp, high, new, execution in path:
        if new:
            for threshold, next_width in thresholds:
                if high >= threshold:
                    width = min(width, next_width)
                    armed = True
            stop = max(stop, tick, tick_round(high * (1 - width / 100), tick))
            if ltp <= stop:
                pending = True
        if t['exit_reason'] == 'EOD_EXIT' and when == t['exit_ms']:
            pending = True
        if pending and execution:
            net = money((execution['price'] - entry) * t['qty'] - D(t['entry_fee']) - execution['fee'])
            return dict(net=float(net), exit_ms=when, exit_price=float(execution['price']),
                        final_width=float(width), activated=armed,
                        earlier=when < t['exit_ms'], stop=float(stop))
    return None


def summary(frame):
    profits = frame.net[frame.net > 0].sum()
    losses = -frame.net[frame.net < 0].sum()
    delta = frame.net - frame.baseline_net
    return dict(n=len(frame), net=round(frame.net.sum(), 2),
                delta=round(delta.sum(), 2), win_rate=round(100 * (frame.net > 0).mean(), 2),
                profit_factor=round(profits / losses, 3) if losses else None,
                mean=round(frame.net.mean(), 2), median=round(frame.net.median(), 2),
                earlier=int(frame.earlier.sum()), activated=int(frame.activated.sum()),
                improved=int((delta > .02).sum()), worsened=int((delta < -.02).sum()),
                unchanged=int((abs(delta) <= .02).sum()))


def main():
    ROOT.mkdir(exist_ok=True)
    dbpath = ROOT / 'live_snapshot.sqlite3'
    if not dbpath.exists():
        with gzip.open(ROOT / 'live_snapshot.sqlite3.gz', 'rb') as source, dbpath.open('wb') as dest:
            shutil.copyfileobj(source, dest)
    digest = hashlib.sha256(dbpath.read_bytes()).hexdigest()
    db = sqlite3.connect(dbpath.resolve().as_uri() + '?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    assert db.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
    cfg = {r['day']: SimpleNamespace(**json.loads(r['configuration']))
           for r in db.execute("SELECT * FROM sessions WHERE mode='live'")}
    books = {(r['trade_id'], r['side']): json.loads(r['quote_payload'])
             for r in db.execute('SELECT * FROM fills')}
    observations = {}
    for r in db.execute('SELECT day,instrument_key,payload FROM observations'):
        observations.setdefault((r['day'], r['instrument_key']), []).append(json.loads(r['payload']))
    gaps = []
    for r in db.execute("SELECT details FROM state_events WHERE event='DATA_GAP'"):
        v = json.loads(r[0]); gaps.append((v['from_at'], v['to_at']))
    schedules = policies()
    (ROOT / 'policy_definitions.json').write_text(json.dumps(schedules, indent=2))
    rows, excluded, failed = [], [], []
    for raw in db.execute('SELECT * FROM trades ORDER BY day,entry_at'):
        t = dict(raw)
        if not t['exit_at'] or t['day'] != t['exit_at'][:10]:
            excluded.append(dict(id=t['id'], day=t['day'], symbol=t['symbol'],
                                 reason='open' if not t['exit_at'] else 'overnight', net=t['net_pnl']))
            continue
        if t['day'] not in cfg:
            raise RuntimeError('Non-live session in snapshot')
        quotes = {q['quote_ms']: q for q in observations.get((t['day'], t['option_key']), [])
                  if t['entry_ms'] < q['quote_ms'] <= t['exit_ms']}
        quotes[t['exit_ms']] = books[(t['id'], 'sell')]
        path = prepare(t, [quotes[k] for k in sorted(quotes)], books[(t['id'], 'buy')], cfg[t['day']])
        base = simulate(t, path, [])
        if not base or abs(base['net'] - float(t['net_pnl'])) > .02 or base['exit_ms'] != t['exit_ms']:
            failed.append(dict(id=t['id'], symbol=t['symbol'], day=t['day'],
                               recorded_net=t['net_pnl'], baseline=base))
            continue
        for name, schedule in schedules.items():
            outcome = simulate(t, path, schedule)
            if outcome is None:
                raise RuntimeError(f'Unresolved tighter policy: {t["id"]} {name}')
            assert outcome['exit_ms'] <= t['exit_ms']
            rows.append(dict(id=t['id'], day=t['day'], symbol=t['symbol'], kind=t['kind'],
                             policy=name, baseline_net=float(t['net_pnl']),
                             entry_price=float(t['entry_price']), entry_ms=t['entry_ms'],
                             original_exit_ms=t['exit_ms'], quote_count=len(path),
                             worker_gap=any(t['entry_at'] < b and t['exit_at'] > a for a, b in gaps),
                             **outcome))
    frame = pd.DataFrame(rows)
    assert len(frame) and frame.groupby('policy').size().nunique() == 1
    frame.to_csv(ROOT / 'trade_policy_results.csv', index=False)
    # Old research had already inspected data through Nov 9. Pick the training
    # winner using ONLY those dates, before examining Nov 11/12 performance.
    train = frame[frame.day <= '2026-11-09']
    validation = frame[frame.day > '2026-11-09']
    train_rank = train.groupby('policy').net.sum().sort_values(ascending=False)
    selected = str(train_rank.index[0])
    totals, daily = [], []
    for name, group in frame.groupby('policy'):
        s = dict(policy=name, **summary(group))
        for label, subset in [('development', train), ('new_dates', validation),
                              ('no_worker_gap', frame[~frame.worker_gap]),
                              ('without_special_nov8', frame[frame.day != '2026-11-08'])]:
            part = subset[subset.policy == name]
            s[label] = summary(part) if len(part) else None
        delta_by_day = group.assign(delta=group.net-group.baseline_net).groupby('day').delta.sum()
        s['days_better'] = int((delta_by_day > .02).sum())
        s['days_worse'] = int((delta_by_day < -.02).sum())
        s['without_best_improvement_day_delta'] = round(delta_by_day.sum()-delta_by_day.max(), 2)
        totals.append(s)
        for day, part in group.groupby('day'):
            daily.append(dict(policy=name, day=day, **summary(part)))
    totals.sort(key=lambda x: x['net'], reverse=True)
    pd.json_normalize(totals).to_csv(ROOT / 'policy_summary.csv', index=False)
    pd.DataFrame(daily).to_csv(ROOT / 'daily_results.csv', index=False)
    results = dict(snapshot_sha256=digest, policy_count=len(schedules),
                   closed_same_day_compared=int(frame[frame.policy=='baseline_5'].shape[0]),
                   dates=sorted(frame.day.unique()), excluded=excluded, baseline_failed=failed,
                   development_dates=sorted(train.day.unique()), new_dates=sorted(validation.day.unique()),
                   selected_on_old_dates_only=selected, policies=totals,
                   caveats=['Actual-feed PAPER trades, not broker executions',
                            'Fixed entries; no re-entry after alternative exit',
                            'Sampled and last-trade-deduplicated books, not complete tick/order-book history',
                            'No invented fills at stop price; use saved executable bid depth and session fees',
                            'Missing observations may hide an earlier stop trigger',
                            'Development dates previously inspected; newer dates provide only a small diagnostic',
                            'No production code, strategy, dashboard or running services changed'])
    (ROOT / 'results.json').write_text(json.dumps(results, indent=2))
    for name in ['baseline_5', 'user_reach_1_at_5', 'step_1.75_floor_1', 'at_7_to_1', selected, totals[0]['policy']]:
        found = next(v for v in totals if v['policy']==name)
        print(json.dumps(found), flush=True)
    print(json.dumps({k:v for k,v in results.items() if k not in ['policies','excluded']}), flush=True)


if __name__ == '__main__':
    main()
