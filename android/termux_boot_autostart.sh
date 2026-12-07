#!/data/data/com.termux/files/usr/bin/bash
# Keeps TURATH-SWARM OS alive 24/7 on Android Termux with automatic crash-restart & WakeLock.
set -u
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$APP_DIR"

termux-wake-lock >/dev/null 2>&1 || true

while true; do
  echo "[$(date)] Starting TURATH-SWARM OS Android 24/7 Autopilot Daemon..."
  python main.py --autopilot --workers 3 --host 0.0.0.0 --port 8080
  echo "[$(date)] Process exited — auto-restarting in 5 seconds (SQLite WAL crash recovery)..."
  sleep 5
done
