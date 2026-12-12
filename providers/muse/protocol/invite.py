"""Invite code pool: redeem pooled codes +回流 own_code (1 fission → 30 uses).

Protocol (muse.ai /api/hatch/*, called in-page with the session cookie):

    GET  /api/hatch/invite               → 200 = live account; own invite code
    POST /api/hatch/invite               → allocate/return this account's own_code
    POST /api/hatch/invite-code/redeem   → {"code": ..., "supportsRedemptionStatus": true}
                                           200 + "success":true = redeemed

Pool file: providers/muse/output/invite_pool.json, cross-process file lock.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable

from providers.muse.protocol.constants import INVITE_POOL_FILE

DEFAULT_MAX_USES = 30
LOCK_FILE = INVITE_POOL_FILE.with_suffix(".lock")


class _Lock:
    """Cross-process mutex so parallel rounds never double-redeem one code."""

    def __init__(self, path: Path = LOCK_FILE, timeout: float = 20.0):
        self.path = path
        self.timeout = timeout
        self.fd = None

    def __enter__(self):
        deadline = time.time() + self.timeout
        while True:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.fd = self.path.open("x")
                return self
            except FileExistsError:
                if time.time() > deadline:
                    raise TimeoutError(f"等锁超时: {self.path}")
                time.sleep(0.1)

    def __exit__(self, *exc):
        try:
            if self.fd:
                self.fd.close()
        finally:
            try:
                self.path.unlink(missing_ok=True)
            except Exception:
                pass


def load(pool_file: Path = INVITE_POOL_FILE) -> list[dict]:
    if not pool_file.exists():
        return []
    try:
        data = json.loads(pool_file.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save(rows: list[dict], pool_file: Path = INVITE_POOL_FILE) -> None:
    pool_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        pool_file.chmod(0o600)
    except Exception:
        pass
    pool_file.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")


def add(code: str, owner: str = "", max_uses: int = DEFAULT_MAX_USES,
        pool_file: Path = INVITE_POOL_FILE) -> bool:
    code = (code or "").strip()
    if not code:
        return False
    with _Lock(LOCK_FILE):
        rows = load(pool_file)
        if any(r.get("code") == code for r in rows):
            return False
        rows.append({
            "code": code, "max_uses": max_uses, "uses": 0, "owner": owner,
            "status": "available", "added": time.strftime("%Y-%m-%d %H:%M:%S"),
        })
        save(rows, pool_file)
        return True


def claim(pool_file: Path = INVITE_POOL_FILE) -> str:
    """Take one still-usable code (available, uses < max_uses); bumps uses."""
    with _Lock(LOCK_FILE):
        rows = load(pool_file)
        for r in rows:
            if r.get("status") != "available":
                continue
            if int(r.get("uses") or 0) >= int(r.get("max_uses") or DEFAULT_MAX_USES):
                r["status"] = "exhausted"
                continue
            r["uses"] = int(r.get("uses") or 0) + 1
            code = r["code"]
            save(rows, pool_file)
            return code
        save(rows, pool_file)
        return ""


def finish(code: str, ok: bool, reason: str = "",
           pool_file: Path = INVITE_POOL_FILE) -> None:
    """Write back the redeem result: refund uses on failure; retire dead codes."""
    code = (code or "").strip()
    if not code:
        return
    with _Lock(LOCK_FILE):
        rows = load(pool_file)
        for r in rows:
            if r.get("code") != code:
                continue
            if ok:
                r["last_result"] = f"{time.strftime('%H:%M:%S')} ok"
            else:
                r["uses"] = max(0, int(r.get("uses") or 1) - 1)
                r["last_result"] = f"{time.strftime('%H:%M:%S')} {reason}"
                if reason in ("invalid", "used_up", "exhausted"):
                    r["status"] = "invalid" if reason == "invalid" else "exhausted"
            break
        save(rows, pool_file)


def stats(pool_file: Path = INVITE_POOL_FILE) -> str:
    rows = load(pool_file)
    avail = sum(1 for r in rows
                if r.get("status") == "available"
                and int(r.get("uses") or 0) < int(r.get("max_uses") or DEFAULT_MAX_USES))
    return f"池内 {len(rows)} 个码，可用 {avail} 个"


# ---------------------------------------------------------------- in-page calls

FETCH_JS = """
async ({method, path, body}) => {
  const opt = {method, credentials: 'include', headers: {}};
  if (body !== null && body !== undefined) {
    opt.headers['content-type'] = 'application/json';
    opt.body = JSON.stringify(body);
  }
  const r = await fetch(path, opt);
  const t = await r.text();
  return {status: r.status, text: t.slice(0, 600)};
}
"""


def page_fetch(page, method: str, path: str, body=None) -> dict:
    return page.evaluate(FETCH_JS, {"method": method, "path": path, "body": body})


def is_live(page) -> bool:
    try:
        return page_fetch(page, "GET", "/api/hatch/invite").get("status") == 200
    except Exception:
        return False


def own_code(page) -> str:
    """POST /api/hatch/invite → this account's own invite code (may need a redeem first)."""
    try:
        r = page_fetch(page, "POST", "/api/hatch/invite")
    except Exception:
        return ""
    if r.get("status") != 200:
        return ""
    try:
        return (json.loads(r.get("text") or "{}").get("code") or "").strip()
    except Exception:
        return ""


def redeem(page, code: str) -> tuple[bool, str]:
    """Redeem a pooled code → (ok, reason)."""
    try:
        r = page_fetch(page, "POST", "/api/hatch/invite-code/redeem",
                       {"code": code, "supportsRedemptionStatus": True})
    except Exception as e:
        return False, f"network_error:{e}"
    text = r.get("text") or ""
    if r.get("status") == 200 and '"success":true' in text.replace(" ", ""):
        return True, "redeemed"
    try:
        reason = json.loads(text).get("reason") or f"http-{r.get('status')}"
    except Exception:
        reason = f"http-{r.get('status')}"
    return False, reason


def run_for_page(page, email_addr: str, log: Callable[[str], None],
                 pool_file: Path = INVITE_POOL_FILE) -> dict:
    """Round tail: redeem a pooled code → fetch own_code → pool it back."""
    out = {"live": False, "redeemed_with": "", "own_code": "", "pooled": False, "reason": ""}
    out["live"] = is_live(page)
    log(f"[invite] 活号校验: {'200 有效' if out['live'] else '未就绪（仍会尝试取码）'}  {stats(pool_file)}")

    code = claim(pool_file)
    if code:
        ok, reason = redeem(page, code)
        finish(code, ok, reason, pool_file)
        log(f"[invite] 兑换 {code}: {'成功' if ok else '失败(' + reason + ')'}")
        if ok:
            out["redeemed_with"] = code
        elif reason == "already_redeemed":
            out["redeemed_with"] = code
        out["reason"] = reason
    else:
        log("[invite] 池里没有可用码，跳过兑换（账号本身已激活，直接取 own_code）")

    own = own_code(page)
    if own:
        out["own_code"] = own
        out["pooled"] = add(own, owner=email_addr, pool_file=pool_file)
        log(f"[invite] 本号 own_code={own}" + ("，已入池（可用 30 次）" if out["pooled"] else "，池里已有"))
    else:
        log("[invite] 本号还没分配 own_code（多半要先兑换一次邀请码）")
    return out
