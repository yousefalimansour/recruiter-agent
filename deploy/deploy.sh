#!/usr/bin/env bash
# Deploy agent-core alongside the existing NUMU stack WITHOUT endangering it.
#
# Safety choices:
#  * published on 127.0.0.1 only — the FastAPI app has NO authentication, and
#    POST /discovery/run, /jobs/{id}/tailor and /jobs/{id}/apply would otherwise
#    be world-callable.
#  * hard memory + cpu caps so it can never starve tn-prod-api on a 1.9 GB box.
#  * log rotation so it cannot fill the 20 GB disk.
set -euo pipefail

APP_DIR=/opt/recruiter-agent
NAME=recruiter-agent-core

cd "$APP_DIR"
mkdir -p "$APP_DIR/data"

echo "=== pull ==="
git pull --ff-only 2>&1 | tail -3

echo "=== build ==="
docker build -q -t recruiter-agent-core:latest ./agent-core 2>&1 | tail -2

echo "=== restart ==="
if docker ps -a --format '{{.Names}}' | grep -qx "$NAME"; then
  docker stop "$NAME" >/dev/null 2>&1 || true
  docker container rm "$NAME" >/dev/null 2>&1 || true
fi

docker run -d --name "$NAME" --restart unless-stopped --env-file "$APP_DIR/.env" -v "$APP_DIR/data":/data -v "$APP_DIR/scripts":/scripts:ro -p 127.0.0.1:8000:8000 --memory=420m --memory-swap=768m --cpus=0.75 --log-opt max-size=10m --log-opt max-file=3 recruiter-agent-core:latest >/dev/null

sleep 8
echo "=== container ==="
docker ps --filter "name=$NAME" --format '{{.Names}} | {{.Status}} | {{.Ports}}'
echo "=== health ==="
curl -s --max-time 15 http://127.0.0.1:8000/health || echo "HEALTH FAILED"
echo ""
echo "=== memory ==="
free -m | head -2
echo "=== NUMU untouched ==="
docker ps --format '{{.Names}} {{.Status}}' | grep tn- || true
