"""Backup, stage, validate and deploy only the approved UI files on this VM."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tarfile

ROOT=Path('/opt/upstox-momentum')
assert ROOT.is_dir()
os.chdir(ROOT)
stamp=datetime.now().strftime('%Y%m%d_%H%M%S')
backup=ROOT/'backups'/('ui_'+stamp);backup.mkdir(parents=True,mode=0o700)
stage=backup/'stage';stage.mkdir()
allowed={'app.py','overview_page.py','backtest_page.py','detailed_page.py','dashboard_data.py','dashboard_widgets.py','.streamlit/config.toml'}
protected=['v3_engine.py','v3_worker.py','v3_execution.py','v3_config.py','v3_store.py','v3_analytics.py',
           'provider.py','feed.py','worker.py','minute_collector.py','daily_recorder.py','v3_candle_backtest.py','schedule.py','settings.py']
def hashes():return {name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in protected}
def services():
    return {name:subprocess.check_output(['systemctl','show','upstox-momentum-'+name,'-p','MainPID','--value'],text=True).strip()
            for name in ['worker','collector','recorder']}
def ledger():
    result={}
    for name in ['v3_live.sqlite3','live_paper.sqlite3']:
        with sqlite3.connect('file:'+str(ROOT/'data'/name)+'?mode=ro',uri=True) as db:
            db.execute('BEGIN')
            tables=['trades','fills'] if name.startswith('v3') else ['trades','paper_orders']
            result[name]={t:hashlib.sha256(json.dumps(db.execute('SELECT * FROM '+t+' ORDER BY rowid').fetchall(),default=str).encode()).hexdigest() for t in tables}
            result[name]['schema']=hashlib.sha256(str(db.execute('SELECT name,sql FROM sqlite_master ORDER BY name').fetchall()).encode()).hexdigest()
    return result
before=dict(protected=hashes(),services=services(),ledger=ledger())
with tarfile.open(backup/'source-before.tgz','w:gz') as archive:
    for p in list(ROOT.glob('*.py'))+[ROOT/'.streamlit/config.toml']:
        archive.add(p,arcname=p.relative_to(ROOT))
for name in ['v3_live.sqlite3','live_paper.sqlite3']:
    with sqlite3.connect('file:'+str(ROOT/'data'/name)+'?mode=ro',uri=True) as src,sqlite3.connect(backup/name) as dst:
        src.backup(dst)
for p in ROOT.glob('*.py'):shutil.copy2(p,stage/p.name)
with tarfile.open(ROOT/'ui-update.tgz') as archive:
    assert {m.name for m in archive.getmembers()}==allowed
    for member in archive.getmembers():
        assert member.isfile() and not member.issym()
        target=stage/member.name;target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(archive.extractfile(member).read())
env=dict(os.environ,DATA_DIR=str(ROOT/'data'))
cmd=[str(ROOT/'.venv/bin/python'),str(ROOT/'deploy/validate-dashboard-ui.py')]
subprocess.run(cmd+[str(stage/'app.py')],check=True,env=env,cwd=ROOT)
original={name:(ROOT/name).read_bytes() if (ROOT/name).exists() else None for name in allowed}
try:
    # Publish dependencies before navigation so a rerun cannot import missing pages.
    for name in sorted(allowed-{'app.py'})+['app.py']:
        target=ROOT/name;target.parent.mkdir(parents=True,exist_ok=True)
        temp=target.with_suffix(target.suffix+'.ui-tmp');temp.write_bytes((stage/name).read_bytes());temp.replace(target)
    subprocess.run(['sudo','-n','systemctl','restart','upstox-momentum-dashboard'],check=True)
    subprocess.run(cmd+[str(ROOT/'app.py')],check=True,env=env,cwd=ROOT)
    after=dict(protected=hashes(),services=services(),ledger=ledger())
    assert before['protected']==after['protected'],'Trading source changed'
    assert before['services']==after['services'],'Background service PID changed'
    assert before['ledger']==after['ledger'],'Stored trade/fill records or schema changed'
    report=dict(backup=str(backup),before=before,after=after,no_migrations=True,only_dashboard_restarted=True)
    (backup/'verification.json').write_text(json.dumps(report,indent=2))
    (ROOT/'ui-deployment.json').write_text(json.dumps(report,indent=2))
    print('UI_DEPLOYED '+str(backup),flush=True)
except Exception:
    for name,content in original.items():
        if content is not None:(ROOT/name).write_bytes(content)
    subprocess.run(['sudo','-n','systemctl','restart','upstox-momentum-dashboard'],check=True)
    raise
