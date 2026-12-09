"""Bounded asynchronous research writer; trade durability stays in engine SQLite."""
import json,queue,sqlite3,threading,time,shutil,os
from pathlib import Path

class Recorder:
    def __init__(self,path,maxsize=5000,max_bytes=512*1024*1024,min_free=8*1024**3):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        self.queue=queue.Queue(maxsize);self.dropped=0;self.error='';self.max_bytes=max_bytes;self.min_free=min_free
        self.stop=threading.Event();self.thread=threading.Thread(target=self.run,daemon=True);self.thread.start()
    def emit(self,kind,**data):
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
                    c.executemany('INSERT INTO records(kind,wall_ns,payload) VALUES(?,?,?)',[(k,w,json.dumps(d,default=str)) for k,w,d in batch]);c.commit()
                else:self.dropped+=len(batch)
            c.close()
        except Exception as e:self.error=type(e).__name__
    def close(self):self.stop.set();self.thread.join(timeout=10)

def atomic_json(path,data):
    path=Path(path);tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(data,default=str));os.replace(tmp,path)
