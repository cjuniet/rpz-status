#!/usr/bin/env bash
# Test locally, then install rpz-status on the Pi and restart it.
set -euo pipefail
cd "$(dirname "$0")"

python3 -m unittest test_rpz_status
scp -q rpz_status.py rpz-status.service "$RPZ_HOST":/tmp/
ssh "$RPZ_HOST" bash -s <<'REMOTE'
set -euo pipefail
sudo install -m 755 /tmp/rpz_status.py /usr/local/bin/rpz-status
sudo install -m 644 /tmp/rpz-status.service /etc/systemd/system/rpz-status.service
sudo systemctl daemon-reload
sudo systemctl restart rpz-status
REMOTE
echo "deployed to $RPZ_HOST"
