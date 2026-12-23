# Read-only pre-open diagnostic

These are the source files of the separate Linux diagnostic deployed on the VM.
They collect pre-open/opening evidence and hypothetical option selections. They
do not enter positions, modify strategy ledgers, or place broker orders.

`preopen_capture.py` uses the SDK's Protobuf schema directly, including presence
checks for wrapped `LTPC.iep`. `preopen_classifier.py` classifies auction and
regular-session evidence, records timing and distinguishes provisional selections
from confirmed observations. The V3/V4 trading feed conversion is unchanged.

The source assumes `/opt/upstox-momentum`, Linux `fcntl` file locking, and the
project virtual environment. `upstox-preopen.service` and `upstox-preopen.timer`
are deployment examples; copying or testing this source does not install or
activate them. Its output directory is `research/preopen-runs/`, excluded from Git.
Credentials are read from the existing private configuration and are never bundled.
Live capture consumes its own feed connection and must fit the account's limits.

Offline unit checks, without connecting a live feed:

```bash
cd /opt/upstox-momentum
.venv/bin/python -m unittest discover -s research/preopen-diagnostic -p 'test_*.py'
```

To inspect the CLI on the intended Linux host:

```bash
.venv/bin/python research/preopen-diagnostic/preopen_capture.py --help
```

`--check` and `--smoke-seconds` are live market-data checks, not offline tests.
Their success does not activate any trading engine or establish complete coverage.
