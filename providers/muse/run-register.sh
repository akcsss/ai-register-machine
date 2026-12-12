#!/usr/bin/env bash
# muse.ai register runner (in-process via register_core).
# Usage:
#   ./providers/muse/run-register.sh [count]
# Env:
#   MUSE_MAIL_DOMAIN / MAIL_DOMAIN   catch-all domain (required; or providers/muse/.env)
#   GMAIL_USER / GMAIL_APP_PASSWORD  Gmail app password (required; or providers/muse/.env)
#   MUSE_COUNTRY                     shifter exit country (default hk)
#   MUSE_INVITE_MODE                 pool | own_code_only (default empty)
#   MUSE_SINK                        pipeline jsonl path
set -euo pipefail

COUNT="${COUNT:-${1:-1}}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"

# --- env: providers/muse/.env feeds os.environ at import; surface it early so
# --- the runner can fail fast with a clear message instead of mid-batch.
if [[ -f "$ROOT/providers/muse/.env" ]]; then
  # export what the .env defines without clobbering the caller's env
  set -a
  # shellcheck disable=SC1091
  . "$ROOT/providers/muse/.env"
  set +a
fi
: "${GMAIL_USER:?set GMAIL_USER (providers/muse/.env)}"
: "${GMAIL_APP_PASSWORD:?set GMAIL_APP_PASSWORD (providers/muse/.env)}"
: "${MUSE_MAIL_DOMAIN:=${MAIL_DOMAIN:-}}"
export MUSE_MAIL_DOMAIN
if [[ -z "$MUSE_MAIL_DOMAIN" ]]; then
  echo "[muse] FATAL: set MUSE_MAIL_DOMAIN (providers/muse/.env)" >&2
  exit 2
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "[muse] FATAL: python3 not found" >&2
  exit 2
fi
if [[ -x "$ROOT/.venv/bin/python" ]]; then
  PY="$ROOT/.venv/bin/python"
else
  PY="${PYTHON:-python3}"
fi

# Chrome must exist: the flow is a real browser, not headless-only.
if [[ -z "${CHROME_PATH:-}" ]] && ! python3 - <<'EOF' >/dev/null 2>&1
import sys; sys.path.insert(0, ".")
from providers.muse.protocol.browser import find_chrome; find_chrome()
EOF
then
  echo "[muse] FATAL: no Chrome/Chromium found (install Google Chrome or set CHROME_PATH)" >&2
  exit 2
fi

SINK="${MUSE_SINK:-$ROOT/providers/muse/output/pipeline.jsonl}"
mkdir -p "$(dirname "$SINK")"

echo "[muse] COUNT=$COUNT country=${MUSE_COUNTRY:-hk} domain=$MUSE_MAIL_DOMAIN" >&2

ARGS=(
  -m register_core run
  --profile "$ROOT/profiles/muse-gmail.example.yaml"
  -p muse
  -n "$COUNT"
  --threads 1
  --timeout "$(( COUNT * 900 + 300 ))"
  --sink "$SINK"
)
# n>1: gate/OTP flakes must not abort the whole batch.
if (( COUNT > 1 )); then
  ARGS+=(--no-fail-fast)
fi

exec "$PY" "${ARGS[@]}"
