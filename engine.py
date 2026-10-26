"""Persistent paper strategy; exits, scanner and one-lot entries share observed data."""
from __future__ import annotations
from datetime import datetime, time
import json
from math import isfinite
from settings import IST, Settings, DEFAULTS
from persistence import connect, as_rows, get_dashboard, ensure_session, record_observations, session_config
from execution import sim_fill, spread_pct, costs, attribution, positive
from risk import metrics, rejection
from schedule import regular_schedule
from security import safe_error


def quote_fresh(q, now, max_age_seconds):
    if not q or not positive(q.get('ltp')) or not positive(q.get('last_trade_ms')):
        return False
    for stamp in (q['last_trade_ms'], q.get('quote_ms') or q['last_trade_ms']):
        age = now.timestamp()-stamp/1000
        if not -2 <= age <= max_age_seconds:
            return False
        if datetime.fromtimestamp(stamp/1000,IST).date() != now.date():
            return False
    return True


def choose_option(contracts, spot, day, kind):
    xs = [x for x in contracts.get(kind, []) if x['expiry'] >= day and x['lot'] > 0
          and x.get('weekly',False) is False and positive(x.get('strike'))]
    if not xs or not positive(spot):
        return None
    expiry = min(x['expiry'] for x in xs)
    return min((x for x in xs if x['expiry']==expiry),key=lambda x:(abs(x['strike']-spot),x['strike']))


def is_session(now, holidays=frozenset()):
    now=now.astimezone(IST)
    session=regular_schedule(now.date(),holidays)
    return bool(session and session.contains(now))


class PaperEngine:
    def __init__(self, db, provider, config=DEFAULTS, mode='live'):
        self.db, self.provider, self.c, self.mode = db, provider, config, mode

    def log(self, day, ts, message, level='INFO'):
        self.db.execute('INSERT INTO events(day,happened_at,level,message) VALUES(?,?,?,?)',
                        (day,ts,level,message[:800]))

    def heartbeat(self, now, state, error='', universe=0, scanned=0):
        self.db.execute('''INSERT INTO heartbeat(id,timestamp,mode,state,last_error,universe_size,scanned_count)
           VALUES(1,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET timestamp=excluded.timestamp,
           mode=excluded.mode,state=excluded.state,last_error=excluded.last_error,
           universe_size=excluded.universe_size,scanned_count=excluded.scanned_count''',
                        (now.isoformat(timespec='milliseconds'),self.mode,state,error[:800],universe,scanned))
        self.db.commit()

    def _open_trades(self, day=None):
        query='SELECT * FROM trades WHERE exit_at IS NULL'
        return as_rows(self.db.execute(query+' AND day=?' if day else query,(day,) if day else ()))

    def _signals(self, day):
        return as_rows(self.db.execute('SELECT * FROM signals WHERE day=?',(day,)))

    def _trades(self, day):
        return as_rows(self.db.execute('SELECT * FROM trades WHERE day=?',(day,)))

    def _position_state(self, day):
        return metrics(self._trades(day), self.c)

    def _status(self, row, status, ts):
        self.db.execute('UPDATE signals SET display_status=?,updated_at=? WHERE day=? AND underlying_key=?',
                        (status,ts,row['day'],row['underlying_key']))
        if status.startswith('Rejected') and status != row.get('display_status'):
            self.db.execute('INSERT INTO rejections(day,underlying_key,happened_at,reason) VALUES(?,?,?,?)',
                            (row['day'],row['underlying_key'],ts,status))

    def _exit(self, trade, q, price, reason, now, ambiguous=False):
        executed_at=datetime.fromtimestamp(q['execution_evidence_ms']/1000,IST) if q.get('execution_evidence_ms') else now
        ts=executed_at.isoformat(timespec='milliseconds')
        config=session_config(self.db,trade['day'],self.c)
        fee=costs(config,price,trade['qty'],'sell')
        gross=round((price-trade['entry_price'])*trade['qty'],2)
        pnl=round(gross-trade['entry_fee']-fee,2)
        spread,slip=attribution(q,trade['qty'],'sell',price)
        self.db.execute('''UPDATE trades SET exit_at=?,exit_price=?,exit_credit=?,exit_fee=?,exit_reason=?,
           realized_pnl=?,gross_pnl=?,exit_spread=?,exit_slippage=?,ambiguous=?,safety_status='CLOSED',
           pending_exit=NULL,mark_pnl=0,marked_bid=?,mark_at=? WHERE id=?''',
                        (ts,price,round(price*trade['qty']-fee,2),fee,reason,pnl,gross,spread,slip,
                         int(ambiguous),price,ts,trade['id']))
        self.db.execute('''INSERT INTO paper_orders(trade_id,happened_at,side,qty,fill_price,charges,
            spread_cost,depth_slippage,quote_payload) VALUES(?,?,'sell',?,?,?,?,?,?)''',
                        (trade['id'],ts,trade['qty'],price,fee,spread,slip,json.dumps(q,allow_nan=False)))
        self.db.execute("UPDATE signals SET status='CLOSED',display_status='Exited',updated_at=? WHERE day=? AND underlying_key=?",
                        (ts,trade['day'],trade['underlying_key']))
        self.log(trade['day'],ts,f"PAPER EXIT {trade['option_symbol']} {reason}: {price:.4f} x {trade['qty']}; net {pnl:.2f}"+(' AMBIGUOUS: stop-first, observed bid only' if ambiguous else ''))

    def _exit_positions(self, now, session, cutoff):
        day,ts=now.date().isoformat(),now.isoformat(timespec='milliseconds')
        positions=self._open_trades()
        if not positions:
            return
        if not session or not session.contains(now):
            for trade in positions:
                state='UNRESOLVED_EOD' if trade['day']<day or now.time()>=self.c.eod_exit_at else 'WAITING_FOR_SESSION'
                self.db.execute('UPDATE trades SET mark_pnl=NULL,safety_status=? WHERE id=?',(state,trade['id']))
                if trade['safety_status']!=state:
                    self.log(trade['day'],ts,'No executable in-session quote; position remains '+state,'ERROR')
            return
        try:
            quotes=self.provider.quotes({t['option_key'] for t in positions})
        except Exception:
            self.db.execute("UPDATE trades SET mark_pnl=NULL,safety_status='FEED_UNAVAILABLE' WHERE exit_at IS NULL")
            self.db.commit()
            raise
        if getattr(self,'_wall_clock',False):
            now=datetime.now(IST)
            day,ts=now.date().isoformat(),now.isoformat(timespec='milliseconds')
            if not session.contains(now):
                self.db.execute("UPDATE trades SET mark_pnl=NULL,safety_status='UNRESOLVED_EOD' WHERE exit_at IS NULL")
                return
        record_observations(self.db,day,ts,quotes)
        for trade in positions:
            q=quotes.get(trade['option_key'])
            stale=not quote_fresh(q,now,self.c.max_quote_age)
            if stale:
                self.db.execute("UPDATE trades SET mark_pnl=NULL,safety_status=? WHERE id=?",
                                ('UNRESOLVED_EOD' if now>=cutoff or trade['day']<day else 'STALE_QUOTE',trade['id']))
                continue
            self.db.execute('UPDATE trades SET current_ltp=? WHERE id=?',(q['ltp'],trade['id']))
            # Ordered stream ticks preserve observed exits within the worker interval.
            after=max(trade['last_quote_ms'] or 0,int(datetime.fromisoformat(trade['entry_at']).timestamp()*1000))
            samples=[x for x in q.get('ticks',[]) if (x.get('quote_ms') or x['last_trade_ms']) > after]
            samples=sorted(samples,key=lambda x:x.get('quote_ms') or x['last_trade_ms'])
            samples.append(q)
            closed=False
            pending=trade['pending_exit']
            for sample in samples:
                if not quote_fresh(sample,now,self.c.max_quote_age):
                    continue
                fill=sim_fill(sample,trade['qty'],'sell')
                reason=pending if pending!='AMBIGUOUS_STOP' else None
                ambiguous=bool(trade['ambiguous'])
                if pending=='AMBIGUOUS_STOP' and fill is not None and fill<=trade['sl']:
                    reason='STOP_LOSS'
                if trade['day']<day:
                    reason='SYSTEM_SAFETY'
                elif now>=cutoff:
                    reason=reason or 'EOD_SQUARE_OFF'
                # Only explicit interval ranges wholly AFTER the previous observation may
                # flag an unordered crossing. Never use session high/low to infer an exit.
                bounded=(sample.get('interval_from_ms',0) >= max(trade['last_quote_ms'] or 0,
                         int(datetime.fromisoformat(trade['entry_at']).timestamp()*1000))
                         and positive(sample.get('interval_low')) and positive(sample.get('interval_high')))
                both=bounded and sample['interval_low']<=trade['sl'] and sample['interval_high']>=trade['tp']
                if both and reason not in {'SYSTEM_SAFETY','EOD_SQUARE_OFF'}:
                    reason,ambiguous='STOP_LOSS',True
                    # Stop-first may only use an actually observed full-lot stop-side
                    # bid. Without that evidence the outcome is explicitly unresolved.
                    evidence=[sample]+sample.get('interval_quotes',[])
                    executable=[]
                    for observed in evidence:
                        stamp=observed.get('quote_ms') or observed.get('last_trade_ms',0)
                        if not sample['interval_from_ms'] <= stamp <= (sample.get('quote_ms') or sample['last_trade_ms']):
                            continue
                        value=sim_fill(observed,trade['qty'],'sell')
                        if quote_fresh(observed,now,self.c.max_quote_age) and value is not None and value<=trade['sl']:
                            executable.append((value,observed))
                    if executable:
                        fill,sample=min(executable,key=lambda item:item[0])
                        sample=dict(sample,execution_evidence_ms=sample.get('quote_ms') or sample['last_trade_ms'])
                    else:
                        pending='AMBIGUOUS_STOP'
                        self.db.execute('UPDATE trades SET ambiguous=1 WHERE id=?',(trade['id'],))
                        continue
                elif not reason and (sample['ltp']<=trade['sl'] or (fill is not None and fill<=trade['sl'])):
                    reason='STOP_LOSS'
                elif not reason and pending!='AMBIGUOUS_STOP' and fill is not None and fill>=trade['tp']:
                    reason='TARGET'
                if reason and fill is not None:
                    # Current observed bid is the only fill assumption when interval order
                    # is unknowable. It is never clamped to an unavailable stop/target.
                    ambiguous=ambiguous or bool(sample.get('overflow'))
                    self._exit(trade,sample,fill,reason,now,ambiguous)
                    closed=True
                    break
                if reason:
                    pending=reason
            if not closed:
                fill=sim_fill(q,trade['qty'],'sell')
                fee=costs(self.c,fill,trade['qty'],'sell') if fill is not None else 0
                mark=round((fill-trade['entry_price'])*trade['qty']-trade['entry_fee']-fee,2) if fill is not None else None
                safety='AMBIGUOUS_NO_STOP_BID' if pending=='AMBIGUOUS_STOP' else ('EXIT_PENDING' if pending else ('OPEN' if fill is not None else 'MISSING_BID_DEPTH'))
                self.db.execute('''UPDATE trades SET marked_bid=?,mark_pnl=?,mark_at=?,safety_status=?,
                    last_quote_ms=?,pending_exit=? WHERE id=?''',
                                (fill,mark,ts,safety,q.get('quote_ms') or q['last_trade_ms'],pending,trade['id']))

    def cycle(self, now=None):
        self._wall_clock=now is None
        now=now or datetime.now(IST)
        if now.tzinfo is None:
            raise ValueError('Trading timestamps must be timezone-aware')
        now=now.astimezone(IST)
        day,ts=now.date().isoformat(),now.isoformat(timespec='milliseconds')
        calendar_error=''
        try:
            session=self.provider.schedule(now.date()) if self.mode=='live' and hasattr(self.provider,'schedule') else regular_schedule(now.date(),self.c.holidays)
        except Exception as exc:
            # Calendar failure blocks entries, but regular-hours exits remain possible.
            session=regular_schedule(now.date(),self.c.holidays)
            calendar_error=safe_error(exc,getattr(self.provider,'token',''))
        cutoff=session.cutoff(self.c.eod_exit_at) if session else datetime.combine(now.date(),self.c.eod_exit_at,IST)
        with self.db:
            self._exit_positions(now,session,cutoff)
        if self.db.execute('SELECT 1 FROM sessions WHERE day=?',(day,)).fetchone():
            self.snapshot(day,ts)
        # Write revised summaries for overdue positions that were finally resolved.
        for old in self.db.execute('SELECT day FROM sessions WHERE day<?',(day,)).fetchall():
            self.summarize(old[0],now)
        if not session or not session.contains(now):
            if now>=cutoff:
                self.summarize(day,now)
            self.heartbeat(now,'MARKET_CLOSED',calendar_error)
            return
        with self.db:
            ensure_session(self.db,day,ts,self.mode,self.c)
        if calendar_error:
            self.heartbeat(now,'CALENDAR_UNAVAILABLE',calendar_error)
            return
        # At the cutoff only exits and summaries run. New entries cannot race square-off.
        if now>=cutoff:
            self.summarize(day,now)
            self.heartbeat(now,'EOD_EXIT_WINDOW')
            return
        equities,options=self.provider.universe(now.date())
        if hasattr(self.provider,'set_stream_keys'):
            keys=set(equities)|{s['option_key'] for s in self._signals(day)}|{t['option_key'] for t in self._open_trades()}
            self.provider.set_stream_keys(keys)
        stock_quotes=self.provider.quotes(equities.keys())
        if self._wall_clock:
            now=datetime.now(IST)
            ts=now.isoformat(timespec='milliseconds')
        fresh={k:q for k,q in stock_quotes.items() if k in equities and quote_fresh(q,now,self.c.max_quote_age)
               and positive(q.get('prev_close')) and q.get('volume',0)>=self.c.min_equity_volume}
        # Always calculate momentum from price/previous close, never trust external pct.
        for q in fresh.values():
            q['pct']=100*(q['ltp']-q['prev_close'])/q['prev_close']
        up=sorted(((k,q) for k,q in fresh.items() if q['pct']>=self.c.threshold_pct),key=lambda x:-x[1]['pct'])
        down=sorted(((k,q) for k,q in fresh.items() if q['pct']<=-self.c.threshold_pct),key=lambda x:x[1]['pct'])
        if self.c.top_per_side:
            up,down=up[:self.c.top_per_side],down[:self.c.top_per_side]
        candidates=dict(up+down)
        can_enter=now < min(datetime.combine(now.date(),self.c.no_entries_after,IST),cutoff)
        # All entry evaluation, observations and state advancement are one atomic write.
        self.db.execute('BEGIN IMMEDIATE')
        try:
            record_observations(self.db,day,ts,stock_quotes)
            prior={s['underlying_key']:s for s in self._signals(day)}
            for key,q in candidates.items():
                traded=self.db.execute('SELECT 1 FROM trades WHERE day=? AND underlying_key=?',(day,key)).fetchone()
                if traded and self.c.one_entry_per_stock:
                    continue
                kind='CE' if q['pct']>=self.c.threshold_pct else 'PE'
                opt=choose_option(options.get(key,{}),q['ltp'],day,kind)
                if not opt:
                    self.log(day,ts,f'{equities[key]} has no valid monthly stock-option contract','WARN')
                    continue
                old=prior.get(key)
                if old and old['status']=='OPEN':
                    continue
                # Re-arm when direction or nearest ATM changes, so references never leak
                # between contracts. A new contract must establish its own prior high.
                if old and old['option_key']==opt['key'] and old['status']!='CLOSED':
                    continue
                values=(day,key,equities[key],opt['key'],opt['symbol'],kind,opt['expiry'],opt['strike'],opt['lot'],ts,ts,q['pct'],opt.get('tick',.05))
                self.db.execute('''INSERT INTO signals
                  (day,underlying_key,symbol,option_key,option_symbol,kind,expiry,strike,lot,reference_high,
                   prev_trade_ms,status,created_at,updated_at,spot_change_pct,tick,display_status)
                  VALUES(?,?,?,?,?,?,?,?,?,0,0,'NEW',?,?,?,?,'Watching') ON CONFLICT(day,underlying_key) DO UPDATE SET
                  option_key=excluded.option_key,option_symbol=excluded.option_symbol,kind=excluded.kind,
                  expiry=excluded.expiry,strike=excluded.strike,lot=excluded.lot,reference_high=0,prev_trade_ms=0,
                  status='NEW',display_status='Watching',tick=excluded.tick,confirm_count=0,confirm_high=NULL,
                  updated_at=excluded.updated_at''',values)
                self.db.execute('INSERT OR REPLACE INTO instruments(day,instrument_key,metadata) VALUES(?,?,?)',
                                (day,opt['key'],json.dumps(opt)))
            signals=self._signals(day)
            active={s['option_key'] for s in signals if s['status'] in ('NEW','ARMED')}
            option_quotes=self.provider.quotes(active) if active else {}
            record_observations(self.db,day,ts,option_quotes)
            for row in signals:
                if row['status'] in ('NEW','ARMED'):
                    self._evaluate(row,option_quotes.get(row['option_key']),fresh.get(row['underlying_key']),now,can_enter)
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        self.snapshot(day,ts)
        feed=getattr(self.provider,'feed_state','MOCKED' if self.mode=='live' else 'SYNTHETIC')
        self.heartbeat(now,('LIVE_PAPER: '+feed) if self.mode=='live' else 'SYNTHETIC_REPLAY',universe=len(equities),scanned=len(fresh))

    def _evaluate(self,row,q,stock,now,can_enter):
        if self._wall_clock:
            now=datetime.now(IST)
            session=self.provider.schedule(now.date()) if hasattr(self.provider,'schedule') else regular_schedule(now.date(),self.c.holidays)
            can_enter=bool(session and session.contains(now) and now<session.cutoff(self.c.eod_exit_at)
                           and now.time()<self.c.no_entries_after)
        day,ts=row['day'],now.isoformat(timespec='milliseconds')
        if not quote_fresh(q,now,self.c.max_quote_age):
            self._status(row,'Rejected — stale quote' if q else 'Rejected — missing option quote',ts)
            self.db.execute('UPDATE signals SET confirm_count=0,confirm_high=NULL WHERE day=? AND underlying_key=?',(day,row['underlying_key']))
            return
        if self._wall_clock and not quote_fresh(stock,now,self.c.max_quote_age):
            self._status(row,'Rejected — stale stock quote',ts)
            return
        if not positive(q.get('high')) or q['high']+1e-8 < q['ltp']:
            self._status(row,'Rejected — invalid day high',ts)
            return
        if q['last_trade_ms'] <= row['prev_trade_ms']:
            # Repeated REST snapshots or out-of-order trades cannot trigger a breakout.
            return
        old_high=row['reference_high']
        new_high=max(old_high,q['high'],q['ltp'])
        right=stock and ((row['kind']=='CE' and stock['pct']>=self.c.threshold_pct) or
                        (row['kind']=='PE' and stock['pct']<=-self.c.threshold_pct))
        reference=row['confirm_high'] if row['confirm_count'] and row['confirm_high'] else old_high
        buffer=row['tick']*self.c.breakout_buffer_ticks
        breakout=row['status']=='ARMED' and q['ltp']>reference+buffer+1e-8
        count=(row['confirm_count']+1) if breakout and right else 0
        status='Waiting for breakout' if right else 'Watching — momentum no longer eligible'
        liquidity=(q.get('volume',0)>=self.c.min_option_volume and spread_pct(q)<=self.c.max_spread_pct
                   and sim_fill(q,row['lot'],'buy') is not None and sim_fill(q,row['lot'],'sell') is not None)
        if not liquidity:
            status='Rejected — liquidity'
        elif breakout and right:
            status='Signal detected'
            if not can_enter:
                status='Watching — entry window closed'
            elif count >= self.c.confirmation_ticks:
                execution=sim_fill(q,row['lot'],'buy')
                fee=costs(self.c,execution,row['lot'],'buy')
                spend=round(execution*row['lot']+fee,2)
                state=self._position_state(day)
                reason=rejection(state,spend,self.c)
                if self._open_trades() and any(t['day']<day for t in self._open_trades()):
                    reason='Rejected — unresolved prior session'
                if self.c.one_entry_per_stock and self.db.execute('SELECT 1 FROM trades WHERE day=? AND underlying_key=?',(day,row['underlying_key'])).fetchone():
                    reason='Rejected — duplicate stock'
                if execution<=self.c.stop_points:
                    reason='Rejected — nonpositive stop premium'
                self.db.execute('''INSERT INTO entry_signals(day,underlying_key,option_key,happened_at,
                    reference_high,price,trade_ms,decision) VALUES(?,?,?,?,?,?,?,?)''',
                    (day,row['underlying_key'],row['option_key'],ts,reference,q['ltp'],q['last_trade_ms'],reason or 'PAPER_BUY'))
                if reason:
                    status=reason
                else:
                    self._enter(row,q,execution,fee,spend,reference,now)
                    status='Paper position open'
        self._status(row,status,ts)
        self.db.execute('''UPDATE signals SET reference_high=?,prev_trade_ms=?,current_ltp=?,spot_change_pct=?,
            status=CASE WHEN status='NEW' THEN 'ARMED' ELSE status END,confirm_count=?,confirm_high=?,updated_at=?
            WHERE day=? AND underlying_key=?''',
            (new_high,q['last_trade_ms'],q['ltp'],stock['pct'] if stock else None,
             count,reference if count else None,ts,day,row['underlying_key']))

    def _enter(self,row,q,price,fee,spend,reference,now):
        ts=now.isoformat(timespec='milliseconds')
        sl,tp=round(price-self.c.stop_points,6),round(price+self.c.target_points,6)
        bid=sim_fill(q,row['lot'],'sell')
        mark=round((bid-price)*row['lot']-fee-costs(self.c,bid,row['lot'],'sell'),2)
        spread,slip=attribution(q,row['lot'],'buy',price)
        cur=self.db.execute('''INSERT INTO trades
           (day,underlying_key,symbol,option_key,option_symbol,kind,expiry,strike,qty,breakout_high,
            entry_at,entry_price,entry_spend,sl,tp,entry_fee,marked_bid,mark_pnl,mark_at,
            entry_ltp,entry_spread,entry_slippage,last_quote_ms)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            (row['day'],row['underlying_key'],row['symbol'],row['option_key'],row['option_symbol'],row['kind'],
             row['expiry'],row['strike'],row['lot'],reference,ts,price,spend,sl,tp,fee,bid,mark,ts,
             q['ltp'],spread,slip,q.get('quote_ms') or q['last_trade_ms']))
        self.db.execute('UPDATE trades SET current_ltp=? WHERE id=?',(q['ltp'],cur.lastrowid))
        self.db.execute('''INSERT INTO paper_orders(trade_id,happened_at,side,qty,fill_price,charges,
            spread_cost,depth_slippage,quote_payload) VALUES(?,?,'buy',?,?,?,?,?,?)''',
            (cur.lastrowid,ts,row['lot'],price,fee,spread,slip,json.dumps(q,allow_nan=False)))
        self.db.execute("UPDATE signals SET status='OPEN' WHERE day=? AND underlying_key=?",(row['day'],row['underlying_key']))
        self.log(row['day'],ts,f"PAPER BUY {row['option_symbol']} one lot ({row['lot']}) @ {price:.4f}; SL {sl:.4f}; TP {tp:.4f}")

    def snapshot(self,day,ts):
        state=self._position_state(day)
        self.db.execute('INSERT OR REPLACE INTO capital_history(day,happened_at,spent,deployed,available,realized) VALUES(?,?,?,?,?,?)',
                        (day,ts,state['spent'],state['deployed'],state['available'],state['realized']))
        self.db.commit()

    def summarize(self,day,now):
        exists=self.db.execute('SELECT 1 FROM sessions WHERE day=?',(day,)).fetchone()
        if not exists:
            return
        trades=self._trades(day)
        config=session_config(self.db,day,self.c)
        state=metrics(trades,config)
        closed=[t for t in trades if t['exit_at']]
        state.update(day=day,mode=self.mode,synthetic=self.mode!='live',
                     gross_profit=round(sum(max(t['gross_pnl'] or 0,0) for t in closed),2),
                     gross_loss=round(sum(min(t['gross_pnl'] or 0,0) for t in closed),2),
                     status='UNRESOLVED' if state['open_count'] else 'COMPLETE',trades=trades)
        payload=json.dumps(state,ensure_ascii=False,sort_keys=True)
        self.db.execute('INSERT OR REPLACE INTO daily_summaries(day,updated_at,payload) VALUES(?,?,?)',
                        (day,now.isoformat(),payload))
        self.db.execute('UPDATE sessions SET state=? WHERE day=?',(state['status'],day))
        self.db.commit()
        directory=self.c.data_dir/'summaries'/self.mode
        directory.mkdir(parents=True,exist_ok=True)
        target=directory/f'{day}.json'
        temp=target.with_suffix('.json.tmp')
        temp.write_text(payload,encoding='utf-8')
        temp.replace(target)
