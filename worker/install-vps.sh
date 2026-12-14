#!/usr/bin/env bash
# Sliver worker install for Victor's server (Ubuntu / WSL on the VPS).
# Run as root or with sudo, from a clone of syntax-services/sliver:
#   sudo WORKER_KEY=<long-random> bash worker/install-vps.sh
# Then expose HTTPS: Caddy reverse_proxy to localhost:8787, or set
# WORKER_URL=http://<server-ip>:8787 on Vercel (HTTPS preferred).
set -euo pipefail
: "${WORKER_KEY:?Set WORKER_KEY to a long random secret}"
apt-get update
apt-get install -y python3 python3-venv ffmpeg nodejs curl git
mkdir -p /opt/sliver/data
cp -r worker /opt/sliver/ 2>/dev/null || true
python3 -m venv /opt/sliver/.venv
/opt/sliver/.venv/bin/pip install -U pip
/opt/sliver/.venv/bin/pip install -r /opt/sliver/worker/requirements.txt
sed -i "s|Environment=WORKER_KEY=.*|Environment=WORKER_KEY=${WORKER_KEY}|" \
  /opt/sliver/worker/sliver-worker.service
cp /opt/sliver/worker/sliver-worker.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now sliver-worker
sleep 3
curl -s http://localhost:8787/health && echo
echo "Worker live on :8787. Set on Vercel: WORKER_URL=https://<your-domain-or-ip> WORKER_KEY=<same secret>, redeploy."
