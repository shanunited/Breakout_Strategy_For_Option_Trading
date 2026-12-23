"""Session-scoped evidence and hypothetical ATM selections."""

from dataclasses import dataclass, field
from datetime import datetime, time
from decimal import Decimal
from math import isfinite
from zoneinfo import ZoneInfo


IST = ZoneInfo('Asia/Kolkata')


def instant(ms):
    try:
        return datetime.fromtimestamp(ms / 1000, IST) if ms else None
    except (OverflowError, OSError, ValueError):
        return None


def iso(ns):
    stamp = instant(ns // 1_000_000) if ns else None
    return stamp.isoformat(timespec='milliseconds') if stamp else None


def positive(price):
    return price is not None and isfinite(price) and price > 0


def same_price(a, b):
    # Covers float serialization noise, far below the smallest NSE cash tick.
    return abs(a - b) <= 0.000001


@dataclass(frozen=True)
class Evidence:
    price: float
    receipt_ns: int
    generation: int
    frame: int
    exchange_ms: int = 0
    quantity: int | None = None

    def report(self):
        return dict(price=self.price, receipt=iso(self.receipt_ns), receipt_ns=self.receipt_ns,
                    exchange_ms=self.exchange_ms or None, quantity=self.quantity,
                    generation=self.generation, frame=self.frame)


@dataclass
class Stock:
    symbol: str
    key: str
    contracts: dict
    previous_close: float | None = None
    previous_close_source: str | None = None
    reference_price: float | None = None
    first_iep: Evidence | None = None
    last_iep: Evidence | None = None
    daily: list = field(default_factory=list)
    trades: list = field(default_factory=list)
    regular: Evidence | None = None
    confirmation: tuple | None = None
    decision_ns: int | None = None
    decision_mono_ns: int | None = None
    provisional: dict | None = None
    confirmed_atm: dict | None = None
    flags: set = field(default_factory=set)
    last_signature: tuple | None = None
    updates: int = 0

    def add_evidence(self, entries, item):
        if entries and (entries[-1].price, entries[-1].exchange_ms, entries[-1].quantity) == (
                item.price, item.exchange_ms, item.quantity):
            return
        entries.append(item)


class Classifier:
    def __init__(self, stocks, day, cutoff, threshold, select_option, clock):
        self.stocks = stocks
        self.day = day
        self.cutoff_ns = int(cutoff.timestamp()) * 10**9 + cutoff.microsecond * 1000
        self.regular_open = datetime.combine(day, time(9, 15), IST)
        self.regular_open_ns = int(self.regular_open.timestamp()) * 10**9
        self.threshold = Decimal(str(threshold))
        self.select_option = select_option
        self.clock = clock
        self.fallback_start = datetime.combine(day, time(9, 8), IST)
        self.match_end = datetime.combine(day, time(9, 12), IST)
        self.match_start = None

    def gap(self, price, close):
        if positive(price) and positive(close):
            return (Decimal(str(price)) / Decimal(str(close)) - 1) * 100
        return None

    def atm(self, stock, price):
        gap = self.gap(price, stock.previous_close)
        if gap is None or abs(gap) < self.threshold:
            return None
        side = 'CE' if gap > 0 else 'PE'
        option = self.select_option(stock.contracts, price, self.day.isoformat(), side)
        return dict(side=side, strike=option['strike'] if option else None,
                    expiry=option['expiry'] if option else None, key=option['key'] if option else None)

    def auction_trades(self, stock):
        start = self.match_start or self.fallback_start
        return [trade for trade in stock.trades if start <= instant(trade.exchange_ms) < self.match_end]

    def matching_status(self, updated_ms):
        stamp = instant(updated_ms)
        earliest = datetime.combine(self.day, time(9, 7), IST)
        if stamp is None or not earliest <= stamp < self.match_end:
            return None
        if self.match_start == stamp:
            return []
        self.match_start = stamp
        decisions = []
        for stock in self.stocks.values():
            decision = self.classify(stock, None, status_refined=True)
            if decision:
                decisions.append((stock.key, decision))
        return decisions

    def classify(self, stock, frame, status_refined=False, simultaneous=None):
        trades = self.auction_trades(stock)
        previous = stock.confirmation
        if previous and (not status_refined or (self.match_start or self.fallback_start)
                         <= instant(previous[0].exchange_ms) < self.match_end):
            return None
        if previous:
            stock.flags.add('confirmation_revised_by_matching_status')
            stock.confirmation = stock.decision_ns = stock.decision_mono_ns = stock.confirmed_atm = None

        # Process in receipt order. For ties prefer evidence carried by the same frame.
        def join_order(pair):
            trade, daily = pair
            return (max(trade.receipt_ns, daily.receipt_ns), trade.frame != daily.frame,
                    daily.frame, trade.frame)

        if frame is None:
            pairs = ((trade, daily) for trade in trades for daily in stock.daily)
        else:
            pairs = ((trade, daily) for trade in trades for daily in stock.daily
                     if frame in (trade.frame, daily.frame))
        candidates = (p for p in pairs if same_price(p[0].price, p[1].price))
        pair = min(candidates,
                   key=join_order, default=None)
        if simultaneous and same_price(simultaneous[0].price, simultaneous[1].price):
            if pair is None or join_order(simultaneous) < join_order(pair):
                pair = simultaneous
        if pair is None:
            return {'status': 'confirmation_withdrawn'} if previous else None

        stock.confirmation = pair
        stock.confirmed_atm = self.atm(stock, pair[1].price)
        stock.decision_ns, stock.decision_mono_ns = self.clock()
        if not same_price(pair[1].price, stock.daily[-1].price):
            stock.flags.add('daily_open_revised_after_confirmation')
        return self.confirmation(stock)

    def observe(self, stock, market, receipt_ns, generation, frame):
        stock.updates += 1
        ltpc = market.ltpc
        def finite(value):
            return value if isfinite(value) else None

        iep = finite(ltpc.iep.value) if ltpc.HasField('iep') else None
        candle = next((x for x in market.marketOHLC.ohlc if x.interval == '1d'), None)
        daily = (finite(candle.open), candle.ts, candle.vol or None) if candle else (None, 0, None)
        signature = (iep, finite(ltpc.ltp), ltpc.ltt, ltpc.ltq, finite(ltpc.cp), daily)
        changed = signature != stock.last_signature
        stock.last_signature = signature

        def evidence(price, exchange_ms=0, quantity=None):
            return Evidence(price, receipt_ns, generation, frame, exchange_ms, quantity)

        shortlist_changed = False
        if positive(iep) and receipt_ns < self.cutoff_ns:
            stock.last_iep = evidence(iep)
            stock.first_iep = stock.first_iep or stock.last_iep
            selection = self.atm(stock, iep)
            shortlist_changed = stock.provisional != selection
            stock.provisional = selection
        if positive(ltpc.cp) and positive(stock.previous_close) and not same_price(ltpc.cp, stock.previous_close):
            stock.flags.add('feed_close_differs_from_baseline')
        trade_time = instant(ltpc.ltt)
        auction = day_open = None
        if positive(ltpc.ltp) and trade_time and trade_time.date() == self.day:
            if ltpc.ltt * 1_000_000 > receipt_ns + 2_000_000_000:
                stock.flags.add('future_trade_timestamp')
            elif trade_time >= self.regular_open:
                stock.regular = stock.regular or evidence(ltpc.ltp, ltpc.ltt, ltpc.ltq or None)
            elif datetime.combine(self.day, time(9, 7), IST) <= trade_time < self.match_end:
                trade = evidence(ltpc.ltp, ltpc.ltt, ltpc.ltq or None)
                stock.add_evidence(stock.trades, trade)
                if trade_time >= (self.match_start or self.fallback_start):
                    auction = trade
            else:
                stock.flags.add('trade_outside_matching_or_regular_window')
        elif positive(ltpc.ltp):
            stock.flags.add('stale_or_missing_trade_timestamp')

        candle_time = instant(daily[1])
        if positive(daily[0]) and candle_time and candle_time.date() == self.day:
            day_open = evidence(*daily)
            if stock.confirmation and not same_price(stock.confirmation[1].price, daily[0]):
                stock.flags.add('daily_open_revised_after_confirmation')
            # Keep the earliest receipt for each consecutive opening price; volume is in the event log.
            if not stock.daily or not same_price(stock.daily[-1].price, daily[0]):
                stock.daily.append(day_open)
        elif positive(daily[0]):
            stock.flags.add('stale_or_missing_daily_candle_timestamp')

        simultaneous = (auction, day_open) if auction and day_open else None
        return changed, shortlist_changed, self.classify(stock, frame, simultaneous=simultaneous), dict(
            iep=iep, ltp=signature[1], ltt_ms=ltpc.ltt or None, ltq=ltpc.ltq or None, cp=signature[4],
            daily_open=daily[0], daily_ts_ms=daily[1] or None, daily_volume=daily[2])

    def confirmation(self, stock):
        if not stock.confirmation:
            return None
        trade, daily = stock.confirmation
        received = max(trade.receipt_ns, daily.receipt_ns)
        return dict(status='confirmed_before_0915' if received < self.cutoff_ns else 'confirmed_at_or_after_0915',
                    trade=trade.report(), daily=daily.report(), receipt=iso(received), receipt_ns=received,
                    classifier_time=iso(stock.decision_ns), classifier_mono_ns=stock.decision_mono_ns,
                    vm_lead_ms=(self.cutoff_ns - received) / 1e6,
                    diagnostic_lead_ms=(self.cutoff_ns - stock.decision_ns) / 1e6,
                    join='same_update' if trade.frame == daily.frame else 'separate_updates',
                    matching_window='exchange_status' if self.match_start else 'inferred')

    def row(self, stock, partial, clock_synced):
        trades = self.auction_trades(stock)
        confirmation = self.confirmation(stock)
        iep = stock.last_iep
        first_daily = stock.daily[0] if stock.daily else None
        p_gap = self.gap(iep.price if iep else None, stock.previous_close)
        c_gap = self.gap(stock.confirmation[1].price if confirmation else None, stock.previous_close)
        status = ('price_mismatch' if first_daily and trades else 'auction_trade_without_daily_open' if trades
                  else 'daily_open_without_auction_evidence' if first_daily else 'no_usable_daily_open')
        if confirmation:
            status = confirmation['status']
        flags = set(stock.flags)
        if not stock.previous_close:
            flags.add('previous_close_unavailable')
        if not self.match_start:
            flags.add('matching_window_inferred')
        if not clock_synced:
            flags.add('clock_sync_unverified')
        if not stock.updates:
            flags.add('no_cash_updates')
        if trades and first_daily and any(not same_price(first_daily.price, trade.price) for trade in trades):
            flags.add('auction_daily_price_disagreement_observed')
        result = dict(symbol=stock.symbol, cash_key=stock.key, previous_close=stock.previous_close,
                      previous_close_source=stock.previous_close_source, reference_price=stock.reference_price,
                      updates=stock.updates, confirmation_status=status, partial_coverage=partial,
                      opening_price_source='auction_evidence' if confirmation else 'unknown',
                      confirmed_open=stock.confirmation[1].price if confirmation else None,
                      confirmation_receipt=confirmation['receipt'] if confirmation else None,
                      classifier_time=confirmation['classifier_time'] if confirmation else None,
                      vm_lead_ms=confirmation['vm_lead_ms'] if confirmation else None,
                      diagnostic_lead_ms=confirmation['diagnostic_lead_ms'] if confirmation else None,
                      diagnostic_before_cutoff=stock.decision_ns < self.cutoff_ns if confirmation else None,
                      provisional_gap_pct=p_gap, confirmed_gap_pct=c_gap,
                      atm_changed=stock.provisional != stock.confirmed_atm if confirmation else None,
                      flags=';'.join(sorted(flags)))
        for label, obs in (('first_iep', stock.first_iep), ('last_iep', iep),
                           ('first_auction_trade', trades[0] if trades else None),
                           ('first_daily_open', first_daily), ('first_regular_trade', stock.regular)):
            result.update({f'{label}_price': obs.price if obs else None,
                           f'{label}_receipt': iso(obs.receipt_ns) if obs else None})
            if label not in ('first_iep', 'last_iep'):
                result[f'{label}_exchange_ms'] = obs.exchange_ms if obs else None
                result[f'{label}_exchange_time'] = iso(obs.exchange_ms * 1_000_000) if obs else None
                result[f'{label}_quantity'] = obs.quantity if obs else None
        for label, atm in (('provisional', stock.provisional), ('confirmed', stock.confirmed_atm)):
            result[f'{label}_shortlisted'] = bool(atm) if label == 'provisional' or confirmation else None
            for field_name in ('side', 'key', 'strike', 'expiry'):
                result[f'{label}_atm_{field_name}'] = atm[field_name] if atm else None
        return result
