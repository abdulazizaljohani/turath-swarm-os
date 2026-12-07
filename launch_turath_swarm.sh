#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
python3 core/setup_env.py
exec python3 main.py "$@"
