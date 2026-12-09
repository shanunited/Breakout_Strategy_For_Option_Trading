"""V3 binary WebSocket, using the official SDK protobuf with verified TLS.

The SDK is used only for its schema. The socket never calls an order API.
One full-mode connection, <=2000 subscriptions. Worker reads bounded tick batches.
"""
from collections import defaultdict, deque
from datetime import datetime
import json
import ssl
import threading
import time
from urllib.parse import urlparse
from uuid import uuid4
from settings import IST


def normalize_stream(key, item, timestamp):
    market = (item.get('fullFeed') or {}).get('marketFF') or {}
    ltpc = market.get('ltpc') or {}
    candles = (market.get('marketOHLC') or {}).get('ohlc') or []
    daily = next((c for c in candles if c.get('interval')=='1d'), {})
    levels = (market.get('marketLevel') or {}).get('bidAskQuote') or []
    price, close = float(ltpc.get('ltp') or 0), float(ltpc.get('cp') or 0)
    return dict(key=key, ltp=price, high=float(daily.get('high') or 0),
                open=float(daily.get('open') or 0),low=float(daily.get('low') or 0),
                close=float(daily.get('close') or 0),session_ms=int(daily.get('ts') or 0),
                prev_close=close, pct=100*(price-close)/close if close>0 else 0,
                volume=int(market.get('vtt') or 0), last_trade_ms=int(ltpc.get('ltt') or 0),
                quote_ms=int(timestamp or 0), source='upstox_websocket_v3',
                bids=[{'price':float(d.get('bidP') or 0),'qty':int(d.get('bidQ') or 0)} for d in levels],
                asks=[{'price':float(d.get('askP') or 0),'qty':int(d.get('askQ') or 0)} for d in levels])


class V3Feed:
    def __init__(self, request, max_keys=1500):
        self.request, self.max_keys = request, max_keys
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.desired, self.subscribed = set(), set()
        self.cache = {}
        self.pending = defaultdict(lambda: deque(maxlen=2000))
        self.overflow = set()
        self.state = 'STARTING'
        self.socket = None
        self.thread = None
        self.last_message = 0

    def set_keys(self, keys):
        keys = set(keys)
        # Oversubscription falls back to REST for extra keys; never exceed API limits.
        with self.lock:
            self.desired = set(sorted(keys)[:self.max_keys])
        if self.thread is None:
            self.thread = threading.Thread(target=self._run, name='upstox-v3', daemon=True)
            self.thread.start()
        self.wake.set()

    def _send(self, method, keys):
        if keys:
            import websocket
            self.socket.send(json.dumps({'guid':str(uuid4()),'method':method,
                             'data':{'mode':'full','instrumentKeys':sorted(keys)}}).encode(),
                             opcode=websocket.ABNF.OPCODE_BINARY)

    def _subscriptions(self):
        with self.lock:
            removed, added = self.subscribed-self.desired, self.desired-self.subscribed
            self._send('unsub',removed)
            self._send('sub',added)
            self.subscribed = set(self.desired)
            for key in removed:
                self.cache.pop(key,None)
                self.pending.pop(key,None)

    def on_message(self, ws, payload):
        from google.protobuf.json_format import MessageToDict
        from upstox_client.feeder.proto import MarketDataFeedV3_pb2
        message = MessageToDict(MarketDataFeedV3_pb2.FeedResponse.FromString(payload))
        self.ingest(message)

    def ingest(self, message):
        with self.lock:
            self.last_message = time.monotonic()
            for key,item in (message.get('feeds') or {}).items():
                q = normalize_stream(key,item,message.get('currentTs'))
                if q['ltp']<=0 or not q['quote_ms']:
                    continue
                previous=self.cache.get(key)
                if previous and q['quote_ms']<previous['quote_ms']:
                    continue
                if len(self.pending[key]) == self.pending[key].maxlen:
                    self.overflow.add(key)
                self.cache[key]=q
                self.pending[key].append(dict(q))

    def quotes(self, keys, max_age):
        now_ms=int(datetime.now(IST).timestamp()*1000)
        with self.lock:
            result={}
            if self.state != 'CONNECTED':
                return result
            for key in keys:
                q=self.cache.get(key)
                if not q or not 0 <= now_ms-q['quote_ms'] <= max_age*1000:
                    continue
                q=dict(q)
                q['ticks']=list(self.pending[key])
                q['overflow']=key in self.overflow
                self.pending[key].clear()
                self.overflow.discard(key)
                result[key]=q
            return result

    def _run(self):
        import websocket
        backoff=1
        while not self.stop.is_set():
            try:
                uri=self.request('https://api.upstox.com/v3/feed/market-data-feed/authorize')['authorized_redirect_uri']
                parsed=urlparse(uri)
                if parsed.scheme!='wss' or not parsed.hostname or not parsed.hostname.endswith('.upstox.com'):
                    raise ValueError('Invalid authorized WebSocket host')
                def on_open(ws):
                    self.state='CONNECTED'
                    self.subscribed=set()
                    self._subscriptions()
                def on_close(*args):
                    self.state='DISCONNECTED'
                def on_error(*args):
                    # Never log signed URI, callback exception, or HTTP response headers.
                    self.state='DISCONNECTED'
                self.socket=websocket.WebSocketApp(uri,on_open=on_open,on_message=self.on_message,
                                                   on_close=on_close,on_error=on_error)
                def monitor():
                    while not self.stop.is_set() and socket_thread.is_alive():
                        self.wake.wait(1)
                        self.wake.clear()
                        if self.state=='CONNECTED':
                            try:
                                self._subscriptions()
                            except Exception:
                                self.socket.close()
                                return
                socket_thread=threading.Thread(target=self.socket.run_forever,
                    kwargs={'sslopt':{'cert_reqs':ssl.CERT_REQUIRED,'check_hostname':True},
                            'ping_interval':20,'ping_timeout':10},daemon=True)
                socket_thread.start()
                monitor()
                socket_thread.join(timeout=2)
                backoff=1 if self.last_message and time.monotonic()-self.last_message<30 else min(backoff*2,30)
            except Exception:
                self.state='DISCONNECTED'
                backoff=min(backoff*2,30)
            with self.lock:
                self.cache.clear()
                self.pending.clear()
                self.overflow.clear()
            if self.stop.wait(backoff):
                break
        self.state='STOPPED'

    def close(self):
        self.stop.set()
        self.wake.set()
        if self.socket:
            self.socket.close()
        if self.thread:
            self.thread.join(timeout=3)
