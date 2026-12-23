# Upstox momentum premium retest paper trading ? V3

Same-timestamp cross-instrument observations use instrument-key order as a deterministic tie-break; exact sub-millisecond cross-stock ordering cannot be recovered from these timestamps.

This application uses real Upstox data for **paper trading only**. It cannot send broker orders: its HTTP gateway accepts only allowlisted GET market-data paths. The SDK is used solely for the official feed protobuf. No order API object is instantiated.

V3 is the default worker. The dashboard has exactly three pages: **Overview**, **Backtest Results**, and **Detailed Report**. Overview shows peak capital used, realized net P&L, profit relative to peak capital, completed trades, win rate, and a six-column entry/exit table. Backtest Results keeps each historical scenario separate. Scanner data, analytics, execution timelines, health, diagnostics, downloads, synthetic test replay and the expandable V2 archive are inside Detailed Report. Earlier V2 records do not describe the V3 strategy or populate its ledger.

Current public dashboard: https://momentum.abhijeetgosavi.in/ . The independent
V3/V4 comparison is at https://momentum.abhijeetgosavi.in/v3v4comparison/ .
The interactive offline architecture guide is [docs/v3-system-design.html](docs/v3-system-design.html).

## Opening schedule and recorded data

The regular-session opening target is 09:15:00 IST. V3 prepares contracts and
stock subscriptions five minutes before the confirmed opening. Closed-market
waits cannot cross that opening and recheck each second in the final minute.
V4 forces the first session scan even if its periodic deadline is later. Both
workers record actual opening-cycle timing; holidays and special sessions still
use the confirmed exchange calendar. This is a scheduling target, not a hard
real-time guarantee of quote arrival or completed processing.

Quarantined references preserve their original entries without claiming an exit
and do not block new trades on later dates. Candle-based recovered reports are
shown separately from the live paper ledger by `recovered_paper.py`; their data
files remain private under `data/v3_recovered/`. Peak capital includes overlapping
and carried positions, with quarantine ending that reference's exposure.

The [pre-open diagnostic](research/preopen-diagnostic/README.md) is a separate
Linux evidence collector. It cannot place trades and is not a second strategy.
It reads Protobuf fields directly; the V3/V4 trading callbacks still use
`MessageToDict` before normalizing and queueing quotes. Greek-history capture
and a replacement direct-Protobuf trading decoder have not been activated.

## Isolated V4 implementation

`momentum_v4/` contains the separate event-driven active-position paper engine,
dashboard, service units and tests. See [V4 operations](momentum_v4/OPERATIONS.txt)
for setup, feed validation and rollback. Its vendor manifest pins the deployed
V3 baseline. V4 defaults to record-only; paper operation requires both `--paper`
and `V4_FEED_RESOURCE_APPROVED=true`. The main V3 services remain separate.

Run the suites in separate processes: `python -m pytest tests -q` and
`python -m pytest momentum_v4/tests -q`. Use the project virtual environment and
install the declared dependencies. Credentials, runtime databases and private
research snapshots are excluded from Git.

## Exact strategy

1. Scan the actual NSE equity stock-option universe from the daily Upstox instrument master. Confirm the regular-session opening price and previous-session close. Require a current-day, post-open trade and session OHLC timestamp; pre-open indicative prices cannot qualify a stock.
2. CE qualifies when the stock is at least +3% from **either** previous close or today's open. PE qualifies at -3% from either. If the references imply both directions, wait until a later valid observation is unambiguous. Record the reference(s), observation time and trade time.
3. Lock the first unambiguous direction and the nearest suitable unexpired **monthly** ATM contract at that qualification price. Equal strike distances select the lower strike using Decimal comparisons. Missing tick/lot/contract metadata is rejected. Later stock moves do not change or discard the setup.
4. Collect only chronological, valid option trades at/after the qualification confirmation. The option's published daily high is deliberately ignored. Track its highest observed premium until a decline of at least one actual contract tick occurs. Freeze that high as the retest reference.
5. Buy **one actual lot** when a later valid option premium reaches or exceeds that frozen reference. Equality is sufficient. A continuously rising premium or repeated equal premiums cannot enter without an earlier pullback. There is no percentage pullback requirement or breakout buffer.
6. Entry uses full-lot ask-side visible-depth VWAP, a configured entry spread limit and both-sided one-lot depth. An unfilled retest can retry on fresh executable depth while the premium remains at/above the reference. A faded retest waits again. Only one filled entry per stock/day is possible, with a deterministic persisted trade ID and database uniqueness constraints.
7. Initial theoretical stop = executed average entry premium x 0.95. Highest post-entry premium starts at the executed entry price, independent of the pre-entry reference. Every new chronological post-entry premium can raise the watermark and trailing stop. **There is no fixed target and no fixed rupee stop.**
8. The stop triggers only when observed **option LTP** reaches/falls below its active level. A low bid alone does not generate the stop signal. Execution uses the observed full-lot bid VWAP. Gaps can fill below the stop; missing/stale executable quotes leave an explicitly pending or unresolved exit. A pending stop is never cancelled on a rebound.
9. Default new-entry cutoff is **15:15 IST**, default square-off **15:20 IST**, exit reason `EOD_EXIT`. Official NSE/NFO overlapping trading windows, holidays, shortened sessions and special sessions are honoured. For sessions opening after configured deadlines, exits move to ten minutes before final close and entries stop five minutes earlier. No valid late-session quote means `UNRESOLVED_EOD`, never a fabricated close. Unresolved prior-session exposure blocks new entries until an observed safety exit resolves it.

## Tick rounding and costs

Financial calculations use `decimal.Decimal`, converting API price representations through strings. Theoretical long-option stops are rounded **down** to the contract's actual exchange tick and never decrease. The theoretical and effective stops and effective percentage distances are persisted. At the minimum representable price, the stop is clamped to one tick; its effective distance can be zero and is explicitly shown.

For example, 1.10 with a 0.01 tick yields theoretical SL 1.045 and effective SL 1.04. Later highs 1.20, 1.30 and 1.40 yield effective stops 1.14, 1.23 and 1.33. At entry 100, highs 110/125/140 give stops 104.50/118.75/133 when the contract tick permits them.

A visible-depth average can lie between ticks, because it averages multiple valid individual exchange prices. Extra adverse slippage in ticks is configurable and separately attributed; default is zero because visible spread and depth slippage are already in the fill prices. Configured flat/turnover charges are estimates, not a claim about statutory broker charges. Spread/slippage attribution is never deducted twice.

## Unlimited virtual capital

V3 has no daily purchase cap, capital rejection, maximum position count or finite starting-capital denominator. Exactly one lot and one filled entry per underlying/day still apply. Different stocks can be open together.

Reports show gross daily purchases, currently deployed option premium, peak simultaneous deployment captured at fills, turnover, gross/realized/unrealized/net P&L, charges and execution attribution. Complete net values are withheld when open marks are unavailable. Win rate uses completed trades; profit factor uses closed net gains / absolute closed net losses. Drawdown uses recorded complete valuations and resets across unknown spans, so it is an observed lower bound where coverage is incomplete.

## Start on Windows

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
# For a fresh installation only: copy .env.example to .env and save the private token.
# Do not overwrite an already configured .env.
.\scripts\start-local.ps1 -Mode live -Port 8502
```

The current local dashboard is http://127.0.0.1:8502. The script launches hidden independent worker, native candle recorder and Streamlit processes. PID/start-time records and logs are under `data/runtime/`. It refuses to duplicate already recorded running services. Use `scripts/stop-local.ps1` to stop those specific services; databases are retained.

Separate terminal alternatives:

```powershell
.\.venv\Scripts\python.exe worker.py --mode live
.\.venv\Scripts\python.exe minute_collector.py --strategy v3
.\.venv\Scripts\python.exe -m streamlit run app.py --server.address 127.0.0.1 --server.port 8502
```

`worker.py --mode live --once` performs one cycle and exits. It does not replace a continuously running worker. Keep the machine awake and connected during market hours. The process lock prevents duplicate workers, and positions/stops survive a restart.

## Synthetic replay and tests

```powershell
.\.venv\Scripts\python.exe scripts/generate_v3_replay.py
.\.venv\Scripts\python.exe worker.py --mode replay
.\.venv\Scripts\python.exe -m pytest -q --junitxml=artifacts/pytest-results.xml
```

Every generated frame and quote is explicitly synthetic. The fixture covers gap-up immediate pullback, continued rise/pullback, gradual qualification, puts, low premiums, strong trends, unqualified sideways stock, whipsaws, data gaps and EOD. It uses its own V3 replay ledger. Its content-hash checkpoint makes repeat runs idempotent. For a different fixture, use a fresh `DATA_DIR`; do not reset or delete a live ledger.

Replay output is `data/v3_synthetic_results.json`; reviewable synthetic outputs are also in `artifacts/v3_synthetic_*`. The fixture makes 550,000 INR in gross purchases and 494,500 INR peak deployment to exercise unlimited capital. Its generated profit is a software test result, not evidence of market profitability.

The tests cover both qualification references, conflicts, ATM locking/Decimal ties, ignored pre-qualification highs, CE/PE equality retests, one-tick pullbacks, rising/equal series, out-of-order/duplicate/future/stale ticks, realistic spread/depth fills, no target, 5% monotonic stops, sub-5-INR options, gap/missing-bid exits, restart/reopen, no re-entry, >2-lakh exposure, next-day reset, synthetic isolation, EOD, holidays/special sessions, source guarding and forbidden broker order paths. Earlier V2 tests remain regression coverage for the read-only archive.

## Dashboard

The default three-page interface reads persisted records and never creates
trades. Overview refreshes every ten seconds; Backtest Results refreshes every
thirty seconds. Detailed Report contains diagnostics, exports and the explicitly
labelled synthetic replay. `v3_dashboard.py` retains the earlier diagnostic view;
it is not the default navigation entry point.

- Scanner: full universe, both stock percentage changes, qualification direction/reference/time, locked option, post-qualification high, pullback, frozen reference, state and data quality.
- Positions: entry/current premium, independent highest post-entry premium, initial/current stop and movement, invested premium, executable-bid valuation, gross/net P&L, and completed-trade costs, excursions and exit reasons.
- Analytics: cumulative closed net P&L, intraday realized/unrealized/net, stock and CE/PE performance, win rate, average win/loss, profit factor, observed drawdown, holding time, captured premium move, deployment and trailing-exit outcome distribution.
- Timeline: chronological qualification, lock, premium high, pullback, retest, fill, trailing updates, stop/operational exit and completion events, with separate data-quality events.
- History: persistent daily summaries and CSV/JSON exports. Synthetic downloads explicitly identify their source.

## Files and persistence

- `v3_config.py`: current strategy/feed/execution configuration. Old `PAPER_CAPITAL`, `STOP_POINTS`, `TARGET_POINTS` and breakout settings are not V3 rules.
- `provider.py`, `feed.py`, `schedule.py`: reused read-only Upstox REST/V3 protobuf feed, subscriptions, reconnect, rate limiter, exact instruments, confirmed session OHLC and actual exchange schedule.
- `v3_engine.py`, `v3_execution.py`: persistent retest state machine, Decimal execution and stop manager.
- `v3_store.py`, `v3_analytics.py`: additive V3 schema, independent ledgers, event/fill/stop records and accounting.
- `worker.py`, `v3_worker.py`: independent live/replay worker and export helper.
- `app.py`, `v3_dashboard.py`: native Streamlit interface; `legacy_app.py` is the V2 archive.
- `data/v3_live.sqlite3`, `data/v3_replay.sqlite3`: distinct WAL ledgers. Earlier `*_paper.sqlite3` files are preserved.
- `data/v3_minute_market.sqlite3`: independent native one-minute archive. Its API refresh cadence scales to reserve quota; it can lag the market and never blocks tick execution. Bars before tracking began are flagged as backfill, and missing/forming bars are not invented.
- `scripts/recover_legacy_positions.py`: one-time, observed-bid operational upgrade exits. It never scans or enters a legacy trade.

The 4 November handover used observed bid-side `STRATEGY_UPGRADE_EXIT` fills for four still-open V2 positions. Their original history remains intact. A date/underlying lock imported from V2 prevents a second filled entry under V3 that same day.

SQLite uses WAL, FULL synchronous mode, transactions, deterministic per-day stock identifiers and database uniqueness constraints. Back up a ledger online with:

```powershell
.\.venv\Scripts\python.exe scripts/backup_db.py data/v3_live.sqlite3 data/backups/v3_live_snapshot.sqlite3
```

The destination must be a new file. Before-upgrade source and consistent V2 backups are under `artifacts/before_v3_source.zip` and `data/backups/before_v3/`.

## Docker

The active VM deployment is documented in [deploy/README.md](deploy/README.md).
Public dashboard: https://momentum.abhijeetgosavi.in/ . Its four V3 systemd services
start at boot; the laptop workers and Windows daily-recorder task were stopped
for this migration so the VM is the active recorder.

```powershell
docker compose config --quiet
docker compose up --build -d
```

Compose provides independent `worker`, `collector` and `dashboard` services with persistent `./data` storage. The production worker command is explicitly live **paper** mode; no environment value can switch it to old demo trading. Docker maps localhost port 8501; change that port if another application occupies it. Stop local services before running another worker against the same ledger. Container deployment requires an installed/running Docker engine; local Windows operation is separately verified.

## Verification and limits

Current checks and actual live/replay evidence are recorded in `artifacts/v3_validation_2026-11-04.json` and `artifacts/validation.md`. The final full suite and source package are delivered with this project. Authentication and V3 subscription/quote behavior were verified during the 4 November market session; all results are paper simulations. EOD and recovery edge cases are tested with controlled replay/mocks; a completed V3 live EOD session has not yet been observed during this upgrade.

Historical candles cannot prove a premium pullback/retest sequence, historical executable depth or exact trailing-stop order. Existing `candle_backtest.py` and its earlier reports are **V2-only** research and are isolated from V3 performance. No retrospective candle-model fills are inserted into V3.

V3 historical research is visible on **Backtest Results** in the dashboard
sidebar, with advanced diagnostics and exports in **Detailed Report**. Scenario
results remain separate from the live paper ledger shown on **Overview**.

The independent `daily_recorder.py` service records each session **15 minutes after the official exchange close** (normally 15:45 IST). It persists its first catch-up date, skips confirmed holidays, retries API failures, and catches up missed dates after a restart. Missing data/unfinished model exits remain partial, with retry status visible on the page. The local startup script and Docker Compose now start this service too. It runs without a browser open. The computer must be awake with working internet and valid credentials; current contract metadata can limit catch-up after expiry.

On Windows, install automatic recorder startup at user login once:

```powershell
.\scripts\install-daily-recorder.ps1
```

Task name: `UpstoxV3DailyRecorder`. It checks at user login and daily at 15:45 local Windows time (IST on this installation), without starting duplicate recorders. Remove it with `Unregister-ScheduledTask -TaskName UpstoxV3DailyRecorder -Confirm:$false`. This starts the recorder only; use `start-local.ps1` for the live worker/dashboard. It does not wake a sleeping or powered-off computer.

Manual historical research remains available:

```powershell
.\.venv\Scripts\python.exe v3_candle_backtest.py --days 2026-11-05 2026-11-06
```

This downloads real one-minute stock/option candles and prior daily closes into `data/v3_historical/raw`, with dated contract metadata and confirmed exchange schedules. Each session produces `results.json`, `trades.csv`, `events.csv`, `eligibility.csv` and `coverage.csv` under its `1m` directory. Cached inputs make reruns reproducible. Run after the requested sessions have closed; current-day candle responses can change during trading.

The model applies V3 qualification, locked ATM monthly contracts, pullback/retest, one lot, one entry per stock and a 5% trailing stop. Qualification uses completed stock closes; intrabar-only threshold touches are disclosed separately. It reports three separate option scenarios: open-high-low-close, open-low-high-close, and completed closes only. The first two assume a continuous path within each candle; they are sensitivity scenarios, not guaranteed bounds. Default execution prices include an adverse allowance of two actual contract ticks per side plus configured estimated charges. Historical liquidity filters cannot be verified. Missing traded-minute intervals and unresolved exits remain explicit. Research results do not change the live ledger or resolve missed live exits. The 5/6 November report and raw-data bundle are in `artifacts/v3_historical_2026-11-05_2026-11-06.md` and the matching ZIP.

Paper fills do not reproduce queue priority, exchange latency, cancellation after observation or real market impact. Feed/PC outages can prevent an observed EOD fill; such exposure is flagged unresolved rather than claimed flat. A later valid session uses documented safety exits before new entries. Missing/stale/invalid premium data and incomplete valuations are explicit in the dashboard. Streaming buffers are bounded and overflow is logged. Other applications share the account's connection/API limits. The native archive reserves API quota rather than claiming every contract is polled every minute. Tokens remain in private `.env`; authentication errors are explicit and token renewal is external.

## Official references checked

- [Full quotes V3](https://upstox.com/developer/api-documentation/get-full-market-quote-v3/): previous close, session OHLC, timestamps and five-level books; batches up to 500.
- [Market Data Feed V3](https://upstox.com/developer/api-documentation/v3/get-market-data-feed/): binary/protobuf full mode, subscription limits and heartbeat behavior.
- [Instrument master](https://upstox.com/developer/api-documentation/instruments/): underlying, monthly contracts, expiry, exchange lot/tick metadata.
- [Rate limits](https://upstox.com/developer/api-documentation/rate-limiting/): standard read endpoints use per-API/user rolling limits; local throttling cannot account for another app.
- [Market timings](https://upstox.com/developer/api-documentation/get-market-timings/) and [holidays](https://upstox.com/developer/api-documentation/get-market-holidays/): actual NSE/NFO trading windows, holiday closures and special open windows.
