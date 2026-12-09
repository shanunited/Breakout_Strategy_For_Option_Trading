"""Independent after-close V3 historical recorder, with persisted catch-up/retries."""
import argparse
from datetime import date, datetime, timedelta
import json
import logging
import os
from pathlib import Path
import signal
import threading

from dotenv import load_dotenv
from filelock import FileLock, Timeout

from daily_history import catalogue, complete
from provider import UpstoxProvider
from security import safe_error
from settings import ENV_PATH, IST
from v3_candle_backtest import execute, write_json
from v3_config import V3_DEFAULTS

LOG = logging.getLogger('daily_recorder')


class DailyRecorder:
    def __init__(self, root, start=None):
        self.root = Path(root)
        self.path = self.root / 'recorder.json'
        if self.path.exists():
            self.state = json.loads(self.path.read_text(encoding='utf-8'))
        else:
            saved, _ = catalogue(self.root)
            first = start or (date.fromisoformat(min(r['day'] for r in saved)) if saved else datetime.now(IST).date()-timedelta(days=1))
            self.state = dict(start_date=str(first), days={})
        if start:
            self.state['start_date'] = str(start)

    def save(self, now, status, error='', active_day=None):
        self.state.update(heartbeat=now.isoformat(), status=status, last_error=error, active_day=active_day)
        write_json(self.path, self.state)

    def cycle(self, provider, now=None, runner=execute):
        now = now or datetime.now(IST)
        saved, _ = catalogue(self.root)
        recorded = {v['day']: v for v in saved}
        day = date.fromisoformat(self.state['start_date'])
        self.save(now, 'CHECKING')
        while day <= now.date():
            key = str(day)
            prior = self.state['days'].get(key, {})
            if key in recorded and complete(recorded[key]):
                self.state['days'][key] = dict(status='RECORDED', generated_at=recorded[key].get('generated_at'))
                day += timedelta(days=1)
                continue
            if prior.get('status') == 'CLOSED':
                day += timedelta(days=1)
                continue
            retry = prior.get('retry_at')
            if retry and now < datetime.fromisoformat(retry):
                day += timedelta(days=1)
                continue
            try:
                schedule = provider.schedule(day)
                if not schedule:
                    self.state['days'][key] = dict(status='CLOSED', checked_at=now.isoformat())
                elif now < schedule.closed + timedelta(minutes=15):
                    self.state['days'][key] = dict(status='WAITING_FOR_CLOSE', due_at=(schedule.closed+timedelta(minutes=15)).isoformat())
                else:
                    self.save(now, 'RUNNING', active_day=key)
                    result = runner([day], root=self.root)[key]
                    healthy = complete(result)
                    self.state['days'][key] = dict(status='RECORDED' if healthy else 'PARTIAL',
                                                  finished_at=datetime.now(IST).isoformat(),
                                                  retry_at=None if healthy else (now+timedelta(hours=1)).isoformat())
                    LOG.info('%s %s', key, self.state['days'][key]['status'])
            except Exception as exc:
                message = safe_error(exc, getattr(provider, 'token', ''))
                self.state['days'][key] = dict(status='ERROR', error=message,
                                              retry_at=(now+timedelta(minutes=15)).isoformat())
                self.save(datetime.now(IST), 'ERROR', message, key)
                LOG.error('%s %s', key, message)
            day += timedelta(days=1)
        failures = [v for v in self.state['days'].values() if v['status'] in ('ERROR', 'PARTIAL')]
        message = next((v.get('error', '') for v in failures if v.get('error')), '')
        self.save(datetime.now(IST), 'RETRY_PENDING' if failures else 'WAITING', message)
        return self.state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--once', action='store_true')
    parser.add_argument('--start-date', type=date.fromisoformat,
                        default=date.fromisoformat(os.environ['V3_HISTORY_START_DATE']) if os.getenv('V3_HISTORY_START_DATE') else None)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    root = V3_DEFAULTS.data_dir / 'v3_historical'
    root.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()
    for sig in [signal.SIGINT, signal.SIGTERM]:
        signal.signal(sig, lambda *_: stop.set())
    try:
        with FileLock(str(root / 'daily_recorder.lock')).acquire(timeout=0):
            recorder = DailyRecorder(root, args.start_date)
            while not stop.is_set():
                provider = None
                try:
                    load_dotenv(ENV_PATH, encoding='utf-8-sig', override=True)
                    provider = UpstoxProvider(config=V3_DEFAULTS)
                    recorder.cycle(provider)
                except Exception as exc:
                    recorder.save(datetime.now(IST), 'ERROR', safe_error(exc, getattr(provider, 'token', '')))
                    LOG.error('%s', recorder.state['last_error'])
                finally:
                    if provider:
                        provider.close()
                if args.once:
                    return 1 if recorder.state['status'] == 'ERROR' else 0
                stop.wait(60)
            recorder.save(datetime.now(IST), 'STOPPED')
    except Timeout:
        LOG.error('Another daily recorder is already running')
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
