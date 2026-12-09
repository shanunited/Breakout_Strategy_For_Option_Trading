"""Real-candle V3 research; isolated from live ledgers and broker orders.

Stock qualification uses completed candle CLOSES. Option OHLC paths are model
assumptions, never tick observations. Two orders are reported, not profit bounds.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from datetime import date, datetime, timedelta
import csv
import hashlib
import json
from pathlib import Path
import threading

from market_report import day_candles
from provider import UpstoxProvider
from schedule import ExchangeSchedule, SessionSchedule
from security import safe_error
from settings import IST
from v3_config import V3_DEFAULTS
from v3_engine import qualification, select_option
from v3_execution import D, fees, money, stop_level, tick_round


def stamp(bar):
    return datetime.fromisoformat(bar['timestamp']).astimezone(IST)


def write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(payload, default=str, indent=2, allow_nan=False), encoding='utf-8')
    temp.replace(path)


def write_csv(path, records):
    keys = list(dict.fromkeys(key for record in records for key in record))
    with Path(path).open('w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.DictWriter(handle, fieldnames=keys)
        writer.writeheader()
        writer.writerows(records)


class HistoricalDownload:
    """Independent read-only clients, shared provider limiter, resumable raw cache."""
    def __init__(self, provider, root):
        self.provider, self.root = provider, Path(root)
        self.local, self.lock, self.clients = threading.local(), threading.Lock(), []

    def client(self):
        if not hasattr(self.local, 'client'):
            client = UpstoxProvider(self.provider.token, self.provider.c)
            client.limiter = self.provider.limiter
            self.local.client = client
            with self.lock:
                self.clients.append(client)
        return self.local.client

    def get(self, key, day, unit='minutes', beginning=None, interval=1):
        identity = f'{key}|{day}|{unit}|{beginning}|{interval}'
        path = self.root / (hashlib.sha256(identity.encode()).hexdigest() + '.json')
        if path.exists():
            saved = json.loads(path.read_text(encoding='utf-8'))
            if saved['identity'] != identity:
                raise ValueError('Candle cache identity mismatch')
            if saved['candles']:
                return saved['candles']
        bars = self.client().candles(key, day, unit=unit, from_day=beginning, interval=interval)
        write_json(path, dict(identity=identity, instrument_key=key, day=str(day), unit=unit,
                             interval=interval, from_day=str(beginning) if beginning else None,
                             source='UPSTOX_REAL_CANDLES', fetched_at=datetime.now(IST).isoformat(), candles=bars))
        return bars

    def many(self, keys, day, unit='minutes', beginning=None, interval=1):
        output, errors = {}, {}
        keys = sorted(set(keys))
        print(f'{day} {unit}/{interval}: fetching {len(keys)} instruments', flush=True)
        with ThreadPoolExecutor(max_workers=4) as pool:
            jobs = {pool.submit(self.get, key, day, unit, beginning, interval): key for key in keys}
            for i, future in enumerate(as_completed(jobs), 1):
                key = jobs[future]
                try:
                    output[key] = future.result()
                    if not output[key]:
                        errors[key] = 'API returned no candles'
                except Exception as exc:
                    errors[key] = safe_error(exc, self.provider.token)
                if i % 40 == 0 or i == len(jobs):
                    print(f'  {i}/{len(jobs)}; unavailable={len(errors)}', flush=True)
        return output, errors

    def close(self):
        for client in self.clients:
            client.close()


def plan_session(equities, contracts, stock_data, daily, day, schedule, interval=1):
    """One immutable option lock at the first unambiguous completed-close signal."""
    setups, audit = [], []
    delta = timedelta(minutes=interval)
    for key, symbol in sorted(equities.items(), key=lambda item: item[1]):
        bars = day_candles(stock_data.get(key, []), day, schedule)
        past = [bar for bar in daily.get(key, []) if stamp(bar).date() < day]
        info = dict(day=str(day), underlying_key=key, symbol=symbol, stock_candles=len(bars),
                    status='NOT_QUALIFIED', touched_intrabar=False)
        if not bars or not past:
            audit.append(dict(info, status='MISSING_STOCK_OR_PREVIOUS_CLOSE'))
            continue
        opening_bar = next((b for b in bars if stamp(b) == schedule.opened and b['volume'] > 0), None)
        if opening_bar is None:
            audit.append(dict(info, status='MISSING_CONFIRMED_SESSION_OPEN'))
            continue
        previous = max(past, key=stamp)['close']
        opening = opening_bar['open']
        info.update(previous_close=previous, session_open=opening,
                    previous_close_date=str(stamp(max(past, key=stamp)).date()))
        conflict_count = 0
        for bar in bars:
            if bar['volume'] <= 0 or stamp(bar) + delta > schedule.closed:
                continue
            for price in [bar['high'], bar['low']]:
                kind, _, _, _ = qualification(price, previous, opening)
                if kind in ('CE', 'PE'):
                    info['touched_intrabar'] = True
            kind, pc, op, reference = qualification(bar['close'], previous, opening)
            if kind == 'CONFLICT':
                conflict_count += 1
                continue
            if kind not in ('CE', 'PE'):
                continue
            when = stamp(bar) + delta
            contract = select_option(contracts.get(key, {}), bar['close'], str(day), kind)
            info.update(status='QUALIFIED' if contract else 'MISSING_MONTHLY_CONTRACT', kind=kind,
                        qualified_at=when.isoformat(), qualification_price=bar['close'],
                        qualification_reference=reference, change_previous=str(pc), change_open=str(op),
                        conflicts_before_qualification=conflict_count,
                        option_key=contract['key'] if contract else None,
                        option_symbol=contract['symbol'] if contract else None)
            if contract:
                setups.append(dict(info, contract=contract))
            break
        if info['status'] == 'NOT_QUALIFIED' and info['touched_intrabar']:
            info['status'] = 'INTRABAR_TOUCH_WITHOUT_CLOSE_CONFIRMATION'
        audit.append(info)
    return setups, audit


def model_stock(setup, bars, schedule, path, config=V3_DEFAULTS, interval=1, cost_ticks=2):
    """Continuous OHLC segments are hypothetical; gaps use actual bar opens.

    A whole pre-qualification candle is excluded. Missing candles are never
    interpolated. Crossing fills have no historical liquidity verification.
    """
    contract = setup['contract']
    tick, qty = D(contract['tick']), contract['lot']
    qualified = datetime.fromisoformat(setup['qualified_at'])
    cutoff = schedule.cutoff(config.eod_exit_at)
    proposed = datetime.combine(qualified.date(), config.no_entries_after, IST)
    entry_cutoff = min(proposed, cutoff - timedelta(minutes=5)) if proposed > schedule.opened else cutoff - timedelta(minutes=5)
    delta = timedelta(minutes=interval)
    high = reference = None
    trade = None
    events = []
    eligible_bars = [b for b in day_candles(bars, qualified.date(), schedule)
                     if stamp(b) >= qualified and stamp(b) + delta <= schedule.closed and b['volume'] > 0]
    last_bar = None
    gap_count = 0

    def event(when, name, price, **details):
        events.append(dict(day=setup['day'], symbol=setup['symbol'], scenario=path,
                           candle_at=when.isoformat(), event=name, price=str(price), **details))

    def enter(price, when, phase):
        nonlocal trade
        executed = tick_round(price + cost_ticks * tick, tick, up=True)
        _, stop, _ = stop_level(executed, tick)
        trade = dict(day=setup['day'], symbol=setup['symbol'], underlying_key=setup['underlying_key'],
                     scenario=path, kind=setup['kind'], option_key=contract['key'], option_symbol=contract['symbol'],
                     expiry=contract['expiry'], strike=contract['strike'], qty=qty, tick=str(tick),
                     qualified_at=setup['qualified_at'], qualification_reference=setup['qualification_reference'],
                     entry_candle=when.isoformat(), entry_phase=phase, reference_high=str(reference),
                     entry_observed_or_crossing_price=str(price), entry_price=str(executed),
                     entry_fee=str(fees(config, executed, qty, 'buy')), initial_sl=str(stop),
                     highest_premium=str(max(executed, price)), trailing_sl=str(stop),
                     exit_candle=None, exit_phase=None, exit_price=None, exit_reason=None,
                     gross_pnl=None, net_pnl=None, execution_verified=False, price_source='UPSTOX_REAL_CANDLES',
                     result_type='HISTORICAL_OHLC_MODEL', cost_ticks_per_side=cost_ticks)
        event(when, 'MODEL_RETEST_ENTRY', price, reference=str(reference), phase=phase)

    def finish(price, when, phase, reason):
        executed = max(tick, tick_round(price - cost_ticks * tick, tick))
        fee = fees(config, executed, qty, 'sell')
        gross = money((executed - D(trade['entry_price'])) * qty)
        net = money(gross - D(trade['entry_fee']) - fee)
        trade.update(exit_candle=when.isoformat(), exit_phase=phase, exit_price=str(executed),
                     exit_observed_or_crossing_price=str(price), exit_reason=reason,
                     exit_fee=str(fee), gross_pnl=str(gross), net_pnl=str(net))
        event(when, 'MODEL_EXIT', price, reason=reason, phase=phase)

    for bar in eligible_bars:
        when = stamp(bar)
        if last_bar is not None and when > last_bar + delta:
            gap_count += 1
            event(when, 'MISSING_CANDLE_GAP', D(bar['open']), previous_candle=last_bar.isoformat())
        last_bar = when
        o, h, l, c = (D(bar[k]) for k in ['open', 'high', 'low', 'close'])
        # Off-tick API premiums are data errors, not silently corrected signals.
        if any(abs(p - tick_round(p, tick)) > tick * D('.000001') for p in [o, h, l, c]):
            event(when, 'OFF_TICK_CANDLE_SKIPPED', o)
            continue
        if trade and trade['exit_candle']:
            break
        if when >= cutoff:
            if trade:
                finish(o, when, 'OPEN', 'EOD_EXIT' if when == cutoff else 'DELAYED_EOD_DATA_GAP')
            break
        points = [('OPEN', o), ('HIGH', h), ('LOW', l), ('CLOSE', c)] if path == 'HIGH_FIRST' else [
            ('OPEN', o), ('LOW', l), ('HIGH', h), ('CLOSE', c)]
        if path == 'CLOSE_ONLY':
            # At close, only this completed close is an observation. Its time is
            # the interval END, and no high/low is used to fabricate a retest.
            points = [('CLOSE', c)]
        for phase, price in points:
            event_time = when + delta if path == 'CLOSE_ONLY' else when
            if path == 'CLOSE_ONLY' and event_time >= cutoff:
                if trade:
                    finish(price, when, phase, 'EOD_COMPLETED_CLOSE')
                break
            if trade:
                stop = D(trade['trailing_sl'])
                if price <= stop:
                    # Bar-open gaps and close-only sampling execute at observed
                    # price. Intrabar crossing uses the assumed stop threshold.
                    exit_price = price if phase == 'OPEN' or path == 'CLOSE_ONLY' else stop
                    finish(exit_price, when, phase, 'TRAILING_SL_EXIT')
                    break
                watermark = max(D(trade['highest_premium']), price)
                _, candidate, _ = stop_level(watermark, tick)
                trade.update(highest_premium=str(watermark), trailing_sl=str(max(stop, candidate)))
            elif high is None:
                high = price
                event(event_time, 'TRACKING_PRE_ENTRY_HIGH', price)
            elif reference is None:
                if price > high:
                    high = price
                elif high - price >= tick:
                    reference = high
                    event(event_time, 'PULLBACK_REFERENCE_FROZEN', price, reference=str(reference))
            elif price >= reference and event_time < entry_cutoff:
                entry_price = price if phase == 'OPEN' or path == 'CLOSE_ONLY' else reference
                enter(entry_price, when, phase)
                # Entry may occur midway through a rising model segment. Its
                # endpoint is after entry and must raise the trailing watermark.
                if price > D(trade['highest_premium']):
                    _, stop, _ = stop_level(price, tick)
                    trade.update(highest_premium=str(price), trailing_sl=str(max(D(trade['trailing_sl']), stop)))
        if trade and trade['exit_candle']:
            break
    if trade:
        trade.update(status='MODEL_CLOSED' if trade['exit_candle'] else 'UNRESOLVED_MISSING_EXIT_CANDLE',
                     missing_candle_gaps=gap_count)
    return trade, events, dict(day=setup['day'], symbol=setup['symbol'], scenario=path,
                               option_symbol=contract['symbol'], positive_volume_candles=len(eligible_bars),
                               missing_candle_gaps=gap_count,
                               status=trade['status'] if trade else 'NO_RETEST_ENTRY' if eligible_bars else 'NO_OPTION_DATA')


ASSUMPTIONS = [
    'REAL Upstox OHLCV inputs at the reported interval; all executions and charges are historical model estimates, never live fills.',
    'Stock qualification uses the first completed candle CLOSE with +3/-3% versus previous daily close OR confirmed regular open. Conflicts wait. Intrabar-only stock touches are separately listed and cannot be timed reliably.',
    'ATM monthly option, direction, exact lot and tick lock at qualification. No pre-qualification option candle is used, even when it ends exactly at qualification.',
    'Option paths HIGH_FIRST (open-high-low-close), LOW_FIRST (open-low-high-close), and CLOSE_ONLY are separate scenarios. They are neither observed tick paths nor guaranteed profit bounds.',
    'Within an OHLC model segment, crossing prices and ordering are assumed. Times identify the candle and model phase, not an observed second. CLOSE_ONLY observes completed closes only.',
    'Post-qualification high, at least one-tick pullback, frozen high, equal-or-above retest; one lot, one entry per stock per session, unlimited capital, 5% tick-rounded monotonic trail, no profit target.',
    'Default adverse execution allowance is two actual option ticks per side, applied to fill prices, plus existing configured estimated order/turnover charges. No historical bid/ask, depth, spread filter, queue priority or market impact verification is possible.',
    'Stops at a gap execute at the observed next open; intrabar stop thresholds are model fills. Zero-volume or missing candles are never filled forward. Missing time may hide earlier stops and is flagged.',
    'Square-off is 15:20 IST in these regular sessions; observed candle open is used, or first later positive-volume open with DELAYED_EOD_DATA_GAP. No later observed exit leaves the trade unresolved. CLOSE_ONLY uses the just-completed close at the cutoff.',
    'Current downloaded contract master is used for both recent dates; it is not a certified point-in-time F&O universe. Raw candle responses and metadata snapshots are retained.',
    'Each historical day is replayed independently, without carrying unresolved live positions or live one-entry locks into the research model. Live ledgers remain unchanged.',
]


def run_day(metadata, stock_data, daily, option_data, day, schedule, errors, config=V3_DEFAULTS, interval=1, cost_ticks=2):
    setups, audit = plan_session(metadata['equities'], metadata['options'], stock_data, daily, day, schedule, interval)
    trades, events, coverage, scenarios = [], [], [], {}
    for path in ['HIGH_FIRST', 'LOW_FIRST', 'CLOSE_ONLY']:
        for setup in setups:
            trade, timeline, quality = model_stock(setup, option_data.get(setup['option_key'], []), schedule, path, config, interval, cost_ticks)
            if trade:
                trades.append(trade)
            events.extend(timeline)
            coverage.append(quality)
        selected = [t for t in trades if t['scenario'] == path]
        closed = [t for t in selected if t['exit_candle']]
        realized = sum((D(t['net_pnl']) for t in closed), D(0))
        scenarios[path] = dict(entries=len(selected), closed=len(closed), unresolved=len(selected)-len(closed),
                               winners=sum(D(t['net_pnl']) > 0 for t in closed),
                               losers=sum(D(t['net_pnl']) < 0 for t in closed),
                               estimated_gross_pnl=str(sum((D(t['gross_pnl']) for t in closed), D(0))),
                               estimated_realized_net=str(money(realized)),
                               estimated_daily_net=str(money(realized)) if len(selected) == len(closed) else None,
                               estimated_charges=str(sum((D(t['entry_fee']) + D(t.get('exit_fee', 0)) for t in selected), D(0))),
                               gross_purchases=str(sum((D(t['entry_price']) * t['qty'] for t in selected), D(0))),
                               trades_with_missing_candle_gaps=sum(t['missing_candle_gaps'] > 0 for t in selected))
    return dict(day=str(day), strategy='V3_RETEST_TRAIL_5_PERCENT', result_type='HISTORICAL_CANDLE_MODEL',
                synthetic_prices=False, verified_execution=False, interval_minutes=interval,
                cost_ticks_per_side=cost_ticks, universe=len(metadata['equities']),
                stocks_with_data=sum(bool(v) for v in stock_data.values()), qualified_stocks=len(setups),
                intrabar_only_stocks=sum(a['status'] == 'INTRABAR_TOUCH_WITHOUT_CLOSE_CONFIRMATION' for a in audit),
                scenarios=scenarios, assumptions=ASSUMPTIONS, download_errors=errors,
                configuration=asdict(config), trades=trades, events=events, eligibility=audit, coverage=coverage)


def execute(days, interval=1, cost_ticks=2, root=Path('data/v3_historical')):
    if interval not in (1, 5, 15) or cost_ticks < 0:
        raise ValueError('Valid candle interval and nonnegative cost ticks required')
    root = Path(root)
    provider = UpstoxProvider(config=V3_DEFAULTS)
    downloader = HistoricalDownload(provider, root / 'raw')
    try:
        metadata_path = root / f'metadata_{datetime.now(IST).date()}.json'
        if metadata_path.exists():
            metadata = json.loads(metadata_path.read_text(encoding='utf-8'))
        else:
            equities, options = provider.universe(max(days))
            metadata = dict(fetched_on=str(datetime.now(IST).date()), equities=equities, options=options)
            write_json(metadata_path, metadata)
        daily, daily_errors = downloader.many(metadata['equities'], max(days)-timedelta(days=1), 'days', min(days)-timedelta(days=14))
        summaries = {}
        for day in sorted(set(days)):
            folder = root / str(day) / f'{interval}m'
            schedule_file = folder / 'schedule.json'
            if schedule_file.exists():
                windows = json.loads(schedule_file.read_text(encoding='utf-8'))['windows']
                schedule = ExchangeSchedule(tuple(SessionSchedule(datetime.fromisoformat(w['opened']), datetime.fromisoformat(w['closed'])) for w in windows))
            else:
                schedule = provider.schedule(day)
                if not schedule:
                    raise ValueError(f'{day}: exchange calendar confirms no common cash/options session')
                write_json(schedule_file, dict(windows=[dict(opened=w.opened.isoformat(), closed=w.closed.isoformat()) for w in schedule.windows]))
            stocks, stock_errors = downloader.many(metadata['equities'], day, interval=interval)
            setups, audit = plan_session(metadata['equities'], metadata['options'], stocks, daily, day, schedule, interval)
            options, option_errors = downloader.many([s['option_key'] for s in setups], day, interval=interval)
            result = run_day(metadata, stocks, daily, options, day, schedule,
                             dict(daily=daily_errors, stocks=stock_errors, options=option_errors), interval=interval, cost_ticks=cost_ticks)
            result['generated_at'] = datetime.now(IST).isoformat()
            result['metadata_fetched_on'] = metadata['fetched_on']
            for table in ['trades', 'events', 'eligibility', 'coverage']:
                write_csv(folder / f'{table}.csv', result[table])
            compact = {k: v for k, v in result.items() if k not in ['trades', 'events', 'eligibility', 'coverage', 'configuration']}
            write_json(folder / 'summary.json', compact)
            write_json(folder / 'results.json', result)
            summaries[str(day)] = compact
            print(json.dumps(compact, default=str), flush=True)
        existing_path = root / 'summary.json'
        existing = json.loads(existing_path.read_text(encoding='utf-8')) if existing_path.exists() else {}
        write_json(existing_path, dict(existing, **summaries))
        return summaries
    finally:
        downloader.close()
        provider.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--days', nargs='+', required=True, type=date.fromisoformat)
    parser.add_argument('--interval', type=int, default=1, choices=[1, 5, 15])
    parser.add_argument('--cost-ticks', type=int, default=2)
    parser.add_argument('--output', type=Path, default=Path('data/v3_historical'))
    args = parser.parse_args()
    execute(args.days, args.interval, args.cost_ticks, args.output)
