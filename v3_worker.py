"""Independent V3 live paper worker and explicitly synthetic chronological replay."""
import argparse
from contextlib import closing
from datetime import datetime
import csv
import json
import hashlib
import logging
from pathlib import Path
import signal
import threading
from filelock import FileLock,Timeout
from dotenv import load_dotenv
from settings import ENV_PATH,IST,DEFAULTS
from provider import UpstoxProvider
from security import safe_error
from v3_config import V3_DEFAULTS
from v3_engine import RetestEngine
from v3_store import connect,dumps,rows,import_legacy_locks
from v3_analytics import summary
from worker_clock import current_window,next_open,opening_wait

LOG=logging.getLogger('v3_paper_worker')


class SyntheticReplay:
    def __init__(self):self.equities={};self.options={};self.frame={}
    def universe(self,day):return self.equities,self.options
    def quotes(self,keys):return {k:dict(self.frame[k]) for k in keys if k in self.frame}
    def advance(self,record):
        if record.get('synthetic') is not True:raise ValueError('Synthetic replay requires synthetic=true on every frame')
        self.equities=record.get('equities',self.equities);self.options=record.get('options',self.options)
        self.frame=record.get('quotes',{})
        if not self.equities or not self.options:raise ValueError('Replay metadata required')
        for q in self.frame.values():q['source']='SYNTHETIC_REPLAY'


def replay(path,config=V3_DEFAULTS):
    dbpath=config.db_path('replay')
    with FileLock(str(dbpath)+'.worker.lock').acquire(timeout=0),closing(connect(dbpath)) as db:
        provider=SyntheticReplay();engine=RetestEngine(db,provider,config,'replay');previous=None
        content=Path(path).read_bytes();content_hash=hashlib.sha256(content).hexdigest()
        checkpoint=db.execute('SELECT * FROM replay_checkpoint WHERE id=1').fetchone()
        if checkpoint and checkpoint['content_hash']!=content_hash:
            raise ValueError('Replay ledger contains a different dataset; use an isolated DATA_DIR')
        for line in content.decode('utf-8-sig').splitlines():
            if not line.strip():continue
            frame=json.loads(line);now=datetime.fromisoformat(frame['timestamp'])
            if now.tzinfo is None or (previous and now<=previous):raise ValueError('Replay time must increase and include timezone')
            provider.advance(frame);previous=now
            if checkpoint and now<=datetime.fromisoformat(checkpoint['last_frame_at']):continue
            engine.cycle(now)
            db.execute('INSERT OR REPLACE INTO replay_checkpoint VALUES(1,?,?)',(content_hash,now.isoformat()));db.commit()
        report={row['day']:summary(db,row['day']) for row in db.execute('SELECT day FROM sessions')}
        (config.data_dir/'v3_synthetic_results.json').write_text(dumps(dict(synthetic=True,source=str(path),sessions=report)),encoding='utf-8')
        return report


def process_once(provider,db,config=V3_DEFAULTS,now=None):
    engine=RetestEngine(db,provider,config,'live')
    try:
        engine.cycle(now);return True
    except Exception as exc:
        db.rollback();now=now or datetime.now(IST)
        message=safe_error(exc,getattr(provider,'token',''))
        db.execute("UPDATE trades SET safety_status='FEED_UNAVAILABLE',gross_unrealized=NULL,net_unrealized=NULL WHERE exit_at IS NULL")
        engine.event(now.date().isoformat(),None,now.isoformat(),'WORKER_ERROR',reason=message)
        engine.snapshot(now)
        engine.heartbeat(now,'ERROR',message);LOG.error('%s',message);return False


def export_day(db,day,directory):
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
    for table in ['setups','trades','state_events','capital_history']:
        labels=summary(db,day,include_history=False)
        data=[dict(r,trading_mode=labels['mode'],synthetic=labels['synthetic']) for r in rows(db,f'SELECT * FROM {table} WHERE day=?',(day,))]
        if data:
            with (directory/(table+'.csv')).open('w',newline='',encoding='utf-8-sig') as handle:
                writer=csv.DictWriter(handle,fieldnames=list(data[0]));writer.writeheader();writer.writerows(data)
    (directory/'summary.json').write_text(dumps(summary(db,day)),encoding='utf-8')


def prepare_open(provider,db,schedule,now,prepared_for=None):
    """Warm today's contracts and subscriptions five minutes before the opening.

    No quotes are passed to the strategy here and no positions are created.
    """
    target=next_open(schedule,now)
    if target is None or target==prepared_for or (target-now).total_seconds()>300:
        return prepared_for
    equities,_=provider.universe(now.date())
    keys=set(equities)
    keys.update(r[0] for r in db.execute('SELECT option_key FROM trades WHERE exit_at IS NULL AND quarantined_at IS NULL'))
    keys.update(r[0] for r in db.execute('SELECT option_key FROM setups WHERE day=? AND option_key IS NOT NULL',(now.date().isoformat(),)))
    provider.set_stream_keys(keys)
    LOG.info('V3 OPENING_PREPARED scheduled_at=%s stock_keys=%s feed=%s',target.isoformat(),len(equities),provider.feed_state)
    return target


def worker_wait(state,ok,config,now,schedule):
    delay=30 if state=='MARKET_CLOSED' else (config.stream_cycle_seconds if config.use_websocket else config.poll_seconds)
    if not ok:delay=max(15,delay)
    # A closed-market cycle may finish just after the opening. Retry immediately.
    if ok and state=='MARKET_CLOSED' and current_window(schedule,now):return 0.0
    return opening_wait(delay,now,schedule)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode',choices=['live','replay'],default='live')
    parser.add_argument('--once',action='store_true')
    parser.add_argument('--replay-file',type=Path,default=Path('examples/v3_synthetic_session.jsonl'))
    args=parser.parse_args()
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    if args.mode=='replay':
        print(dumps(dict(synthetic=True,sessions=replay(args.replay_file))));return 0
    stop=threading.Event()
    for signum in [signal.SIGINT,signal.SIGTERM]:signal.signal(signum,lambda *_:stop.set())
    path=V3_DEFAULTS.db_path('live')
    try:
        with FileLock(str(path)+'.worker.lock').acquire(timeout=0),closing(connect(path)) as db:
            import_legacy_locks(db,DEFAULTS.db_path('live'))
            provider=None;schedule=None;prepared_for=None;opening_logged=None
            try:
                while not stop.is_set():
                    try:
                        if provider is None:
                            load_dotenv(ENV_PATH,encoding='utf-8-sig',override=True)
                            provider=UpstoxProvider(config=V3_DEFAULTS)
                        now=datetime.now(IST)
                        schedule=provider.schedule(now.date())
                        prepared_for=prepare_open(provider,db,schedule,now,prepared_for)
                        started=datetime.now(IST);window=current_window(schedule,started)
                        if window and opening_logged!=window.opened:
                            LOG.info('V3 OPENING_CYCLE scheduled_at=%s started_at=%s lag_ms=%.3f',
                                     window.opened.isoformat(),started.isoformat(),(started-window.opened).total_seconds()*1000)
                            opening_logged=window.opened
                        ok=process_once(provider,db)
                    except Exception as exc:
                        message=safe_error(exc,getattr(provider,'token',''))
                        RetestEngine(db,provider,V3_DEFAULTS).heartbeat(datetime.now(IST),'ERROR',message)
                        LOG.error('%s',message);ok=False
                    if args.once:return 0 if ok else 1
                    state=db.execute('SELECT state FROM heartbeat').fetchone()
                    delay=worker_wait(state[0] if state else 'ERROR',ok,V3_DEFAULTS,datetime.now(IST),schedule)
                    LOG.info('V3 PAPER %s',state[0] if state else 'ERROR')
                    stop.wait(delay)
            finally:
                if provider:provider.close()
    except Timeout:
        LOG.error('Another worker owns the V3 ledger; no duplicate process started');return 2
    return 0


if __name__=='__main__':raise SystemExit(main())
