"""Coherent per-run desktop device class for muse signups.

muse.ai is a Meta property, and Meta fingerprints aggressively. Under Xvfb this
browser is an unmistakeable automation box:

    ua        Mozilla/5.0 (X11; Linux x86_64) ...          (Xvfb host)
    webgl     ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (Subzero) ...))
    screen    1280x1024 @1x                                (Xvfb default)
    languages [en-US, en]  vs  locale zh-HK                (incoherent)

Presenting the same signature every run is how a per-device velocity limit turns
into "You can't create a new account right now" after a few accounts. This module
hands the browser a *complete, self-consistent* consumer-desktop identity per
attempt: UA string, Client Hints metadata, platform, GPU vendor/renderer pair,
core count and memory — all agreeing with each other.

Screen geometry is NOT overridden here: it belongs to the real X11 screen and
the window size (see `MUSE_WINDOW_SIZE` / the xvfb-run screen), so click
coordinates keep mapping 1:1. Every class therefore targets one common geometry
(1920x1080); the launcher must start Xvfb with that screen (the muse runner
scripts do) — a 1280x1024 Xvfb screen would leave a 1920-wide window clipped and
incoherent with the profile.
"""

from __future__ import annotations

import os
import random
from typing import Any

# The Chromium build on the host; UA / Client Hints must agree with it.
# UA strings are reduced to the major ("Chrome/154.0.0.0"), but Sec-CH-UA-Full-
# Version-List carries the *real* build — reporting "154.0.0.0" there is a
# cross-check tell. Keep this in sync with `chromium --version` on the host;
# MUSE_CHROME_VERSION overrides for a different build. The major is derived from
# that build (a host with 156.x must not claim brands 154 while its full version
# list says 156 — that is the same cross-check tell in the other direction).
CHROME_FULL_VERSION = os.environ.get("MUSE_CHROME_VERSION", "").strip() or "154.0.8037.57"
CHROME_MAJOR = CHROME_FULL_VERSION.split(".")[0] or "154"

DEVICE_CLASSES: tuple[dict[str, Any], ...] = (
    {
        "name": "win-intel-uhd630",
        "ua_platform": "Windows",
        "platform": "Win32",
        "ua_os": "Windows NT 10.0; Win64; x64",
        "vendor": "Google Inc. (Intel)",
        "renderer": (
            "ANGLE (Intel, Intel(R) UHD Graphics 630 (0x00003E92) "
            "Direct3D11 vs_5_0 ps_5_0, D3D11)"
        ),
        "hardware_concurrency": 8,
        "device_memory": 8,
        "screen": (1920, 1080),
    },
    {
        "name": "win-nvidia-gtx1660",
        "ua_platform": "Windows",
        "platform": "Win32",
        "ua_os": "Windows NT 10.0; Win64; x64",
        "vendor": "Google Inc. (NVIDIA)",
        "renderer": (
            "ANGLE (NVIDIA, NVIDIA GeForce GTX 1660 SUPER (0x00001F82) "
            "Direct3D11 vs_5_0 ps_5_0, D3D11)"
        ),
        "hardware_concurrency": 12,
        "device_memory": 8,
        "screen": (1920, 1080),
    },
    {
        "name": "win-amd-rx6600",
        "ua_platform": "Windows",
        "platform": "Win32",
        "ua_os": "Windows NT 10.0; Win64; x64",
        "vendor": "Google Inc. (AMD)",
        "renderer": (
            "ANGLE (AMD, AMD Radeon RX 6600 (0x000073FF) "
            "Direct3D11 vs_5_0 ps_5_0, D3D11)"
        ),
        "hardware_concurrency": 16,
        "device_memory": 8,
        "screen": (1920, 1080),
    },
    {
        "name": "mac-m1",
        "ua_platform": "macOS",
        "platform": "MacIntel",
        "ua_os": "Macintosh; Intel Mac OS X 10_15_7",
        "vendor": "Google Inc. (Apple)",
        "renderer": "ANGLE (Apple, ANGLE Metal Renderer: Apple M1, Unspecified Version)",
        "hardware_concurrency": 8,
        "device_memory": 8,
        "screen": (1920, 1080),
    },
)


def pick_device_class(rng: random.Random | None = None) -> dict[str, Any]:
    rnd = rng or random
    return dict(rnd.choice(DEVICE_CLASSES))


def languages(locale: str) -> list[str]:
    """navigator.languages chain for a locale, base language and English.

    Deduped: an English UI locale ("en-US") would otherwise report
    ["en-US", "en", "en"] — a duplicate no real browser ships.
    """
    return list(dict.fromkeys([locale, locale.split("-")[0], "en"]))


def user_agent(device: dict[str, Any]) -> str:
    # Chrome froze the UA at major.0.0.0 (UA reduction); the real build only
    # travels in Sec-CH-UA-Full-Version-List (see user_agent_metadata).
    return (
        "Mozilla/5.0 ({ua_os}) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/{ver}.0.0.0 Safari/537.36".format(ua_os=device["ua_os"], ver=CHROME_MAJOR)
    )


def client_hint_brands() -> list[dict[str, str]]:
    """Sec-CH-UA brands of the browser that actually runs here.

    The host binary is open-source **Chromium** (playwright/patchright ship
    Chromium builds, not Google-branded Chrome). Its real low-entropy brands are
    two entries — a GREASE token and "Chromium" — and *never* "Google Chrome"
    (verified on this build: `Not:A-Brand;v="8"`, `Chromium;v="156"`).

    Claiming a "Google Chrome" brand from a Chromium binary is exactly the
    UA-CH cross-check tell the cover exists to eliminate: the browser's own
    Sec-CH-UA-Full-Version-List would contradict the brand list we inject. The
    one successful signup (2026-12-12) predates this override; every refused
    attempt since carried the fabricated Google-branded list on every device
    class and exit.
    """
    return [
        {"brand": "Not:A-Brand", "version": "8"},
        {"brand": "Chromium", "version": CHROME_MAJOR},
    ]


def user_agent_metadata(device: dict[str, Any]) -> dict[str, Any]:
    """CH metadata: real Chromium brand set + a coherent desktop OS claim."""
    return {
        "brands": client_hint_brands(),
        "fullVersionList": [
            {"brand": "Not:A-Brand", "version": "8.0.0.0"},
            {"brand": "Chromium", "version": CHROME_FULL_VERSION},
        ],
        "fullVersion": CHROME_FULL_VERSION,
        "platform": device["ua_platform"],
        "platformVersion": "15.0.0" if device["ua_platform"] == "Windows" else "13.4.0",
        "architecture": "x86",
        "bitness": "64",
        "wow64": False,
        "model": "",
        "mobile": False,
    }


def init_script(device: dict[str, Any], langs: list[str],
                noise_seed: int | None = None) -> str:
    """JS injected before the first frame: make every hardware probe agree.

    `noise_seed` perturbs the canvas readback by ±1 on one channel of one pixel.
    Canvas bytes are otherwise *identical* every run on the same machine (same
    fonts, same rasterizer), which lets a site cluster all attempts as one
    device — the likely mechanism behind Meta's "You can't create a new account
    right now" (the message tracks a device/session cluster, not an IP: it
    persisted across every fresh HK exit, email domain and device class).
    """
    vendor = device["vendor"].replace("\\", "\\\\").replace("'", "\\'")
    renderer = device["renderer"].replace("\\", "\\\\").replace("'", "\\'")
    langs_js = "[%s]" % ", ".join("'%s'" % str(x).replace("'", "\\'") for x in langs)
    seed = random.randint(1, 255) if noise_seed is None else int(noise_seed)
    return (
        """
(() => {
  const LANGUAGES = %(langs)s;
  const UNMASKED_VENDOR = '%(vendor)s';
  const UNMASKED_RENDERER = '%(renderer)s';
  const CORES = %(cores)d;
  const MEMORY = %(memory)d;
  const PLATFORM = '%(platform)s';
  const CANVAS_NOISE = %(noise)d;

  const define = (obj, prop, value) => {
    try { Object.defineProperty(obj, prop, {get: () => value, configurable: true}); }
    catch (e) {}
  };

  define(navigator, 'webdriver', undefined);
  define(navigator, 'languages', LANGUAGES);
  define(navigator, 'platform', PLATFORM);
  define(navigator, 'hardwareConcurrency', CORES);
  define(navigator, 'deviceMemory', MEMORY);

  // Open-source Chromium exposes window.chrome with only loadTimes/csi and NO
  // chrome.runtime (verified on this build). Faking runtime contradicts the
  // "Chromium" brand in Sec-CH-UA — the same class of tell as claiming a
  // Google-branded browser. Only ensure the chrome object itself exists.
  if (!window.chrome) { window.chrome = {}; }

  // SwiftShader under Xvfb is the loudest bot tell: report the device's own GPU.
  // Patch WebGL1 *and* WebGL2 — modern Chrome hands back a WebGL2 context for
  // a bare getContext('webgl') request, so WebGL1-only spoofs are dead code.
  const patchContext = (Ctor) => {
    if (!Ctor || !Ctor.prototype || !Ctor.prototype.getParameter) { return; }
    const original = Ctor.prototype.getParameter;
    Ctor.prototype.getParameter = function (parameter) {
      if (parameter === 0x9245) { return UNMASKED_VENDOR; }    // UNMASKED_VENDOR_WEBGL
      if (parameter === 0x9246) { return UNMASKED_RENDERER; }  // UNMASKED_RENDERER_WEBGL
      return original.apply(this, arguments);
    };
  };
  patchContext(window.WebGLRenderingContext);
  patchContext(window.WebGL2RenderingContext);

  // Canvas hash: deterministic per (machine, fonts), so every run from one box
  // reads back identical bytes. Nudge one channel of one pixel by the per-run
  // seed, once per canvas, so successive attempts are not one device.
  const touched = new WeakSet();
  const nudge = (data) => {
    try {
      if (data && data.length >= 4) { data[0] = (data[0] + CANVAS_NOISE) & 0xFF; }
    } catch (e) {}
    return data;
  };
  const proto = window.HTMLCanvasElement && window.HTMLCanvasElement.prototype;
  if (proto && proto.getImageData) {
    const origGet = proto.getImageData;
    proto.getImageData = function (x, y, w, h) {
      const data = origGet.apply(this, arguments);
      if (!touched.has(this)) {
        touched.add(this);
        nudge(data && data.data);
      }
      return data;
    };
  }
  if (proto && proto.toDataURL) {
    const origUrl = proto.toDataURL;
    proto.toDataURL = function () {
      if (!touched.has(this)) {
        touched.add(this);
        try {
          const ctx = this.getContext && this.getContext('2d');
          if (ctx && this.width && this.height) {
            ctx.putImageData(nudge(ctx.getImageData(0, 0, 1, 1)), 0, 0);
          }
        } catch (e) {}
      }
      return origUrl.apply(this, arguments);
    };
  }
})()
"""
        % {
            "langs": langs_js,
            "vendor": vendor,
            "renderer": renderer,
            "noise": seed,
            "cores": int(device["hardware_concurrency"]),
            "memory": int(device["device_memory"]),
            "platform": str(device["platform"]).replace("'", "\\'"),
        }
    )
