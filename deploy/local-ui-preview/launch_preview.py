"""Launch only Streamlit, with isolated historical data and backend egress blocked."""
import ipaddress
import json
import os
from pathlib import Path
import runpy
import socket
import sys

state = Path(__file__).resolve().parent
manifest = json.loads((state / 'preview-manifest.json').read_text(encoding='utf-8'))
root = Path(manifest['worktree']).resolve()
if (root / '.env').exists() or (root / '.streamlit' / 'secrets.toml').exists():
    raise RuntimeError('This preview must not load repository credentials.')

for name in list(os.environ):
    upper = name.upper()
    if upper.startswith(('UPSTOX_', 'V4_', 'STREAMLIT_')):
        os.environ.pop(name, None)
os.environ.update({
    'DATA_DIR': manifest['data_dir'],
    'UI_PREVIEW_STATE_DIR': str(state),
    'USE_WEBSOCKET': 'false',
    'PYTHONDONTWRITEBYTECODE': '1',
    'STREAMLIT_BROWSER_GATHER_USAGE_STATS': 'false',
    'STREAMLIT_SERVER_HEADLESS': 'true',
    'STREAMLIT_SERVER_FILE_WATCHER_TYPE': 'none',
})
sys.dont_write_bytecode = True
os.chdir(root)
sys.path.insert(0, str(root))

with socket.socket() as test:
    if test.connect_ex(('127.0.0.1', 8502)) == 0:
        raise RuntimeError('Port 8502 is already occupied; no existing process was touched.')

blocked_modules = {
    'provider', 'feed', 'engine', 'v3_engine', 'v3_worker', 'worker',
    'minute_collector', 'v3_minute_collector', 'upstox_client',
}

def local_address(host):
    if host in ('localhost', '127.0.0.1', '::1', b'localhost'):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False

def preview_guard(event, args):
    if event == 'import' and args[0].split('.')[0] in blocked_modules:
        raise RuntimeError('Trading/feed modules are disabled in the UI preview.')
    if event == 'socket.connect':
        address = args[1]
        if isinstance(address, tuple) and not local_address(address[0]):
            print('PREVIEW_GUARD: blocked non-loopback backend connection', flush=True)
            raise PermissionError('Non-loopback backend connections are disabled in this preview.')
    if event == 'socket.getaddrinfo' and not local_address(args[0]):
        raise PermissionError('External DNS is disabled in this preview.')

sys.addaudithook(preview_guard)
(state / 'preview-process.json').write_text(json.dumps({
    'pid': os.getpid(), 'url': 'http://localhost:8502',
    'data_dir': manifest['data_dir'], 'commit': manifest['commit'],
    'backend_network': 'loopback only', 'trading_workers': 'disabled',
}, indent=2), encoding='utf-8')
sys.argv = [
    'streamlit', 'run', str(root / '_local_preview.py'),
    '--server.address=127.0.0.1', '--server.port=8502',
    '--server.headless=true', '--server.fileWatcherType=none',
    '--browser.gatherUsageStats=false', '--server.runOnSave=false',
]
runpy.run_module('streamlit', run_name='__main__')
