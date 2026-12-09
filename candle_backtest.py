"""Archived V2 OHLC breakout model; this does not test the V3 retest/trailing rules.

Only API observations are downloaded. Fill prices and path ordering are MODEL
ASSUMPTIONS, not broker executions. Never writes live trading tables or orders.
"""
from __future__ import annotations
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from datetime import date, datetime, time, timedelta
import csv
import hashlib
import json
from math import floor
from pathlib import Path
import threading

from engine import choose_option
from execution import costs, positive
from market_report import day_candles
from provider import UpstoxProvider
from security import safe_error
from settings import DEFAULTS, IST


def stamp(row):
    return datetime.fromisoformat(row['timestamp']).astimezone(IST)


def slots(day,interval):
    current=datetime.combine(day,time(9,15),IST)
    end=datetime.combine(day,time(15,30),IST)
    while current<end:
        yield current
        current+=timedelta(minutes=interval)


def breakout_price(reference,tick,buffer_ticks=0):
    # Equality with the old high never enters, including an off-tick VWAP reference.
    return round((floor((reference+tick*buffer_ticks)/tick+1e-8)+1)*tick,6)


def candle_index(rows):
    return {stamp(row):row for row in rows if row.get('volume',0)>0}


def build_plan(stocks,stock_data,options,day,interval,config=DEFAULTS,include_after_cutoff=False):
    """Eligibility and ATM use ONLY the immediately preceding completed stock bar."""
    indices={key:candle_index(rows) for key,rows in stock_data.items()}
    plan={}
    required={}
    eligible=set()
    delta=timedelta(minutes=interval)
    moments=list(slots(day,interval))
    if include_after_cutoff:
        moments.append(datetime.combine(day,time(15,30),IST))
    for when in moments:
        if not include_after_cutoff and when.time()>=min(config.no_entries_after,config.eod_exit_at):
            break
        now_rows=[]
        for stock in sorted(stocks,key=lambda s:s['symbol']):
            prev=indices.get(stock['key'],{}).get(when-delta)
            if not prev or not positive(stock.get('prev_close')):
                continue
            pct=100*(prev['close']-stock['prev_close'])/stock['prev_close']
            if abs(pct)+1e-9<config.threshold_pct:
                continue
            eligible.add(stock['key'])
            kind='CE' if pct>=config.threshold_pct else 'PE'
            contract=choose_option(options.get(stock['key'],{}),prev['close'],day.isoformat(),kind)
            if not contract:
                continue
            contract=dict(contract)
            required[contract['key']]=contract
            now_rows.append(dict(stock=stock,contract=contract,pct=pct,known_stock_price=prev['close'],
                                 stock_observation_end=when.isoformat()))
        plan[when]=now_rows
    return plan,required,eligible


class Downloader:
    """Four read-only HTTP sessions share one limiter; raw responses stay local."""
    def __init__(self,provider,day,interval,directory):
        self.provider,self.day,self.interval,self.directory=provider,day,interval,Path(directory)
        self.local=threading.local()
        self.clients=[]
        self.lock=threading.Lock()

    def _client(self):
        if not hasattr(self.local,'client'):
            client=UpstoxProvider(self.provider.token,self.provider.c)
            client.limiter=self.provider.limiter
            self.local.client=client
            with self.lock:self.clients.append(client)
        return self.local.client

    def one(self,key):
        filename=hashlib.sha256(key.encode()).hexdigest()[:24]+'.json'
        path=self.directory/filename
        if path.exists():
            saved=json.loads(path.read_text(encoding='utf-8'))
            if saved['instrument_key']==key and saved['day']==self.day.isoformat() and saved['interval']==self.interval:
                return day_candles(saved['candles'],self.day)
        rows=self._client().candles(key,self.day,interval=self.interval)
        # Persist original normalized API observations, including off-session rows,
        # before returning only the requested regular-session bars to the engine.
        self.directory.mkdir(parents=True,exist_ok=True)
        content=dict(day=self.day.isoformat(),interval=self.interval,instrument_key=key,
                     source='UPSTOX_V3_CANDLES',fetched_at=datetime.now(IST).isoformat(),candles=rows)
        temp=path.with_suffix('.tmp')
        temp.write_text(json.dumps(content,allow_nan=False),encoding='utf-8')
        temp.replace(path)
        return day_candles(rows,self.day)

    def many(self,keys,label):
        keys=list(dict.fromkeys(keys))
        result,errors={},{}
        print(f'Downloading {label}: {len(keys)} instruments, {self.interval}-minute candles',flush=True)
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures={pool.submit(self.one,key):key for key in keys}
            for i,future in enumerate(as_completed(futures),1):
                key=futures[future]
                try:
                    result[key]=future.result()
                    if not result[key]:errors[key]='No matching-date regular-session candles returned'
                except Exception as exc:
                    errors[key]=safe_error(exc,self.provider.token)
                if i%25==0 or i==len(keys):print(f'{label}: {i}/{len(keys)} complete; unavailable={len(errors)}',flush=True)
        return result,errors

    def close(self):
        for client in self.clients:client.close()


def run_model(stocks,stock_data,options,option_data,day,interval,config=DEFAULTS,execution_cost_ticks=2):
    """Touch breakout approximation: worst-case stop ordering for unordered OHLC.

    Threshold/gap prices inside observed OHLC are hypothetical fills. Historical
    bid/ask, actual traded ticks at thresholds, volume priority and market impact
    cannot be established. Configured cost allowances are NOT actual quotes.
    """
    plan,contracts,eligible=build_plan(stocks,stock_data,options,day,interval,config)
    audit_plan,audit_contracts,all_eligible=build_plan(stocks,stock_data,options,day,interval,config,include_after_cutoff=True)
    indices={key:candle_index(rows) for key,rows in option_data.items()}
    watches={}
    armed=set()
    bought=set()
    positions={}
    trades=[]
    signals=[]
    rejections=[]
    snapshots=[]
    highs={}
    spend=0.0
    realized=0.0
    skipped_low_premium=set()
    delta=timedelta(minutes=interval)
    configured_cutoff=datetime.combine(day,config.eod_exit_at,IST)
    session_open=datetime.combine(day,time(9,15),IST)
    cutoff=session_open+timedelta(minutes=(int((configured_cutoff-session_open).total_seconds()/60)//interval)*interval)

    def cash():
        return round(config.capital+realized-sum(t['entry_spend'] for t in positions.values()),2)

    def finish(trade,bar,price,reason,when,ambiguous=False,detail=''):
        nonlocal realized
        quantity=trade['qty']
        fee=costs(config,price,quantity,'sell')
        allowance=round(execution_cost_ticks*trade['tick']*quantity,2)
        gross=round((price-trade['entry_price'])*quantity,2)
        net=round(gross-trade['entry_fee']-fee-trade['entry_execution_allowance']-allowance,2)
        trade.update(exit_at=when.isoformat(),exit_bar=bar['timestamp'],exit_price=price,exit_reason=reason,
                     exit_fee=fee,exit_execution_allowance=allowance,gross_pnl=gross,net_pnl=net,
                     ambiguous=ambiguous,ambiguity_detail=detail,status='MODEL_CLOSED')
        realized=round(realized+net,2)
        positions.pop(trade['underlying_key'])

    def test_exit(trade,bar,when,entry_bar=False):
        # Candle opens have a known temporal priority for an already-open position.
        if when>=cutoff:
            finish(trade,bar,bar['open'],'EOD' if when==cutoff else 'DELAYED_EOD_DATA_GAP',when)
            return
        if not entry_bar and bar['open']<=trade['sl']:
            finish(trade,bar,bar['open'],'STOP_GAP',when)
            return
        if not entry_bar and bar['open']>=trade['tp']:
            finish(trade,bar,bar['open'],'TARGET_GAP',when)
            return
        stop=bar['low']<=trade['sl']
        target=bar['high']>=trade['tp']
        if stop:
            ambiguous=target or (entry_bar and trade['entry_price']>bar['open'])
            detail='Both stop and target in same bar; stop assumed first' if target else ('Entry-bar low may precede intrabar entry; stop assumed after entry' if ambiguous else '')
            finish(trade,bar,trade['sl'],'STOP',when+delta,ambiguous,detail)
        elif target:
            finish(trade,bar,trade['tp'],'TARGET',when+delta)

    for when in slots(day,interval):
        cash_at_start=cash()
        # Only the previous completed bar can increase the known day high.
        for key,index in indices.items():
            bar=index.get(when-delta)
            if bar:highs[key]=max(highs.get(key,0),bar['high'])
        for key,trade in list(positions.items()):
            bar=indices.get(trade['option_key'],{}).get(when)
            if bar:test_exit(trade,bar,when)
        entry_allowance=min(cash_at_start,cash())
        candidates=[]
        for candidate in (plan.get(when,[]) if when<cutoff else []):
            stock,contract=candidate['stock'],candidate['contract']
            key,optkey=stock['key'],contract['key']
            if key in bought or key in positions:
                continue
            bar=indices.get(optkey,{}).get(when)
            reference=highs.get(optkey)
            old=watches.get(key)
            # Match the live engine's re-arming on a new direction/ATM contract.
            if old!=optkey:
                armed.discard(key)
            watches[key]=optkey
            if not bar:
                continue
            if key not in armed:
                # A newly selected contract needs an actual traded observation to
                # arm. Elapsed minutes without a trade cannot establish a watch.
                armed.add(key)
                continue
            if not reference:
                continue
            trigger=breakout_price(reference,contract['tick'],config.breakout_buffer_ticks)
            if bar['high']+1e-8<trigger:
                continue
            # Open gap or first tick beyond prior high. This is a MODEL PRICE;
            # crossing an OHLC range does not prove an executable ask existed.
            price=round(max(bar['open'],trigger),6)
            candidates.append((candidate,bar,reference,price))
        simultaneous=len(candidates)>1
        # Same-bar signal order cannot be known. Symbols are the disclosed tie-break.
        for candidate,bar,reference,price in candidates:
            stock,contract=candidate['stock'],candidate['contract']
            key=stock['key']
            signal=dict(symbol=stock['symbol'],underlying_key=key,option_key=contract['key'],kind=contract['type'],
                        bar_at=when.isoformat(),known_stock_price=candidate['known_stock_price'],
                        known_stock_change_pct=candidate['pct'],reference_high=reference,model_entry=price,
                        same_bar_signal_tie=simultaneous)
            signals.append(signal)
            reason=''
            quantity=contract['lot']
            fee=costs(config,price,quantity,'buy')
            allowance=round(execution_cost_ticks*contract['tick']*quantity,2)
            required=round(price*quantity+fee+allowance,2)
            remaining=cash() if config.recycle_capital else round(config.capital-spend,2)
            if price<=config.stop_points:
                reason='NONPOSITIVE_STOP_PREMIUM'
                skipped_low_premium.add(stock['symbol'])
            elif required>min(remaining,entry_allowance)+1e-8:
                reason='CAPITAL_LIMIT'
            elif config.max_open and len(positions)>=config.max_open:
                reason='POSITION_LIMIT'
            elif config.max_trades and len(trades)>=config.max_trades:
                reason='TRADE_LIMIT'
            elif config.max_daily_loss and realized<=-config.max_daily_loss:
                reason='DAILY_LOSS_LIMIT'
            if reason:
                signal['decision']=reason
                rejections.append(dict(signal,reason=reason,required_capital=required))
                continue
            signal['decision']='MODEL_ENTRY'
            trade=dict(id=len(trades)+1,underlying_key=key,symbol=stock['symbol'],option_key=contract['key'],
                       option_symbol=contract['symbol'],kind=contract['type'],strike=contract['strike'],expiry=contract['expiry'],
                       qty=quantity,tick=contract['tick'],entry_at=when.isoformat(),entry_bar=bar['timestamp'],entry_price=price,
                       reference_high=reference,stock_change_pct=candidate['pct'],entry_fee=fee,
                       entry_execution_allowance=allowance,entry_spend=required,sl=round(price-config.stop_points,6),
                       tp=round(price+config.target_points,6),exit_at=None,exit_bar=None,exit_price=None,exit_reason=None,
                       exit_fee=0,exit_execution_allowance=0,gross_pnl=None,net_pnl=None,ambiguous=False,
                       ambiguity_detail='',status='MODEL_OPEN',same_bar_signal_tie=simultaneous,
                       entry_time_precision=f'Within {interval}-minute candle; timestamp is bar start',
                       exit_time_precision='Candle-boundary approximation for intrabar thresholds',
                       fill_provenance='HYPOTHETICAL_OHLC_MODEL_NOT_VERIFIED_EXECUTION')
            positions[key]=trade
            trades.append(trade)
            bought.add(key)
            spend=round(spend+required,2)
            entry_allowance=round(entry_allowance-required,2)
            test_exit(trade,bar,when,True)
        snapshots.append(dict(at=when.isoformat(),cumulative_purchases=spend,available_cash=cash(),
                              deployed=sum(t['entry_spend'] for t in positions.values()),realized_net=realized))
    closed=[t for t in trades if t['exit_at']]
    for t in positions.values():t['status']='UNRESOLVED_NO_TRADED_EOD_BAR'
    net=round(sum(t['net_pnl'] for t in closed),2)
    counts={reason:sum(r['reason']==reason for r in rejections) for reason in sorted({r['reason'] for r in rejections})}
    by_stock=[]
    eligibility_history=[]
    eligible_by_stock={}
    for when,candidates in audit_plan.items():
        for candidate in candidates:
            stock,contract=candidate['stock'],candidate['contract']
            record=dict(symbol=stock['symbol'],underlying_key=stock['key'],
                        eligible_at=when.isoformat(),stock_bar_start=(when-delta).isoformat(),
                        known_stock_close=candidate['known_stock_price'],previous_session_close=stock['prev_close'],
                        known_change_pct=candidate['pct'],kind=contract['type'],option_key=contract['key'],
                        option_symbol=contract['symbol'],strike=contract['strike'],expiry=contract['expiry'],lot=contract['lot'],
                        entry_window_open=when<cutoff and when.time()<config.no_entries_after)
            eligibility_history.append(record)
            eligible_by_stock.setdefault(stock['key'],[]).append(record)
    traded={t['underlying_key']:t for t in trades}
    for stock in sorted(stocks,key=lambda row:row['symbol']):
        if stock['key'] not in all_eligible:continue
        trade=traded.get(stock['key'])
        reasons=sorted({r['reason'] for r in rejections if r['underlying_key']==stock['key']})
        moments=eligible_by_stock.get(stock['key'],[])
        by_stock.append(dict(symbol=stock['symbol'],closing_change_pct=stock.get('pct'),
                             closing_eligible=stock.get('pct') is not None and abs(stock['pct'])>=config.threshold_pct,
                             first_eligible_at=moments[0]['eligible_at'] if moments else None,
                             last_eligible_at=moments[-1]['eligible_at'] if moments else None,
                             eligible_bar_count=len(moments),
                             eligible_before_entry_cutoff=stock['key'] in eligible,
                             model_status=trade['status'] if trade else ('ENTRY_WINDOW_CLOSED' if stock['key'] not in eligible else
                                 'REJECTED: '+', '.join(reasons) if reasons else 'NO_VALID_BREAKOUT'),
                             option=trade['option_symbol'] if trade else None,net_pnl=trade['net_pnl'] if trade else None))
    end_of_day_marks=[]
    for trade in positions.values():
        prior=[(when,row) for when,row in indices.get(trade['option_key'],{}).items()
               if when+delta<=cutoff and when>=datetime.fromisoformat(trade['entry_at'])]
        latest=max(prior,key=lambda pair:pair[0]) if prior else None
        mark=latest[1]['close'] if latest else None
        mark_end=latest[0]+delta if latest else None
        hypothetical_fee=costs(config,mark,trade['qty'],'sell') if mark is not None else None
        allowance=round(execution_cost_ticks*trade['tick']*trade['qty'],2)
        valuation=round((mark-trade['entry_price'])*trade['qty']-trade['entry_fee']-hypothetical_fee-
                        trade['entry_execution_allowance']-allowance,2) if mark is not None else None
        end_of_day_marks.append(dict(symbol=trade['symbol'],option_symbol=trade['option_symbol'],qty=trade['qty'],
            entry_price=trade['entry_price'],squareoff_at=cutoff.isoformat(),last_observed_close=mark,
            observed_bar_end=mark_end.isoformat() if mark_end else None,
            age_seconds_at_squareoff=(cutoff-mark_end).total_seconds() if mark_end else None,
            indicative_net_if_valued_at_last_trade=valuation,
            provenance='INDICATIVE_LAST_TRADED_PRICE_VALUATION_NOT_AN_EXIT_OR_VERIFIED_FILL'))
    indicative=(round(net+sum(m['indicative_net_if_valued_at_last_trade'] for m in end_of_day_marks),2)
                if all(m['indicative_net_if_valued_at_last_trade'] is not None for m in end_of_day_marks) else None)
    summary=dict(day=day.isoformat(),interval_minutes=interval,model='CONSERVATIVE_OHLC_TOUCH_BREAKOUT',
                 strategy_changed_in_live_worker=False,verified_execution=False,
                 stock_count=len(stocks),stock_history_count=sum(bool(v) for v in stock_data.values()),
                 intraday_eligible_stock_count=len(all_eligible),entry_window_eligible_stock_count=len(eligible),
                 required_option_contracts=len(audit_contracts),entry_window_option_contracts=len(contracts),
                 option_history_count=sum(bool(option_data.get(k)) for k in audit_contracts),signal_count=len(signals),
                 trade_count=len(trades),closed_count=len(closed),unresolved_count=len(positions),
                 wins=sum(t['net_pnl']>0 for t in closed),losses=sum(t['net_pnl']<0 for t in closed),
                 win_rate=100*sum(t['net_pnl']>0 for t in closed)/len(closed) if closed else 0,
                 starting_capital=config.capital,purchase_spend=spend,remaining_purchase_budget=round(config.capital-spend,2),
                 ending_available_cash=cash(),gross_pnl=round(sum(t['gross_pnl'] for t in closed),2),
                 estimated_charges=round(sum(t['entry_fee']+t['exit_fee'] for t in trades),2),
                 execution_cost_allowance=round(sum(t['entry_execution_allowance']+t['exit_execution_allowance'] for t in trades),2),
                 estimated_net_pnl=net if not positions else None,known_closed_net_pnl=net,
                 indicative_portfolio_net_at_last_observed_prices=indicative,
                 ambiguous_trade_count=sum(t['ambiguous'] for t in closed),rejection_counts=counts,
                 execution_cost_ticks_per_side=execution_cost_ticks,
                 stop_points=config.stop_points,target_points=config.target_points,entry_cutoff=config.no_entries_after.isoformat(),
                 eod_cutoff=config.eod_exit_at.isoformat(),model_eod_cutoff=cutoff.time().isoformat())
    return dict(summary=summary,trades=trades,signals=signals,rejections=rejections,by_stock=by_stock,
                capital_history=snapshots,eligibility_history=eligibility_history,end_of_day_marks=end_of_day_marks)


ASSUMPTIONS=[
    'Research estimate on real Upstox OHLCV, not verified paper/live executions. No historical bid/ask/depth liquidity filter can be verified.',
    'All discovered F&O stocks are checked; eligibility uses the immediately preceding completed stock candle versus its known previous-session close.',
    'The eligibility audit includes qualifiers through the last regular-session candle. Stocks first qualifying after the entry cutoff are recorded as ENTRY_WINDOW_CLOSED and never traded.',
    'Monthly expiry and ATM strike are selected using that preceding close, not the end-of-day stock/option selection. A new contract arms for one bar before entry.',
    'Arming requires an actual positive-volume option candle. Minutes with no trades do not arm a new contract; zero-volume carried prices cannot establish entries or exits.',
    'A strict crossing of the option high recorded before the current bar triggers a hypothetical buy at max(bar open, first tick above prior high). OHLC does not prove that tick was traded or executable.',
    'Exactly one lot and one entry per stock; cumulative purchases plus entry fees and modeled entry execution costs stay within the daily capital budget.',
    'As in the existing live engine, model entries at premiums of 5 or less are rejected because entry minus 5 would not be a positive stop premium.',
    'Stops/targets remain entry premium minus/plus 5. Opening gaps exit at the observed open; unordered both-hit bars assume stop first. An entry-bar stop whose low may precede entry also assumes the stop and is flagged ambiguous.',
    'Estimated charges use configured flat/turnover costs. Execution allowance is separately modeled as two option ticks per unit per side by default, covering spread/slippage; actual costs may differ.',
    'Same-bar signals use alphabetical stock order. Intrabar ordering and capital allocation are unknowable at candle resolution. Exit proceeds are not made available for same-bar entries.',
    'For a cutoff inside a candle (e.g. 15:20 with 15-minute data), the model rounds down to the last candle boundary (15:15), exits earlier, and disallows new entries from then. Missing EOD candles leave an unresolved result rather than a fabricated exit.',
    'For unresolved positions, a separate indicative end-of-day valuation uses the latest traded close known before square-off, less modeled costs. Its timestamp and age are shown. It is not a liquidation fill or complete realized P&L.',
    'One-minute, five-minute and fifteen-minute candles cannot reproduce tick-by-tick trades or establish historical executable liquidity. The live trading engine is unchanged.'
]


def write_results(result,directory):
    directory=Path(directory)
    directory.mkdir(parents=True,exist_ok=True)
    payload=json.dumps(result,ensure_ascii=False,allow_nan=False,indent=2)
    temp=directory/'results.json.tmp'
    temp.write_text(payload,encoding='utf-8')
    temp.replace(directory/'results.json')
    for name in ('trades','signals','rejections','by_stock','capital_history','eligibility_history','end_of_day_marks','candle_coverage'):
        rows=result.get(name,[])
        if rows:
            with (directory/f'{name}.csv').open('w',newline='',encoding='utf-8-sig') as handle:
                writer=csv.DictWriter(handle,fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
        else:
            (directory/f'{name}.csv').write_text('',encoding='utf-8')


def write_candles(data,metadata,path):
    """Portable actual-price export, retaining zero-volume bars as API observations."""
    columns=['instrument_key','symbol','underlying_key','type','expiry','strike','lot','tick',
             'timestamp','open','high','low','close','volume','oi','source']
    with Path(path).open('w',newline='',encoding='utf-8-sig') as handle:
        writer=csv.DictWriter(handle,fieldnames=columns)
        writer.writeheader()
        for key,rows in data.items():
            instrument=metadata.get(key,{})
            for row in rows:
                writer.writerow(dict(instrument_key=key,**{c:instrument.get(c) for c in columns[1:8]},
                                     **{c:row.get(c) for c in columns[8:]}))


def execute(day,interval=1,config=DEFAULTS):
    saved=config.data_dir/'market_reports'/f'{day}.json'
    report=json.loads(saved.read_text(encoding='utf-8'))
    if report.get('synthetic') is not False or report.get('source')!='UPSTOX_REAL_MARKET_DATA':
        raise ValueError('A real Upstox market report is required')
    provider=UpstoxProvider(config=config)
    directory=config.data_dir/'backtests'/day.isoformat()/f'{interval}m'
    downloader=Downloader(provider,day,interval,directory/'raw')
    try:
        universe_path=directory.parent/'instrument_metadata.json'
        if universe_path.exists():
            universe=json.loads(universe_path.read_text(encoding='utf-8'))
            if universe['day']!=day.isoformat():raise ValueError('Instrument metadata session mismatch')
            equities,options=universe['equities'],universe['options']
        else:
            if day!=datetime.now(IST).date():
                raise ValueError('Historical sessions require their archived instrument metadata; current expiries/lots cannot be substituted')
            equities,options=provider.universe(day)
            universe_path.parent.mkdir(parents=True,exist_ok=True)
            universe_path.write_text(json.dumps(dict(day=day.isoformat(),source='UPSTOX_NSE_INSTRUMENT_MASTER',
                downloaded_at=datetime.now(IST).isoformat(),equities=equities,options=options)),encoding='utf-8')
        stocks=[row for row in report['stocks'] if row['key'] in equities and positive(row.get('prev_close'))]
        stock_data,stock_errors=downloader.many([s['key'] for s in stocks],'Stocks')
        if not any(stock_data.values()):raise RuntimeError(f'No {interval}-minute stock candles available')
        plan,required,eligible=build_plan(stocks,stock_data,options,day,interval,config,include_after_cutoff=True)
        print(f'Intraday eligible stocks: {len(eligible)}; dynamic ATM contracts required: {len(required)}',flush=True)
        option_data,option_errors=downloader.many(required,'Options')
        if required and not any(option_data.values()):raise RuntimeError(f'No {interval}-minute option candles available')
        result=run_model(stocks,stock_data,options,option_data,day,interval,config)
        result.update(assumptions=ASSUMPTIONS,source='UPSTOX_V3_NATIVE_CANDLES',synthetic=False,
                      generated_at=datetime.now(IST).isoformat(),configuration=asdict(config),
                      stock_data_errors=stock_errors,option_data_errors=option_errors,
                      stock_candle_count=sum(len(v) for v in stock_data.values()),
                      option_candle_count=sum(len(v) for v in option_data.values()))
        coverage=[]
        for asset,data,metadata in [('STOCK',stock_data,{s['key']:s for s in stocks}),('OPTION',option_data,required)]:
            for key,rows in data.items():
                traded=[r for r in rows if r.get('volume',0)>0]
                coverage.append(dict(asset=asset,instrument_key=key,symbol=metadata[key]['symbol'],
                    regular_session_bar_count=len(rows),positive_volume_bar_count=len(traded),
                    zero_volume_bar_count=len(rows)-len(traded),
                    first_bar=rows[0]['timestamp'] if rows else None,last_bar=rows[-1]['timestamp'] if rows else None,
                    last_traded_bar=traded[-1]['timestamp'] if traded else None))
        result['candle_coverage']=coverage
        # Only source metadata contains Paths/clocks/sets; no credentials are included.
        result['configuration']=json.loads(json.dumps(result['configuration'],default=str))
        result['cost_sensitivity']=[run_model(stocks,stock_data,options,option_data,day,interval,config,ticks)['summary'] for ticks in (0,2,4)]
        write_results(result,directory)
        write_candles(stock_data,{s['key']:s for s in stocks},directory/'stock_candles.csv')
        write_candles(option_data,required,directory/'option_candles.csv')
        print(json.dumps(result['summary'],ensure_ascii=True,indent=2),flush=True)
        print('Results:',directory.resolve(),flush=True)
        return result
    finally:
        downloader.close()
        provider.close()


def main():
    parser=argparse.ArgumentParser(description='Research backtest on REAL Upstox candles; no orders or live ledger writes')
    parser.add_argument('--date',type=date.fromisoformat,default=datetime.now(IST).date())
    parser.add_argument('--interval',type=int,choices=(1,5,15),default=1)
    args=parser.parse_args()
    try:execute(args.date,args.interval)
    except Exception as exc:
        print(safe_error(exc),flush=True)
        return 1
    return 0


if __name__=='__main__':raise SystemExit(main())
