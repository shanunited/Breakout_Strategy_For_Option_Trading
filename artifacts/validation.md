# Current validation: real Upstox dashboard

Checked **26 October 2026 IST** after the request to use actual market data.

## Active application

- Dashboard: http://127.0.0.1:8502
- Production source: **Upstox only**. The dashboard has no demo/replay selector and does not read synthetic databases.
- Worker: `python worker.py --mode live`, running independently of the browser.
- Old synthetic records are retained in their separate databases for test/history preservation. They are not production market results.

## Checks executed

| Check | Result |
|---|---|
| Full automated suite | **65 passed in 7.21 seconds** |
| Test evidence | `artifacts/pytest-results.xml` |
| Production report rejects synthetic quote sources | PASS |
| Quotes from another date cannot become today's report | PASS |
| Importing today's observations cannot create retrospective trades | PASS |
| Missing quotes/history are not interpolated or invented | PASS |
| After-close prices remain readable without treating them as fresh executable prices | PASS |
| Actual intraday/daily candle endpoint request and response handling | PASS with mocked API |
| All production dashboard views and search | PASS with isolated mocked data |
| Production UI does not fall back to existing synthetic replay history | PASS |
| Live worker/dashboard restart | PASS |

## Credential and actual-data status

The user saved the private access token in the project's `.env` file. **Live Upstox REST authentication succeeded**. Credentials were neither printed nor copied into source files. A forced real-data import completed successfully for 26 October 2026, fetched at **22:40:44 IST**.

Downloaded actual report contents:

| Item | Verified result |
|---|---:|
| F&O stock universe | 213 |
| Matching-date stock quotes | 213 |
| Closing gainers at least +3% | 29 |
| Closing losers at most -3% | 5 |
| Shortlisted monthly stock options with quotes/history | 34 |
| Actual one-minute stock candles | 12,750 |
| Actual one-minute option candles | 12,661 |
| API warnings / missing stock quotes | 0 / 0 |
| Recorded paper trades for today | 0 |
| Verified strategy P&L | Not recorded |

The production dashboard was exercised against the downloaded real database: 34 shortlist rows, 213 all-stock rows, and two actual price-history charts rendered without exceptions. The server health check returned HTTP 200 / ok. The independent live worker and dashboard were restarted with the saved configuration. Exact historical fills and strategy P&L are not claimed, because this worker started collecting data after the session ended.

The running live worker rereads the saved .env while waiting for a missing token. Once the token is saved, it retries authentication, checks the market calendar, and after market close imports matching-date Upstox stock/option quotes and intraday price paths. Report evidence is written only from actual Upstox observations to `data/market_reports/<date>.json` and the live database's `market_reports` table. No demo fallback is present.

## What today's report establishes

Once authentication succeeds, the after-close report shows available matching-date stock prices and previous closes across the discovered NSE stock-option universe, the closing +/-3% momentum shortlist, nearest listed monthly ATM contracts, lot sizes, option premiums/highs, and actual one-minute price paths for shortlisted instruments. It shows fetch and last-trade timestamps and identifies missing-date quotes.

This closing shortlist does not reconstruct every stock's intraday eligibility. Historical OHLCV alone cannot establish exact intraday bid/ask depth or execution order. When the worker did not record executable prices during the session, strategy P&L is **Not recorded**. No retrospective fill prices or profit/loss numbers are invented. Existing genuine paper fills collected by the live worker remain in the Paper ledger.

Read `README.md` for setup and automatic import behavior, and `API_VERIFICATION.md` for the official quote, candle and schedule references. The unchanged trading worker remains paper-only with no real order API calls.
