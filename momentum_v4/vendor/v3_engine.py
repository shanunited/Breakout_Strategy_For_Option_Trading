"""Persistent V3: dual stock qualification -> locked option high retest -> 5% trail.

All economics are Decimal. Only this state machine decides V3 paper trades.
It never accepts a broker order client or calls a brokerage order endpoint.
"""
from datetime import datetime,timedelta
from uuid import uuid5,NAMESPACE_URL
import json
from settings import IST
from schedule import regular_schedule
from v3_config import V3_DEFAULTS
from v3_execution import D,ZERO,fill,spread_pct,stop_level,money,tick_round
from v3_store import rows,save_row,dumps,session
from v3_analytics import summary


def at_ms(value):return datetime.fromtimestamp(int(value)/1000,IST).isoformat(timespec='milliseconds')


def clean(q):return {key:value for key,value in q.items() if key not in {'ticks','overflow'}}


def fresh(q,now,age):
    try:
        if D(q.get('ltp',0))<=0:return False
        for key in ['last_trade_ms','quote_ms']:
            stamp=int(q.get(key,0))
            if not -2<=now.timestamp()-stamp/1000<=age:return False
            if datetime.fromtimestamp(stamp/1000,IST).date()!=now.date():return False
        return True
    except (ValueError,TypeError,AttributeError,OverflowError):return False


def qualification(price,previous,opening):
    price,previous,opening=map(D,(price,previous,opening))
    if min(price,previous,opening)<=0:raise ValueError('Positive regular open and previous close required')
    pc=(price-previous)/previous*100;op=(price-opening)/opening*100
    bull=pc>=3 or op>=3;bear=pc<=-3 or op<=-3
    if bull and bear:return 'CONFLICT',pc,op,'CONTRADICTORY_REFERENCES'
    kind='CE' if bull else 'PE' if bear else None
    refs=[]
    if kind:
        if (pc>=3 if kind=='CE' else pc<=-3):refs.append('PREVIOUS_CLOSE')
        if (op>=3 if kind=='CE' else op<=-3):refs.append('SESSION_OPEN')
    return kind,pc,op,'+'.join(refs)


def select_option(contracts,spot,day,kind):
    valid=[]
    for item in contracts.get(kind,[]):
        try:
            if (item.get('weekly',False) is False and item['expiry']>=day and item['lot']>0
                    and D(item['tick'])>0 and D(item['strike'])>0 and item['key'] and item['symbol']):valid.append(item)
        except (KeyError,ValueError,TypeError):continue
    if not valid:return None
    expiry=min(c['expiry'] for c in valid)
    return min((c for c in valid if c['expiry']==expiry),key=lambda c:(abs(D(c['strike'])-D(spot)),D(c['strike']),c['key']))


class RetestEngine:
    def __init__(self,db,provider,config=V3_DEFAULTS,mode='live'):
        self.db,self.provider,self.c,self.mode=db,provider,config,mode
        self.universe_size=0;self.scanned=0;self.requested=0
        self.dirty_days=set()
        self.active_schedule=None;self.actual_cutoff=None;self.actual_entry_cutoff=None

    def event(self,day,key,when,event,premium=None,state=None,trade_id=None,**details):
        save_row(self.db,'state_events',dict(day=day,underlying_key=key,trade_id=trade_id,
            happened_at=when,state=state,event=event,premium=D(premium) if premium is not None else None,details=dumps(details)))

    def setup(self,day,key):
        row=self.db.execute('SELECT * FROM setups WHERE day=? AND underlying_key=?',(day,key)).fetchone()
        return dict(row) if row else None

    def transition(self,row,state,when,premium=None,**details):
        previous=row['state']
        save_row(self.db,'setups',dict(state=state,updated_at=when,status_detail=details.get('reason','')),
                 dict(day=row['day'],underlying_key=row['underlying_key']))
        row.update(state=state,updated_at=when)
        self.event(row['day'],row['underlying_key'],when,'STATE_ENTERED',premium,state,previous=previous,**details)

    def quality(self,row,when,reason,premium=None):
        if row.get('status_detail')!=reason:
            self.event(row['day'],row['underlying_key'],when,'DATA_QUALITY',premium,row['state'],reason=reason)
        save_row(self.db,'setups',dict(status_detail=reason),dict(day=row['day'],underlying_key=row['underlying_key']))

    def observe(self,day,key,q):
        self.db.execute('''INSERT OR IGNORE INTO observations(day,instrument_key,observed_at,trade_ms,source,payload)
            VALUES(?,?,?,?,?,?)''',(day,key,at_ms(q['quote_ms']),q['last_trade_ms'],q.get('source','UNKNOWN'),dumps(clean(q))))

    def stock(self,key,symbol,q,now,schedule,options,can_enter):
        day=now.date().isoformat();when=at_ms(q['last_trade_ms'])
        if not fresh(q,now,self.c.max_quote_age):return False
        if q['last_trade_ms']<schedule.opened.timestamp()*1000:return False
        prior=self.db.execute('SELECT last_trade_ms,quality FROM market_stocks WHERE day=? AND instrument_key=?',(day,key)).fetchone()
        if prior and (q['last_trade_ms']<prior[0] or (q['last_trade_ms']==prior[0] and prior[1]=='VALID')):return True
        quality='VALID'
        try:
            candle_day=datetime.fromtimestamp(int(q.get('session_ms') or 0)/1000,IST).date()
            if candle_day!=now.date():raise ValueError('Session OHLC timestamp does not belong to today')
            if int(q.get('volume',0))<=0:raise ValueError('No confirmed regular-session trade volume')
            kind,pc,op,reference=qualification(q['ltp'],q.get('prev_close',0),q.get('open',0))
        except (ValueError,OverflowError):
            kind,pc,op,reference=None,None,None,'';quality='DATA ERROR: confirmed regular open / previous close unavailable'
        self.db.execute('''INSERT INTO market_stocks VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(day,instrument_key) DO UPDATE SET previous_close=excluded.previous_close,
            session_open=excluded.session_open,ltp=excluded.ltp,change_previous=excluded.change_previous,
            change_open=excluded.change_open,observed_at=excluded.observed_at,last_trade_ms=excluded.last_trade_ms,
            payload=excluded.payload,quality=excluded.quality''',
            (day,key,symbol,str(q.get('prev_close',0)),str(q.get('open',0)),str(q['ltp']),
             str(pc) if pc is not None else None,str(op) if op is not None else None,when,q['last_trade_ms'],dumps(clean(q)),quality))
        row=self.setup(day,key)
        if not row:
            save_row(self.db,'setups',dict(day=day,underlying_key=key,symbol=symbol,state='NOT_QUALIFIED',created_at=when,updated_at=when))
            row=self.setup(day,key)
        if self.db.execute('SELECT 1 FROM legacy_entry_locks WHERE day=? AND underlying_key=?',(day,key)).fetchone():
            if row['state']!='COMPLETED_FOR_DAY':
                self.transition(row,'COMPLETED_FOR_DAY',when,reason='A legacy paper entry already used this stock today')
            return True
        if row['kind']:return True  # Direction and qualification remain locked all session.
        if quality!='VALID':
            self.quality(row,when,quality)
            return True
        if row['status_detail'].startswith('DATA ERROR'):
            save_row(self.db,'setups',dict(status_detail=''),dict(day=day,underlying_key=key))
        if kind=='CONFLICT':
            if row['state']!='CONFLICT':self.transition(row,'CONFLICT',when,q['ltp'],reason='Wait until a later observation is unambiguous')
            return True
        if not kind:
            if row['state']=='CONFLICT':self.transition(row,'NOT_QUALIFIED',when,q['ltp'],reason='Conflict cleared; neither direction qualifies')
            return True
        when=at_ms(q['quote_ms'])  # qualification exists when its confirming observation is known
        save_row(self.db,'setups',dict(kind=kind,qualified_at=when,qualification_ms=q['quote_ms'],
            qualification_reference=reference,qualification_price=D(q['ltp']),previous_close=D(q['prev_close']),session_open=D(q['open'])),
            dict(day=day,underlying_key=key))
        row=self.setup(day,key)
        self.transition(row,'STOCK_QUALIFIED',when,q['ltp'],reference=reference,change_previous=pc,change_open=op,
                        underlying_trade_at=at_ms(q['last_trade_ms']))
        self.observe(day,key,q)
        self.lock_option(row,options.get(key,{}),when)
        if not can_enter:self.quality(self.setup(day,key),when,'ENTRY WINDOW CLOSED')
        return True

    def lock_option(self,row,options,when):
        if row['option_key']:return
        contract=select_option(options,row['qualification_price'],row['day'],row['kind'])
        if not contract or not contract.get('key') or D(contract.get('tick',0))<=0 or int(contract.get('lot',0))<=0:
            self.quality(row,when,'DATA ERROR: no suitable monthly contract metadata')
            return
        save_row(self.db,'setups',dict(option_key=contract['key'],option_symbol=contract['symbol'],
            strike=D(contract['strike']),expiry=contract['expiry'],lot=int(contract['lot']),tick=D(contract['tick'])),
            dict(day=row['day'],underlying_key=row['underlying_key']))
        row=self.setup(row['day'],row['underlying_key'])
        self.transition(row,'OPTION_LOCKED',when,contract=contract)

    def entry(self,row,q,now):
        when=at_ms(q['quote_ms']);tick=D(row['tick'])
        spread=spread_pct(q,tick)
        bid=fill(q,row['lot'],'sell',tick,self.c)
        buy=fill(q,row['lot'],'buy',tick,self.c)
        reason=''
        if spread is None:reason='LIQUIDITY REJECTED: missing or crossed book'
        elif spread>D(self.c.max_spread_pct):reason='LIQUIDITY REJECTED: wide spread'
        elif int(q.get('volume',0))<self.c.min_option_volume:reason='LIQUIDITY REJECTED: no volume'
        elif bid is None or buy is None:reason='LIQUIDITY REJECTED: insufficient one-lot depth'
        if reason:
            self.quality(row,when,reason,q['ltp']);return
        if self.db.execute('SELECT 1 FROM trades WHERE day=? AND underlying_key=?',(row['day'],row['underlying_key'])).fetchone():return
        if self.db.execute('SELECT 1 FROM legacy_entry_locks WHERE day=? AND underlying_key=?',(row['day'],row['underlying_key'])).fetchone():
            self.quality(row,when,'COMPLETED FOR DAY: legacy entry already filled');return
        if self.db.execute('SELECT 1 FROM trades WHERE exit_at IS NULL AND quarantined_at IS NULL AND day<?',(row['day'],)).fetchone():
            self.quality(row,when,'UNRESOLVED PRIOR SESSION: new entries blocked');return
        trade_id=str(uuid5(NAMESPACE_URL,f"upstox-paper-v3:{row['day']}:{row['underlying_key']}"))
        theoretical,stop,distance=stop_level(buy['price'],tick)
        record=dict(id=trade_id,day=row['day'],underlying_key=row['underlying_key'],symbol=row['symbol'],kind=row['kind'],
            option_key=row['option_key'],option_symbol=row['option_symbol'],strike=D(row['strike']),expiry=row['expiry'],
            qty=row['lot'],tick=tick,entry_at=when,entry_ms=q['quote_ms'],entry_price=buy['price'],entry_fee=buy['fee'],
            initial_sl=stop,initial_theoretical_sl=theoretical,initial_effective_distance_pct=distance,
            highest_premium=buy['price'],lowest_premium=buy['price'],trailing_sl=stop,effective_distance_pct=distance,
            current_ltp=D(q['ltp']),safety_status='TRAILING_STOP_ACTIVE',last_premium_ms=q['last_trade_ms'],last_quote_ms=q['quote_ms'])
        save_row(self.db,'trades',record)
        exposure=sum((D(t['entry_price'])*t['qty'] for t in rows(self.db,'SELECT entry_price,qty FROM trades WHERE day=? AND exit_at IS NULL AND quarantined_at IS NULL',(row['day'],))),ZERO)
        prior_peak=self.db.execute('SELECT amount FROM exposure_peak WHERE day=?',(row['day'],)).fetchone()
        peak=max(exposure,D(prior_peak[0]) if prior_peak else ZERO)
        self.db.execute('INSERT OR REPLACE INTO exposure_peak VALUES(?,?)',(row['day'],str(peak)))
        self.persist_fill(trade_id,'buy',q,buy,row['lot'])
        save_row(self.db,'trailing_updates',dict(trade_id=trade_id,happened_at=when,premium_ms=q['last_trade_ms'],
            highest_premium=buy['price'],theoretical_sl=theoretical,effective_sl=stop,effective_distance_pct=distance))
        self.transition(row,'PAPER_POSITION_OPEN',when,q['ltp'],trade_id=trade_id,executed=buy['price'])
        row=self.setup(row['day'],row['underlying_key'])
        self.transition(row,'TRAILING_STOP_ACTIVE',when,q['ltp'],trade_id=trade_id,initial_sl=stop,
                        theoretical_sl=theoretical,effective_distance_pct=distance)
        self.mark(dict(record),q,now)

    def persist_fill(self,trade_id,side,q,execution,qty):
        save_row(self.db,'fills',dict(trade_id=trade_id,side=side,happened_at=at_ms(q['quote_ms']),qty=qty,
            **execution,quote_payload=dumps(clean(q))))

    def mark(self,trade,q,now):
        result=fill(q,trade['qty'],'sell',trade['tick'],self.c)
        gross=money((result['price']-D(trade['entry_price']))*trade['qty']) if result else None
        net=money(gross-D(trade['entry_fee'])-result['fee']) if result else None
        save_row(self.db,'trades',dict(marked_bid=result['price'] if result else None,mark_at=at_ms(q['quote_ms']),
            current_ltp=D(q['ltp']),gross_unrealized=gross,net_unrealized=net,
            safety_status=('EXIT_PENDING' if result else 'EXIT_PENDING_NO_BID') if trade.get('pending_exit') else 'TRAILING_STOP_ACTIVE' if result else 'MISSING_BID_DEPTH'),dict(id=trade['id']))

    def exit(self,trade,q,reason):
        when=at_ms(q['quote_ms']);tick=D(trade['tick'])
        execution=fill(q,trade['qty'],'sell',tick,self.c)
        spread=spread_pct(q,tick)
        if spread is None or spread>D(self.c.max_spread_pct):
            self.event(trade['day'],trade['underlying_key'],when,'EXIT_LIQUIDITY_WARNING',q['ltp'],
                       trade_id=trade['id'],spread_pct=spread,reason='Risk exit uses available bid even when spread is wide')
        if execution is None:
            save_row(self.db,'trades',dict(pending_exit=reason,safety_status='EXIT_PENDING_NO_BID',gross_unrealized=None,net_unrealized=None),dict(id=trade['id']))
            self.event(trade['day'],trade['underlying_key'],when,'EXIT_PENDING_NO_BID',q['ltp'],trade_id=trade['id'],reason=reason)
            return False
        gross=money((execution['price']-D(trade['entry_price']))*trade['qty'])
        net=money(gross-D(trade['entry_fee'])-execution['fee'])
        self.dirty_days.add(trade['day'])
        save_row(self.db,'trades',dict(exit_at=when,exit_ms=q['quote_ms'],exit_price=execution['price'],exit_fee=execution['fee'],
            exit_reason=reason,gross_pnl=gross,net_pnl=net,safety_status='COMPLETED_FOR_DAY',pending_exit=None,
            marked_bid=execution['price'],current_ltp=D(q['ltp']),mark_at=when,gross_unrealized=ZERO,net_unrealized=ZERO,
            mfe=money(D(trade['highest_premium'])-D(trade['entry_price'])),
            mae=money(D(trade['lowest_premium'])-D(trade['entry_price']))),dict(id=trade['id']))
        self.persist_fill(trade['id'],'sell',q,execution,trade['qty'])
        row=self.setup(trade['day'],trade['underlying_key'])
        self.transition(row,reason,when,q['ltp'],trade_id=trade['id'],executed=execution['price'],gross=gross,net=net)
        self.transition(self.setup(trade['day'],trade['underlying_key']),'COMPLETED_FOR_DAY',when,q['ltp'],trade_id=trade['id'])
        return True

    def position(self,trade,q,now,cutoff):
        when=at_ms(q['last_trade_ms']);ltp=D(q['ltp'])
        if q['quote_ms']<=trade['last_quote_ms'] or q['last_trade_ms']<trade['last_premium_ms']:return
        if q['last_trade_ms']==trade['last_premium_ms'] and trade.get('current_ltp') is not None and ltp!=D(trade['current_ltp']):
            save_row(self.db,'trades',dict(gross_unrealized=None,net_unrealized=None,safety_status='DATA_ERROR'),dict(id=trade['id']))
            self.event(trade['day'],trade['underlying_key'],at_ms(q['quote_ms']),'DATA_QUALITY',ltp,
                trade_id=trade['id'],reason='Conflicting premium with duplicate trade timestamp ignored')
            return
        new=q['last_trade_ms']>trade['last_premium_ms'] and q['last_trade_ms']>trade['entry_ms']
        reason=trade['pending_exit']
        if trade['day']<now.date().isoformat():reason='SYSTEM_SAFETY_EXIT'
        elif now>=cutoff and q['quote_ms']>=cutoff.timestamp()*1000:reason=reason or 'EOD_EXIT'
        if new:
            high=max(D(trade['highest_premium']),ltp);low=min(D(trade['lowest_premium']),ltp)
            theoretical,stop,distance=stop_level(high,trade['tick'])
            stop=max(D(trade['trailing_sl']),stop)
            if stop>D(trade['trailing_sl']):
                save_row(self.db,'trailing_updates',dict(trade_id=trade['id'],happened_at=when,
                    premium_ms=q['last_trade_ms'],highest_premium=high,theoretical_sl=theoretical,
                    effective_sl=stop,effective_distance_pct=distance))
                self.event(trade['day'],trade['underlying_key'],when,'TRAILING_SL_UPDATED',ltp,
                           trade_id=trade['id'],highest_premium=high,theoretical_sl=theoretical,effective_sl=stop,effective_distance_pct=distance)
            trade.update(highest_premium=str(high),lowest_premium=str(low),trailing_sl=str(stop),effective_distance_pct=str(distance))
            save_row(self.db,'trades',dict(highest_premium=high,lowest_premium=low,trailing_sl=stop,effective_distance_pct=distance),dict(id=trade['id']))
            if not reason and ltp<=stop:
                reason='TRAILING_SL_EXIT'
                self.event(trade['day'],trade['underlying_key'],when,'TRAILING_SL_TRIGGERED',ltp,
                           trade_id=trade['id'],active_sl=stop)
                self.transition(self.setup(trade['day'],trade['underlying_key']),'TRAILING_STOP_HIT',when,ltp,
                                trade_id=trade['id'],active_sl=stop)
        save_row(self.db,'trades',dict(last_premium_ms=max(trade['last_premium_ms'],q['last_trade_ms']),last_quote_ms=q['quote_ms']),dict(id=trade['id']))
        if reason:
            trade['pending_exit']=reason
            save_row(self.db,'trades',dict(pending_exit=reason),dict(id=trade['id']))
            if self.exit(trade,q,reason):return
        self.mark(trade,q,now)

    def option(self,key,q,now,can_enter,cutoff):
        if self.mode=='live' and q.get('source') not in {'upstox_rest_v3','upstox_websocket_v3'}:
            raise ValueError('Live V3 accepts only authenticated Upstox observations')
        if not fresh(q,now,self.c.max_quote_age):return
        if self.active_schedule and q['last_trade_ms']<self.active_schedule.opened.timestamp()*1000:return
        active=self.db.execute('SELECT * FROM trades WHERE option_key=? AND exit_at IS NULL AND quarantined_at IS NULL',(key,)).fetchone()
        if active:
            if (active['day'] == now.date().isoformat()
                    and active['pending_exit'] == 'EOD_EXIT'
                    and q['quote_ms'] < cutoff.timestamp() * 1000):
                save_row(self.db,'trades',dict(safety_status='UNRESOLVED_EOD',gross_unrealized=None,net_unrealized=None),dict(id=active['id']))
                return
            if abs(D(q['ltp'])-tick_round(q['ltp'],active['tick']))>D(active['tick'])*D('.000001'):
                save_row(self.db,'trades',dict(gross_unrealized=None,net_unrealized=None,safety_status='DATA_ERROR'),dict(id=active['id']))
                self.event(active['day'],active['underlying_key'],at_ms(q['quote_ms']),'DATA_QUALITY',q['ltp'],
                    trade_id=active['id'],reason='Off-tick premium ignored; stop level preserved')
                return
            self.observe(now.date().isoformat(),key,q)
            self.position(dict(active),q,now,cutoff)
            current=self.db.execute('SELECT current_ltp,last_premium_ms,last_quote_ms FROM trades WHERE id=?',(active['id'],)).fetchone()
            save_row(self.db,'setups',dict(current_ltp=current[0],last_premium_ms=current[1],last_quote_ms=current[2]),
                     dict(day=active['day'],underlying_key=active['underlying_key']))
            return
        day=now.date().isoformat()
        raw=self.db.execute('SELECT * FROM setups WHERE day=? AND option_key=?',(day,key)).fetchone()
        if not raw:return
        row=dict(raw)
        if row['state']=='COMPLETED_FOR_DAY' or self.db.execute('SELECT 1 FROM trades WHERE day=? AND underlying_key=?',(day,row['underlying_key'])).fetchone():
            if q['last_trade_ms']>=row['last_premium_ms'] and q['quote_ms']>row['last_quote_ms']:
                save_row(self.db,'setups',dict(current_ltp=D(q['ltp']),last_premium_ms=q['last_trade_ms'],last_quote_ms=q['quote_ms']),
                         dict(day=day,underlying_key=row['underlying_key']))
            return
        if q['last_trade_ms']<row['qualification_ms'] or q['last_trade_ms']<row['last_premium_ms'] or q['quote_ms']<=row['last_quote_ms']:return
        if int(q.get('volume',0))<=0:
            self.quality(row,at_ms(q['quote_ms']),'DATA ERROR: option trade volume unavailable');return
        ltp=D(q['ltp']);new=q['last_trade_ms']>row['last_premium_ms'];when=at_ms(q['last_trade_ms'])
        if abs(ltp-tick_round(ltp,row['tick']))>D(row['tick'])*D('.000001'):
            self.quality(row,at_ms(q['quote_ms']),'DATA ERROR: off-tick premium ignored',ltp);return
        if not new and row['current_ltp'] is not None and ltp!=D(row['current_ltp']):
            self.quality(row,at_ms(q['quote_ms']),'DATA ERROR: conflicting duplicate premium timestamp ignored',ltp);return
        if row['status_detail'].startswith('DATA ERROR'):
            self.event(day,row['underlying_key'],at_ms(q['quote_ms']),'DATA_RESTORED',ltp,row['state'])
        save_row(self.db,'setups',dict(status_detail=''),dict(day=day,underlying_key=row['underlying_key']))
        self.observe(day,key,q)
        save_row(self.db,'setups',dict(current_ltp=ltp,last_quote_ms=q['quote_ms']),dict(day=day,underlying_key=row['underlying_key']))
        if new:
            save_row(self.db,'setups',dict(last_premium_ms=q['last_trade_ms']),dict(day=day,underlying_key=row['underlying_key']))
            if row['pre_entry_high'] is None:
                save_row(self.db,'setups',dict(pre_entry_high=ltp),dict(day=day,underlying_key=row['underlying_key']))
                self.transition(row,'TRACKING_PRE_ENTRY_HIGH',when,ltp)
                return
            if row['reference_high'] is None:
                high=D(row['pre_entry_high'])
                if ltp>high:
                    save_row(self.db,'setups',dict(pre_entry_high=ltp),dict(day=day,underlying_key=row['underlying_key']))
                    self.event(day,row['underlying_key'],when,'PRE_ENTRY_HIGH_UPDATED',ltp,row['state'])
                elif high-ltp>=D(row['tick']):
                    save_row(self.db,'setups',dict(reference_high=high,pullback_at=when,pullback_price=ltp),dict(day=day,underlying_key=row['underlying_key']))
                    self.transition(row,'PULLBACK_DETECTED',when,ltp,frozen_reference=high)
                    self.transition(self.setup(day,row['underlying_key']),'WAITING_FOR_RETEST',when,ltp,frozen_reference=high)
                return
        row=self.setup(day,row['underlying_key'])
        if row['reference_high'] is not None and ltp>=D(row['reference_high']):
            if can_enter and q['last_trade_ms']>int(datetime.fromisoformat(row['pullback_at']).timestamp()*1000):
                if row['state']!='RETEST_TRIGGERED':self.transition(row,'RETEST_TRIGGERED',when,ltp,reference=D(row['reference_high']))
                self.entry(self.setup(day,row['underlying_key']),q,now)
            elif not can_enter:self.quality(row,when,'ENTRY WINDOW CLOSED',ltp)
        elif row['state']=='RETEST_TRIGGERED':
            self.transition(row,'WAITING_FOR_RETEST',when,ltp,reason='Retest faded before an executable entry')

    def heartbeat(self,now,state,error=''):
        stream=getattr(self.provider,'stream',None)
        subscribed=len(stream.subscribed) if stream else 0
        self.db.execute('INSERT OR REPLACE INTO heartbeat VALUES(1,?,?,?,?,?,?,?,?,?,?)',
            (now.isoformat(),self.mode,state,error[:800],self.universe_size,self.scanned,self.requested,
             subscribed,self.c.ws_max_keys,getattr(self.provider,'feed_state','UNAVAILABLE' if self.mode=='live' else 'SYNTHETIC_REPLAY')))
        self.db.commit()

    def snapshot(self,now):
        day=now.date().isoformat();state=summary(self.db,day,include_history=False)
        cache=self.db.execute('SELECT * FROM run_metrics WHERE day=?',(day,)).fetchone()
        prior_peak=D(cache['net_peak']) if cache and cache['net_peak'] is not None else None
        drawdown=D(cache['max_drawdown']) if cache else ZERO
        unknown=cache['unknown_samples'] if cache else 0
        if state['net'] is None:peak=None;unknown+=1
        else:
            value=D(state['net']);peak=max(prior_peak,value) if prior_peak is not None else value
            drawdown=max(drawdown,peak-value)
        self.db.execute('INSERT OR REPLACE INTO run_metrics VALUES(?,?,?,?)',
            (day,str(peak) if peak is not None else None,str(drawdown),unknown))
        save_row(self.db,'capital_history',dict(day=day,happened_at=now.isoformat(),deployed=str(state['deployed']),
            gross_purchases=str(state['gross_purchases']),realized=str(state['realized']),
            unrealized=str(state['unrealized']) if state['unrealized'] is not None else None,
            net=str(state['net']) if state['net'] is not None else None,turnover=str(state['turnover']),unknown_marks=state['unknown_marks']))
        days={day}|self.dirty_days|{r[0] for r in self.db.execute('SELECT DISTINCT day FROM trades WHERE exit_at IS NULL')}
        for row in self.db.execute('SELECT day FROM sessions').fetchall():
            d=row[0]
            if d not in days:continue
            report=summary(self.db,d,include_history=False)
            cutoff=self.actual_cutoff or datetime.combine(now.date(),self.c.eod_exit_at,IST)
            status='UNRESOLVED' if report['open_count'] and (d<day or now>=cutoff) else 'ACTIVE' if now<cutoff and d==day else 'COMPLETE'
            report.update(status=status,strategy='V3_RETEST_TRAIL_5_PERCENT',synthetic=self.mode=='replay')
            if d==day and self.active_schedule:
                report.update(session_open=self.active_schedule.opened.isoformat(),session_close=self.active_schedule.closed.isoformat(),
                              effective_exit_cutoff=cutoff.isoformat(),effective_entry_cutoff=self.actual_entry_cutoff.isoformat() if self.actual_entry_cutoff else None)
            self.db.execute('UPDATE sessions SET state=? WHERE day=?',(status,d))
            self.db.execute('INSERT OR REPLACE INTO daily_summaries VALUES(?,?,?)',(d,now.isoformat(),dumps(report)))
        self.db.commit()

    def cycle(self,now=None):
        wall=now is None;now=now or datetime.now(IST)
        schedule=self.provider.schedule(now.date()) if hasattr(self.provider,'schedule') else regular_schedule(now.date(),self.c.holidays)
        self.active_schedule=schedule
        self.actual_cutoff=schedule.cutoff(self.c.eod_exit_at) if schedule else None
        opened=rows(self.db,'SELECT * FROM trades WHERE exit_at IS NULL AND quarantined_at IS NULL')
        if not schedule or not schedule.contains(now):
            for trade in opened:
                status='UNRESOLVED_EOD' if trade['day']<now.date().isoformat() or not schedule or now>=self.actual_cutoff else 'WAITING_FOR_SESSION'
                save_row(self.db,'trades',dict(safety_status=status,gross_unrealized=None,net_unrealized=None),dict(id=trade['id']))
            self.snapshot(now);self.heartbeat(now,'MARKET_CLOSED');return
        cutoff=schedule.cutoff(self.c.eod_exit_at)
        configured_entry=datetime.combine(now.date(),self.c.no_entries_after,IST)
        entry_cutoff=cutoff-timedelta(minutes=5) if configured_entry<=schedule.opened else min(configured_entry,cutoff-timedelta(minutes=5))
        self.actual_entry_cutoff=entry_cutoff
        for trade in opened:
            reason='SYSTEM_SAFETY_EXIT' if trade['day']<now.date().isoformat() else 'EOD_EXIT' if now>=cutoff else None
            if reason and not trade['pending_exit']:
                save_row(self.db,'trades',dict(pending_exit=reason),dict(id=trade['id']))
                self.event(trade['day'],trade['underlying_key'],now.isoformat(),'OPERATIONAL_EXIT_SIGNAL',
                           trade_id=trade['id'],reason=reason,scheduled_cutoff=cutoff.isoformat())
                self.transition(self.setup(trade['day'],trade['underlying_key']),'OPERATIONAL_EXIT_PENDING',now.isoformat(),
                                trade_id=trade['id'],reason=reason)
        self.db.commit()  # Exit signals persist even if the following network read fails.
        equities,options=self.provider.universe(now.date())
        locked=rows(self.db,'SELECT * FROM setups WHERE day=? AND option_key IS NOT NULL',(now.date().isoformat(),))
        keys=set(equities)|{r['option_key'] for r in locked}|{t['option_key'] for t in opened}
        self.requested=len(keys);self.universe_size=len(equities)
        if hasattr(self.provider,'set_stream_keys'):self.provider.set_stream_keys(keys)
        quotes=self.provider.quotes(keys)
        if wall:now=datetime.now(IST)
        if not schedule.contains(now):
            for trade in opened:save_row(self.db,'trades',dict(safety_status='UNRESOLVED_EOD',gross_unrealized=None,net_unrealized=None),dict(id=trade['id']))
            self.snapshot(now);self.heartbeat(now,'MARKET_CLOSED');return
        can_enter=now<entry_cutoff
        previous=self.db.execute('SELECT timestamp FROM heartbeat WHERE id=1').fetchone()
        if previous and previous[0]:
            gap_start=max(datetime.fromisoformat(previous[0]),schedule.opened)
            if (now-gap_start).total_seconds()>self.c.max_quote_age:
                self.event(now.date().isoformat(),None,now.isoformat(),'DATA_GAP',
                    reason='Worker/feed observations were interrupted; unseen market path is unknown',from_at=gap_start.isoformat(),to_at=now.isoformat())
                self.db.execute('UPDATE trades SET gross_unrealized=NULL,net_unrealized=NULL WHERE exit_at IS NULL AND quarantined_at IS NULL')
                self.snapshot(now-timedelta(microseconds=1))
        self.db.execute('BEGIN IMMEDIATE')
        try:
            session(self.db,now.date().isoformat(),now.isoformat(),self.mode,self.c)
            # Stock and option trade timestamps determine causal ordering within a batch.
            events=[]
            for key,q in quotes.items():
                for sample in q.get('ticks',[])+[q]:
                    if self.mode=='live' and sample.get('source') not in {'upstox_rest_v3','upstox_websocket_v3'}:
                        raise ValueError('Live V3 accepts only authenticated Upstox observations')
                    events.append((int(sample.get('last_trade_ms') or 0),0 if key in equities else 1,
                                   int(sample.get('quote_ms') or 0),key,sample))
                if q.get('overflow'):
                    self.event(now.date().isoformat(),key,now.isoformat(),'DATA_GAP',reason='Streaming tick buffer overflow; unobserved path unknown')
            scanned=set()
            for _,kind,_,key,q in sorted(events,key=lambda e:(e[0],e[1],e[2],e[3])):
                if kind==0:
                    if self.stock(key,equities[key],q,now,schedule,options,can_enter):scanned.add(key)
                else:self.option(key,q,now,can_enter,cutoff)
            self.scanned=len(scanned)
            for key in set(equities)-scanned:
                self.db.execute('''INSERT INTO market_stocks(day,instrument_key,symbol,last_trade_ms,payload,quality)
                    VALUES(?,?,?,0,'{}','DATA ERROR: stale or missing stock quote')
                    ON CONFLICT(day,instrument_key) DO UPDATE SET quality=excluded.quality''',
                    (now.date().isoformat(),key,equities[key]))
                if not self.setup(now.date().isoformat(),key):
                    save_row(self.db,'setups',dict(day=now.date().isoformat(),underlying_key=key,symbol=equities[key],
                        state='NOT_QUALIFIED',status_detail='DATA ERROR: no current stock observation',
                        created_at=now.isoformat(),updated_at=now.isoformat()))
            # New locks are fetched immediately; never use quotes preceding qualification.
            current=rows(self.db,'SELECT * FROM setups WHERE day=? AND kind IS NOT NULL',(now.date().isoformat(),))
            for row in current:
                if not row['option_key']:self.lock_option(row,options.get(row['underlying_key'],{}),now.isoformat())
            new_keys={r['option_key'] for r in rows(self.db,'SELECT option_key FROM setups WHERE day=? AND option_key IS NOT NULL',(now.date().isoformat(),))}-set(quotes)
            self.db.commit()  # Network reads never hold the SQLite write lock.
            if new_keys:
                if hasattr(self.provider,'set_stream_keys'):self.provider.set_stream_keys(keys|new_keys)
                new_quotes=self.provider.quotes(new_keys)
                if wall:now=datetime.now(IST)
                self.db.execute('BEGIN IMMEDIATE')
                if schedule.contains(now):
                    extra=[(key,sample) for key,q in new_quotes.items() for sample in q.get('ticks',[])+[q]]
                    for key,sample in sorted(extra,key=lambda pair:(pair[1].get('last_trade_ms',0),pair[1].get('quote_ms',0),pair[0])):
                        self.option(key,sample,now,now<entry_cutoff,cutoff)
                self.db.commit()
            # An unavailable mark is never displayed as a current valuation.
            for trade in rows(self.db,'SELECT * FROM trades WHERE exit_at IS NULL AND quarantined_at IS NULL'):
                q=quotes.get(trade['option_key'])
                if q is None:q=locals().get('new_quotes',{}).get(trade['option_key'])
                if not fresh(q,now,self.c.max_quote_age):
                    state='UNRESOLVED_EOD' if now>=cutoff else 'STALE_QUOTE'
                    save_row(self.db,'trades',dict(safety_status=state,gross_unrealized=None,net_unrealized=None),dict(id=trade['id']))
                    row=self.setup(trade['day'],trade['underlying_key'])
                    self.quality(row,now.isoformat(),'DATA ERROR: stale or missing position quote')
            for row in rows(self.db,"SELECT * FROM setups WHERE day=? AND option_key IS NOT NULL AND state!='COMPLETED_FOR_DAY'",(now.date().isoformat(),)):
                q=quotes.get(row['option_key']) or locals().get('new_quotes',{}).get(row['option_key'])
                if not fresh(q,now,self.c.max_quote_age):self.quality(row,now.isoformat(),'DATA ERROR: stale or missing locked-option quote')
            self.db.commit();self.snapshot(now)
            self.requested=len(keys|new_keys)
            self.heartbeat(now,'LIVE_PAPER: '+getattr(self.provider,'feed_state','UNAVAILABLE') if self.mode=='live' else 'SYNTHETIC_REPLAY')
        except Exception:
            self.db.rollback();raise
