# Isolated local UI preview

These are the helpers used for the local PR #1 / `ui-refresh` preview. They run
only Streamlit on `127.0.0.1:8502`, with separate historical data and a visible
preview banner. They do not merge the PR or start a trading worker.

Prepare a separate detached worktree at the PR's reviewed commit. Copy
`preview_entrypoint.py` to that worktree as `_local_preview.py`. Copy
`launch_preview.py` to a separate state directory, alongside a
`preview-manifest.json` based on `preview-manifest.example.json`.

The isolated data directory must already contain its own consistent
`v3_live.sqlite3` snapshot and saved `v3_historical/<day>/1m/results.json` reports.
List their available dates in the manifest. Preserve recorded missing values;
do not relabel candle reconstructions or synthetic fixtures as live executions.
Do not copy `.env`, API tokens, SSH keys or Streamlit secrets to the worktree.

Run the state directory's launcher with the project virtual environment:

```powershell
& 'C:\path\to\project\.venv\Scripts\python.exe' -B 'C:\path\to\preview-state\launch_preview.py'
```

The launcher reads the reviewed worktree/data paths from the manifest, disables
bytecode writes and Streamlit telemetry, removes inherited Upstox/V4 settings,
blocks non-loopback backend connections and trading/feed imports, and refuses
to start if port 8502 is occupied. Only run it against an isolated worktree.

Pages are `/`, `/daily-backtests` and `/detailed-report`. The process details are
written to `preview-process.json` beside the launcher. Stop only that recorded
preview process after checking its command line; never terminate by port alone.

The live preview's state files, copied databases and exports remain outside Git.
The `ui-refresh` branch remains separate from production `main`.
