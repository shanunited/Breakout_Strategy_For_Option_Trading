# Archived V2 instructions

These instructions describe the earlier strategy. Use README.md and worker.py for V3. Historical tests use legacy_worker.py.

# Upstox momentum breakout — PAPER TRADING — NO REAL ORDERS

A separate market-data/trading worker and a Streamlit viewer. The original REST scanner, contract discovery, prior-high breakout logic, depth fills, SQLite tables, and dashboard concept have been retained and extended. Original source is preserved locally in `artifacts/original_source.zip`.

## Run the real-data dashboard

The production dashboard now opens **Upstox data only**. Synthetic demo/replay databases are never offered as dashboard sources. Old synthetic records remain isolated in their original files for testing and are not mixed into live results.

Python 3.11+ is recommended. From this project directory:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
# Save UPSTOX_ACCESS_TOKEN=<your private current token> in this project's .env.
.\scripts\start-local.ps1 -Mode live -Port 8502
```

Open **http://127.0.0.1:8502**. The independent worker uses real Upstox observations. The browser is a read-only viewer. If a token was missing when the worker started, it rereads the project's saved .env and retries; never paste the token into chat or commit it. The exact .env location is the file beside settings.py; an unsaved editor tab is not visible to Python. A private system environment variable is also supported. Restart the worker after replacing a previously loaded token.

## Today after market close

The worker automatically imports today's market report after 15:30 IST. To explicitly refresh it once, stop the running worker before issuing:

```powershell
.\.venv\Scripts\python.exe worker.py --mode live --once --refresh-report
```

The report contains actual matching-date Upstox stock quotes across the discovered stock-option universe, previous closes, percentage changes, the closing +/-3% shortlist, nearest monthly ATM option observations, dynamic lot sizes, and actual one-minute stock/option price history for shortlisted instruments. CSV and JSON downloads are available. Raw report evidence is saved in data/market_reports/<date>.json and the live SQLite market_reports table.

A closing snapshot does not reconstruct all intraday stock eligibility. A stock that crossed +3% and later reversed may be absent from the closing shortlist. Closing ATM selection may differ from the ATM option that was available earlier.

**A real market report is not a reconstructed fill history.** Upstox OHLCV candles do not contain historical bid/ask depth. If this worker was not collecting executable prices during today's session, verified strategy P&L is displayed as **Not recorded**, rather than assigning imaginary entries, stops, targets or profits. Existing recorded paper trades remain accessible in the separate Paper ledger view. Actual market prices are not automatically treated as executed trades.

## Upstox access and market hours

Obtain your own valid token via the official [OAuth flow](https://upstox.com/developer/api-documentation/authentication/) and [token documentation](https://upstox.com/developer/api-documentation/get-token/). Store UPSTOX_ACCESS_TOKEN privately in .env or your environment. Regular tokens require daily renewal according to Upstox's expiry policy. Keep the worker running before 09:15 IST to collect actual quotes and simulate the original strategy during the next session. It never calls an order-placement API.

Market timings and holidays are checked through Upstox. The requested regular trading window is 09:15?15:30 IST. Default entry cutoff and square-off start are 15:20 IST. Calendar failures block entries. Holidays can also be added via MARKET_HOLIDAYS. Shortened sessions move liquidation earlier; special sessions entirely outside regular hours are skipped.

If authentication is missing or rejected, the dashboard shows an explicit error and no invented market figures. Live REST authentication was verified on 26 October 2026 after the token was saved. Today's report successfully downloaded quotes for 213 F&O stocks, 34 shortlisted stock options (29 gainers / 5 losers), and 25,411 actual one-minute candles. The dashboard and real-data charts were verified against this downloaded report.

## Strategy and execution

- Discover all NSE equity underlyings with unexpired monthly stock options from the public daily instrument JSON. Reject index options, other exchanges, weekly contracts, missing/invalid lots, and expired contracts. Use the actual lot and tick sizes in that master. Always buy **one lot**.
- Scan stock change against **previous session close**, never indicators. At +3% select CE, at -3% select PE. No top-N, equity-volume, concurrency, daily-loss or trade-count restriction is mandatory by default. These optional settings use 0 for disabled.
- Select the nearest listed monthly expiry (`weekly=false`) and nearest ATM strike. If direction/ATM changes before entry, discard that contract's old reference and establish a new one. A nearest ATM contract that lacks usable liquidity is rejected; the engine does not chase arbitrary strikes or defer to a later expiry without an explicit policy.
- The first valid option observation only arms its session-high reference. A subsequent **new trade timestamp** must have LTP strictly greater than the previously recorded high. Equality never enters. Evaluate before raising the reference. Default buffer is zero and confirmation count one. Multiple confirmation ticks hold the original breakout reference while the confirmation is pending.
- Stock momentum must still qualify and quotes must be fresh in the same IST session. Missing, stale, repeated and out-of-order quotes cannot create entries. Both bid and ask depth must support one lot, option volume must be positive, and spread must be within the configured limit. Reference highs are still advanced on observed, rejected signals; a later entry requires a fresh breakout.
- The virtual stop-buy fills at **visible ask-depth VWAP at evaluation**, with enough visible quantity for the entire lot. This models observation/worker delay, not an order that was resting at the exchange. No fill is clamped to an unavailable trigger. Spread and depth slippage relative to best price/mid are recorded separately.
- Stop = actual entry VWAP minus ₹5; target = entry VWAP plus ₹5. A stop triggers on observed LTP or executable bid VWAP at/below stop. A target requires executable bid VWAP at/above target. Both sell into available bid depth. Stops latch when triggered without enough exit depth; later available bids fill the pending exit. Gaps can exceed nominal ₹5 risk. There is no synthetic guaranteed stop price.
- V3 full-mode ticks received between worker cycles are processed in timestamp order for exits. REST snapshots cannot reconstruct unseen crossings. Never use full-session high/low to claim a post-entry stop/target hit.
- Replay may provide unordered `interval_low`, `interval_high`, and `interval_from_ms` evidence. The interval must begin after entry and the previous observation. If both levels cross, classify stop-first, flag ambiguity, and use only an observed executable bid. When interval quote evidence is provided, the worst executable bid is used. Without an executable stop-side bid, the outcome is explicitly unresolved rather than assigning an invented conservative price. A later valid exit is flagged ambiguous. See limitations below.
- The worker attempts square-off from 15:20. Missing/stale/insufficient bids **cannot** support an honest closing fill. Such positions remain explicitly unresolved, lose their current P&L mark, and block new-session entries while unresolved. During a later valid session the worker retries them as `SYSTEM_SAFETY`, retains their original session accounting, and updates the old summary. It never silently marks them as closed at a stale or zero price.

## Capital and P&L

Starting session budget is **₹200,000**. Entry spend = ask VWAP × instrument lot size + estimated entry charges. Default remaining purchase budget = ₹200,000 minus **all** entry spends that session, including closed trades. Exit proceeds do not replenish it. Entries must also fit cash available. Only one entry per underlying per day is allowed by default; a database constraint additionally prevents two open positions in the same stock.

Cash available = starting budget + realized **net** P&L - open entry spend. Deployed capital is open entry spend. Realized net = exit bid VWAP × quantity - entry premium × quantity - entry charges - exit charges. Unrealized net uses current bid-side depth and estimated exit charges. Missing valuation is **unknown**, not zero profit; dashboard shows how many valuations are missing and labels totals incomplete. Spread/slippage are already embedded in fill prices and are **not subtracted twice**.

`RECYCLE_CAPITAL=true` changes the entry allowance to available cash; realized losses reduce it and realized gains can increase it. `ONE_ENTRY_PER_STOCK=false` permits re-arming only after the previous trade is closed. Each entry remains exactly one lot. Accounting and exit assumptions are snapshotted per session; changing capital, recycling, fees or stop/target assumptions during that session is rejected. Historical dashboard metrics use their session's stored settings.

Charges are configurable estimates: default ₹20 per order plus buy 10 basis points and sell 20 basis points of premium turnover. These are **illustrative aggregate costs**, not verified tax or Upstox brokerage schedules. Update them to your account's actual charges before interpreting net results. This project does not promise an exact contract-note calculation.

## Architecture and persistence

```mermaid
flowchart LR
  U[Upstox read-only REST + V3 full WebSocket] --> P[provider.py / feed.py]
  P --> W[worker.py]
  W --> E[engine.py strategy]
  E --> R[risk.py capital]
  E --> X[execution.py observed depth fills]
  E --> D[(SQLite WAL / persistence.py)]
  D --> S[app.py Streamlit viewer]
  D --> H[Daily JSON summaries / CSV exports]
```

- `worker.py`: signal-aware independent service, per-database process lock, replay runner, redacted error logging.
- `provider.py`: read-only HTTP allowlist, 500-instrument batches, per-endpoint rolling rate limits, bounded retry, daily instrument discovery, cached authoritative schedule, fresh stream/REST fallback.
- `feed.py`: one V3 full-mode binary socket using the official SDK's protobuf schema, verified TLS, server ping/pong support plus client heartbeat, subscription reconciliation, reconnect backoff (up to 30 seconds), stale-data fallback. Default subscription cap 1500; additional keys use REST. Normal full-only documented limit is 2000; subscriptions in other applications count against account limits.
- `engine.py`: exit-first position management, causal breakout evaluation, single-transaction entries and durable high references, summary generation.
- `execution.py`, `risk.py`, `schedule.py`: testable depth/pricing, costs, capital and session decisions.
- `persistence.py`: additive migration of the original tables; SQLite `user_version=2`, WAL, FULL synchronization, foreign keys and transactional constraints. The UI only reads trading state.

Persisted tables: sessions/configuration, selected signals, contract metadata, unique market observations, entry-signal decisions, paper orders/fills and their quote evidence, trades/open positions, rejections, events, heartbeat, capital history and daily summaries. Existing history is retained. Each mode has its own DB in `data/`. Session summaries, including every executed trade, are saved in `data/summaries/<mode>/<date>.json`. Partial or unresolved summaries are labeled; they are not final completed market results. The dashboard exports trades, daily results and rejection records to CSV.

Use one worker per mode/database. The worker holds a file lock; another process exits clearly. Dashboard reruns cannot place entries. Stop services before moving data. Back up SQLite with its online backup API or `scripts/backup_db.py`; copying only the main database while WAL is active can omit recent transactions. SQLite is intended for one local machine/shared local disk, not a network filesystem or multiple replicated workers. Observation history grows with activity; archive it periodically. Do not delete live databases to reset a day: session accounting resets by IST date automatically.

## Tests and replay format

### Continuous live minute recording

The **Live monitor** workspace opens by default while a recent live worker heartbeat is available. It shows current paper positions, executable bid valuations, recorded exits, stock eligibility and option rejection reasons, plus actual one-minute price charts and CSV exports. The browser refreshes every 10 seconds; the independent worker evaluates streamed prices every second and retains the existing one-lot, prior option day-high breakout, premium stop/target and capital rules.

`python minute_collector.py` runs alongside the worker. It reads that worker's selected stock/option instruments, downloads actual completed Upstox one-minute OHLCV, and stores them separately in `data/minute_market.sqlite3`. It backfills today's available history from 09:15 when an instrument is first selected, then refreshes shortly after each minute closes. Backfilled bars are explicitly flagged; they never create retrospective paper fills. Current forming bars are excluded, timestamps are deduplicated, and unavailable minutes are left missing. Previously selected contracts remain archived and tracked after an ATM change. Coverage errors and recorder heartbeat appear in the dashboard. API limits and request latency can delay archival updates without blocking the execution worker.

Windows `scripts/start-local.ps1 -Mode live -Port 8502` starts the worker, recorder and dashboard as separate hidden processes. For an already running worker, `scripts/start-minute-collector.ps1` adds only the recorder. The stop script checks and stops all recorded project services while preserving both databases. Compose also includes a separate `collector` service.

The 27 October live session started at **12:48 IST**, so earlier bars are historical downloads, not evidence of morning monitoring. A live-feed paper entry and automatic stop exit were recorded for DIVISLAB 9400 CE (100 units, 12:54:23 entry at 63.00, 12:56:25 exit at 57.75; estimated net -582.85). Execution remains paper only. The saved token authenticated the real V3 WebSocket during trading hours; no real brokerage orders are placed.

### Real-data historical candle research

The one-minute test for **27 October 2026** is available in **Candle backtest**, including all-stock/option CSV downloads, minute eligibility, first/last qualification per stock, cost sensitivity and unresolved-position valuations. Run `python candle_backtest.py --date 2026-10-27 --interval 1`. One minute is now the CLI default; 5 and 15 remain supported.

Actual native data covered **213 stocks, 106 ATM option histories, 79,875 stock bars and 39,361 option bars**. There were **53 intraday qualifiers**, including **43 before the entry cutoff**. The model produced **24 entries: 22 closed (6 wins / 16 losses), 2 unresolved**, with estimated closed-trade net **-6,236.18 INR**. Zero-volume carried bars are excluded from fills and cannot arm a new option. Two contracts had no traded square-off candle, so complete realized model P&L remains unavailable. A separate indicative valuation at their last observed traded closes gives a portfolio estimate of **-5,981.65 INR**; it does not claim executable liquidation. Full assumptions, all trades and evidence are in `artifacts/candle_backtest_2026-10-27.md`; the local research bundle is `artifacts/backtest_2026-10-27_1m.zip`. The live paper ledger was preserved.

The dashboard's **Candle backtest** workspace shows an isolated OHLC approximation, with model trades, estimated net results, source coverage, ambiguity flags, cost sensitivity and CSV exports. It does not write historical trades into the live ledger or claim verified executable fills.

Run `python candle_backtest.py --date 2026-10-26 --interval 5`; use `--interval 15` for the coarser comparison. This downloads actual native V3 bars for the entire stock-option universe, reconstructs eligibility from each previous completed stock candle, selects the monthly ATM contract known at that time, and evaluates strict breakouts against the previously known option high. A new contract arms for a bar first. One lot, the cumulative purchase cap and premium ±₹5 levels are retained. Native 5-minute data was available for every requested instrument on the tested date.

Threshold entries and stop/target prices are hypothetical OHLC fill assumptions. Historical depth and precise tick order are unavailable. Both-hit bars assume stop first; entry-bar lows that may precede entry are flagged and treated conservatively. Alphabetical order resolves simultaneous bar signals. Transaction fees and an additional two-tick spread/slippage cost allowance per side are estimates. Costs consume the entry budget. Fifteen-minute tests liquidate at 15:15 rather than using the future 15:30 candle close for a 15:20 cutoff. Five-minute tests liquidate on the 15:20 boundary.

The 26 October model produced estimated net **−₹11,747.13** on 19 five-minute trades (4 ambiguous), and **−₹12,751.19** on 14 fifteen-minute trades (7 ambiguous). These are research estimates, not actual paper-trade results. Full source/assumptions and trade details are in `artifacts/candle_backtest_2026-10-26.md`. Raw API bars, session instrument metadata and CSV/JSON outputs are retained locally in `data/backtests/<date>/`. Archived instrument metadata is required to rerun old sessions without substituting current contracts or lots. The live trading strategy is unchanged.

`python -m pytest -q` runs unit, provider and full-engine integration tests. Tests cover the requested breakout/stop/target/budget/lot/duplicate/data-outage/restart/EOD/cost/accounting/ambiguity cases, plus authentication, retry, schedules, migrations, buffer/confirmation and protobuf decoding. Streamlit AppTest verifies the real dashboard against populated fixtures without contacting Upstox.

`python worker.py --mode replay --replay-file <file.jsonl>` reads frames sequentially. Each line has an aware `timestamp`, `quotes` mapping, and on the first frame `equities` and `options` mappings. Use `synthetic=true` for invented fixtures. Quote keys/fields follow the normalized `DemoProvider` examples, including `ltp`, `high`, `prev_close`, `volume`, `last_trade_ms`, `quote_ms`, `bids`/`asks` arrays of `price`/`qty`. Timestamps must increase strictly. The file is never read ahead to generate a signal. Replay resumes persisted state. Use an isolated `DATA_DIR` for a different experiment or a new strategy configuration.

`python scripts/generate_replay.py` regenerates the bundled synthetic fixture. No historical-depth download/backtest service is implemented; feed recordings must be supplied for historical replay. OHLC candles alone cannot verify depth, fill availability, or intra-candle order.

## Docker and unattended operation

Docker Compose v2.24+ is required for optional env-file support. With a running Docker engine:

```powershell
Copy-Item .env.example .env
# Set WORKER_MODE=live in .env after token setup.
docker compose config
docker compose up --build -d
docker compose logs -f worker
```

The dashboard listens at http://127.0.0.1:8501. A shared `./data` volume persists records. Both services restart unless stopped. To run the complete fixture in the container: `docker compose run --rm worker python worker.py --mode replay`. After token rotation: `docker compose up -d --force-recreate worker`. `docker compose down` stops services without deleting `./data`. The dashboard container has an HTTP health check. An externally hosted instance requires your own authentication/TLS and persistent local volume; no remote cloud account was configured or deployed here.

Windows alternative: `scripts/start-local.ps1` launches hidden worker/dashboard processes using this project's virtual environment, writes logs/PIDs under `data/runtime`, and binds the dashboard to localhost. Use `-Port 8502` when 8501 is occupied; this session was launched at **http://127.0.0.1:8502**. `scripts/stop-local.ps1` stops only those recorded processes after checking their command lines. Use Windows Task Scheduler to run the start script before the session under your user account, with this project as working directory; leave the machine awake and connected. The worker sleeps outside trading hours. Daily summaries are written at square-off, at close and on later recovery. Docker daemon must be running before Compose deployment; the supplied files have been syntax-validated, but container startup was unavailable locally.

## Known limits and validation boundary

- Live REST authentication, NSE instrument mapping, quote retrieval, market calendar and candle retrieval were verified on 26 October 2026. The V3 WebSocket and an automatic paper entry/exit were verified during trading hours on 27 October 2026. Real disconnect recovery and final session square-off still need observation; mocked failure tests cover their implementation.
- Feed gaps, missing depth, delisted/expired contracts after a restart and machine downtime can prevent square-off. No software can guarantee a non-fabricated pre-close fill without data. Unresolved exposures remain visible; the system does not claim overnight risk was eliminated in that case.
- Current-book paper fills do not model queue priority, cancellations after observation, latency to an exchange, or the market impact of a real order. Stop-first ambiguity handling is conservative only where observed stop-side depth exists; otherwise it remains unresolved. REST cannot tell whether an unseen intra-poll crossing happened.
- The worker processes live state on a configurable one-second cycle; it is not a tick-perfect exchange execution simulator. The streaming tick buffer is bounded; overflow is flagged ambiguous. Stock eligibility uses the current available equity observation, not a historically synchronized stock tick at each intra-cycle option tick.
- Full quote rates and socket limits are enforced within this process; other applications using the same account can still exhaust shared quotas. Persistent outage errors pause entries and remove stale valuation marks. Operator attention is needed for prolonged errors or unresolved exits.
- Estimated charges need calibration. Net reported results are simulations. No actual orders, executions, broker positions or account capital are read or changed.

Official endpoint, schema and limit references are recorded in [API_VERIFICATION.md](API_VERIFICATION.md).
