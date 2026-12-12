#!/usr/bin/env bash
# muse.ai smoke.
#
# Default: connectivity + static shape only (no browser, no mailbox).
# Live n=1: MUSE_SMOKE_LIVE=1 — real register, this-run 0600 json only.
# Never treat accounts_ledger.jsonl / pipeline.jsonl tail as success.
set -euo pipefail

PROVIDER_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$PROVIDER_DIR/../.." && pwd)"
cd "$ROOT"

# env for fail-fast checks (providers/muse/.env feeds os.environ at import,
# but the shell checks below need it surfaced)
if [[ -f "$ROOT/providers/muse/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  . "$ROOT/providers/muse/.env"
  set +a
fi

if [[ -x "$ROOT/.venv/bin/python" ]]; then
  PY="$ROOT/.venv/bin/python"
else
  PY="${PYTHON:-python3}"
fi

echo "=== muse.ai reachability ==="
curl -sS --max-time 20 -o /dev/null -w "muse=%{http_code} time=%{time_total}\n" \
  https://muse.ai/ || {
  echo "muse.ai unreachable" >&2
  exit 1
}

echo "=== static checks (no browser) ==="
"$PY" - <<'PY'
import re

from providers.muse.protocol.constants import (
    CONTINUE_TXT, EMAIL_JS, GEO, MUSE_TARGET, SHIFTER_BASE,
)
from providers.muse.protocol.mailbox import (
    fission_local_part, mint_address, rand_local_part,
)
from providers.muse.protocol.browser import find_chrome

assert MUSE_TARGET.startswith("https://muse.ai"), MUSE_TARGET
assert SHIFTER_BASE.startswith("https://"), SHIFTER_BASE
assert set(GEO) >= {"hk", "us", "jp"}, sorted(GEO)
assert EMAIL_JS and CONTINUE_TXT.pattern, "form probes must be non-empty"

# address minting: 1 lowercase letter + 9 lowercase digits
pat = re.compile(r"^[a-z][0-9]{9}$")
for _ in range(50):
    assert pat.fullmatch(rand_local_part()), rand_local_part()
    assert pat.fullmatch(mint_address("x@y.com")), mint_address("x@y.com")
f = fission_local_part(lambda: {"GFR18@x.com", "HKQ72@x.com"})
assert pat.fullmatch(f) and f.startswith("g") and f[1:].isdigit(), f

# chrome on disk (find_chrome raises when missing)
print("chrome=", find_chrome())
print("static_ok")
PY

echo "=== env check ==="
if [[ -z "${GMAIL_USER:-}" || -z "${GMAIL_APP_PASSWORD:-}" || -z "${MUSE_MAIL_DOMAIN:-}" ]]; then
  echo "env incomplete (GMAIL_USER / GMAIL_APP_PASSWORD / MUSE_MAIL_DOMAIN in providers/muse/.env)" >&2
  exit 2
fi
echo "env_ok domain=$MUSE_MAIL_DOMAIN user=$GMAIL_USER"

if [[ "${MUSE_SMOKE_LIVE:-0}" != "1" ]]; then
  echo "SMOKE_OK (static only; set MUSE_SMOKE_LIVE=1 for n=1 live register)"
  exit 0
fi

echo "=== live n=1 (this-run 0600 json only) ==="
mkdir -p logs providers/muse/output
TS=$(date +%Y%m%d_%H%M%S)
LOG="logs/muse_smoke_${TS}.log"
BEFORE=$("$PY" - <<'PY'
from pathlib import Path
p = Path("providers/muse/output")
p.mkdir(parents=True, exist_ok=True)
print(max((f.stat().st_mtime for f in p.glob("muse-*.json")), default=0))
PY
)

set +e
./register.sh muse 1 >"$LOG" 2>&1
RC=$?
set -e
echo "register_rc=$RC log=$LOG"

"$PY" - "$RC" "$LOG" "$BEFORE" <<'PY'
import json, sys
from pathlib import Path

rc = int(sys.argv[1])
log = Path(sys.argv[2]).read_text(errors="replace")
before = float(sys.argv[3])
out = Path("providers/muse/output")
fresh = [p for p in out.glob("muse-*.json") if p.stat().st_mtime >= before - 1]

summary = None
decoder = json.JSONDecoder()
scan, pos = log, 0
while pos < len(scan):
    brace = scan.find("{", pos)
    if brace < 0:
        break
    try:
        obj, end = decoder.raw_decode(scan, brace)
    except json.JSONDecodeError:
        pos = brace + 1
        continue
    pos = end
    if isinstance(obj, dict) and "results" in obj and "ok" in obj:
        summary = obj

ok = bool(summary and int(summary.get("ok") or 0) == 1)
r0 = (summary or {}).get("results", [{}])[0] if summary else {}
email = str(r0.get("email") or "")
auth = json.loads(fresh[-1].read_text(encoding="utf-8")) if fresh else None

live_ok = (
    rc == 0
    and ok
    and auth is not None
    and bool(auth.get("ok"))
    and auth.get("landing") == "ready"
    and bool(str(auth.get("email") or "").strip())
    and (not email or auth.get("email") == email)
)
print(json.dumps({
    "live_ok": live_ok,
    "rc": rc,
    "email": email,
    "landing": (auth or {}).get("landing", ""),
    "fresh_json": str(fresh[-1]) if fresh else "",
    "ledgers_ignored": True,
}, ensure_ascii=False))
if not live_ok:
    sys.exit(1)
PY

echo SMOKE_OK
