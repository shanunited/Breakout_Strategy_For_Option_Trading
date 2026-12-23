"""Bounded asynchronous research writer; trade durability stays in engine SQLite."""
import json,queue,sqlite3,threading,time,shutil,os
from math import isfinite
from pathlib import Path

def minimum_free_bytes():
    gib=float(os.getenv('V4_MIN_FREE_DISK_GIB','1'))
    if not isfinite(gib) or gib<0:raise ValueError('V4_MIN_FREE_DISK_GIB must be finite and non-negative')
    return int(gib*1024**3)

class Recorder:
    def __init__(self,path,maxsize=5000,max_bytes=512*1024*1024,min_free=None,run_id=None):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        self.queue=queue.Queue(maxsize);self.dropped=0;self.error='';self.max_bytes=max_bytes;self.min_free=minimum_free_bytes() if min_free is None else min_free
        self.stop=threading.Event();self.thread=threading.Thread(target=self.run,daemon=True);self.thread.start()
        self.run_id=run_id
        self.written=0
    def emit(self,kind,**data):
        if self.run_id:data.setdefault('run_id',self.run_id)
        try:self.queue.put_nowait((kind,time.time_ns(),data));return True
        except queue.Full:self.dropped+=1;return False
    def run(self):
        try:
            c=sqlite3.connect(self.path);c.execute('PRAGMA journal_mode=WAL');c.execute('PRAGMA synchronous=NORMAL')
            c.execute('CREATE TABLE IF NOT EXISTS records(id INTEGER PRIMARY KEY,kind TEXT,wall_ns INTEGER,payload TEXT)')
            c.execute('CREATE INDEX IF NOT EXISTS record_kind ON records(kind,wall_ns)');c.commit()
            last_check=0;healthy=True
            while not self.stop.is_set() or not self.queue.empty():
                batch=[]
                try:batch.append(self.queue.get(timeout=.2))
                except queue.Empty:continue
                while len(batch)<200:
                    try:batch.append(self.queue.get_nowait())
                    except queue.Empty:break
                if time.monotonic()-last_check>5:
                    last_check=time.monotonic()
                    size=sum(p.stat().st_size for p in self.path.parent.glob(self.path.name+'*'))
                    healthy=size<self.max_bytes and shutil.disk_usage(self.path.parent).free>=self.min_free
                    self.error='' if healthy else 'CAPTURE_STORAGE_LIMIT: research recording stopped; coverage incomplete'
                if healthy:
                    c.executemany('INSERT INTO records(kind,wall_ns,payload) VALUES(?,?,?)',[(k,w,json.dumps(d,default=str,separators=(',',':'))) for k,w,d in batch]);c.commit()
                    self.written+=len(batch)
                else:self.dropped+=len(batch)
            c.close()
        except Exception as e:self.error=type(e).__name__
    def close(self):self.stop.set();self.thread.join(timeout=10)

def atomic_json(path,data):
    path=Path(path);tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(data,default=str));os.replace(tmp,path)
