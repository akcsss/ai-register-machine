#!/usr/bin/env python3
"""muse.ai 裂变循环：1 主号 + 30 子号，串行执行。

主号：invite_mode=own_code_only（捞到 own_code 落底）
子号：invite_mode=redeem_code，redeem 主号 own_code（1 次 30 子号）

STOP 文件（providers/muse/output/STOP）存在时在轮次间退出。
"""

from __future__ import annotations

import argparse
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STOP_FILE = ROOT / "providers" / "muse" / "output" / "STOP"
ENV_FILE = ROOT / "providers" / "muse" / ".env"

MAIN_ARGS = ["muse", "1"]
SUB_ARGS = ["muse", "1"]

LOG = logging.getLogger("fission")


def load_env() -> dict[str, str]:
    env = {}
    if ENV_FILE.is_file():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def _run(extra_env: dict[str, str], label: str) -> bool:
    env = {**os.environ, **load_env(), **extra_env}
    cmd = [sys.executable, "-m", "register_core", "run",
           "--profile", str(ROOT / "profiles" / "muse-gmail.example.yaml"),
           "-p", "muse", "-n", "1", "--threads", "1", "--timeout", "1200"]
    log_path = ROOT / "logs" / f"muse_fission_{label}_{int(time.time())}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    LOG.info("subprocess %s → %s", label, log_path)
    with log_path.open("ab") as fh:
        proc = subprocess.run(cmd, cwd=ROOT, env=env, stdout=fh, stderr=subprocess.STDOUT)
    if proc.returncode != 0:
        LOG.error("%s failed rc=%s (see %s)", label, proc.returncode, log_path)
        return False
    LOG.info("%s ok", label)
    return True


def stop_requested() -> bool:
    return STOP_FILE.exists()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rounds", type=int, default=1,
                    help="主号轮次（每轮 1 主号 + --subs 个子号）")
    ap.add_argument("--subs", type=int, default=30,
                    help="每主号子号数（own_code 上限 30）")
    ap.add_argument("--delay", type=float, default=30.0,
                    help="子号之间最少间隔（秒），避免同 IP 速率告警")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    for rnd in range(1, args.rounds + 1):
        if stop_requested():
            LOG.info("STOP file present — aborting before round %s", rnd)
            return 2
        LOG.info("=== round %s: main account (own_code_only) ===", rnd)
        if not _run({"MUSE_INVITE_MODE": "own_code_only"}, f"round{rnd}-main"):
            LOG.warning("main account failed; skipping subs for this round")
            continue

        for i in range(1, args.subs + 1):
            if stop_requested():
                LOG.info("STOP file present — aborting subs at %s/%s", i, args.subs)
                return 2
            LOG.info("=== round %s sub %s/%s (redeem_code from main pool) ===",
                     rnd, i, args.subs)
            if not _run({"MUSE_INVITE_MODE": ""}, f"round{rnd}-sub{i}"):
                LOG.warning("sub %s failed; continuing subs", i)
            time.sleep(args.delay)

    LOG.info("fission done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
