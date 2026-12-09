"""Read-only Upstox V3 market data. NO order placement endpoint is present."""
from __future__ import annotations
from collections import defaultdict, deque
from datetime import datetime, date
import gzip
import os
import time
from zoneinfo import ZoneInfo
import requests
import threading
from urllib.parse import urlparse, quote
import re
from schedule import from_api,official_schedule
from settings import DEFAULTS
from settings import IST

NSE_INSTRUMENTS_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
QUOTES_URL = "https://api.upstox.com/v3/market-quote/quotes"


def expiry_date(value) -> date:
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000, IST).date()
    return date.fromisoformat(str(value)[:10])


def tick_rupees(value) -> float:
    # The BOD JSON represents tick sizes in paise (5 => ₹0.05).
    number = float(value or 5)
    return number / 100 if number >= 1 else number


def normalize(q: dict) -> dict:
    """Upstox returns quote data keyed by trading symbol; use instrument_token instead."""
    depth = q.get("depth") or {}
    prev_close = float(q.get("prev_close_price") or 0)
    price = float(q.get("last_price") or 0)
    stamp = q.get('timestamp')
    quote_ms = int(datetime.fromisoformat(stamp).timestamp()*1000) if stamp else 0
    return {
        "key": q.get("instrument_token") or "",
        "ltp": price,
        "high": float((q.get("ohlc") or {}).get("high") or 0),
        "open": float((q.get("ohlc") or {}).get("open") or 0),
        "low": float((q.get("ohlc") or {}).get("low") or 0),
        "close": float((q.get("ohlc") or {}).get("close") or 0),
        "session_ms": int((q.get("ohlc") or {}).get("ts") or 0),
        "volume": int(q.get("volume") or 0),
        "pct": 100 * (price - prev_close) / prev_close if prev_close > 0 else 0,
        "prev_close": prev_close,
        "last_trade_ms": int(q.get("last_trade_time") or 0),
        "quote_ms": quote_ms,
        "source": "upstox_rest_v3",
        "bids": [{"price": float(x.get("price") or 0), "qty": int(x.get("quantity") or 0)} for x in (depth.get("buy") or [])],
        "asks": [{"price": float(x.get("price") or 0), "qty": int(x.get("quantity") or 0)} for x in (depth.get("sell") or [])],
    }


class MarketDataError(RuntimeError):
    pass


class RateLimiter:
    """Per-endpoint rolling standard API limits, shared with the WS authorization thread."""
    def __init__(self):
        self.calls = defaultdict(deque)
        self.lock = threading.Lock()

    def acquire(self, key):
        while True:
            with self.lock:
                now = time.monotonic()
                queue = self.calls[key]
                while queue and now-queue[0] >= 1800:
                    queue.popleft()
                waits = [queue[-limit]+window-now for window,limit in ((1,50),(60,500),(1800,2000)) if len(queue)>=limit]
                delay = max(waits, default=0)
                if delay <= 0:
                    queue.append(now)
                    return
            time.sleep(min(delay+.01, 1))


class UpstoxProvider:
    def __init__(self, access_token: str | None = None, config=DEFAULTS):
        self.token = access_token if access_token is not None else os.getenv("UPSTOX_ACCESS_TOKEN", "")
        self.token=self.token.strip()
        if self.token.lower().startswith('bearer '):
            self.token=self.token[7:].strip()
        if not self.token:
            raise RuntimeError("UPSTOX_ACCESS_TOKEN is missing; set it in your private .env file")
        self.session = requests.Session()
        self.session.headers.update({"Authorization": f"Bearer {self.token}", "Accept": "application/json"})
        self.c = config
        self.limiter = RateLimiter()
        self._schedule_cache = {}
        self.stream = None
        self._rest_cache = {}
        self._rest_at = {}
        self._date = None
        self._equities = {}
        self._options = {}

    def request(self, url, params=None):
        """Strict read-only endpoint allowlist. Never echo response bodies or URLs."""
        path = urlparse(url).path
        candle_path = re.fullmatch(r'/v3/historical-candle/(?:intraday/)?[^/]+/(?:minutes/(?:1|5|15)|days/1)(?:/\d{4}-\d{2}-\d{2}/\d{4}-\d{2}-\d{2})?',path)
        allowed = path in {'/v3/market-quote/quotes', '/v3/feed/market-data-feed/authorize', '/v2/market/holidays'} or bool(re.fullmatch(r'/v2/market/timings/\d{4}-\d{2}-\d{2}',path)) or bool(candle_path)
        if urlparse(url).netloc != 'api.upstox.com' or not allowed:
            raise MarketDataError('Read-only market-data endpoint required')
        for retry in range(3):
            # Path parameters do not create separate rate-limit buckets.
            rate_key='/v3/historical-candle/intraday' if '/historical-candle/intraday/' in path else ('/v3/historical-candle' if '/historical-candle/' in path else ('/v2/market/timings' if '/market/timings/' in path else path))
            self.limiter.acquire(rate_key)
            try:
                response = self.session.get(url, params=params, timeout=12, allow_redirects=False)
            except requests.RequestException:
                if retry == 2:
                    raise MarketDataError('Market-data connection failed after 3 attempts') from None
                time.sleep(2**retry)
                continue
            if response.status_code in (401,403):
                raise MarketDataError('Upstox authentication rejected (401/403); renew the private access token or check market-data permissions')
            if response.status_code == 429 or response.status_code >= 500:
                if retry < 2:
                    try:
                        delay = float(response.headers.get('Retry-After',2**retry))
                    except ValueError:
                        delay = 2**retry
                    time.sleep(min(max(delay,1),30))
                    continue
            if response.status_code != 200:
                raise MarketDataError(f'Upstox market-data HTTP {response.status_code}')
            try:
                payload = response.json()
            except ValueError:
                raise MarketDataError('Invalid JSON from market-data service') from None
            if payload.get('status') != 'success':
                raise MarketDataError('Upstox market-data request was unsuccessful')
            return payload.get('data')
        raise MarketDataError('Upstox rate limit or service failure after 3 attempts')

    def schedule(self, day):
        if day not in self._schedule_cache:
            timings = self.request(f'https://api.upstox.com/v2/market/timings/{day.isoformat()}')
            holidays = self.request('https://api.upstox.com/v2/market/holidays')
            parse=official_schedule if getattr(self.c,'honor_special_sessions',False) else from_api
            self._schedule_cache = {day: parse(day,timings or [],holidays or [],self.c.holidays)}
        return self._schedule_cache[day]

    def candles(self, key, day, unit='minutes', from_day=None, interval=1):
        """Real V3 OHLCV only; these records never imply historical depth/fills."""
        if unit not in {'minutes','days'}:
            raise ValueError('Unsupported candle unit')
        if interval not in {1,5,15} or (unit=='days' and interval!=1):
            raise ValueError('Supported candle intervals: 1, 5 or 15 minutes; 1 day')
        today=datetime.now(IST).date()
        instrument=quote(key,safe='')
        if day==today and unit=='minutes' and from_day is None:
            url=f'https://api.upstox.com/v3/historical-candle/intraday/{instrument}/minutes/{interval}'
        else:
            beginning=from_day or day
            url=f'https://api.upstox.com/v3/historical-candle/{instrument}/{unit}/{interval}/{day.isoformat()}/{beginning.isoformat()}'
        data=self.request(url) or {}
        result=[]
        for row in data.get('candles',[]):
            if len(row)<6:
                continue
            stamp=datetime.fromisoformat(row[0])
            if stamp.tzinfo is None:
                raise MarketDataError('Candle API returned a timestamp without timezone')
            result.append(dict(timestamp=stamp.astimezone(IST).isoformat(),open=float(row[1]),
                               high=float(row[2]),low=float(row[3]),close=float(row[4]),
                               volume=int(row[5]),oi=int(row[6] or 0) if len(row)>6 else 0,
                               source='upstox_intraday_v3' if '/intraday/' in url else 'upstox_historical_v3'))
        return sorted(result,key=lambda candle:candle['timestamp'])

    def set_stream_keys(self, keys):
        if self.c.use_websocket:
            if self.stream is None:
                from feed import V3Feed
                self.stream = V3Feed(self.request, self.c.ws_max_keys)
            self.stream.set_keys(keys)

    @property
    def feed_state(self):
        return self.stream.state if self.stream else 'REST_POLLING'

    def close(self):
        if self.stream:
            self.stream.close()
        self.session.close()

    def universe(self, today: date):
        if self._date == today and self._equities:
            return self._equities, self._options
        # Never forward the account Authorization header to the public CDN.
        response = requests.get(NSE_INSTRUMENTS_URL, timeout=40)
        response.raise_for_status()
        raw = response.content
        instruments = __import__("json").loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)
        # Discover the F&O stock list from contracts, not from a hardcoded watchlist.
        opts = defaultdict(lambda: {"CE": [], "PE": []})
        for item in instruments:
            if (item.get("segment") != "NSE_FO" or item.get("instrument_type") not in ("CE", "PE")
                or item.get("underlying_type") != "EQUITY" or item.get('weekly') is not False):
                continue
            try:
                if getattr(self.c,'require_exact_instrument_metadata',False):
                    from math import isfinite
                    raw_tick=float(item.get('tick_size') or 0)
                    raw_lot=float(item.get('lot_size') or 0)
                    if not isfinite(raw_tick) or raw_tick<=0 or not isfinite(raw_lot) or raw_lot<=0 or not raw_lot.is_integer():
                        continue
                expiry = expiry_date(item["expiry"])
                if expiry < today or not item.get("underlying_key"):
                    continue
                obj = {
                    "key": item["instrument_key"],
                    "symbol": item.get("trading_symbol", item["instrument_key"]),
                    "underlying_key": item["underlying_key"],
                    "strike": float(item["strike_price"]),
                    "expiry": expiry.isoformat(),
                    "lot": int(item["lot_size"]),
                    "tick": tick_rupees(item.get("tick_size", 5)),
                    "type": item["instrument_type"],
                    "weekly": False,
                }
                if obj["lot"] > 0:
                    opts[obj["underlying_key"]][obj["type"]].append(obj)
            except (KeyError, ValueError, TypeError):
                continue
        equities = {}
        for item in instruments:
            if (item.get("segment") == "NSE_EQ" and item.get("instrument_type") == "EQ"
                and item.get("instrument_key") in opts):
                equities[item["instrument_key"]] = item.get("trading_symbol") or item["instrument_key"]
        if not equities:
            raise RuntimeError("Unable to map any NSE equity/stock-option contracts; check instrument file")
        self._date, self._equities, self._options = today, equities, dict(opts)
        return equities, self._options

    def quotes(self, keys):
        result = {}
        keys = list(dict.fromkeys(k for k in keys if k))
        if self.stream:
            result.update(self.stream.quotes(keys, self.c.max_quote_age))
        if getattr(self.c,'require_session_open',False):
            # A daily session open is essential to V3 qualification. Ask REST when
            # the stream has not supplied its daily OHLC, rather than guessing it.
            result={key:q for key,q in result.items() if not key.startswith('NSE_EQ|') or
                    (q.get('open',0)>0 and q.get('session_ms',0)>0 and q.get('prev_close',0)>0)}
        missing = [k for k in keys if k not in result]
        due = [k for k in missing if time.monotonic()-self._rest_at.get(k,-1e12)>=self.c.poll_seconds]
        for start in range(0,len(due),500):
            batch = due[start:start+500]
            payload = self.request(QUOTES_URL, {'instrument_key': ','.join(batch)})
            # Omitted contracts invalidate old cached quotes immediately.
            for key in batch:
                self._rest_cache.pop(key,None)
                self._rest_at[key] = time.monotonic()
            for item in (payload or {}).values():
                q = normalize(item)
                if q['key'] in batch:
                    self._rest_cache[q['key']] = q
        for key in missing:
            if key in self._rest_cache:
                result[key] = dict(self._rest_cache[key])
        return result


class DemoProvider:
    """Clearly synthetic ticks for checking the workflow without an API token."""
    def __init__(self, step: int = 0, now=None):
        self.step = step
        self.now = now
        self.eq = {"NSE_EQ|DEMOA": "SIM_ALPHA", "NSE_EQ|DEMOB": "SIM_BETA", "NSE_EQ|DEMOC": "SIM_GAMMA"}
        self.options = {}
        for key, sym in self.eq.items():
            self.options[key] = {side: [{
                "key": "NSE_FO|" + sym + side,
                "symbol": f"{sym} 100 {side} DEMO",
                "underlying_key": key, "strike": 100.0, "expiry": "2099-12-31",
                "lot": 100, "tick": 0.05, "type": side, "weekly": False
            }] for side in ("CE", "PE")}

    def universe(self, today: date):
        return self.eq, self.options

    def quotes(self, keys):
        # step 0 arms. step 1 breaks out. step 2 CE wins. step 3 PE loses.
        idx = min(self.step, 5)
        price_series = {
            "NSE_EQ|DEMOA": [104, 105, 106, 105, 104, 104],
            "NSE_EQ|DEMOB": [96, 95, 94, 93, 92, 92],
            "NSE_EQ|DEMOC": [101, 101, 101, 101, 101, 101],
            "NSE_FO|SIM_ALPHACE": [100, 102, 108, 108, 108, 108],
            "NSE_FO|SIM_BETAPE": [80, 82, 79, 76, 75, 75],
        }
        high_series = {
            "NSE_FO|SIM_ALPHACE": [101, 102, 108, 108, 108, 108],
            "NSE_FO|SIM_BETAPE": [81, 82, 82, 82, 82, 82],
        }
        now_ms = int((self.now or datetime.now(IST)).timestamp() * 1000)
        output = {}
        for key in keys:
            if key not in price_series:
                continue
            price = float(price_series[key][idx]); high = float(high_series.get(key, [price] * 6)[idx])
            close = 100.0 if key.startswith("NSE_EQ") else 75.0
            output[key] = {
                "key": key, "ltp": price, "high": high, "volume": 200_000,
                "pct": 100 * (price-close) / close, "prev_close": close,
                "last_trade_ms": now_ms + idx, "quote_ms": now_ms, "source": "SYNTHETIC",
                "bids": [{"price": round(price - .10, 2), "qty": 100000}],
                "asks": [{"price": round(price + .20, 2), "qty": 100000}],
            }
        return output
