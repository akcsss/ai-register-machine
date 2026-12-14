#!/usr/bin/env python3
"""muse.ai 裂变循环 — 1 主号 + N 子号（port of the muse toolkit's run_fission.py）.

模式一：指定邀请码（--code）
  跳过主号，顺序为每个邀请码注册子号并兑换；成功判据 = sink 行 ok=True 且
  artifacts.redeemed_with == 该码。撞 waitlist / 网络波动自动补跑
  （默认最多 目标数×2 次，--max-attempts 可调）；邀请码返回
  used_up / invalid 时提前停止，不白跑。

    python providers/muse/scripts/fission_loop.py --code ABC123 --subs 1      # 试跑
    python providers/muse/scripts/fission_loop.py --code ABC123 --subs 30
    python providers/muse/scripts/fission_loop.py --code 码1,码2 --subs 30

模式二：自动主号循环（不传 --code）
  每轮：注册 1 个裂变主号（邮箱 3 大写字母+2 数字，MUSE_EMAIL_STYLE=fission，
  MUSE_INVITE_MODE=own_code_only 捞 own_code）→ 顺序注册 N 个子号兑换主号码。
  凑满写入 accounts_fission.json 后进入下一轮，直到 --rounds 跑满、Ctrl+C
  或在 providers/muse/output/ 放 STOP 文件。

    python providers/muse/scripts/fission_loop.py                 # 无限循环
    python providers/muse/scripts/fission_loop.py --rounds 1      # 1 主号 + 30 子号
    python providers/muse/scripts/fission_loop.py --subs 5        # 调试

产物（providers/muse/output/）：
    accounts_fission.json   达标完成的裂变记录
    fission_attempts.jsonl  每轮尝试过程（含未满额的）
    pipeline.jsonl          register_core sink（子号/主号明细，this-run 归因源）

每轮经 register_core Pipeline shell-out 执行（`python -m register_core run`），
sink 文件按「运行前 offset → 追加 delta」读取，历史尾部永远不算成功。
串行执行：每次尝试独占一个真实 Chrome 窗口。
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STOP_FILE = ROOT / "providers" / "muse" / "output" / "STOP"
DEFAULT_SINK = ROOT / "providers" / "muse" / "output" / "pipeline.jsonl"
DEFAULT_PROFILE = ROOT / "profiles" / "muse-gmail.example.yaml"
FISSION_FILE = ROOT / "providers" / "muse" / "output" / "accounts_fission.json"
ATTEMPT_FILE = ROOT / "providers" / "muse" / "output" / "fission_attempts.jsonl"
LOG_DIR = ROOT / "logs"

SUBS_DEFAULT = 30
FATAL_REDEEM_REASONS = ("used_up", "invalid")

CN_COUNTRY = {"hk": "香港", "mo": "澳门", "tw": "台湾", "jp": "日本",
              "kr": "韩国", "sg": "新加坡", "us": "美国", "uk": "英国"}


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def stop_requested() -> bool:
    return STOP_FILE.exists()


# ---------------------------------------------------------------- sink delta

def sink_size(sink: Path) -> int:
    try:
        return sink.stat().st_size
    except OSError:
        return 0


def read_sink_delta(sink: Path, offset: int) -> dict | None:
    """Parse the LAST sink row appended after `offset` (this-run attribution:
    historical tail never counts). Returns {} -shaped dict or None."""
    if not sink.exists():
        return None
    with sink.open("rb") as fh:
        fh.seek(offset)
        blob = fh.read().decode("utf-8", "ignore")
    rows = [json.loads(x) for x in blob.splitlines() if x.strip()]
    if not rows:
        return None
    return rows[-1]


# ---------------------------------------------------------------- one run

def run_attempt(extra_env: dict[str, str], label: str, *,
                profile: Path, sink: Path, timeout_s: int = 1500) -> tuple[dict | None, str]:
    """One register_core attempt; returns (sink row, redeem reason from log).

    Per ARCHITECTURE: subprocess timeout kills the whole process group
    (start_new_session + killpg) so the Chrome window never outlives the run.
    """
    env = {**os.environ, **extra_env}
    cmd = [sys.executable, "-m", "register_core", "run",
           "--profile", str(profile), "-p", "muse", "-n", "1",
           "--threads", "1", "--timeout", "1200"]
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / f"muse_fission_{label}_{int(time.time())}.log"
    offset = sink_size(sink)
    log(f"→ {label}（日志 {log_path.name}）")
    with log_path.open("ab") as fh:
        proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=fh,
                                stderr=subprocess.STDOUT, start_new_session=True)
        try:
            rc = proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            log(f"超时 {timeout_s}s，杀掉整个进程组")
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                proc.kill()
            rc = -9
    log(f"← {label} exit={rc}")
    row = read_sink_delta(sink, offset)
    # redeem 失败原因不在 sink 行里（账号本身可能注册成功），从本轮日志补捞
    reason = ""
    try:
        blob = log_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        blob = ""
    for line in blob.splitlines():
        if "兑换指定码" in line and "失败" in line:
            reason = line.strip().rsplit("失败", 1)[-1].strip()
            break
    return row, reason


# ---------------------------------------------------------------- records

def record_attempt(main: dict, subs_ok: int, subs_total: int,
                   children: list[str], status: str) -> None:
    row = {
        "时间": now(),
        "主号": main.get("email", ""),
        "邀请码": (main.get("artifacts") or {}).get("own_code", "") or main.get("code", ""),
        "子号成功": subs_ok,
        "子号目标": subs_total,
        "状态": status,
        "子账号": children,
    }
    ATTEMPT_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(ATTEMPT_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def append_fission(rec: dict) -> int:
    rows = []
    if FISSION_FILE.exists():
        try:
            rows = json.loads(FISSION_FILE.read_text(encoding="utf-8"))
        except Exception:
            rows = []
    rows.append(rec)
    FISSION_FILE.parent.mkdir(parents=True, exist_ok=True)
    FISSION_FILE.write_text(json.dumps(rows, ensure_ascii=False, indent=1),
                            encoding="utf-8")
    return len(rows)


def fission_record(main: dict, children: list[str]) -> dict:
    art = main.get("artifacts") or {}
    country = str(main.get("artifacts", {}).get("country", "") or "hk")
    return {
        "类型": "30次裂变账号" if len(children) == 30 else "裂变账号",
        "邮箱": main.get("email", ""),
        "姓名": art.get("name", ""),
        "出生日期": art.get("birthday", ""),
        "国家": CN_COUNTRY.get(country, country),
        "注册时间": art.get("ts", ""),
        "邀请码": art.get("own_code", ""),
        "裂变次数": len(children),
        "状态": f"已完成 {len(children)} 次裂变",
        "完成时间": now(),
        "子账号": children,
    }


def code_fission_record(code: str, children: list[str], status: str) -> dict:
    return {
        "类型": "指定邀请码裂变",
        "邀请码": code,
        "裂变次数": len(children),
        "状态": status,
        "完成时间": now(),
        "子账号": children,
    }


# ---------------------------------------------------------------- pipelines

def register_subs(code: str, subs_target: int, stamp: str, *,
                  profile: Path, sink: Path, max_attempts: int = 0,
                  delay_s: float = 30.0) -> tuple[list[str], str]:
    """Sequentially register subs redeeming `code`; returns (children, stop_reason).

    Success = sink row ok=True AND artifacts.redeemed_with == code
    (already_redeemed also sets redeemed_with on the flow side).
    """
    children: list[str] = []
    attempts = 0
    limit = max_attempts if max_attempts > 0 else subs_target * 2
    stop_reason = ""
    while len(children) < subs_target and attempts < limit:
        if stop_requested():
            log("发现 STOP 文件，停止本轮子号注册")
            stop_reason = "stopped"
            break
        attempts += 1
        log(f"--- 子号 第 {attempts}/{limit} 次尝试"
            f"（目标 {subs_target}，已有 {len(children)}）用 {code} ---")
        row, reason = run_attempt(
            {"MUSE_REDEEM_CODE": code, "MUSE_INVITE_MODE": "",
             "MUSE_EMAIL_STYLE": "random"},
            f"{stamp}_s{attempts:02d}", profile=profile, sink=sink)
        if row and row.get("ok") and (row.get("artifacts") or {}).get("redeemed_with") == code:
            children.append(row.get("email", ""))
            log(f"  子号成功（累计 {len(children)}/{subs_target}）")
            continue
        reason = reason or ((row.get("artifacts") or {}).get("redeem_reason", "")
                            if row else "")
        if reason in FATAL_REDEEM_REASONS:
            log(f"  邀请码 {code} 返回 {reason}，无法继续兑换，提前结束")
            stop_reason = reason
            break
        log(f"  这次没成（ok={row.get('ok') if row else '?'}, "
            f"reason={reason or '无'}），补跑一个")
        time.sleep(delay_s)

    if not stop_reason:
        stop_reason = "done" if len(children) >= subs_target else "max_attempts"
    return children, stop_reason


def run_for_code(code: str, subs_target: int, *,
                 profile: Path, sink: Path, max_attempts: int = 0,
                 delay_s: float = 30.0) -> bool:
    """Mode 1: fill `subs_target` sub accounts for one given invite code."""
    stamp = time.strftime("%m%d%H%M%S")
    log(f"===== 指定邀请码 {code}：开始顺序注册 {subs_target} 个子号 =====")
    children, stop_reason = register_subs(
        code, subs_target, stamp, profile=profile, sink=sink,
        max_attempts=max_attempts, delay_s=delay_s)
    done = len(children) >= subs_target
    if done:
        status = f"{len(children)}次裂变完成"
    elif stop_reason in FATAL_REDEEM_REASONS:
        status = f"提前结束:{stop_reason}({len(children)}/{subs_target})"
    elif stop_reason == "stopped":
        status = f"手动停止({len(children)}/{subs_target})"
    else:
        status = f"未完成({len(children)}/{subs_target})"

    record_attempt({"email": "(指定邀请码)", "code": code},
                   len(children), subs_target, children, status)
    if done:
        n = append_fission(code_fission_record(code, children, status))
        log(f"✅ 邀请码 {code} 完成 {len(children)} 个子号注册，"
            f"已写入 {FISSION_FILE.name}（共 {n} 条）")
    else:
        log(f"⚠ 邀请码 {code} 成功 {len(children)}/{subs_target} 个（{status}），"
            f"已记录到 {ATTEMPT_FILE.name}")
    return done


def one_cycle(round_no: int, subs_target: int, *, profile: Path, sink: Path,
              max_attempts: int = 0, delay_s: float = 30.0) -> bool:
    """Mode 2 cycle: 1 fission main + N subs. Returns True when quota met."""
    stamp = time.strftime("%m%d%H%M%S")
    log(f"===== 第 {round_no} 轮裂变：先注册主号（3字母+2数字）=====")
    row, _ = run_attempt(
        {"MUSE_EMAIL_STYLE": "fission", "MUSE_INVITE_MODE": "own_code_only",
         "MUSE_REDEEM_CODE": ""},
        f"{stamp}_main", profile=profile, sink=sink)
    if not (row and row.get("ok") and (row.get("artifacts") or {}).get("own_code")):
        log(f"主号没拿到邀请码（ok={row.get('ok') if row else '?'})，本轮作废，等 20 秒再试")
        record_attempt(row or {}, 0, subs_target, [], "主号失败")
        time.sleep(20)
        return False

    code = row["artifacts"]["own_code"]
    log(f"主号 {row.get('email')} 邀请码 = {code}，开始顺序注册 {subs_target} 个子号")
    children, stop_reason = register_subs(
        code, subs_target, stamp, profile=profile, sink=sink,
        max_attempts=max_attempts, delay_s=delay_s)

    done = len(children) >= subs_target
    if done:
        status = f"{len(children)}次裂变完成"
    elif stop_reason in FATAL_REDEEM_REASONS:
        status = f"提前结束:{stop_reason}({len(children)}/{subs_target})"
    else:
        status = f"未完成({len(children)}/{subs_target})"
    record_attempt(row, len(children), subs_target, children, status)
    if done:
        n = append_fission(fission_record(row, children))
        log(f"✅ 主号 {row.get('email')} 完成 {len(children)} 次裂变，"
            f"已写入 {FISSION_FILE.name}（共 {n} 条）")
    else:
        log(f"⚠ 主号 {row.get('email')} 只成功 {len(children)}/{subs_target} 次，"
            f"未记入 {FISSION_FILE.name}")
    return done


# ---------------------------------------------------------------- cli

def parse_codes(raw_values: list[str]) -> list[str]:
    codes: list[str] = []
    for raw in raw_values:
        for part in raw.replace("，", ",").split(","):
            c = part.strip().upper()
            if c and c not in codes:
                codes.append(c)
    env_code = (os.environ.get("INVITE_CODE") or "").strip()
    if not raw_values and env_code:
        for part in env_code.replace("，", ",").split(","):
            c = part.strip().upper()
            if c and c not in codes:
                codes.append(c)
    return codes


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--code", action="append", default=[],
                    help="指定邀请码（可多个，逗号分隔）")
    ap.add_argument("--subs", type=int, default=SUBS_DEFAULT,
                    help="每码/每主号子号数（own_code 上限 30，默认 30）")
    ap.add_argument("--rounds", type=int, default=0,
                    help="自动主号循环轮数（0=无限）")
    ap.add_argument("--max-attempts", type=int, default=0,
                    help="每码最大尝试次数（0=目标数×2）")
    ap.add_argument("--delay", type=float, default=30.0,
                    help="子号尝试间隔秒数（默认 30）")
    ap.add_argument("--sink", default=str(DEFAULT_SINK), help="pipeline sink jsonl")
    ap.add_argument("--profile", default=str(DEFAULT_PROFILE), help="register profile")
    args = ap.parse_args()

    if args.subs <= 0:
        ap.error("--subs 必须大于 0")
    codes = parse_codes(args.code)
    sink = Path(args.sink)
    profile = Path(args.profile)
    if not profile.exists():
        log(f"profile 不存在: {profile}")
        return 2

    if stop_requested():
        STOP_FILE.unlink()
        log("检测到残留 STOP 文件，已清除")

    t_all = time.time()
    try:
        if codes:
            log(f"模式=指定邀请码 邀请码={','.join(codes)} 每码目标={args.subs} "
                f"最大尝试={args.max_attempts or args.subs * 2}")
            ok_codes = 0
            for idx, code in enumerate(codes, 1):
                if stop_requested():
                    log("发现 STOP 文件，收工")
                    break
                log(f"[{idx}/{len(codes)}] 处理邀请码 {code}")
                if run_for_code(code, args.subs, profile=profile, sink=sink,
                                max_attempts=args.max_attempts, delay_s=args.delay):
                    ok_codes += 1
            log(f"指定邀请码模式结束：{ok_codes}/{len(codes)} 个码达标，"
                f"累计用时 {int(time.time() - t_all)} 秒")
            return 0 if ok_codes == len(codes) else 1

        log(f"模式=自动主号循环 每轮子号={args.subs} "
            f"轮数={'无限（Ctrl+C 或放 STOP 文件停）' if args.rounds == 0 else args.rounds}")
        n = 0
        while True:
            if args.rounds and n >= args.rounds:
                log(f"跑满 {args.rounds} 轮，结束")
                break
            if stop_requested():
                log("发现 STOP 文件，收工")
                break
            n += 1
            one_cycle(n, args.subs, profile=profile, sink=sink,
                      max_attempts=args.max_attempts, delay_s=args.delay)
            log(f"第 {n} 轮结束，累计用时 {int(time.time() - t_all)} 秒")
        done = len(json.loads(FISSION_FILE.read_text(encoding="utf-8"))) \
            if FISSION_FILE.exists() else 0
        log(f"共 {n} 轮，累计 {done} 条达标记录在 {FISSION_FILE.name}")
        return 0
    except KeyboardInterrupt:
        log("收到 Ctrl+C，正在收尾（子进程由 register_core 自己收 Chrome）")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
