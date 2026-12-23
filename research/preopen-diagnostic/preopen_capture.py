#!/usr/bin/env python3
"""Manually run a read-only NSE pre-open capture on the momentum VM."""

import argparse
from collections import Counter, deque
import csv
from datetime import date, datetime, time as market_time, timedelta
import fcntl
import json
import logging
from pathlib import Path
import queue
import signal
import ssl
import sqlite3
import subprocess
import sys
import threading
import time
from urllib.parse import urlparse
from uuid import uuid4

from dotenv import dotenv_values
from google.protobuf.message import DecodeError
from upstox_client.feeder.proto import MarketDataFeedV3_pb2 as proto
import websocket

from preopen_classifier import Classifier, IST, Stock, iso, positive, same_price


ROOT = Path('/opt/upstox-momentum')
sys.path.insert(0, str(ROOT))
from feed import V3Feed
from provider import MarketDataError, QUOTES_URL, UpstoxProvider
from v3_config import V3_DEFAULTS
from v3_engine import select_option


MAX_FULL_KEYS = 1500  # Conservative combined-mode ceiling; this socket uses only full mode.
AUTHORIZE = 'https://api.upstox.com/v3/feed/market-data-feed/authorize'
STRATEGY_DB = Path('/var/lib/upstox-momentum-v4/v4_live.sqlite3')


class CaptureError(RuntimeError):
    """An error with a message safe to display without response bodies or URLs."""


def now_ns():
    return time.time_ns(), time.monotonic_ns()


def stamp_ns(stamp):
    return int(stamp.timestamp()) * 10**9 + stamp.microsecond * 1000


def safe_number(value):
    try:
        number = float(value)
        return number if positive(number) else None
    except (TypeError, ValueError):
        return None


def decoder_check():
    iep = proto.LTPC.DESCRIPTOR.fields_by_name.get('iep')
    status = proto.MarketInfo.DESCRIPTOR.fields_by_name.get('preOpenSessionStatus')
    if not (iep and iep.message_type and iep.message_type.full_name == 'google.protobuf.DoubleValue' and status):
        raise CaptureError('Installed Upstox V3 decoder lacks wrapped LTPC.iep or pre-open status')


def pre_session_baselines(provider, stocks, day):
    keys = list(stocks)
    for offset in range(0, len(keys), 100):
        batch = keys[offset:offset + 100]
        data = provider.request(QUOTES_URL, {'instrument_key': ','.join(batch)}) or {}
        for quote in data.values():
            stock = stocks.get(quote.get('instrument_token'))
            if stock is None or stock.key not in batch:
                continue
            ohlc = quote.get('ohlc') or {}
            last_trade_ms = int(quote.get('last_trade_time') or 0)
            last_trade_date = datetime.fromtimestamp(last_trade_ms / 1000, IST).date() if last_trade_ms else None
            candle_ms = int(ohlc.get('ts') or 0)
            candle_date = datetime.fromtimestamp(candle_ms / 1000, IST).date() if candle_ms else None
            if candle_date and candle_date == last_trade_date and candle_date < day and safe_number(ohlc.get('close')):
                # A prior-session snapshot may still report that session's previous close.
                stock.previous_close = safe_number(ohlc['close'])
                stock.previous_close_source = f'upstox_full_quote_v3.ohlc.close:{candle_date}'
                if (day - candle_date).days > 3:
                    stock.flags.add('baseline_session_age_requires_review')
            elif not candle_date or candle_date == day:
                stock.previous_close = safe_number(quote.get('prev_close_price'))
                if stock.previous_close:
                    stock.previous_close_source = 'upstox_full_quote_v3.prev_close_price'
                    if not candle_date:
                        stock.flags.add('baseline_quote_session_unverified')
            stock.reference_price = safe_number(quote.get('reference_price'))
            if stock.reference_price and stock.previous_close and not same_price(stock.reference_price, stock.previous_close):
                stock.flags.add('reference_price_differs_possible_corporate_action')


class Receiver(V3Feed):
    """Reuse full-mode subscription reconciliation without the strategy's quote cache."""

    def __init__(self, request, keys, end_ns, capacity):
        super().__init__(request, max_keys=MAX_FULL_KEYS)
        self.cash = set(keys)
        self.desired = set(keys)
        self.end_ns = end_ns
        self.frames = queue.Queue(capacity)
        self.generation = 0
        self.frame = 0
        self.losses = deque()
        self.loss = None
        self.exit_reason = None

    def offer_frame(self, wall, monotonic, payload):
        self.frame += 1
        try:
            self.frames.put_nowait(('frame', wall, monotonic, self.generation, self.frame, (payload, self.loss)))
        except queue.Full:
            if self.loss is None:
                self.loss = [wall, wall, self.generation, 1]
            else:
                self.loss[1] = wall
                self.loss[3] += 1
        else:
            self.loss = None

    def flush_loss(self):
        if self.loss:
            self.losses.append(self.loss)
            self.loss = None

    def lifecycle(self, kind, wall, **fields):
        self.flush_loss()
        event = (kind, wall, None, self.generation, self.frame, fields)
        while not self.stop.is_set():
            try:
                self.frames.put(event, timeout=.2)
                return
            except queue.Full:
                pass

    def _run(self):
        backoff = 1
        while not self.stop.is_set() and time.time_ns() < self.end_ns:
            attempted = time.time_ns()
            socket = None
            connected = False
            try:
                uri = self.request(AUTHORIZE)['authorized_redirect_uri']
                parsed = urlparse(uri)
                if parsed.scheme != 'wss' or not parsed.hostname or not parsed.hostname.endswith('.upstox.com'):
                    raise CaptureError('Unexpected authorized feed host')
                if self.stop.is_set() or time.time_ns() >= self.end_ns:
                    break
                socket = websocket.create_connection(uri, timeout=3, enable_multithread=True,
                    sslopt={'cert_reqs': ssl.CERT_REQUIRED, 'check_hostname': True})
                socket.settimeout(.35)
                self.socket = socket
                self.generation += 1
                self.subscribed.clear()
                self._subscriptions()
                connected = True
                self.lifecycle('subscribed', time.time_ns(), cash_keys=len(self.cash),
                               option_keys=sorted(self.subscribed - self.cash),
                               authorization_started_ns=attempted)
                last_received = time.monotonic()
                while not self.stop.is_set() and time.time_ns() < self.end_ns:
                    if self.desired != self.subscribed:
                        self._subscriptions()
                        self.lifecycle('subscriptions_changed', time.time_ns(), cash_keys=len(self.cash),
                                       option_keys=sorted(self.subscribed - self.cash))
                    try:
                        opcode, payload = socket.recv_data(control_frame=True)
                        received, mono = now_ns()
                    except websocket.WebSocketTimeoutException:
                        if time.monotonic() - last_received > 45:
                            raise TimeoutError('Feed idle') from None
                        continue
                    last_received = time.monotonic()
                    if opcode == websocket.ABNF.OPCODE_CLOSE:
                        raise ConnectionError('Feed closed')
                    if received >= self.end_ns:
                        break
                    if opcode in (websocket.ABNF.OPCODE_BINARY, websocket.ABNF.OPCODE_TEXT):
                        self.offer_frame(received, mono, payload if opcode == websocket.ABNF.OPCODE_BINARY else None)
                        backoff = 1
            except Exception as error:
                status = getattr(error, 'status_code', None)
                denied = isinstance(error, MarketDataError) and '(401/403)' in str(error)
                self.lifecycle('disconnect' if connected else 'connect_failed', time.time_ns(),
                               error_type=type(error).__name__, http_status=status,
                               authorization_denied=denied, attempt_started_ns=attempted)
                if denied or status in (401, 403, 429):
                    self.exit_reason = 'authorization_or_connection_limit_rejected'
                    break
            finally:
                if socket is not None:
                    try:
                        socket.close(timeout=0.25)
                    except Exception:
                        pass
                self.socket = None
            remaining = (self.end_ns - time.time_ns()) / 1e9
            if remaining <= 0 or self.stop.wait(min(backoff, remaining)):
                break
            backoff = min(2 * backoff, 15)
        self.flush_loss()

    def set_options(self, option_keys):
        with self.lock:
            self.desired = self.cash | set(sorted(option_keys)[:self.max_keys - len(self.cash)])


class Recorder:
    def __init__(self, output, classifier, receiver, start_ns, end_ns, synced, watch_options, smoke):
        self.output, self.classifier, self.receiver = output, classifier, receiver
        self.start_ns, self.end_ns, self.synced = start_ns, end_ns, synced
        self.watch_options, self.smoke = watch_options, smoke
        self.events = None
        self.connection_start = None
        self.covered = []
        self.receipt_first = self.receipt_last = None
        self.frame_errors = self.worst_queue_depth = 0
        self.worst_delays = []
        self.status = None
        self.active_options = set()
        self.option_quotes = {}
        self.option_candidates = {}
        self.dropped = 0

    def emit(self, event, wall, **details):
        self.events.write(json.dumps(dict(event=event, time_ist=iso(wall), wall_ns=wall, **details),
                                     separators=(',', ':'), default=str) + '\n')

    def segment(self, message, wall, meta):
        info = message.marketInfo
        if 'NSE_EQ' not in info.preOpenSessionStatus and 'NSE_EQ' not in info.segmentStatus:
            return
        pre = info.preOpenSessionStatus.get('NSE_EQ')
        segment = info.segmentStatus.get('NSE_EQ')
        signature = (pre.status if pre else None, pre.updatedTime if pre else None, segment)
        if self.status == signature:
            return
        self.status = signature
        decisions = self.classifier.matching_status(pre.updatedTime) if pre and pre.status == 'PRE_OPEN_M_END' else []
        self.emit('segment_status', wall, pre_open_status=signature[0], updated_ms=signature[1],
                  updated_ist=iso(signature[1] * 1_000_000) if signature[1] else None,
                  segment_status=proto.MarketStatus.Name(segment) if segment is not None else None,
                  matching_timestamp_rejected=decisions is None, **meta)
        for key, decision in decisions or []:
            self.emit('confirmation', wall, key=key, decision=decision, reason='exchange_matching_status', **meta)

    def option_update(self, key, book, message, wall, meta):
        if (not self.watch_options or key not in self.active_options or key in self.option_quotes
                or meta['message_type'] != 'live_feed' or wall < self.classifier.regular_open_ns):
            return
        quote_age_ms = wall / 1e6 - message.currentTs
        if (message.currentTs * 1_000_000 < self.classifier.regular_open_ns or not -2000 <= quote_age_ms <= 5000
                or not book):
            return
        bids = [level.bidP for level in book if positive(level.bidP) and level.bidQ > 0]
        asks = [level.askP for level in book if positive(level.askP) and level.askQ > 0]
        if bids and asks and max(bids) <= min(asks):
            record = dict(bid=max(bids), ask=min(asks), receipt=iso(wall),
                          freshness_source='live_feed_envelope', quote_age_ms=quote_age_ms)
            self.option_quotes[key] = record
            self.emit('first_regular_option_book', wall, key=key, **record, **meta)

    def record_frame(self, wall, monotonic, generation, frame, payload):
        try:
            if payload is None:
                raise DecodeError('Unexpected text frame')
            message = proto.FeedResponse.FromString(payload)
        except DecodeError:
            self.frame_errors += 1
            self.emit('undecodable_frame', wall, generation=generation, frame=frame)
            return
        if self.start_ns <= wall < self.end_ns:
            self.receipt_first = self.receipt_first or wall
            self.receipt_last = wall
        meta = dict(generation=generation, frame=frame, receive_monotonic_ns=monotonic,
                    decode_monotonic_ns=time.monotonic_ns(), envelope_ms=message.currentTs or None,
                    message_type=proto.Type.Name(message.type) if message.type in proto.Type.values() else str(message.type),
                    queue_depth=self.receiver.frames.qsize())
        self.worst_queue_depth = max(self.worst_queue_depth, meta['queue_depth'])
        self.segment(message, wall, meta)
        if not self.start_ns <= wall < self.end_ns:
            return
        option_changed = False
        events = []
        latest = None
        for key, feed in message.feeds.items():
            if not feed.fullFeed.HasField('marketFF'):
                continue
            market = feed.fullFeed.marketFF
            stock = self.classifier.stocks.get(key)
            if not stock:
                self.option_update(key, market.marketLevel.bidAskQuote, message, wall, meta)
                continue
            changed, shortlist, confirmation, observed = self.classifier.observe(stock, market, wall, generation, frame)
            processed, processed_mono = now_ns()
            latest = ((processed_mono - monotonic) / 1e6, key)
            if changed or shortlist or confirmation:
                events.append((key, processed, processed_mono, observed, shortlist, confirmation))
            if shortlist:
                self.option_candidates[key] = stock.provisional['key'] if stock.provisional else None
                option_changed = True
        if latest:
            self.worst_delays = sorted(self.worst_delays + [(latest[0], latest[1], frame)], reverse=True)[:5]
        if option_changed and self.watch_options:
            self.active_options = {key for key in self.option_candidates.values() if key}
            self.receiver.set_options(self.active_options)
        for key, processed, processed_mono, observed, shortlist, confirmation in events:
            stock = self.classifier.stocks[key]
            self.emit('cash_update', wall, key=key, classifier_time=iso(processed), classifier_monotonic_ns=processed_mono,
                      receive_to_classifier_ms=(processed_mono - monotonic) / 1e6,
                      matching_window='exchange_status' if self.classifier.match_start else 'inferred',
                      flags=sorted(stock.flags), **observed, **meta)
            if shortlist:
                self.emit('provisional_shortlist', wall, key=key, hypothetical_atm=stock.provisional, **meta)
            if confirmation:
                self.emit('confirmation', wall, key=key, decision=confirmation, hypothetical_atm=stock.confirmed_atm, **meta)

    def lifecycle(self, kind, wall, generation, fields):
        if kind == 'subscribed':
            if self.connection_start is not None:
                self.covered.append((self.connection_start, wall))
            self.connection_start = wall
        if kind == 'disconnect' and self.connection_start is not None:
            self.covered.append((self.connection_start, wall))
            self.connection_start = None
        if kind == 'capture_loss':
            self.dropped += fields['dropped_frames']
        self.emit(kind, wall, generation=generation, **fields)

    def process(self, item):
        kind, wall, mono, generation, frame, fields = item
        while self.receiver.losses and self.receiver.losses[0][0] <= wall:
            first, last, epoch, dropped = self.receiver.losses.popleft()
            self.lifecycle('capture_loss', first, epoch, dict(last_dropped_ns=last, dropped_frames=dropped))
        if kind == 'frame':
            payload, loss = fields
            if loss:
                first, last, epoch, dropped = loss
                self.lifecycle('capture_loss', first, epoch, dict(last_dropped_ns=last, dropped_frames=dropped))
            self.record_frame(wall, mono, generation, frame, payload)
        else:
            self.lifecycle(kind, wall, generation, fields)

    def finish(self, wall, strategy=None):
        while self.receiver.losses:
            first, last, epoch, dropped = self.receiver.losses.popleft()
            self.lifecycle('capture_loss', first, epoch, dict(last_dropped_ns=last, dropped_frames=dropped))
        if self.connection_start is not None:
            self.covered.append((self.connection_start, min(wall, self.end_ns)))
        gaps = []
        cursor = self.start_ns
        for opened, closed in self.covered:
            if opened > cursor:
                gaps.append((cursor, min(opened, self.end_ns)))
            cursor = max(cursor, closed)
        if cursor < self.end_ns:
            gaps.append((cursor, self.end_ns))
        gaps = [dict(start=iso(start), end=iso(end)) for start, end in gaps if start < end]
        partial = bool(self.smoke or gaps or self.dropped or self.frame_errors or self.receipt_first is None
                       or not any(stock.updates for stock in self.classifier.stocks.values()))
        rows = []
        for stock in self.classifier.stocks.values():
            row = self.classifier.row(stock, partial, self.synced)
            strategy_data = strategy.rows.get(stock.key, {}) if strategy else {}
            row.update({f'v4_{name}': strategy_data.get(name) for name in StrategyObserver.COLUMNS})
            for label, atm in (('provisional', stock.provisional), ('confirmed', stock.confirmed_atm)):
                quote = self.option_quotes.get(atm['key'], {}) if atm else {}
                for name in ('bid', 'ask', 'receipt'):
                    row[f'{label}_option_first_{name}'] = quote.get(name)
            rows.append(row)
        with (self.output / 'stocks.csv').open('x', newline='', encoding='utf-8') as handle:
            writer = csv.DictWriter(handle, rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)
        statuses = Counter(row['confirmation_status'] for row in rows)
        summary = dict(partial=partial, transport_smoke=self.smoke, clock_synchronized=self.synced,
                       capture_start=iso(self.start_ns), capture_end=iso(self.end_ns), cutoff=iso(self.classifier.cutoff_ns),
                       requested=len(rows), subscription_sent=len(self.receiver.cash) if self.covered else 0,
                       cash_keys_seen=sum(row['updates'] > 0 for row in rows), frames_received=self.receiver.frame,
                       first_frame=iso(self.receipt_first), last_frame=iso(self.receipt_last),
                       generations=self.receiver.generation, gaps=gaps, frame_errors=self.frame_errors,
                       dropped_frames=self.dropped, exit_reason=self.receiver.exit_reason,
                       statuses=dict(statuses),
                       confirmed_before_0915=statuses['confirmed_before_0915'],
                       confirmed_at_or_after_0915=statuses['confirmed_at_or_after_0915'],
                       incomplete=len(rows) - statuses['confirmed_before_0915'] - statuses['confirmed_at_or_after_0915'],
                       early_received_late_diagnostic=sum(row['confirmation_status'] == 'confirmed_before_0915'
                           and not row['diagnostic_before_cutoff'] for row in rows),
                       provisional_gap_up=sum(row['provisional_atm_side'] == 'CE' for row in rows),
                       provisional_gap_down=sum(row['provisional_atm_side'] == 'PE' for row in rows),
                       confirmed_gap_up=sum(row['confirmed_atm_side'] == 'CE' for row in rows),
                       confirmed_gap_down=sum(row['confirmed_atm_side'] == 'PE' for row in rows),
                       worst_queue_depth=self.worst_queue_depth,
                       worst_diagnostic_delays=[dict(ms=round(ms, 3), key=key, frame=frame)
                                                for ms, key, frame in self.worst_delays],
                       actual_strategy_timing='v4_persisted_receipts_and_poll_visibility_upper_bound',
                       v4_observed_cash_keys=sum('cash_visible_by' in row for row in strategy.rows.values()) if strategy else 0,
                       v4_visible_qualifications=sum('qualification_visible_by' in row for row in strategy.rows.values()) if strategy else 0,
                       v4_observer_error=strategy.error if strategy else None)
        self.emit('run_complete', wall, **summary)
        (self.output / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf-8')
        return summary


class StrategyObserver:
    """Sample the existing V4 paper tracker read-only, outside the feed pipeline."""

    COLUMNS = ('first_stock_receipt', 'first_stock_envelope_ms', 'cash_visible_by',
               'qualification_visible_by', 'qualification_envelope_ms',
               'qualification_receipt', 'qualification_receipt_to_visibility_upper_ms')

    def __init__(self, path, keys, day, start_ns, end_ns):
        self.path, self.keys, self.day = path, keys, day
        self.start_ns, self.end_ns = start_ns, end_ns
        self.rows = {}
        self.stop = threading.Event()
        self.error = None

    def run(self, output):
        try:
            with sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True, timeout=.1) as db, (
                    output / 'strategy_v4.jsonl').open('x', encoding='utf-8') as log:
                db.execute('PRAGMA query_only=ON')
                while not self.stop.is_set() and time.time_ns() < self.end_ns:
                    cutoff_ms = self.start_ns // 1_000_000
                    try:
                        snapshot = db.execute('''SELECT m.instrument_key, m.payload, s.qualification_ms
                            FROM market_stocks AS m LEFT JOIN setups AS s
                            ON m.day=s.day AND m.instrument_key=s.underlying_key
                            WHERE m.day=? AND m.last_trade_ms>=?''', (self.day.isoformat(), cutoff_ms)).fetchall()
                    except sqlite3.OperationalError as error:
                        if 'locked' not in str(error).lower():
                            raise
                        self.stop.wait(.25)
                        continue
                    visible_ns = time.time_ns()
                    for key, payload, qualification in snapshot:
                        if key not in self.keys:
                            continue
                        quote = json.loads(payload)
                        envelope = quote.get('quote_ms') or 0
                        receipt = (quote.get('_v4') or {}).get('receipt_wall_ns')
                        row = self.rows.setdefault(key, {})
                        changes = {}
                        if envelope >= cutoff_ms and receipt and 'cash_visible_by' not in row:
                            changes.update(first_stock_receipt=iso(receipt), first_stock_envelope_ms=envelope,
                                           cash_visible_by=iso(visible_ns))
                        if qualification and qualification >= cutoff_ms and 'qualification_visible_by' not in row:
                            changes.update(qualification_visible_by=iso(visible_ns), qualification_envelope_ms=qualification)
                            if qualification == envelope and receipt:
                                changes.update(qualification_receipt=iso(receipt),
                                               qualification_receipt_to_visibility_upper_ms=(visible_ns - receipt) / 1e6)
                        if changes:
                            row.update(changes)
                            log.write(json.dumps(dict(key=key, observed_ist=iso(visible_ns), **changes)) + '\n')
                    log.flush()
                    self.stop.wait(.25)
        except (OSError, sqlite3.Error, ValueError) as error:
            self.error = type(error).__name__


def clock_synced():
    try:
        result = subprocess.run(['timedatectl', 'show', '--property=NTPSynchronized', '--value'],
                                capture_output=True, text=True, timeout=3, check=True)
        return result.stdout.strip() == 'yes'
    except (OSError, subprocess.SubprocessError):
        return False


def resolve_universe(provider, day, requested):
    symbols, contracts = provider.universe(day)
    stocks = {key: Stock(symbol, key, contracts[key]) for key, symbol in sorted(symbols.items(), key=lambda p: p[1])
              if key.startswith('NSE_EQ|') and any(contracts[key].values())}
    if requested:
        lookup = {stock.symbol.upper(): key for key, stock in stocks.items()}
        chosen = set()
        for item in requested.split(','):
            item = item.strip()
            key = item if item in stocks else lookup.get(item.upper())
            if not key:
                raise CaptureError(f'Unknown listed stock-option underlying: {item!r}')
            chosen.add(key)
        stocks = {key: stock for key, stock in stocks.items() if key in chosen}
    if not stocks or len(stocks) > MAX_FULL_KEYS:
        raise CaptureError('Requested cash universe is empty or exceeds the full-feed subscription cap')
    return stocks


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--date', type=date.fromisoformat, default=datetime.now(IST).date())
    for name, default in (('start', '09:00:00'), ('cutoff', '09:15:00'), ('end', '09:16:00')):
        parser.add_argument(f'--{name}', type=market_time.fromisoformat, default=default)
    parser.add_argument('--connect-lead-seconds', type=int, default=30)
    parser.add_argument('--symbols', help='Comma-separated NSE trading symbols or NSE_EQ instrument keys')
    parser.add_argument('--gap-pct', type=float, default=3.0)
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'research' / 'preopen-runs')
    parser.add_argument('--queue-capacity', type=int, default=8192)
    parser.add_argument('--option-quotes', action='store_true', help='Opt in to shortlisted ATM books on the same feed')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--smoke-seconds', type=int, help='Run a short live transport check now, marked partial')
    mode.add_argument('--check', action='store_true', help='Check credentials, decoder and universe without a WebSocket')
    mode.add_argument('--scheduled', action='store_true', help='Exit 77 for a closed or expired session, or 2 for a partial capture')
    options = parser.parse_args()
    if (not all(t.tzinfo is None for t in (options.start, options.cutoff, options.end))
            or not options.start < options.cutoff < options.end or not positive(options.gap_pct)
            or options.connect_lead_seconds < 0 or options.queue_capacity < 1):
        parser.error('Require start < cutoff < end (IST), positive gap and queue capacity, and nonnegative connection lead')
    if options.smoke_seconds is not None and not (5 <= options.smoke_seconds <= 180 and options.symbols):
        parser.error('A live smoke test requires --symbols and a duration of 5 to 180 seconds')
    return options


def wait_until(target, stopped):
    while not stopped.is_set():
        remaining = (target - time.time_ns()) / 1e9
        if remaining <= 0:
            break
        stopped.wait(min(remaining, 30))


def run(args):
    decoder_check()
    today = datetime.now(IST).date()
    if args.date < today or (args.smoke_seconds and args.date != today):
        raise CaptureError('A live run requires today or a future session date; a smoke test requires today')
    start, cutoff, end = (datetime.combine(args.date, value, IST) for value in (args.start, args.cutoff, args.end))
    connect_at = stamp_ns(start - timedelta(seconds=args.connect_lead_seconds))
    stopped = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stopped.set())
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    if not (args.check or args.smoke_seconds):
        if time.time_ns() >= stamp_ns(end):
            if args.scheduled:
                print(f'Skipped {args.date}: the requested capture window already ended', flush=True)
                return 77
            raise CaptureError('The requested market window has ended. Choose a future session or use --smoke-seconds.')
        preparation_at = connect_at - 90 * 10**9
        if time.time_ns() < preparation_at:
            print(f'Waiting for preparation time before {start.isoformat(timespec="seconds")}', flush=True)
            wait_until(preparation_at, stopped)
    if stopped.is_set():
        return 130

    # Read directly using the OI collector's credential mechanism, independently of shell credentials.
    token = dotenv_values('/opt/upstox-oi-dashboard/.env', encoding='utf-8-sig').get('UPSTOX_ACCESS_TOKEN')
    if not token:
        raise CaptureError('The OI analytics app has no configured Upstox access token')
    provider = UpstoxProvider(access_token=token, config=V3_DEFAULTS)
    try:
        schedule = provider.schedule(args.date) if not (args.check or args.smoke_seconds) else None
        if not (args.check or args.smoke_seconds) and (schedule is None or schedule.opened.time() != market_time(9, 15)):
            if args.scheduled:
                print(f'Skipped {args.date}: Upstox calendar shows no normal NSE cash open at 09:15 IST', flush=True)
                return 77
            raise CaptureError('Upstox market calendar does not show a normal NSE cash session for that date')
        stocks = resolve_universe(provider, args.date, args.symbols)
        baseline_error = None
        try:
            pre_session_baselines(provider, stocks, args.date)
        except MarketDataError as error:
            baseline_error = str(error)
        if args.check:
            print(json.dumps(dict(decoder='V3 with IEP and pre-open status', resolved_cash_keys=len(stocks),
                  previous_closes=sum(s.previous_close is not None for s in stocks.values()),
                  clock_synchronized=clock_synced(), quote_check_error=baseline_error), indent=2))
            return int(baseline_error is not None)
        if args.smoke_seconds:
            start = datetime.now(IST)
            end = start + timedelta(seconds=args.smoke_seconds)
            connect_at = stamp_ns(start)
        start_ns, end_ns = stamp_ns(start), stamp_ns(end)
        summary = capture(args, stocks, cutoff, stopped, provider, connect_at, start_ns, end_ns, baseline_error)
        if args.scheduled and summary['partial']:
            return 2
        return 0
    finally:
        provider.session.close()


def capture(args, stocks, cutoff, stopped, provider, connect_at, start_ns, end_ns, baseline_error):
    args.output_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_path = ROOT / 'research' / '.preopen-oi-feed.lock'
    with lock_path.open('a', encoding='utf-8') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise CaptureError('An OI-token pre-open diagnostic already holds the feed slot on this VM') from None
        output = args.output_dir / (datetime.now(IST).strftime('%Y%m%d_%H%M%S') + '_' + uuid4().hex[:8])
        output.mkdir(mode=0o700)
        classifier = Classifier(stocks, args.date, cutoff, args.gap_pct, select_option, now_ns)
        receiver = Receiver(provider.request, stocks, end_ns, args.queue_capacity)
        strategy = StrategyObserver(STRATEGY_DB, stocks, args.date, start_ns, end_ns)
        synced = clock_synced()
        recorder = Recorder(output, classifier, receiver, start_ns, end_ns, synced, args.option_quotes,
                            bool(args.smoke_seconds))
        print(f'Writing {len(stocks)} cash stocks to {output}', flush=True)
        with (output / 'events.jsonl').open('x', encoding='utf-8', buffering=64 * 1024) as handle:
            recorder.events = handle
            recorder.emit('run_start', time.time_ns(), date=args.date, start=iso(start_ns), end=iso(end_ns),
                          cutoff=iso(classifier.cutoff_ns), connect_target=iso(connect_at), mode='full',
                          transport_smoke=bool(args.smoke_seconds), timing_scope='dedicated_diagnostic',
                          receive_boundary='immediately_after_websocket_recv_data', clock_synchronized=synced,
                          queue_capacity=args.queue_capacity, gap_pct=args.gap_pct, option_quotes=args.option_quotes,
                          baseline_error=baseline_error, stocks=[dict(key=s.key, symbol=s.symbol,
                              previous_close=s.previous_close, previous_close_source=s.previous_close_source,
                              reference_price=s.reference_price) for s in stocks.values()])
            wait_until(connect_at, stopped)
            receiver.thread = threading.Thread(target=receiver._run, name='preopen-feed', daemon=True)
            observer_thread = threading.Thread(target=strategy.run, args=(output,), name='preopen-strategy', daemon=True)
            receiver.thread.start()
            observer_thread.start()
            last_flush = time.monotonic()
            finish_wall = None
            try:
                while receiver.thread.is_alive() or not receiver.frames.empty():
                    if stopped.is_set() and finish_wall is None:
                        finish_wall = time.time_ns()
                        receiver.stop.set()
                    try:
                        recorder.process(receiver.frames.get(timeout=.2))
                    except queue.Empty:
                        pass
                    if time.monotonic() - last_flush >= 1:
                        handle.flush()
                        last_flush = time.monotonic()
            finally:
                receiver.stop.set()
                strategy.stop.set()
                receiver.thread.join(timeout=5)
                observer_thread.join()
            summary = recorder.finish(finish_wall or time.time_ns(), strategy)
        print(json.dumps(summary, indent=2))
        if receiver.exit_reason or not summary['subscription_sent'] or not summary['cash_keys_seen']:
            raise CaptureError('No usable live capture completed. See the run summary and connection events.')
        return summary


if __name__ == '__main__':
    logging.getLogger('websocket').disabled = True
    try:
        sys.exit(run(arguments()))
    except (CaptureError, MarketDataError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
    except Exception as error:
        print(f'Capture failed ({type(error).__name__})', file=sys.stderr)
        sys.exit(1)
