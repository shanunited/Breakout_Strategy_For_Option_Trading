# V3 integration verification - 4 November 2026

Authenticated REST market data and a live TLS-verified Market Data Feed V3 connection were verified during the session. The current snapshot and its observed subscription/freshness counts are in artifacts/v3_validation_2026-11-04.json. The SDK is used solely for its official protobuf schema, not order submission.

The active V3 parser uses daily OHLC open and timestamp, previous close, last-trade and quote timestamps, cumulative volume and five-level books. Qualification requires confirmed current-day regular-session trading, and option highs come only from chronological post-qualification LTP observations. Instrument ticks/lots must be explicitly present in the JSON master; absent metadata is rejected.

Official references rechecked:

- [Full quotes V3](https://upstox.com/developer/api-documentation/get-full-market-quote-v3/) - 500-key batches, prev_close_price, session OHLC and depth.
- [V3 feed](https://upstox.com/developer/api-documentation/v3/get-market-data-feed/) - binary full-mode protobuf, daily OHLC, LTPC, VTT and level quotes. Standard full-only maximum is 2,000 keys; this app defaults to 1,500 and exposes requested/subscribed/fresh coverage.
- [Rate limits](https://upstox.com/developer/api-documentation/rate-limiting/) - standard read APIs: 50/second, 500/minute and 2,000/30 minutes per API/user. The native archive reserves quota by scaling its refresh cadence; other apps still share account limits.
- [Instruments](https://upstox.com/developer/api-documentation/instruments/) - equity underlying, weekly flag, contract expiry/strike, exchange tick and exact lot metadata. JSON ticks are normalized from the master format to rupees and checked against executable price increments.
- [Timings](https://upstox.com/developer/api-documentation/get-market-timings/) and [holidays](https://upstox.com/developer/api-documentation/get-market-holidays/) - common NSE/NFO windows, holiday closures and special open windows.

No broker account/order endpoints are allowed by the HTTP gateway. Tests explicitly reject order-place/cancel paths on the Upstox domain. Credentials are private environment values and never included in source/output bundles.

---

The earlier V2 verification record follows. Its historical strategy details do not describe V3.

# Official Upstox integration checks

Verified against official documentation on **26 October 2026 (Asia/Kolkata)**. After the private token was saved, real REST calls also verified authentication, market calendar, NSE instrument mapping, 213 stock quotes, 34 shortlisted option quotes and 25,411 one-minute stock/option candles for that date. No broker orders were requested.

| Component | Verified contract and implementation |
|---|---|
| [Full quotes V3](https://upstox.com/developer/api-documentation/get-full-market-quote-v3/) | `GET https://api.upstox.com/v3/market-quote/quotes`, bearer authorization, comma-separated `instrument_key`, maximum 500 instruments. Map symbol-keyed responses through `instrument_token`. Use `last_price`, `prev_close_price`, `last_trade_time`, `timestamp`, daily `ohlc.high`, `volume`, and `depth.buy/sell` price/quantity. No V2 OHLC-close substitution for previous close. |
| [Instrument JSON](https://upstox.com/developer/api-documentation/instruments/) | Public NSE JSON gzip master. Filter `segment=NSE_FO`, `instrument_type=CE/PE`, `underlying_type=EQUITY`, `weekly=false`, valid expiry and positive lot size; map through `underlying_key` to `NSE_EQ` equities. JSON tick 5 corresponds to ₹0.05 (the original implementation's unit conversion is retained; actual account testing remains outstanding). Daily master is refreshed by the worker when IST date changes. |
| [V3 market feed](https://upstox.com/developer/api-documentation/v3/get-market-data-feed/) | Binary subscription messages in `full` mode; official protobuf decoding, `fullFeed.marketFF.ltpc`, `marketOHLC.ohlc` with `interval=1d`, `marketLevel.bidAskQuote`, `vtt`, and envelope `currentTs`. Standard account: 2 connections, full-only 2000 keys; mixed-mode full limit 1500. This process uses one full-only connection capped at 1500 by default. Other applications share account limits. Server pings get automatic library pongs; client ping timeout detects broken connections. |
| [Authorized feed URL](https://upstox.com/developer/api-documentation/get-market-data-feed-authorize-v3/) | `GET /v3/feed/market-data-feed/authorize`, `data.authorized_redirect_uri`, valid for one connection. Request a new URI on each reconnect. Only `wss` hosts under `.upstox.com` are accepted; certificate and hostname verification are enabled. Signed URIs are never logged. |
| [Rate limits](https://upstox.com/developer/api-documentation/rate-limiting/) | Standard API published rolling limits: 50/second, 500/minute, 2000/30 minutes per API/user. A locked, per-endpoint limiter checks all three windows; 429/5xx receive bounded retries. REST fallback refresh defaults to 15 seconds. These local checks cannot account for another app using the same user. No order limit is relevant because there are no order calls. |
| [Market timings](https://upstox.com/developer/api-documentation/get-market-timings/) and [holidays](https://upstox.com/developer/api-documentation/get-market-holidays/) | `GET /v2/market/timings/{YYYY-MM-DD}` and `/v2/market/holidays`. Intersect NSE and NFO start/end epoch milliseconds with requested regular hours. Respect closed exchanges and manual dates. Calendar failure blocks entries. |
| [OAuth token](https://upstox.com/developer/api-documentation/get-token/) | A regular token is private bearer authorization and has daily 03:30 IST expiry. Acquisition/renewal is performed by the account owner outside this app. Authentication errors are explicit; no token is embedded in source or test results. |

The application HTTP client accepts only the read-only quote, schedule, holiday and WebSocket authorization paths. It exposes no broker order methods. The SDK is used for its official protobuf schema, rather than its socket transport: direct `websocket-client` transport ensures certificate verification remains enabled. Browser/UI code never instantiates the provider.

Live update, 27 October 2026: the saved token authenticated the V3 WebSocket during trading hours on the monthly expiry date. The worker recorded an actual-feed paper entry and automatic stop exit for DIVISLAB 9400 CE. One-minute stock/option candle collection was verified independently during the session. Outstanding live verification: in-session disconnect recovery, final session square-off and behavior on a real holiday. Retry/disconnection edge cases remain tested with mocks. Charges are configurable estimates and were not verified against a broker contract note.

## After-close market-report addition

The read-only allowlist now also accepts [V3 intraday candles](https://upstox.com/developer/api-documentation/v3/get-intra-day-candle-data/) at `/v3/historical-candle/intraday/{instrument_key}/minutes/1` and [V3 historical candles](https://upstox.com/developer/api-documentation/v3/get-historical-candle-data/) at `/v3/historical-candle/{instrument_key}/{unit}/1/{to_date}/{from_date}`. Instrument keys are URL encoded. The returned arrays are timestamp/open/high/low/close/volume/open-interest. Daily history is used only to find an actual prior-session close if the quote omits it. One-minute history is displayed without interpolation, fabricated depth or retrospective paper fills. Rate limits share one bucket per API, not one bucket per instrument URL. Matching-date checks prevent yesterday's retained quotes from being shown as today's results.

Native minute intervals **5 and 15** were also verified with real API requests for 26 October 2026. The historical model downloaded all 213 stock histories and 89 dynamically selected option histories at five-minute resolution, and 213 stock / 77 option histories at fifteen-minute resolution, with no missing instruments. Off-session option bars after 15:30 were excluded. Historical OHLC cannot verify executable bid/ask prices; the model explicitly labels inferred fills and ambiguity. The existing default candle method still uses interval 1 for the real market report.
