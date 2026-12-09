# V3 execution and validation

As of 2026-11-04T11:39:20.383197+05:30 (Asia/Kolkata). This is an active partial market session, not a completed daily result.

## Implemented and running

- Dual 3% stock qualification vs previous close OR confirmed session open; first unambiguous direction and monthly ATM contract locked.
- Post-qualification option premium high, >=1-contract-tick pullback, frozen high, equality-inclusive retest buy.
- One lot and one entry per stock/day, unlimited virtual capital, no fixed rupee stop or profit target.
- Initial and immediately active 5% trailing premium stop, Decimal tick rounding, chronological watermark, observed bid-side exits and pending/unresolved handling.
- Separate persistent live/replay ledgers, state timelines, fills/stop updates, complete/incomplete accounting, analytics and CSV exports.
- Independent worker/recorder/dashboard running at http://127.0.0.1:8502. V2 reports/ledgers remain on their separate archive page.

## Live verification snapshot

| Check | Evidence |
|---|---|
| Upstox V3 feed | CONNECTED, no heartbeat error |
| Actual universe | 218 F&O stocks |
| Fresh stock observations at snapshot | 215 |
| Requested / WebSocket subscribed | 250 / 250 |
| V3 paper entries / exits / open | 25 / 24 / 1 |
| Gross purchases | INR 463,695.00 |
| Realized net paper P&L | INR 621.04 |
| Current complete marked net P&L | INR 812.45 |
| Unknown marks at this snapshot | 0 |
| Legacy open positions | 0 |

Every V3 trade was checked for actual locked lot/tick metadata, one entry per stock, a stop initialized from the executed entry, monotonic recorded stop updates, authentic Upstox quote payload sources, exactly one buy and at most one sell, valid exit reasons and net P&L reconciliation. The active schema has no fixed target column. V2 and V3 same-day underlying entry sets do not overlap. Open SAGILITY/OFSS stop states survived a controlled process restart; later changes reflect subsequent market observations.

Four open V2 positions were operationally closed during handover at observed bid prices with reason STRATEGY_UPGRADE_EXIT. They were not retrospectively converted to V3 retest trades. Earlier V2 entry dates/records remain unchanged.

## Tests and replay

Full suite: **151 passed**, 19.886 seconds, no failures. Evidence: artifacts/pytest-results.xml. This includes mandatory V3 signal/trailing/execution/restart/capital/calendar/isolation/safety checks plus preserved V2 regression tests.

All five V3 dashboard views were exercised with actual live data and separately with synthetic data using Streamlit AppTest; no UI exceptions. HTTP health returned ok. Dependencies were checked with pip install -r requirements.lock.txt and pip check; all pinned requirements were present with no broken dependencies.

Fresh, explicitly synthetic replay completed eight trades, zero open, gross purchases INR 550,000, peak deployment INR 494,500. Its generated profit is a software test outcome and must not be treated as market performance. The fixture intentionally includes missing observations, and coverage flags remain visible. Outputs: artifacts/v3_synthetic_results.json, v3_synthetic_trades.csv and v3_synthetic_events.csv. Replay checkpoints were tested for repeat-run idempotence and isolation from the live ledger.

## Deployment and remaining boundaries

PowerShell services start/stop only recorded project processes after PID/start-time checks. SQLite locks prevent duplicate workers. The native one-minute archive backfills actual candles independently; its cadence scales to reserve API quota, and it can lag live execution. Streamlit never makes trading decisions.

Docker Compose configuration validated successfully. Container runtime/build execution was not verified because the Docker Desktop Linux engine is not running. The application is running via the verified Windows services.

A completed live V3 EOD session has not yet occurred during this upgrade. EOD, missing quotes, safety recovery and special-session deadlines pass controlled tests. Data/PC outages or missing executable depth can still prevent liquidation; the ledger keeps an unresolved position rather than inventing a fill. Past unknown valuations and observation gaps make drawdown/coverage incomplete even when the current mark is available. The session began after the regular open; no full-day live coverage is claimed.

Paper depth fills omit real order queue priority, cancellation after observation and market impact. Charges and extra slippage are configurable estimates. The read-only API allowlist blocks broker order paths; no real orders were submitted.

Official source links and exact startup commands are in README.md. Earlier validation notes are preserved in artifacts/validation_v2_archive.md.
