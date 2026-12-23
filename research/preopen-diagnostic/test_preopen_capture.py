import json
import sqlite3
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from preopen_capture import Receiver, Recorder, StrategyObserver, decoder_check, proto, select_option, stamp_ns, websocket
from preopen_classifier import Classifier, IST, Stock


DAY = date(2026, 12, 11)
KEY = 'NSE_EQ|FIXTURE'


def instant(value):
    return datetime.fromisoformat(f'{DAY}T{value}').replace(tzinfo=IST)


def observation(trade=None, price=104, daily=None, opening=104, iep=None):
    response = proto.FeedResponse(type=proto.live_feed)
    market = response.feeds[KEY].fullFeed.marketFF
    market.ltpc.ltp = price
    market.ltpc.ltq = 7
    market.ltpc.ltt = stamp_ns(trade) // 1_000_000 if trade else 0
    if iep is not None:
        market.ltpc.iep.value = iep
    market.marketOHLC.ohlc.add(interval='I1', open=999)
    if daily:
        market.marketOHLC.ohlc.add(interval='1d', open=opening, ts=stamp_ns(daily) // 1_000_000, vol=42)
    return proto.FeedResponse.FromString(response.SerializeToString()).feeds[KEY].fullFeed.marketFF


class ClassifierFixtures(unittest.TestCase):
    def setUp(self):
        self.stock = Stock('FIXTURE', KEY, {
            'CE': [dict(key=f'NSE_FO|{strike}', symbol='CALL', strike=strike, lot=1, tick=.05,
                        expiry=DAY.isoformat(), weekly=False) for strike in (102, 104, 106)]}, 100, 'fixture')
        self.decision = instant('09:11:00')
        self.classifier = Classifier({KEY: self.stock}, DAY, instant('09:15:00'), 3, select_option,
                                     lambda: (stamp_ns(self.decision), 1))
        self.frame = 0

    def feed(self, received, **kwargs):
        self.frame += 1
        return self.classifier.observe(self.stock, observation(**kwargs), stamp_ns(instant(received)), 1, self.frame)

    def row(self):
        return self.classifier.row(self.stock, False, True)

    def test_same_update_early(self):
        self.feed('09:10:45', trade=instant('09:10:43'), daily=instant('00:00:00'), iep=104)
        row = self.row()
        self.assertEqual(row['confirmation_status'], 'confirmed_before_0915')
        self.assertEqual(row['vm_lead_ms'], 255000)
        self.assertEqual(row['confirmed_atm_key'], 'NSE_FO|104')
        self.assertEqual(self.classifier.confirmation(self.stock)['join'], 'same_update')

    def test_daily_first_received_late(self):
        self.feed('09:10:45', trade=instant('09:10:43'), iep=106)
        self.decision = instant('09:15:02.100')
        self.feed('09:15:02', daily=instant('00:00:00'))
        self.assertEqual(self.row()['confirmation_status'], 'confirmed_at_or_after_0915')
        self.assertTrue(self.row()['atm_changed'])
        self.assertEqual(self.classifier.confirmation(self.stock)['join'], 'separate_updates')

    def test_iep_with_yesterdays_ltt_is_insufficient(self):
        self.feed('09:11:00', trade=instant('09:10:58') - timedelta(days=1), daily=instant('00:00:00'), iep=104)
        self.assertEqual(self.row()['confirmation_status'], 'daily_open_without_auction_evidence')

    def test_first_regular_trade_has_unknown_open_source(self):
        self.feed('09:15:01.100', trade=instant('09:15:01'), daily=instant('00:00:00'), price=105)
        self.assertEqual(self.row()['confirmation_status'], 'daily_open_without_auction_evidence')
        self.assertEqual(self.row()['opening_price_source'], 'unknown')
        self.assertEqual(self.row()['first_regular_trade_price'], 105)

    def test_early_receipt_late_classifier(self):
        self.decision = instant('09:15:01')
        self.feed('09:14:59.800', trade=instant('09:10:43'), daily=instant('00:00:00'))
        self.assertEqual(self.row()['vm_lead_ms'], 200)
        self.assertEqual(self.row()['diagnostic_lead_ms'], -1000)
        self.assertFalse(self.row()['diagnostic_before_cutoff'])

    def test_missing_iep_is_distinct_from_explicit_zero(self):
        decoder_check()
        self.assertIsNone(self.feed('09:10:45')[3]['iep'])
        self.assertEqual(self.feed('09:10:46', iep=0)[3]['iep'], 0)
        self.assertIsNone(self.row()['first_iep_price'])

    def test_stale_daily_candle(self):
        self.feed('09:10:45', trade=instant('09:10:43'), daily=instant('00:00:00') - timedelta(days=1))
        self.assertEqual(self.row()['confirmation_status'], 'auction_trade_without_daily_open')
        self.assertIn('stale_or_missing_daily_candle_timestamp', self.row()['flags'])

    def test_exactly_at_cutoff(self):
        self.feed('09:15:00', trade=instant('09:10:43'), daily=instant('00:00:00'), iep=104)
        self.assertEqual(self.row()['confirmation_status'], 'confirmed_at_or_after_0915')
        self.assertEqual(self.row()['vm_lead_ms'], 0)
        self.assertIsNone(self.row()['last_iep_price'])

    def test_late_auction_snapshot_and_price_mismatch(self):
        self.feed('09:15:02', trade=instant('09:10:43'), daily=instant('00:00:00'), opening=104.01)
        self.assertEqual(self.row()['confirmation_status'], 'price_mismatch')
        self.feed('09:15:03', daily=instant('00:00:00'))
        self.assertEqual(self.row()['confirmation_status'], 'confirmed_at_or_after_0915')
        self.feed('09:15:04', daily=instant('00:00:00'), opening=103.95)
        self.assertIn('daily_open_revised_after_confirmation', self.row()['flags'])

    def test_matching_transition_refines_previous_inference(self):
        self.feed('09:11:00', trade=instant('09:08:15'), daily=instant('00:00:00'))
        self.assertEqual(self.row()['confirmation_status'], 'confirmed_before_0915')
        self.classifier.matching_status(stamp_ns(instant('09:08:30')) // 1_000_000)
        self.assertEqual(self.row()['confirmation_status'], 'daily_open_without_auction_evidence')
        self.assertIn('confirmation_revised_by_matching_status', self.row()['flags'])

    def test_later_positive_iep_leaves_shortlist_at_four_percent(self):
        self.classifier.threshold = 4
        self.assertTrue(self.feed('09:08:00', iep=104)[1])
        self.assertTrue(self.feed('09:08:01', iep=103.99)[1])
        self.assertFalse(self.row()['provisional_shortlisted'])


class TransportFixtures(unittest.TestCase):
    def test_reconnect_reauthorizes_and_resubscribes_binary(self):
        requests, sockets = [], []

        class Socket:
            def __init__(self, uri):
                self.uri, self.sent = uri, []

            def settimeout(self, seconds):
                pass

            def send(self, message, opcode):
                self.sent.append((json.loads(message), opcode))

            def recv_data(self, control_frame):
                if self is sockets[0]:
                    raise ConnectionError('fixture')
                receiver.stop.set()
                return websocket.ABNF.OPCODE_BINARY, proto.FeedResponse().SerializeToString()

            def close(self, timeout):
                pass

        def authorize(url):
            requests.append(url)
            return {'authorized_redirect_uri': f'wss://fixture.upstox.com/{len(requests)}'}

        def connect(uri, **kwargs):
            socket = Socket(uri)
            sockets.append(socket)
            return socket

        start = time.time_ns()
        receiver = Receiver(authorize, [KEY], start + 10**10, 20)
        with patch('preopen_capture.websocket.create_connection', connect):
            receiver._run()
        self.assertEqual(len(requests), 2)
        self.assertNotEqual(sockets[0].uri, sockets[1].uri)
        for socket in sockets:
            message, opcode = socket.sent[0]
            self.assertEqual(opcode, websocket.ABNF.OPCODE_BINARY)
            self.assertEqual(message['data'], {'mode': 'full', 'instrumentKeys': [KEY]})
        self.assertNotEqual(sockets[0].sent[0][0]['guid'], sockets[1].sent[0][0]['guid'])
        events = list(receiver.frames.queue)
        self.assertEqual([event[0] for event in events], ['subscribed', 'disconnect', 'subscribed', 'frame'])
        self.assertEqual([event[3] for event in events], [1, 1, 2, 2])
        with tempfile.TemporaryDirectory() as temp:
            stock = Stock('FIXTURE', KEY, {})
            classifier = Classifier({KEY: stock}, DAY, instant('09:15:00'), 3, select_option,
                                    lambda: (time.time_ns(), time.monotonic_ns()))
            recorder = Recorder(Path(temp), classifier, receiver, start, time.time_ns() + 1000, True, False, False)
            with (Path(temp) / 'events.jsonl').open('w') as recorder.events:
                for event in events:
                    recorder.process(event)
                summary = recorder.finish(time.time_ns())
            self.assertTrue(summary['partial'])
            self.assertGreaterEqual(len(summary['gaps']), 2)
            self.assertEqual(summary['requested'], 1)

    def test_queue_overflow_is_counted(self):
        receiver = Receiver(None, [KEY], 0, 1)
        for wall in range(1, 4):
            receiver.offer_frame(wall, wall, b'fixture')
        receiver.frames.get_nowait()
        receiver.offer_frame(4, 4, b'fixture')
        self.assertEqual(receiver.frames.get_nowait()[-1][1], [2, 3, 0, 2])

    def test_strategy_observer_preserves_receipt_and_visibility_separately(self):
        now = time.time_ns()
        envelope = now // 1_000_000
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp)
            path = output / 'strategy.db'
            with sqlite3.connect(path) as db:
                db.execute('CREATE TABLE market_stocks (day, instrument_key, last_trade_ms, payload)')
                db.execute('CREATE TABLE setups (day, underlying_key, qualification_ms)')
                db.execute('INSERT INTO market_stocks VALUES (?, ?, ?, ?)', (DAY.isoformat(), KEY, envelope,
                    json.dumps(dict(quote_ms=envelope, _v4=dict(receipt_wall_ns=now)))))
                db.execute('INSERT INTO setups VALUES (?, ?, ?)', (DAY.isoformat(), KEY, envelope))
            observer = StrategyObserver(path, {KEY}, DAY, now - 10**9, now + 200_000_000)
            observer.run(output)
            self.assertIsNone(observer.error)
            row = observer.rows[KEY]
            self.assertEqual(row['qualification_receipt'], row['first_stock_receipt'])
            self.assertGreaterEqual(row['qualification_receipt_to_visibility_upper_ms'], 0)
            self.assertEqual(row['qualification_envelope_ms'], envelope)

    def test_option_book_requires_live_regular_fresh_envelope(self):
        key = 'NSE_FO|FIXTURE'
        wall = stamp_ns(instant('09:15:00.100'))
        stock = Stock('FIXTURE', KEY, {})
        classifier = Classifier({KEY: stock}, DAY, instant('09:15:00'), 3, select_option, lambda: (wall, 1))
        receiver = Receiver(None, [KEY], wall + 10**9, 1)
        recorder = Recorder(None, classifier, receiver, wall - 10**9, wall + 10**9, True, True, False)
        message = proto.FeedResponse(currentTs=wall // 1_000_000)
        book = message.feeds[key].fullFeed.marketFF.marketLevel.bidAskQuote
        book.add(bidP=8, bidQ=1, askP=9, askQ=1)
        recorder.active_options.add(key)
        with patch.object(recorder, 'emit') as emit:
            recorder.option_update(key, book, message, wall, {'message_type': 'initial_feed'})
            recorder.option_update(key, book, message, wall + 6 * 10**9, {'message_type': 'live_feed'})
            self.assertFalse(emit.called)
            recorder.option_update(key, book, message, wall, {'message_type': 'live_feed'})
            self.assertEqual(recorder.option_quotes[key]['bid'], 8)
            self.assertEqual(recorder.option_quotes[key]['ask'], 9)


if __name__ == '__main__':
    unittest.main()
