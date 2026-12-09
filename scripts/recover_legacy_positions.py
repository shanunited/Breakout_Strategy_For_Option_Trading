"""One-time operational upgrade exits; never scans or opens a legacy trade."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import argparse
from datetime import datetime
from contextlib import closing
import time
from filelock import FileLock
from settings import DEFAULTS,IST
from provider import UpstoxProvider
from persistence import connect
from engine import PaperEngine,quote_fresh
from execution import sim_fill
from security import safe_error


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--once',action='store_true');args=parser.parse_args()
    path=DEFAULTS.db_path('live')
    with FileLock(str(path)+'.worker.lock').acquire(timeout=0),closing(connect(path)) as db:
        provider=UpstoxProvider(config=DEFAULTS);engine=PaperEngine(db,provider,DEFAULTS,'live')
        try:
            while True:
                trades=engine._open_trades()
                if not trades:return 0
                now=datetime.now(IST);session=provider.schedule(now.date())
                if session and session.contains(now):
                    try:
                        quotes=provider.quotes({t['option_key'] for t in trades})
                        now=datetime.now(IST)
                        if session.contains(now):
                            for trade in trades:
                                q=quotes.get(trade['option_key'])
                                value=sim_fill(q,trade['qty'],'sell') if quote_fresh(q,now,DEFAULTS.max_quote_age) else None
                                if value is not None:
                                    engine._exit(trade,q,value,'STRATEGY_UPGRADE_EXIT',now)
                                    print('Observed-bid legacy upgrade exit:',trade['symbol'],value,flush=True)
                            for day in {t['day'] for t in trades}:
                                engine.snapshot(day,now.isoformat());engine.summarize(day,now)
                            db.commit()
                    except Exception as exc:
                        db.rollback();print(safe_error(exc,provider.token),flush=True)
                remaining=len(engine._open_trades());print('Unresolved legacy positions:',remaining,flush=True)
                if args.once:return int(remaining>0)
                if not remaining:return 0
                time.sleep(15)
        finally:provider.close()


if __name__=='__main__':raise SystemExit(main())
