#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ ! -f config/config.json ]]; then
  echo 'Missing config/config.json' >&2
  exit 1
fi

# Load persistent MQTT credentials
MQTT_ENV="$HOME/.config/rems/mqtt.env"

if [[ -f "$MQTT_ENV" ]]; then
  set -a
  source "$MQTT_ENV"
  set +a
else
  echo "Warning: MQTT credentials file not found: $MQTT_ENV" >&2
fi

export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

# Refuse incomplete cutovers and prevent a stale environment override.
python -m rems.production_cutover check-startup --root "$ROOT"
if [[ -f config/storage.env ]]; then
  source config/storage.env
fi

exec python -m rems.app \
  --config "$ROOT/config/config.json" \
  --db "${REMS_DB_PATH:-$ROOT/data/rems.sqlite3}" \
  --repository "${REMS_REPOSITORY:-legacy}" \
  --port 5080


