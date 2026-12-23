"""One independent WS; only active positions enter the immediate risk queue."""
import bootstrap
from feed import V3Feed,normalize_stream
from provider import UpstoxProvider,normalize,QUOTES_URL
from settings import IST
from datetime import datetime
from collections import Counter,defaultdict,deque
import threading,queue,time,json
import ssl
from urllib.parse import urlparse
from google.protobuf.json_format import MessageToDict
from upstox_client.feeder.proto import MarketDataFeedV3_pb2

class PriorityFeed(V3Feed):
    event_driven=True
    def __init__(self,request,max_keys,recorder,capacity=4096,buffer_scans=True):
        super().__init__(request,max_keys);self.recorder=recorder;self.risk=queue.Queue(capacity)
        self.active=frozenset();self.seen={};self.counters=Counter();self.epoch=0;self.overflow_count=0
        self.last_disconnect=None;self.closed_http=None
        self.buffer_scans=buffer_scans
        self.pending=defaultdict(lambda:deque(maxlen=256))
        self.pending_count=0;self.max_pending=8192
        self.scan_day=None;self.scan_session_drops=0
        self.last_message_wall_ns=None
    def set_scan_session(self,day,enabled):
        with self.lock:
            changed=day!=self.scan_day
            if changed:
                self.scan_day=day;self.scan_session_drops=0
            if changed or not enabled:
                # Outside scan hours retain current quotes, never old scan batches.
                # Active-position processing has its own queue and is not cleared.
                self.pending.clear();self.pending_count=0;self.overflow.clear()
            self.buffer_scans=enabled
    def set_active(self,keys):
        with self.lock:
            added=set(keys)-set(self.active);removed=set(self.active)-set(keys);self.active=frozenset(keys)
            for key in removed:self.seen.pop(key,None)
            for key in added:
                # Do not replay the pre-entry buffer as active-position observations.
                self.pending_count-=len(self.pending.pop(key,()))
                if key in self.cache:self.offer(key,self.cache[key])
    def quotes(self,keys,max_age):
        with self.lock:
            result=super().quotes(keys,max_age)
            self.pending_count=sum(len(v) for v in self.pending.values())
            return result
    def _subscriptions(self):
        with self.lock:
            super()._subscriptions()
            self.pending_count=sum(len(v) for v in self.pending.values())
    def offer(self,key,q):
        previous=self.seen.get(key);current=(q['quote_ms'],q['last_trade_ms'],q['ltp'])
        if previous:
            if current[0]<=previous[0] or current[1]<previous[1]:self.counters['duplicate_or_old']+=1;return
            if current[1]==previous[1]:
                self.counters['book_only' if current[2]==previous[2] else 'conflicting_trade']+=1
                self.seen[key]=current;return
        self.seen[key]=current
        q=dict(q);meta=dict(q.get('_v4') or {})
        meta['enqueue_ns']=time.perf_counter_ns();q['_v4']=meta
        try:self.risk.put_nowait(q);self.counters['priority_trade_updates']+=1
        except queue.Full:self.overflow_count+=1;self.counters['overflow']+=1
    def on_message(self,ws,payload):
        receipt_wall=time.time_ns();receipt=time.perf_counter_ns()
        message=MessageToDict(MarketDataFeedV3_pb2.FeedResponse.FromString(payload));decoded=time.perf_counter_ns()
        # Protobuf omits the enum's zero/default value: initial_feed == 0.
        initial=message.get('type','initial_feed')=='initial_feed'
        if initial:self.epoch+=1;self.seen.clear();self.recorder.emit('feed_snapshot',epoch=self.epoch)
        with self.lock:
            self.last_message=time.monotonic();self.last_message_wall_ns=receipt_wall
            for key,item in (message.get('feeds') or {}).items():
                q=normalize_stream(key,item,message.get('currentTs'))
                if q['ltp']<=0 or not q['quote_ms']:continue
                old=self.cache.get(key)
                if old and q['quote_ms']<old['quote_ms']:self.counters['out_of_order']+=1;continue
                q['_v4']=dict(receipt_wall_ns=receipt_wall,receipt_ns=receipt,decode_ns=decoded,epoch=self.epoch,initial=initial)
                self.cache[key]=q
                if self.buffer_scans and key not in self.active:
                    if self.pending_count>=self.max_pending or len(self.pending[key])==self.pending[key].maxlen:
                        self.overflow.add(key);self.counters['scan_buffer_drops']+=1;self.scan_session_drops+=1
                    else:
                        self.pending[key].append(q);self.pending_count+=1
                self.counters['updates']+=1
                if key in self.active:self.offer(key,q)
    def _run(self):
        import websocket
        backoff=1
        while not self.stop.is_set():
            self.closed_http=None
            try:
                uri=self.request('https://api.upstox.com/v3/feed/market-data-feed/authorize')['authorized_redirect_uri']
                host=urlparse(uri)
                if host.scheme!='wss' or not host.hostname.endswith('.upstox.com'):raise ValueError('Invalid feed host')
                def opened(ws):
                    self.state='CONNECTED';self.subscribed=set();self._subscriptions()
                    self.recorder.emit('feed_connected',wall_ns=time.time_ns())
                def error(ws,exc):
                    self.closed_http=getattr(exc,'status_code',None);self.state='DISCONNECTED'
                    self.recorder.emit('feed_error',http_status=self.closed_http,error_type=type(exc).__name__)
                def closed(*_):
                    self.state='DISCONNECTED';self.recorder.emit('feed_gap',wall_ns=time.time_ns())
                self.socket=websocket.WebSocketApp(uri,on_open=opened,on_message=self.on_message,on_error=error,on_close=closed)
                socket_thread=threading.Thread(target=self.socket.run_forever,kwargs={'sslopt':{'cert_reqs':ssl.CERT_REQUIRED,'check_hostname':True},'ping_interval':20,'ping_timeout':10},daemon=True)
                socket_thread.start()
                while socket_thread.is_alive() and not self.stop.is_set():
                    self.wake.wait(.2);self.wake.clear()
                    if self.state=='CONNECTED':self._subscriptions()
                if self.stop.is_set():self.socket.close()
                socket_thread.join(timeout=2)
            except Exception as exc:
                self.state='DISCONNECTED';self.recorder.emit('feed_error',error_type=type(exc).__name__)
            with self.lock:
                self.cache.clear();self.pending.clear();self.seen.clear();self.overflow.clear();self.pending_count=0
            delay=300 if self.closed_http in [401,403] else min(backoff,30)
            backoff=min(backoff*2,30)
            if self.stop.wait(delay):break
        self.state='STOPPED'

class BackgroundProvider(UpstoxProvider):
    def __init__(self,config,recorder,buffer_scans=True):
        super().__init__(config=config);self.recorder=recorder;self.stream=PriorityFeed(self.request,config.ws_max_keys,recorder,buffer_scans=buffer_scans)
        self.bg_stop=threading.Event();self.bg_lock=threading.RLock();self.targets=set();self.errors='';self.rest_calls=0
        self.thread=threading.Thread(target=self.background,daemon=True);self.thread.start()
    def request(self,url,params=None):
        self.rest_calls=getattr(self,'rest_calls',0)+1
        return super().request(url,params)
    def schedule(self,day):
        if day not in self._schedule_cache:raise RuntimeError('MARKET_METADATA_NOT_READY')
        return self._schedule_cache[day]
    def universe(self,day):
        if self._date!=day or not self._equities:raise RuntimeError('MARKET_METADATA_NOT_READY')
        return self._equities,self._options
    def quotes(self,keys):
        result=self.stream.quotes(keys,self.c.max_quote_age)
        if self.c.require_session_open:
            result={k:q for k,q in result.items() if not k.startswith('NSE_EQ|') or (q.get('open',0)>0 and q.get('session_ms',0)>0 and q.get('prev_close',0)>0)}
        with self.bg_lock:
            self.targets.update(keys)
            for key in keys:
                if key not in result and key in self._rest_cache:result[key]=dict(self._rest_cache[key])
        return result
    def background(self):
        while not self.bg_stop.is_set():
            try:
                day=datetime.now(IST).date()
                UpstoxProvider.schedule(self,day);UpstoxProvider.universe(self,day)
                with self.bg_lock:
                    keys=[k for k in self.targets if time.monotonic()-self._rest_at.get(k,-1e12)>=self.c.poll_seconds]
                # Only missing/stale stream keys require rate-limited fallback.
                now_ms=time.time_ns()/1e6
                with self.stream.lock:keys=[k for k in keys if k not in self.stream.cache or now_ms-self.stream.cache[k]['quote_ms']>self.c.max_quote_age*1000]
                for offset in range(0,len(keys),500):
                    batch=keys[offset:offset+500];raw=self.request(QUOTES_URL,{'instrument_key':','.join(batch)})
                    with self.bg_lock:
                        for key in batch:self._rest_at[key]=time.monotonic();self._rest_cache.pop(key,None)
                        for row in (raw or {}).values():
                            q=normalize(row)
                            if q['key'] in batch:self._rest_cache[q['key']]=q
                self.errors=''
            except Exception as e:self.errors=type(e).__name__
            self.bg_stop.wait(2)
    def close(self):
        self.bg_stop.set();super().close();self.thread.join(timeout=1)
