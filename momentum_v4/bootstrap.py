"""Load a frozen, hash-verified deployed strategy, never the production directory."""
from pathlib import Path
import os,sys,json,hashlib
ROOT=Path(__file__).resolve().parent
VENDOR=ROOT/'vendor'
if os.getenv('V4_CREDENTIAL_FILE'):
    from dotenv import load_dotenv
    load_dotenv(os.environ['V4_CREDENTIAL_FILE'],encoding='utf-8-sig',override=False)
STATE=Path(os.getenv('V4_STATE_DIR',str(ROOT/'data'))).resolve()
if STATE==Path('/opt/upstox-momentum/data') or Path('/opt/upstox-momentum') in STATE.parents:
    raise RuntimeError('V4 state must not be inside production V3')
os.environ['DATA_DIR']=str(STATE)
sys.path.insert(0,str(VENDOR))
def verify():
    expected=json.loads((ROOT/'baseline_manifest.json').read_text())
    for name,digest in expected.items():
        if hashlib.sha256((VENDOR/name).read_bytes()).hexdigest()!=digest:
            raise RuntimeError('Frozen baseline mismatch: '+name)
    return expected
