"""Real Upstox session reports. Importing observations never creates paper trades."""
from datetime import datetime, timedelta, time
import json
from math import isfinite
from pathlib import Path
from engine import choose_option
from execution import positive
from persistence import connect, as_rows
from security import safe_error
from settings import DEFAULTS, IST


def session_quote(q, day):
    """A post-close price can be old in seconds, but must belong to the requested day."""
    if not q or not positive(q.get('ltp')) or not positive(q.get('last_trade_ms')):
        return False
    return datetime.fromtimestamp(q['last_trade_ms']/1000,IST).date()==day


def day_candles(rows, day, schedule=None):
    """Validate actual observations; never fill missing minutes with invented prices."""
    output={}
    for row in rows:
        stamp=datetime.fromisoformat(row['timestamp'])
        if stamp.tzinfo is None:
            raise ValueError('Candle timestamp must include timezone')
        stamp=stamp.astimezone(IST)
        prices=[row[k] for k in ('open','high','low','close')]
        valid_session=schedule.contains(stamp) if schedule else time(9,15)<=stamp.time()<time(15,30)
        if stamp.date()!=day or not valid_session:
            continue
        if not all(positive(x) for x in prices) or row['high']<max(row['open'],row['close'],row['low']) or row['low']>min(row['open'],row['close']):
            raise ValueError('Invalid OHLC candle returned by market-data API')
        output[stamp.isoformat()]=dict(row,timestamp=stamp.isoformat())
    return sorted(output.values(),key=lambda row:row['timestamp'])


def import_session(provider,day,config=DEFAULTS,db=None,include_candles=True):
    """Persist closing scanner data and actual price paths, with separate P&L provenance.

    This is a snapshot scanner, not an intraday strategy backtest. Closing momentum
    and closing ATM choice cannot establish historical eligibility or executions.
    """
    owned=db is None
    db=db or connect(config.db_path('live'))
    fetched=datetime.now(IST).isoformat(timespec='seconds')
    try:
        if day!=datetime.now(IST).date():
            raise ValueError('Quote snapshot import supports today only; old quotes cannot be relabeled as historical data')
        schedule=provider.schedule(day)
        equities,options=provider.universe(day)
        quotes=provider.quotes(equities)
        if any(q.get('source') not in {'upstox_rest_v3','upstox_websocket_v3'} for q in quotes.values()):
            raise ValueError('Only actual Upstox market observations may enter the production report')
        stocks=[]
        missing=[]
        for key,symbol in equities.items():
            q=quotes.get(key)
            if not session_quote(q,day):
                missing.append(symbol)
                continue
            previous=q.get('prev_close',0)
            if not positive(previous):
                # Explicit previous-session daily close, never today's candle close.
                history=provider.candles(key,day-timedelta(days=1),'days',day-timedelta(days=14))
                past=[c for c in history if datetime.fromisoformat(c['timestamp']).astimezone(IST).date()<day and positive(c['close'])]
                previous=max(past,key=lambda c:c['timestamp'])['close'] if past else 0
            pct=100*(q['ltp']-previous)/previous if positive(previous) else None
            stocks.append(dict(key=key,symbol=symbol,ltp=q['ltp'],prev_close=previous or None,
                               pct=pct,open=q.get('open') or None,high=q.get('high') or None,
                               low=q.get('low') or None,volume=q.get('volume'),
                               last_trade_at=datetime.fromtimestamp(q['last_trade_ms']/1000,IST).isoformat(),
                               source=q.get('source','upstox_rest_v3')))
        selected=[]
        for stock in stocks:
            change=stock['pct']
            if change is None or abs(change)+1e-9<config.threshold_pct:
                continue
            side='CE' if change>=config.threshold_pct else 'PE'
            opt=choose_option(options.get(stock['key'],{}),stock['ltp'],day.isoformat(),side)
            selected.append(dict(stock,kind=side,contract=opt,option_symbol=opt['symbol'] if opt else None,
                                 status='No suitable monthly stock option' if not opt else 'After-close observation — no entry',
                                 option_ltp=None,option_high=None,option_volume=None,option_trade_at=None,
                                 lot=opt['lot'] if opt else None,option_candles=[],stock_candles=[]))
        opt_quotes=provider.quotes({s['contract']['key'] for s in selected if s['contract']})
        warnings=[]
        for row in selected:
            opt=row['contract']
            q=opt_quotes.get(opt['key']) if opt else None
            if session_quote(q,day):
                row.update(option_ltp=q['ltp'],option_high=q.get('high'),option_volume=q.get('volume'),
                           option_trade_at=datetime.fromtimestamp(q['last_trade_ms']/1000,IST).isoformat())
            elif opt:
                row['status']='No option trade observed for this date'
            if not include_candles:
                continue
            for instrument,column in ((row['key'],'stock_candles'),(opt['key'] if opt else None,'option_candles')):
                if not instrument:
                    continue
                try:
                    row[column]=day_candles(provider.candles(instrument,day),day)
                    if not row[column]:
                        warnings.append(f"{row['symbol']}: no {column.replace('_',' ')} returned for {day}")
                except Exception as exc:
                    warnings.append(f"{row['symbol']} {column}: {safe_error(exc,getattr(provider,'token',''))}")
        trades=as_rows(db.execute('SELECT * FROM trades WHERE day=? ORDER BY entry_at',(day.isoformat(),)))
        closed=[t for t in trades if t['exit_at']]
        complete=bool(trades) and len(closed)==len(trades)
        result=dict(day=day.isoformat(),fetched_at=fetched,source='UPSTOX_REAL_MARKET_DATA',synthetic=False,
                    market_session='CLOSED' if schedule is None or not schedule.contains(datetime.now(IST)) else 'OPEN',
                    universe_count=len(equities),quoted_count=len(stocks),missing_symbols=missing,
                    gainers_count=sum(s['pct'] is not None and s['pct']>=config.threshold_pct for s in stocks),
                    losers_count=sum(s['pct'] is not None and s['pct']<=-config.threshold_pct for s in stocks),
                    stocks=sorted(stocks,key=lambda s:abs(s['pct'] or 0),reverse=True),
                    candidates=sorted(selected,key=lambda s:abs(s['pct']),reverse=True),warnings=warnings,
                    recorded_trade_count=len(trades),recorded_closed_count=len(closed),
                    verified_net_pnl=round(sum(t['realized_pnl'] or 0 for t in closed),2) if complete else None,
                    pnl_status='RECORDED_PAPER_TRADES' if complete else ('OPEN_OR_UNRESOLVED_TRADES' if trades else 'NOT_RECORDED'),
                    coverage='Closing/last-traded snapshot of NSE stock-option underlyings. Stocks that crossed momentum thresholds intraday but reversed before close may be absent from the shortlist.',
                    execution_note='Quotes and OHLCV are real Upstox observations. Candle data contains no historical bid/ask depth. No retrospective entries, exits or strategy P&L are invented.')
        if not stocks:
            raise ValueError(f'Upstox returned no equity quotes belonging to {day}; no report for today can be claimed')
        payload=json.dumps(result,ensure_ascii=False,allow_nan=False)
        db.execute('''INSERT INTO market_reports(day,fetched_at,status,payload,last_error) VALUES(?,?,'READY',?,'')
            ON CONFLICT(day) DO UPDATE SET fetched_at=excluded.fetched_at,status='READY',payload=excluded.payload,last_error='' ''',
                   (day.isoformat(),fetched,payload))
        db.commit()
        directory=config.data_dir/'market_reports'
        directory.mkdir(parents=True,exist_ok=True)
        temporary=directory/f'{day}.json.tmp'
        temporary.write_text(payload,encoding='utf-8')
        temporary.replace(directory/f'{day}.json')
        return result
    except Exception as exc:
        error=safe_error(exc,getattr(provider,'token',''))
        db.rollback()
        db.execute('''INSERT INTO market_reports(day,fetched_at,status,last_error) VALUES(?,?,'ERROR',?)
            ON CONFLICT(day) DO UPDATE SET fetched_at=excluded.fetched_at,status='ERROR',last_error=excluded.last_error''',
                   (day.isoformat(),fetched,error))
        db.commit()
        raise
    finally:
        if owned:
            db.close()


def read_report(db,day):
    row=db.execute('SELECT * FROM market_reports WHERE day=?',(day,)).fetchone()
    if not row:
        return None
    value=dict(row)
    value['data']=json.loads(value['payload']) if value['payload'] else None
    value.pop('payload')
    return value
