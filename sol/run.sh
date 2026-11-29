#!/usr/bin/env bash
set -euo pipefail

mkdir -p /data

# Read timezone from HAOS /data/options.json if present
if [ -f /data/options.json ]; then
  TZ_VAL=$(python3 -c "import json; d=json.load(open('/data/options.json')); print(d.get('timezone','') or '')" 2>/dev/null || true)
  if [ -n "${TZ_VAL}" ]; then
    export TZ="${TZ_VAL}"
  fi
fi

echo "[Sol] Starting Household Budget on 0.0.0.0:8000 (DB: ${DATABASE_PATH:-/data/budget.db})"
exec uvicorn sol.backend.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips="*"
