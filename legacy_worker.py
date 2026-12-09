"""Independent paper worker with a per-database process lock and deterministic replay."""
import argparse
from datetime import datetime, time as clock, timedelta
import json
import logging
from pathlib import Path
import signal
import threading
import time
from filelock import FileLock, Timeout
from settings import IST, DEFAULTS, ENV_PATH
from dotenv import load_dotenv
from provider import DemoProvider, UpstoxProvider
from engine import connect, PaperEngine
from security import safe_error
from market_report import import_session

LOG=logging.getLogger('paper_worker')


def synthetic_time(day,step):
    while day.weekday()>=5:
        day-=timedelta(days=1)
    return datetime.combine(day,clock(9,16),IST)+timedelta(seconds=15*step)


def process_once(mode,cfg=DEFAULTS,provider=None,db=None,now=None,refresh_report=False):
    use_wall_clock=now is None and mode=='live'
    owns_db=db is None
    db=db or connect(cfg.db_path(mode))
    engine=None
    owned_provider=False
    try:
        step=None
        if mode=='demo':
            step=db.execute('SELECT step FROM demo_progress WHERE id=1').fetchone()[0]
            now=now or synthetic_time(datetime.now(IST).date(),step)
            provider=provider or DemoProvider(step,now)
        now=now or datetime.now(IST)
        engine=PaperEngine(db,provider,cfg,mode)
        try:
            if provider is None:
                provider=UpstoxProvider(config=cfg)
                owned_provider=True
                engine.provider=provider
            engine.cycle(None if use_wall_clock else now)
            heartbeat=db.execute('SELECT state FROM heartbeat WHERE id=1').fetchone()
            if mode=='live' and (refresh_report or (heartbeat and heartbeat[0]=='MARKET_CLOSED' and now.time()>=clock(15,30))):
                prior=db.execute('SELECT status FROM market_reports WHERE day=?',(now.date().isoformat(),)).fetchone()
                if refresh_report or not prior or prior[0]!='READY':
                    report=import_session(provider,now.date(),cfg,db)
                    engine.heartbeat(datetime.now(IST),'MARKET_CLOSED',universe=report['universe_count'],scanned=report['quoted_count'])
            if mode=='demo':
                # Once the short replay completes, keep its synthetic clock fixed.
                db.execute('UPDATE demo_progress SET step=MIN(step+1,6) WHERE id=1')
                db.commit()
            return True,f'{mode.upper()} paper cycle at {now.isoformat()}'
        except Exception as exc:
            db.rollback()
            message=safe_error(exc,getattr(provider,'token',''))
            # Prices/valuations from before a failed cycle must not look current.
            db.execute("UPDATE trades SET mark_pnl=NULL,safety_status='FEED_UNAVAILABLE' WHERE exit_at IS NULL")
            engine.log(now.date().isoformat(),now.isoformat(),message,'ERROR')
            engine.heartbeat(now,'ERROR',message)
            return False,message
    finally:
        if owned_provider:
            provider.close()
        if owns_db:
            db.close()


class ReplayProvider:
    """A frame is visible only once its timestamp is reached. No lookahead reads."""
    def __init__(self):
        self.equities,self.options,self.frame={},{},{}

    def advance(self,frame):
        self.equities=frame.get('equities',self.equities)
        self.options=frame.get('options',self.options)
        self.frame=frame.get('quotes',{})
        if not self.equities or not self.options:
            raise ValueError('Replay first frame must include equities and option metadata')
        for q in self.frame.values():
            q['source']='REPLAY_SYNTHETIC' if frame.get('synthetic') else 'RECORDED_REPLAY'

    def universe(self,today):
        return self.equities,self.options

    def quotes(self,keys):
        return {k:dict(self.frame[k]) for k in keys if k in self.frame}


def replay(path,cfg=DEFAULTS,db=None):
    owned=db is None
    db=db or connect(cfg.db_path('replay'))
    provider=ReplayProvider()
    engine=PaperEngine(db,provider,cfg,'replay')
    previous=None
    count=0
    try:
        with Path(path).open(encoding='utf-8-sig') as handle:
            for line in handle:
                if not line.strip():
                    continue
                frame=json.loads(line)
                now=datetime.fromisoformat(frame['timestamp'])
                if now.tzinfo is None or previous and now<=previous:
                    raise ValueError('Replay timestamps must be aware and strictly increasing')
                provider.advance(frame)
                engine.cycle(now)
                previous=now
                count+=1
        if previous:
            for row in db.execute('SELECT day FROM sessions').fetchall():
                engine.summarize(row[0],previous)
        return count
    finally:
        if owned:
            db.close()


def main():
    parser=argparse.ArgumentParser(description='PAPER TRADING — NO REAL ORDERS')
    parser.add_argument('--mode',choices=['demo','replay'],default='replay',help='Archived synthetic modes only; production live paper trading uses worker.py V3')
    parser.add_argument('--once',action='store_true')
    parser.add_argument('--refresh-report',action='store_true',help='Refresh today’s actual Upstox quotes and 1-minute price history')
    parser.add_argument('--replay-file',type=Path,default=Path('examples/synthetic_session.jsonl'))
    args=parser.parse_args()
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    stop=threading.Event()
    for signum in (signal.SIGINT,signal.SIGTERM):
        signal.signal(signum,lambda *_:stop.set())
    path=DEFAULTS.db_path(args.mode)
    lock=FileLock(str(path)+'.worker.lock')
    try:
        with lock.acquire(timeout=0):
            if args.mode=='replay':
                count=replay(args.replay_file)
                LOG.info('Replayed %s explicitly labeled frames. Results: %s',count,path)
                return 0
            provider=None
            db=connect(path)
            try:
                while not stop.is_set():
                    # Initialization errors are persisted just like runtime feed errors.
                    if args.mode=='live' and provider is None:
                        try:
                            load_dotenv(ENV_PATH,encoding='utf-8-sig')
                            provider=UpstoxProvider(config=DEFAULTS)
                        except Exception:
                            pass
                    ok,message=process_once(args.mode,provider=provider,db=db,refresh_report=args.refresh_report)
                    LOG.log(logging.INFO if ok else logging.ERROR,message)
                    if args.once:
                        return 0 if ok else 1
                    interval=DEFAULTS.stream_cycle_seconds if args.mode=='live' and DEFAULTS.use_websocket else DEFAULTS.poll_seconds
                    heartbeat=db.execute('SELECT state FROM heartbeat WHERE id=1').fetchone()
                    if args.mode=='live' and heartbeat and heartbeat[0]=='MARKET_CLOSED':
                        interval=max(interval,30)
                    stop.wait(interval if ok else max(interval,15))
            finally:
                if provider:
                    provider.close()
                db.close()
    except Timeout:
        LOG.error('A worker already owns this database; stop it before starting another')
        return 2


if __name__=='__main__':
    raise SystemExit(main())
