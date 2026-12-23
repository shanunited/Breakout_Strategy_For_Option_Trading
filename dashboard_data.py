"""Read-only UI projections. Trading decisions and stored records are untouched."""
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
import sqlite3

from settings import IST
from v3_store import reader, rows

EXIT_REASONS = {
    'TRAILING_SL_EXIT': '5% trailing stop', 'EOD_EXIT': 'End-of-day close',
    'EOD_COMPLETED_CLOSE': 'End-of-day close', 'SYSTEM_SAFETY_EXIT': 'System safety exit',
    'STRATEGY_UPGRADE_EXIT': 'Strategy upgrade exit',
    'DELAYED_EOD_DATA_GAP': 'Delayed end-of-day close (data gap)',
}


def number(value):
    if value is None or value == '':
        return None
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except Exception:
        return None


def money(value):
    value = number(value)
    return 'Not available' if value is None else f'₹{value:,.2f}'


def exit_reason(value):
    return EXIT_REASONS.get(value, value or 'Not available')


def trade_status(trade):
    if trade.get('quarantined_at'):
        return 'Quarantined'
    if trade.get('exit_at') or trade.get('exit_candle'):
        return 'Completed' if number(trade.get('exit_price')) is not None else 'Unresolved'
    if (trade.get('result_type') == 'HISTORICAL_OHLC_MODEL'
            or trade.get('net_unrealized') is None
            or 'UNRESOLVED' in (trade.get('safety_status') or '')):
        return 'Unresolved'
    return 'Open'


def totals(trades, recorded=True):
    closed = [t for t in trades if trade_status(t) == 'Completed']
    eligible = [t for t in closed if number(t.get('net_pnl')) is not None]
    wins = sum(number(t['net_pnl']) > 0 for t in eligible)
    losses = sum(number(t['net_pnl']) < 0 for t in eligible)
    unknown = sum(trade_status(t) in {'Unresolved', 'Quarantined'} or
                  (trade_status(t) == 'Completed' and number(t.get('net_pnl')) is None) for t in trades)
    realized = sum((number(t['net_pnl']) for t in eligible), Decimal(0)) if recorded and len(eligible) == len(closed) else None
    return dict(realized=realized, completed=len(closed), eligible=len(eligible), wins=wins, losses=losses,
                win_rate=100*wins/len(eligible) if eligible else None, unknown=unknown,
                open_count=len(trades)-len(closed))



def peak_capital(path, day):
    """Maximum recorded entry value open at once during an IST calendar day."""
    if not Path(path).exists():
        return None
    try:
        start = datetime.fromisoformat(day).replace(tzinfo=IST)
        end = start + timedelta(days=1)
        with closing(reader(path)) as db:
            trades = rows(db, 'SELECT * FROM trades WHERE day <= ?', (day,))
        events = []
        for trade in trades:
            entered = datetime.fromisoformat(trade['entry_at']) if trade.get('entry_at') else None
            end_of_exposure = trade.get('exit_at') or trade.get('quarantined_at')
            exited = datetime.fromisoformat(end_of_exposure) if end_of_exposure else None
            if entered is None or entered.tzinfo is None or (exited and exited.tzinfo is None):
                return None
            if exited and exited < entered:
                return None
            if entered >= end or (exited and exited < start):
                continue
            price, qty = number(trade.get('entry_price')), number(trade.get('qty'))
            if price is None or qty is None or price < 0 or qty <= 0:
                return None
            value = price * qty
            events.append((max(entered, start), 0, value))
            if exited and exited < end:
                events.append((exited, 1, -value))
        current = peak = Decimal(0)
        for _, _, amount in sorted(events):
            current += amount
            peak = max(peak, current)
        return peak
    except (ValueError, TypeError, sqlite3.Error):
        return None


def compact_trades(trades):
    """Exactly six public columns; null P&L remains unavailable, never zero."""
    output = []
    ordered = sorted(trades, key=lambda t: t.get('entry_at') or t.get('entry_candle') or '', reverse=True)
    for trade in ordered:
        state = trade_status(trade)
        output.append({'Stock': f"{trade['symbol']} {trade['kind']}",
                       'Entry': money(trade.get('entry_price')),
                       'Entry Reason': f"{trade['kind']} premium high retest",
                       'Exit': money(trade.get('exit_price')) if state == 'Completed' else state,
                       'Exit Reason': exit_reason(trade.get('exit_reason')) if state == 'Completed' else state,
                       'Net P&L': money(trade.get('net_pnl')) if state == 'Completed' else 'Not available'})
    return output


def dates(path):
    if not Path(path).exists():
        return []
    with closing(reader(path)) as db:
        return [r[0] for r in db.execute('SELECT day FROM sessions UNION SELECT day FROM trades ORDER BY day DESC')]


def live_day(path, day):
    empty = dict(trades=[], setups=[], heartbeat={}, session=None, daily=[], quality=[], history=[],
                 scanner=[], events=[], trails=[], fills=[], unresolved=[], observation=None, locks=0, metrics={})
    if not Path(path).exists():
        return empty
    with closing(reader(path)) as db:
        db.execute('BEGIN')
        empty['trades'] = rows(db, 'SELECT * FROM trades WHERE day=? ORDER BY entry_at DESC', (day,))
        session = db.execute('SELECT * FROM sessions WHERE day=?', (day,)).fetchone()
        empty['session'] = dict(session) if session else None
        heartbeat = db.execute('SELECT * FROM heartbeat WHERE id=1').fetchone()
        empty['heartbeat'] = dict(heartbeat) if heartbeat else {}
        empty['daily'] = [json.loads(r[0]) for r in db.execute('SELECT payload FROM daily_summaries ORDER BY day')]
        empty['setups'] = rows(db, 'SELECT * FROM setups WHERE day=? ORDER BY symbol', (day,))
        return empty


def detailed_day(path, day):
    data = live_day(path, day)
    if not Path(path).exists():
        return data
    with closing(reader(path)) as db:
        db.execute('BEGIN')
        data['scanner'] = rows(db, '''SELECT m.*,s.kind,s.qualified_at,s.qualification_reference,
            s.option_symbol,s.current_ltp,s.pre_entry_high,s.reference_high,s.pullback_at,s.state,s.status_detail
            FROM market_stocks m LEFT JOIN setups s ON s.day=m.day AND s.underlying_key=m.instrument_key
            WHERE m.day=? ORDER BY m.symbol''', (day,))
        data['events'] = rows(db, 'SELECT * FROM state_events WHERE day=? ORDER BY happened_at,id', (day,))
        data['history'] = rows(db, 'SELECT * FROM capital_history WHERE day=? ORDER BY happened_at', (day,))
        data['fills'] = rows(db, 'SELECT f.* FROM fills f JOIN trades t ON t.id=f.trade_id WHERE t.day=?', (day,))
        data['trails'] = rows(db, 'SELECT u.* FROM trailing_updates u JOIN trades t ON t.id=u.trade_id WHERE t.day=? ORDER BY u.premium_ms', (day,))
        data['unresolved'] = rows(db, 'SELECT * FROM trades WHERE exit_at IS NULL ORDER BY day,symbol')
        data['locks'] = db.execute('SELECT COUNT(*) FROM legacy_entry_locks WHERE day=?', (day,)).fetchone()[0]
        data['observation'] = db.execute('SELECT MAX(observed_at) FROM observations WHERE day=?', (day,)).fetchone()[0]
        from v3_analytics import summary
        try:
            data['metrics'] = summary(db, day)
        except (ValueError, TypeError):
            data['metrics'] = {'data_error': 'Some recorded economics are unavailable; inspect reconciliation below.'}
    data['quality'] = [e for e in data['events'] if e['event'] in
                       ['DATA_QUALITY', 'WORKER_ERROR', 'DATA_GAP', 'EXIT_PENDING_NO_BID', 'EXIT_LIQUIDITY_WARNING']]
    return data


def trade_details(data):
    setups = {s['underlying_key']: s for s in data['setups']}
    output=[]
    for t in data['trades']:
        setup=setups.get(t['underlying_key'], {})
        charges=None if number(t.get('entry_fee')) is None or (t.get('exit_at') and number(t.get('exit_fee')) is None) else number(t['entry_fee'])+(number(t.get('exit_fee')) or 0)
        output.append(dict(Stock=t['symbol'], Option=t['option_symbol'], Side=t['kind'], Strike=t['strike'], Expiry=t['expiry'],
            Quantity=t['qty'], **{'Qualification time':setup.get('qualified_at'), 'Entry time':t['entry_at'],
            'Entry price':t['entry_price'], 'Entry reason':f"{t['kind']} premium high retest", 'Exit time':t['exit_at'],
            'Exit price':t['exit_price'], 'Exit reason':exit_reason(t['exit_reason']), 'Reference high':setup.get('reference_high'),
            'Highest premium':t['highest_premium'], 'Initial stop':t['initial_sl'], 'Final trailing stop':t['trailing_sl'],
            'Gross P&L':t['gross_pnl'], 'Charges':str(charges) if charges is not None else None, 'Net P&L':t['net_pnl'],
            'Status':trade_status(t), 'Safety status':t['safety_status']}))
    return output


def reconciliation(data):
    problems=[]
    buys={f['trade_id'] for f in data['fills'] if f['side']=='buy'}
    sells={f['trade_id'] for f in data['fills'] if f['side']=='sell'}
    for t in data['trades']:
        issues=[]
        if t['id'] not in buys:issues.append('Missing recorded buy fill')
        if t['exit_at'] and t['id'] not in sells:issues.append('Missing recorded sell fill')
        if t['exit_at']:
            values=[number(t.get(k)) for k in ['entry_price','exit_price','entry_fee','exit_fee','net_pnl']]
            if any(v is None for v in values):issues.append('Incomplete exit economics')
            elif abs((values[1]-values[0])*t['qty']-values[2]-values[3]-values[4])>Decimal('.02'):
                issues.append('Net P&L does not reconcile')
        if issues:problems.append(dict(Stock=t['symbol'], Issues='; '.join(issues)))
    return problems


def archive(path, day=None):
    if not Path(path).exists():return {}
    allowed=['trades','signals','events','paper_orders','entry_signals','rejections','capital_history','sessions','daily_summaries','market_reports','instruments']
    output={}
    with closing(reader(path)) as db:
        existing={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for name in allowed:
            if name not in existing:continue
            columns={r[1] for r in db.execute(f'PRAGMA table_info({name})')}
            if 'day' in columns and day:
                output[name]=rows(db,f'SELECT * FROM {name} WHERE day=?',(day,))
            elif name=='paper_orders' and day:
                output[name]=rows(db,'SELECT p.* FROM paper_orders p JOIN trades t ON t.id=p.trade_id WHERE t.day=?',(day,))
            else:output[name]=rows(db,f'SELECT * FROM {name}')
    return output
