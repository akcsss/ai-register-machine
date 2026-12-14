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

from providers.muse.protocol.constants import GEO, PROFILE_ROOT, UI_LOCALE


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


def resolve_egress(proxy: str) -> tuple[str, object | None]:
    """Map a config proxy URL to the Chromium value + optional auth bridge.

    Parametric gateway URLs carry their constraints (and our shared password)
    in `user:pass@host`; Chrome refuses userinfo with
    net::ERR_NO_SUPPORTED_PROXIES. `resolve_browser_proxy` starts a 127.0.0.1
    bridge that re-sends `Proxy-Authorization` upstream, so Chrome only ever
    sees a credential-free local URL. Returns ("", None) when no proxy is set.
    """
    raw = str(proxy or "").strip()
    if not raw:
        return "", None
    from proxy_bridge import resolve_browser_proxy

    return resolve_browser_proxy(raw)


def chrome_argv(chrome: str, profile_dir: Path, port: int, locale: str,
                proxy: str = "") -> list[str]:
    """Chrome argv for one attempt; `proxy` becomes --proxy-server.

    `proxy` is the credential-free value from `resolve_egress` (the local auth
    bridge when the upstream needs credentials).
    """
    # Chrome ≥124 ships a post-quantum hybrid key share (X25519MLKEM768) by
    # default, inflating the ClientHello to ~1.2KB. MTU-limited tunnel bridges
    # (pigeonw / teleapisub) drop that record, so Chrome's TLS dies with
    # ERR_CONNECTION_CLOSED while curl (no PQ share) still answers 200.
    # MUSE_EXTRA_DISABLE_FEATURES lets a probe switch the share off.
    disable_features = ["IsolateOrigins", "site-per-process"]
    extra = os.environ.get("MUSE_EXTRA_DISABLE_FEATURES", "").strip()
    if extra:
        disable_features += [f.strip() for f in extra.split(",") if f.strip()]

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
        f"--disable-features={','.join(disable_features)}",
        # Headless-hosted displays (Xvfb) + VM GPUs often land on Chrome's GPU
        # blocklist → WebGL context fails → Turnstile scores the env as a bot
        # and cycles the checkbox forever. Force software GL + unblock so
        # WebGL reports a renderer.
        "--ignore-gpu-blocklist",
        "--enable-unsafe-swiftshader",
        "--use-gl=angle",
        "--use-angle=swiftshader",
    ]
    if os.geteuid() == 0:
        # root has no setuid sandbox available (crbug.com/638180): without
        # this flag Chrome exits rc=1 immediately ("Running as root without
        # --no-sandbox is not supported") — seen on the UpCloud VM.
        argv.append("--no-sandbox")
    if proxy:
        argv.append(f"--proxy-server={proxy}")
    argv.append("about:blank")
    return argv


def launch(profile_dir: Path, port: int, locale: str,
           proxy: str = "") -> subprocess.Popen:
    """Start Chrome with a fresh user-data-dir + CDP port; wait for readiness."""
    profile_dir.mkdir(parents=True, exist_ok=True)
    chrome = find_chrome()
    argv = chrome_argv(chrome, profile_dir, port, locale, proxy)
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


def apply_fp(page, tz: str, locale: str, log=lambda _m: None,
             device: dict | None = None) -> dict:
    """Give the page one coherent desktop identity: locale, tz, device class.

    A single Linux+Xvfb+SwiftShader signature repeated every attempt is what
    Meta's anti-abuse appears to meter ("You can't create a new account right
    now" after a few accounts). Each attempt now presents one self-consistent
    consumer desktop profile instead — see protocol/fingerprint.py.

    Returns the cover so it can be re-applied after navigation; see
    `apply_fp_runtime` for why a pre-navigation hook is not enough here.
    """
    from providers.muse.protocol.fingerprint import (
        init_script,
        languages,
        pick_device_class,
        user_agent,
        user_agent_metadata,
    )

    dev = device or pick_device_class()
    script = init_script(dev, languages(locale))
    cover = {"device": dev["name"], "script": script}
    try:
        # Best-effort only: patchright routes this through install_inject_route(),
        # which does not exist for a connect_over_cdp context (never fires there).
        page.add_init_script(script)
    except Exception as e:
        log(f"注入初始化脚本失败: {e}")
    try:
        cdp = page.context.new_cdp_session(page)
        cdp.send("Emulation.setTimezoneOverride", {"timezoneId": tz})
        try:
            cdp.send("Emulation.setLocaleOverride", {"locale": locale})
        except Exception:
            cdp.send("Emulation.setLocaleOverride", {"locale": locale.split("-")[0]})
        # UA + Client Hints must move together, otherwise UA-CH cross-checks
        # flag the mismatch (branded Chrome vs Chromium-only brand list is a tell).
        cdp.send(
            "Network.setUserAgentOverride",
            {
                "userAgent": user_agent(dev),
                "acceptLanguage": f"{locale},en",
                "platform": dev["platform"],
                "userAgentMetadata": user_agent_metadata(dev),
            },
        )
        log(f"指纹: tz={tz} locale={locale} device={dev['name']}")
    except Exception as e:
        log(f"指纹时区设置跳过: {e}")
    apply_fp_runtime(page, cover, log=log)
    return cover


def apply_fp_runtime(page, cover: dict, log=lambda _m: None) -> int:
    """Re-apply the device cover to every frame of the *current* document.

    Why this exists: over connect_over_cdp patchright's add_init_script goes
    through install_inject_route(), which only exists for Playwright-owned
    contexts, so the pre-navigation hook silently never fires (verified on
    example.com and muse.ai). A runtime evaluate does stick — and muse.ai keeps
    a single document (its ?aymh_complete= rewrite is a history-API call), so
    this is the path that actually changes what the page can see.

    Call it after every navigation; returns the number of frames patched.
    """
    script = cover.get("script") if isinstance(cover, dict) else ""
    if not script:
        return 0
    patched = 0
    for frame in list(page.frames):
        try:
            frame.evaluate(script)
            patched += 1
        except Exception as e:
            log(f"指纹注入跳过一帧: {e}")
    return patched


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
                 ws_or_port: str | int = "", proxy: str = "") -> None:
        self.country = country
        self.keep = keep
        self.ws_or_port = str(ws_or_port or "").strip()
        self.proxy = str(proxy or "").strip()
        # Chromium reads --proxy-server, so credentials ride a local bridge.
        self.chrome_proxy = ""
        self.bridge: object | None = None
        self.tz = GEO.get(country.lower(), GEO["hk"])
        self.locale = UI_LOCALE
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
        # Start the auth bridge first: Chrome must get a live local proxy.
        self.chrome_proxy, self.bridge = resolve_egress(self.proxy)
        self.proc = launch(self.profile_dir, self.port, self.locale, self.chrome_proxy)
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
        if self.bridge is not None:
            try:
                stop = getattr(self.bridge, "stop", None)
                if callable(stop):
                    stop()
            except Exception:
                pass
            self.bridge = None
        if self.profile_dir is not None and not self.keep:
            remove_profile(self.profile_dir)
