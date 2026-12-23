# VM deployment

Application directory: `/opt/upstox-momentum` on `ubuntu@132.226.187.222`.

Public dashboard: `https://momentum.abhijeetgosavi.in/`.
Daily results: `https://momentum.abhijeetgosavi.in/daily-backtests`.
Detailed report: `https://momentum.abhijeetgosavi.in/detailed-report`.
Streamlit listens on port 8502. The active domain-based Nginx site proxies its
root path to that dashboard, including WebSocket upgrades. The older direct-IP
`/momentum/` configuration remains in the historical installer; do not apply it
over the active HTTPS site without reviewing the intended route.

The independent V4 comparison uses loopback port 8504 and the public prefix
`/v3v4comparison/`; see `momentum_v4/OPERATIONS.txt` and its Nginx snippet.

Four systemd services are enabled at boot and restart after process failure:

- `upstox-momentum-dashboard`
- `upstox-momentum-worker` (live market data, paper trades only)
- `upstox-momentum-collector` (native minute archive)
- `upstox-momentum-recorder` (after-close historical research and catch-up)

```bash
sudo systemctl status upstox-momentum-{dashboard,worker,collector,recorder}
sudo journalctl -u upstox-momentum-worker -n 30 --no-pager
curl http://127.0.0.1:8502/_stcore/health
```

Credentials are in the private `/opt/upstox-momentum/.env` (mode 600). The
application directory is private to ubuntu. The SSH private key stays on the
local machine and is excluded from Git, Docker and deployment bundles. No
credentials are included in the source or data archives. Renew credentials
there when required, then restart the worker/collector/recorder services.

The migration retains the complete V3 ledgers, current minute archives,
synthetic ledger (separately labelled), saved historical research and earlier
paper trades. The V2 archive retains all trade/fill/event/session records but
omits its 1.5-million-row raw observation table from the VM copy. The complete
original V2 database and consistent migration snapshots remain on the laptop.
Unresolved live paper positions retain their original state; no exit was
invented during deployment.

Local project services and the Windows `UpstoxV3DailyRecorder` task are stopped
and disabled during the handover to avoid competing workers and diverging
ledgers. The VM is the active recorder. Do not run a second local live worker
against a stale copy of the migrated ledger.

`install-vm.sh` installs/enables the systemd units. It deliberately leaves
starting them until the consistent data snapshot has been restored. The
Nginx file is `nginx-momentum.conf`; install it in `sites-available`, link it
from `sites-enabled`, validate with `sudo nginx -t`, then reload Nginx.

## Opening timing

The operational clock helpers are `worker_clock.py` and the independent copy
under `momentum_v4/`. V3 warms its universe and subscriptions five minutes before
the official session and caps its wait at the opening. V4 forces an opening scan.
V3 logs `OPENING_PREPARED` and `OPENING_CYCLE`; V4 records `opening_cycle` and
the opening timestamps/lag in its health JSON. Test with
`python -m pytest tests/test_worker_opening.py -q`.

The V4 vendor baseline remains byte-pinned and is not replaced by the later
Production V3 scheduler or quarantine changes. Both systems own separate ledgers.
