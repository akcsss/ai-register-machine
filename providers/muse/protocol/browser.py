"""Local-Chrome engine: per-attempt CDP profile, fingerprint overrides, cleanup.

Ported from run_new.py (local engine) + muse_register.launch/apply_fp, made
cross-platform (macOS/Linux/Windows) and in-process: the launcher owns the
Popen and kills the whole process tree on exit. BitBrowser engine is out of
scope (Windows-only local API; see README non-goals).
"""

from __future__ import annotations

import os
import platform
import random
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Iterator

from providers.muse.protocol.constants import FP_INIT, PROFILE_ROOT
from providers.muse.protocol.constants import GEO


def find_chrome() -> str:
    """Locate a Chromium build; CHROME_PATH wins, then platform defaults."""
    cand = os.environ.get("CHROME_PATH", "")
    if cand and Path(cand).exists():
        return cand
    system = platform.system()
    if system == "Darwin":
        candidates = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
        ]
    elif system == "Linux":
        candidates = [
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            # playwright / patchright pinned builds
            *(str(p) for p in Path.home().joinpath(".cache", "ms-playwright").glob("chromium-*/chrome-linux*/chrome")),
        ]
    elif system == "Windows":
        candidates = [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            os.path.join(os.environ.get("LOCALAPPDATA", ""), r"ms-playwright\chromium-1228\chrome-win\chrome.exe"),
        ]
    else:
        candidates = []
    for c in candidates:
        if c and Path(c).exists():
            return c
    which = shutil.which("chrome") or shutil.which("google-chrome") or shutil.which("chromium")
    if which:
        return which
    raise LookupError(
        "no Chrome/Chromium found: install Google Chrome or set CHROME_PATH"
    )


def pick_port(start: int = 9300) -> int:
    for port in range(start, start + 200):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise RuntimeError(f"no free CDP port in {start}-{start + 199}")


def cdp_alive(port: int) -> bool:
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1).read()
        return True
    except Exception:
        return False


def launch(profile_dir: Path, port: int, locale: str) -> subprocess.Popen:
    """Start Chrome with a fresh user-data-dir + CDP port; wait for readiness."""
    profile_dir.mkdir(parents=True, exist_ok=True)
    chrome = find_chrome()
    argv = [
        chrome,
        f"--user-data-dir={profile_dir.resolve()}",
        f"--remote-debugging-port={port}",
        "--no-first-run",
        "--no-default-browser-check",
        "--start-maximized",
        "--window-size=1280,900",
        f"--lang={locale}",
        "--disable-blink-features=AutomationControlled",
        "--disable-features=IsolateOrigins,site-per-process",
        # Headless-hosted displays (Xvfb) + VM GPUs often land on Chrome's GPU
        # blocklist → WebGL context fails → Turnstile scores the env as a bot
        # and cycles the checkbox forever. Force software GL + unblock so
        # WebGL reports a renderer.
        "--ignore-gpu-blocklist",
        "--enable-unsafe-swiftshader",
        "--use-gl=angle",
        "--use-angle=swiftshader",
        "about:blank",
    ]
    kwargs: dict = {"close_fds": True}
    if platform.system() == "Windows":
        kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED | NEW_GROUP
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(argv, **kwargs)  # noqa: S603 — fixed argv, no shell
    try:
        (profile_dir / ".chrome.pid").write_text(str(proc.pid), encoding="utf-8")
    except Exception:
        pass
    deadline = time.time() + 30
    while time.time() < deadline:
        if cdp_alive(port):
            return proc
        if proc.poll() is not None:
            raise RuntimeError(f"Chrome exited early (rc={proc.returncode})")
        time.sleep(0.5)
    raise RuntimeError("CDP not ready within 30s")


def kill_tree(proc: subprocess.Popen | None, profile_dir: Path | None = None) -> None:
    """Kill the launched Chrome (and, best-effort, any pid-file orphan)."""
    pids: list[int] = []
    if profile_dir is not None:
        try:
            pids.append(int((profile_dir / ".chrome.pid").read_text(encoding="utf-8").strip()))
        except Exception:
            pass
    if proc is not None and proc.poll() is None:
        pids.append(proc.pid)
    for pid in dict.fromkeys(pids):
        if platform.system() == "Windows":
            subprocess.run(  # noqa: S603
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True, timeout=20,
            )
        else:
            try:
                os.kill(pid, 15)
            except ProcessLookupError:
                pass
            except Exception:
                pass
    if proc is not None and proc.poll() is None:
        try:
            proc.wait(timeout=8)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    # give Chrome a beat to release the profile dir before rmtree
    time.sleep(1.0)


def remove_profile(profile_dir: Path) -> None:
    for _ in range(3):
        try:
            shutil.rmtree(profile_dir, ignore_errors=False)
            return
        except Exception:
            time.sleep(1.5)
    shutil.rmtree(profile_dir, ignore_errors=True)


def apply_fp(page, tz: str, locale: str, log=lambda _m: None) -> None:
    """Local-engine fingerprint patch: timezone / locale / webdriver flag."""
    langs = [locale, locale.split("-")[0], "en"]
    try:
        page.add_init_script(FP_INIT % (langs,))
    except Exception as e:
        log(f"注入初始化脚本失败: {e}")
    try:
        cdp = page.context.new_cdp_session(page)
        cdp.send("Emulation.setTimezoneOverride", {"timezoneId": tz})
        try:
            cdp.send("Emulation.setLocaleOverride", {"locale": locale})
        except Exception:
            cdp.send("Emulation.setLocaleOverride", {"locale": locale.split("-")[0]})
        log(f"指纹: tz={tz} locale={locale}")
    except Exception as e:
        log(f"指纹时区设置跳过: {e}")


def rand_identity(rng=None) -> tuple[str, str, str, str, str]:
    """(first, last, month-name, day, year) — toolkit identity pool."""
    from providers.muse.protocol.constants import BIRTH_MONTHS, FIRST_NAMES, LAST_NAMES

    rnd = rng or random
    first = rnd.choice(FIRST_NAMES)
    last = rnd.choice(LAST_NAMES)
    month = rnd.choice(BIRTH_MONTHS)
    return first, last, month, str(rnd.randint(3, 27)), str(rnd.randint(1988, 2003))


class TempBrowser:
    """One attempt = one temp Chrome profile; always cleaned up on exit.

    Reuses a running CDP endpoint when `ws_or_port` is given (attended debug /
    keep_browser), otherwise launches a fresh profile under PROFILE_ROOT.
    """

    def __init__(self, *, country: str = "hk", keep: bool = False,
                 ws_or_port: str | int = "") -> None:
        self.country = country
        self.keep = keep
        self.ws_or_port = str(ws_or_port or "").strip()
        self.tz, self.locale = GEO.get(country.lower(), GEO["hk"])
        self.port = 0
        self.proc: subprocess.Popen | None = None
        self.profile_dir: Path | None = None
        self.reused = False
        self.started_at = time.time()

    def __enter__(self) -> "TempBrowser":
        if self.ws_or_port:
            self.reused = True
            self.port = int(self.ws_or_port) if self.ws_or_port.isdigit() else 0
            if not self.port or not cdp_alive(self.port):
                raise RuntimeError(f"CDP endpoint not alive: {self.ws_or_port!r}")
            return self
        PROFILE_ROOT.mkdir(parents=True, exist_ok=True)
        tag = time.strftime("%m%d%H%M%S") + f"_{os.getpid()}"
        self.profile_dir = PROFILE_ROOT / f"{self.country}_{tag}"
        self.port = pick_port()
        self.proc = launch(self.profile_dir, self.port, self.locale)
        return self

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def session_tag(self) -> str:
        return f"{os.getpid()}:{self.port}:{int(self.started_at)}"

    def __exit__(self, *exc) -> None:
        if self.reused:
            return
        kill_tree(self.proc, self.profile_dir)
        if self.profile_dir is not None and not self.keep:
            remove_profile(self.profile_dir)
