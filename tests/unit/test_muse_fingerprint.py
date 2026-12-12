"""Unit tests for the muse device-class fingerprint cover."""

from __future__ import annotations

import random
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from providers.muse.protocol.fingerprint import (
    CHROME_MAJOR,
    DEVICE_CLASSES,
    client_hint_brands,
    init_script,
    languages,
    pick_device_class,
    user_agent,
    user_agent_metadata,
)


class TestUiLanguage(unittest.TestCase):
    def test_languages_chain_is_deduped(self) -> None:
        # an English UI locale must not report ["en-US", "en", "en"]
        self.assertEqual(languages("en-US"), ["en-US", "en"])
        self.assertEqual(languages("zh-HK"), ["zh-HK", "zh", "en"])

    def test_ui_locale_is_english_and_region_independent(self) -> None:
        # muse.ai localizes from Accept-Language while every selector/text
        # matcher in this provider is English-only → the UI must stay English
        # for any exit region (see constants.GEO).
        from providers.muse.protocol.constants import GEO, UI_LOCALE

        self.assertTrue(UI_LOCALE.startswith("en"), UI_LOCALE)
        for region, tz in GEO.items():
            self.assertTrue(tz.startswith(("Asia/", "America/", "Europe/")), region)
        self.assertIn("hk", GEO)


class TestDeviceClasses(unittest.TestCase):
    def test_every_class_is_internally_coherent(self) -> None:
        for dev in DEVICE_CLASSES:
            ua = user_agent(dev)
            self.assertIn(dev["ua_os"], ua)
            self.assertIn(f"Chrome/{CHROME_MAJOR}", ua)
            # platform string must agree with the OS the UA claims
            expected = {"Windows": "Win32", "macOS": "MacIntel"}[dev["ua_platform"]]
            self.assertEqual(dev["platform"], expected)
            meta = user_agent_metadata(dev)
            self.assertEqual(meta["platform"], dev["ua_platform"])
            self.assertFalse(meta["mobile"])
            self.assertIn(dev["renderer"], init_script(dev, ["zh-HK", "zh", "en"]))
            self.assertIn(dev["vendor"], init_script(dev, ["zh-HK", "zh", "en"]))

    def test_no_swiftshader_or_linux_ua_leaks(self) -> None:
        for dev in DEVICE_CLASSES:
            ua = user_agent(dev)
            self.assertNotIn("X11", ua)
            self.assertNotIn("Linux", ua)
            self.assertNotIn("SwiftShader", dev["renderer"])

    def test_brands_match_the_real_chromium_binary(self) -> None:
        # The host binary is open-source Chromium: its real low-entropy brands are
        # a GREASE token + "Chromium". Claiming "Google Chrome" from a Chromium
        # build is a UA-CH cross-check tell (probe: Not:A-Brand;v="8",
        # Chromium;v="156").
        brands = [b["brand"] for b in client_hint_brands()]
        self.assertIn("Chromium", brands)
        self.assertIn("Not:A-Brand", brands)
        self.assertNotIn("Google Chrome", brands)
        self.assertNotIn("Not_A Brand", brands)
        meta = user_agent_metadata(DEVICE_CLASSES[0])
        self.assertEqual(meta["brands"], client_hint_brands())
        full = {b["brand"]: b["version"] for b in meta["fullVersionList"]}
        self.assertEqual(full["Chromium"], meta["fullVersion"])
        self.assertEqual(full["Not:A-Brand"], "8.0.0.0")
        self.assertEqual(meta["bitness"], "64")

    def test_pick_is_random_over_class_set(self) -> None:
        rng = random.Random(0)
        seen = {pick_device_class(rng)["name"] for _ in range(12)}
        self.assertGreater(len(seen), 1)
        for name in seen:
            self.assertIn(name, {d["name"] for d in DEVICE_CLASSES})

    def test_init_script_escapes_and_patches_both_webgl_generations(self) -> None:
        js = init_script(DEVICE_CLASSES[0], ["zh-HK"])
        self.assertIn("patchContext(window.WebGLRenderingContext);", js)
        self.assertIn("patchContext(window.WebGL2RenderingContext);", js)
        self.assertIn("0x9245", js)  # UNMASKED_VENDOR_WEBGL
        self.assertIn("0x9246", js)  # UNMASKED_RENDERER_WEBGL

    def test_script_is_a_bare_expression_not_a_statement(self) -> None:
        # page/frame.evaluate() wraps a string in parentheses; a trailing ";" (or
        # any statement form) makes it "((...)();)" → SyntaxError: Unexpected token ')'
        js = init_script(DEVICE_CLASSES[0], ["zh-HK"]).strip()
        self.assertTrue(js.endswith("})()"))
        self.assertFalse(js.endswith(";"))

    def test_generated_js_parses(self) -> None:
        """Guard the generated JS itself: a syntax slip ships silently to Meta.

        The cover is evaluated at runtime, so a stray paren does not fail the
        build — it fails the signup. `node --check` is the cheapest oracle; skip
        when node is absent so the suite stays runnable on bare hosts.
        """
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        for dev in DEVICE_CLASSES:
            with tempfile.TemporaryDirectory() as tmp:
                f = Path(tmp) / "cover.js"
                f.write_text(init_script(dev, ["zh-HK", "zh", "en"]), encoding="utf-8")
                proc = subprocess.run(
                    [node, "--check", str(f)], capture_output=True, text=True
                )
                self.assertEqual(
                    proc.returncode, 0, f"{dev['name']}: {proc.stderr[:400]}"
                )

    def test_init_script_carries_hardware_claims(self) -> None:
        dev = dict(DEVICE_CLASSES[0])
        js = init_script(dev, ["zh-HK"])
        self.assertIn(f"const CORES = {dev['hardware_concurrency']};", js)
        self.assertIn(f"const MEMORY = {dev['device_memory']};", js)
        self.assertIn(f"const PLATFORM = '{dev['platform']}';", js)

    def test_init_script_does_not_fabricate_chrome_runtime(self) -> None:
        # A real open-source Chromium exposes window.chrome with only
        # loadTimes/csi; injecting a fake chrome.runtime contradicts the
        # "Chromium" brand (verified on the host build).
        js = init_script(DEVICE_CLASSES[0], ["en-US"])
        self.assertIn("if (!window.chrome) { window.chrome = {}; }", js)
        # no `window.chrome.runtime = ...` assignment (the comment mentions it)
        self.assertNotIn("window.chrome.runtime =", js)
        self.assertNotIn("engine.runtime", js)

    def test_canvas_noise_is_per_run(self) -> None:
        # identical canvas bytes every run = one device to a site that clusters
        # attempts; the seed must move, and land in the script
        dev = DEVICE_CLASSES[0]
        a = init_script(dev, ["en-US"], noise_seed=7)
        b = init_script(dev, ["en-US"], noise_seed=9)
        self.assertIn("const CANVAS_NOISE = 7;", a)
        self.assertIn("const CANVAS_NOISE = 9;", b)
        self.assertIn("proto.toDataURL = function", a)
        self.assertIn("proto.getImageData = function", a)
        seeds = {init_script(dev, ["en-US"]) for _ in range(6)}
        self.assertGreater(len(seeds), 1)

    def test_full_version_is_a_real_build_not_major_zero(self) -> None:
        # Sec-CH-UA-Full-Version-List carries the build; "154.0.0.0" is a tell
        from providers.muse.protocol.fingerprint import CHROME_FULL_VERSION, user_agent

        meta = user_agent_metadata(DEVICE_CLASSES[0])
        self.assertEqual(meta["fullVersion"], CHROME_FULL_VERSION)
        self.assertNotEqual(CHROME_FULL_VERSION, f"{CHROME_MAJOR}.0.0.0")
        self.assertTrue(CHROME_FULL_VERSION.startswith(f"{CHROME_MAJOR}."))
        # UA stays reduced (major.0.0), CH full version carries the real build
        self.assertIn(f"Chrome/{CHROME_MAJOR}.0.0.0", user_agent(DEVICE_CLASSES[0]))


if __name__ == "__main__":
    unittest.main()
