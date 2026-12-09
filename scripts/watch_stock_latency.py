"""Passive read-only visibility timestamps for production stock snapshots."""
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
import json
import os
import signal
import sqlite3
import sys
import time

os.nice(15)
out=Path(sys.argv[1]);duration=float(sys.argv[2])
c=sqlite3.connect('file:/opt/upstox-momentum/data/v3_live.sqlite3?mode=ro',uri=True,timeout=2)
day=datetime.now(ZoneInfo('Asia/Kolkata')).date().isoformat()
seen=dict(c.execute('SELECT instrument_key,last_trade_ms FROM market_stocks WHERE day=?',(day,)))
stop=False
def shutdown(*_):
    global stop
    stop=True
signal.signal(signal.SIGTERM,shutdown)
deadline=time.monotonic()+duration
with (out/'production_stock_marks.jsonl').open('w',buffering=65536) as f,(out/'stock_watcher_work.jsonl').open('w',buffering=65536) as w:
    while not stop and time.monotonic()<deadline:
        begin=time.perf_counter_ns();start=time.time_ns()
        latest=dict(c.execute('SELECT instrument_key,last_trade_ms FROM market_stocks WHERE day=?',(day,)))
        changed=[k for k,v in latest.items() if v!=seen.get(k)]
        if changed:
            rows=c.execute('SELECT instrument_key,payload FROM market_stocks WHERE day=? AND instrument_key IN ('+','.join('?' for _ in changed)+')',[day]+changed).fetchall()
            visible=time.time_ns()
            for key,payload in rows:
                q=json.loads(payload)
                f.write(json.dumps(dict(key=key,quote_ms=q.get('quote_ms'),trade_ms=q.get('last_trade_ms'),source=q.get('source'),ltp=q.get('ltp'),visible_ns=visible))+'\n')
        seen=latest
        w.write(json.dumps(dict(start_ns=start,work_ms=(time.perf_counter_ns()-begin)/1e6,changed=len(changed)))+'\n')
        if int(time.monotonic())%5==0:f.flush();w.flush()
        time.sleep(.05)
c.close()
print('STOCK_WATCH_FINISHED',datetime.now(ZoneInfo('Asia/Kolkata')).isoformat(),flush=True)
