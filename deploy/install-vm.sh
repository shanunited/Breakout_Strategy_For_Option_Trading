#!/usr/bin/env bash
set -euo pipefail
app=/opt/upstox-momentum
test -x "$app/.venv/bin/python"
test -f "$app/.env"
chmod 600 "$app/.env"
for service in dashboard worker collector recorder; do
  case "$service" in
    dashboard) command="$app/.venv/bin/python -m streamlit run app.py --server.address 0.0.0.0 --server.port 8502 --server.baseUrlPath momentum --server.headless true --browser.gatherUsageStats false" ;;
    worker) command="$app/.venv/bin/python -u worker.py --mode live" ;;
    collector) command="$app/.venv/bin/python -u minute_collector.py --strategy v3" ;;
    recorder) command="$app/.venv/bin/python -u daily_recorder.py" ;;
  esac
  sudo tee "/etc/systemd/system/upstox-momentum-$service.service" >/dev/null <<EOF
[Unit]
Description=Upstox momentum V3 paper trading $service
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=ubuntu
Group=ubuntu
WorkingDirectory=$app
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONDONTWRITEBYTECODE=1
Environment=TZ=Asia/Kolkata
Environment=DATA_DIR=$app/data
ExecStart=$command
Restart=always
RestartSec=10
TimeoutStopSec=30
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full

[Install]
WantedBy=multi-user.target
EOF
done
sudo systemctl daemon-reload
sudo systemctl enable upstox-momentum-{dashboard,worker,collector,recorder}.service
# Services are started explicitly after a consistent data migration.
