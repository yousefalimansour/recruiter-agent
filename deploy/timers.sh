#!/usr/bin/env bash
# Install the scoring + digest timers. Discovery already has one.
#
# Scripts run INSIDE the agent-core container (python 3.12 + deps + env), with
# /opt/recruiter-agent/scripts mounted read-only, so the 3.9 host python and a
# second dependency install are both avoided.
set -euo pipefail

APP_DIR=/opt/recruiter-agent
NAME=recruiter-agent-core

cd "$APP_DIR"
git pull --ff-only 2>&1 | tail -2

# Rebuild: pulling source alone does NOT change the running image, and a stale
# image silently runs old logic (this bit us once — LLM_PROVIDER isolation was
# in the source but not in the container).
docker build -q -t recruiter-agent-core:latest ./agent-core 2>&1 | tail -1

# Re-create the container with the scripts mounted (idempotent).
if docker ps -a --format '{{.Names}}' | grep -qx "$NAME"; then
  docker stop "$NAME" >/dev/null 2>&1 || true
  docker container rm "$NAME" >/dev/null 2>&1 || true
fi
docker run -d --name "$NAME" --restart unless-stopped --env-file "$APP_DIR/.env" -v "$APP_DIR/data":/data -v "$APP_DIR/scripts":/scripts:ro -p 127.0.0.1:8000:8000 --memory=420m --memory-swap=768m --cpus=0.75 --log-opt max-size=10m --log-opt max-file=3 recruiter-agent-core:latest >/dev/null
sleep 6

# ---- scoring: 30 min after each discovery run -------------------------------
cat >/etc/systemd/system/recruiter-scoring.service <<'UNIT'
[Unit]
Description=Recruiter agent - score discovered jobs
After=docker.service
Requires=docker.service

[Service]
Type=oneshot
# Small batch: both LLM free tiers are request-capped, and the pacer in app.llm
# blocks between calls. 25 keeps a run well inside the daily allowance.
ExecStart=/usr/bin/docker exec recruiter-agent-core python /scripts/score_jobs.py --limit 25
TimeoutStartSec=3600
UNIT

cat >/etc/systemd/system/recruiter-scoring.timer <<'UNIT'
[Unit]
Description=Score discovered jobs every 6h (offset from discovery)

[Timer]
OnCalendar=*-*-* 02,08,14,20:30:00
Persistent=true

[Install]
WantedBy=timers.target
UNIT

# ---- daily Telegram digest ---------------------------------------------------
cat >/etc/systemd/system/recruiter-digest.service <<'UNIT'
[Unit]
Description=Recruiter agent - daily Telegram digest
After=docker.service
Requires=docker.service

[Service]
Type=oneshot
ExecStart=/usr/bin/docker exec recruiter-agent-core python /scripts/daily_report.py
TimeoutStartSec=600
UNIT

cat >/etc/systemd/system/recruiter-digest.timer <<'UNIT'
[Unit]
Description=Send the daily recruiter digest to Telegram

[Timer]
OnCalendar=*-*-* 07:00:00
Persistent=true

[Install]
WantedBy=timers.target
UNIT

systemctl daemon-reload
systemctl enable --now recruiter-scoring.timer recruiter-digest.timer >/dev/null 2>&1

echo "=== timers ==="
systemctl list-timers --no-pager 'recruiter-*' | head -6
echo "=== container ==="
docker ps --filter "name=$NAME" --format '{{.Names}} | {{.Status}}'
