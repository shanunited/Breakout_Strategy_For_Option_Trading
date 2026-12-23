"""The frozen V3 state machine with an active-position-only fast entry point."""
import bootstrap
from v3_engine import RetestEngine
from settings import IST
from datetime import datetime
import time

class ActiveEngine(RetestEngine):
    def __init__(self,*args,recorder=None,enabled=lambda:True,**kwargs):
        super().__init__(*args,**kwargs);self.recorder=recorder;self.enabled=enabled;self.context=None
    def observe(self,day,key,q):
        # Persist high-frequency observations only for positions owned by V4.
        # Fast raw research uses the async archive; scanner stock/setup state remains durable.
        return
    def option(self,key,q,now,can_enter,cutoff):
        stream=getattr(self.provider,'stream',None)
        if self.context is None and getattr(stream,'event_driven',False):
            active=self.db.execute('SELECT pending_exit FROM trades WHERE option_key=? AND exit_at IS NULL AND quarantined_at IS NULL',(key,)).fetchone()
            if active:
                # The periodic scanner must not jump ahead of queued trade events.
                # A pending exit may retry on book-only data after the trade queue drains.
                if stream.risk.empty() and (active[0] or q.get('source')=='upstox_rest_v3'):
                    return self.active_update(q,now)
                return
        return super().option(key,q,now,can_enter,cutoff)
    def entry(self,*args,**kwargs):
        if not self.enabled():return
        start=time.perf_counter_ns();result=super().entry(*args,**kwargs)
        if self.recorder:
            q=args[1];meta=q.get('_v4') or {}
            self.recorder.emit('entry_evaluation',key=q['key'],source_ms=q['quote_ms'],signal_ns=start,
                               receipt_to_signal_ms=(start-meta['receipt_ns'])/1e6 if meta.get('receipt_ns') else None)
        return result
    def event(self,*args,**kwargs):
        if self.context is not None and len(args)>3 and args[3]=='TRAILING_SL_TRIGGERED':
            self.context['stop_trigger_ns']=time.perf_counter_ns();self.context['stop_trigger_wall_ns']=time.time_ns()
        return super().event(*args,**kwargs)
    def persist_fill(self,trade_id,side,q,execution,qty):
        result=super().persist_fill(trade_id,side,q,execution,qty)
        if self.context is not None:self.context.update(paper_execution_ns=time.perf_counter_ns(),paper_execution_wall_ns=time.time_ns(),side=side,execution_price=str(execution['price']))
        if self.recorder:self.recorder.emit('execution',trade_id=trade_id,side=side,quote_ms=q['quote_ms'],wall_ns=time.time_ns(),price=str(execution['price']),signal_context=dict(self.context) if self.context else None)
        if self.recorder and side=='buy':
            self.recorder.emit('position_started',trade_id=trade_id,key=q['key'],source_ms=q['quote_ms'],
                               capture_started_wall_ns=time.time_ns(),entry_price=str(execution['price']),qty=qty,
                               quote={k:v for k,v in q.items() if k not in {'ticks','overflow','_v4'}})
        self.refresh_active()
        return result
    def refresh_active(self):
        keys={r[0] for r in self.db.execute('SELECT option_key FROM trades WHERE exit_at IS NULL AND quarantined_at IS NULL')}
        stream=getattr(self.provider,'stream',None)
        if stream and hasattr(stream,'set_active'):stream.set_active(keys)
        return keys
    def active_update(self,q,now=None):
        # This check prevents fast-path processing from qualifying or entering stocks.
        before=self.db.execute('SELECT id,last_quote_ms,highest_premium,trailing_sl,entry_price FROM trades WHERE option_key=? AND exit_at IS NULL AND quarantined_at IS NULL',(q['key'],)).fetchone()
        if not before:return None
        meta=dict(q.get('_v4') or {});meta.update(trade_id=before['id'],key=q['key'],source_ms=q['quote_ms'],ltp=q['ltp'],trade_ms=q['last_trade_ms'],dequeue_ns=time.perf_counter_ns(),
            highest_before=before['highest_premium'],stop_before=before['trailing_sl'],entry_price=before['entry_price'])
        self.context=meta
        try:
            meta['evaluation_start_ns']=time.perf_counter_ns()
            now=now or datetime.now(IST)
            if not self.active_schedule or self.active_schedule.opened.date()!=now.date():
                from schedule import regular_schedule
                self.active_schedule=self.provider.schedule(now.date()) if hasattr(self.provider,'schedule') else regular_schedule(now.date(),self.c.holidays)
                self.actual_cutoff=self.active_schedule.cutoff(self.c.eod_exit_at) if self.active_schedule else None
            if not self.active_schedule or not self.active_schedule.contains(now):return None
            super().option(q['key'],q,now,False,self.actual_cutoff)
            meta['evaluation_end_ns']=time.perf_counter_ns();meta['decision_wall_ns']=time.time_ns()
            meta['commit_start_ns']=time.perf_counter_ns();self.db.commit();meta['commit_end_ns']=time.perf_counter_ns()
            if meta.get('receipt_ns'):meta['receipt_to_decision_ms']=(meta['evaluation_end_ns']-meta['receipt_ns'])/1e6
            if meta.get('enqueue_ns'):meta['queue_ms']=(meta['dequeue_ns']-meta['enqueue_ns'])/1e6
            meta['processing_ms']=(meta['evaluation_end_ns']-meta['evaluation_start_ns'])/1e6
            meta['commit_ms']=(meta['commit_end_ns']-meta['commit_start_ns'])/1e6
            after=self.db.execute('SELECT last_quote_ms,highest_premium,trailing_sl,pending_exit,exit_price,net_pnl FROM trades WHERE id=?',(before['id'],)).fetchone()
            accepted=after[0]>before['last_quote_ms']
            meta.update(accepted=accepted,highest_after=after['highest_premium'],stop_after=after['trailing_sl'],
                breached=bool(meta.get('stop_trigger_ns')),pending_exit=after['pending_exit'],exit_price=after['exit_price'],net_pnl=after['net_pnl'],
                broker_to_receipt_ms=meta['receipt_wall_ns']/1e6-q['quote_ms'] if meta.get('receipt_wall_ns') else None,
                last_trade_age_at_quote_ms=q['quote_ms']-q['last_trade_ms'])
            if self.recorder:self.recorder.emit('risk' if accepted else 'risk_ignored',**meta,quote={k:v for k,v in q.items() if k not in {'ticks','overflow','_v4'}})
            self.refresh_active();return meta
        except Exception:
            self.db.rollback();raise
        finally:self.context=None
