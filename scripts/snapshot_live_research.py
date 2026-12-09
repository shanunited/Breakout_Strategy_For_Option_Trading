"""Take a consistent read-only snapshot for research, without stopping workers."""
from datetime import datetime
from pathlib import Path
import gzip
import shutil
import sqlite3

root=Path('/opt/upstox-momentum')
out=root/'research';out.mkdir(exist_ok=True,mode=0o700)
snapshot=out/('v3_live_'+datetime.now().strftime('%Y%m%d_%H%M%S')+'.sqlite3')
with sqlite3.connect('file:'+str(root/'data/v3_live.sqlite3')+'?mode=ro',uri=True) as source,sqlite3.connect(snapshot) as dest:
    source.backup(dest)
with snapshot.open('rb') as source,gzip.open(out/'latest_live_snapshot.sqlite3.gz','wb',compresslevel=6) as dest:
    shutil.copyfileobj(source,dest)
print(snapshot, (out/'latest_live_snapshot.sqlite3.gz').stat().st_size,flush=True)
