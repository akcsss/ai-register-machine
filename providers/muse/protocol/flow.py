"""muse.ai register flow: gate → email → OTP → profile → onboarding → landing.

Ported from muse_register.py (production-tested). Battle rules baked in:

- The final onboarding **Continue must be clicked**, or the server parks the
  account on the waitlist (waitlist != success).
- Inputs are typed with real key events and verified per character; React
  controlled inputs silently reorder fill() writes.
- Birthday combos are read back after picking; Year often snaps back to default.
- Success attribution: landing == "ready" in THIS run + session markers
  (validate_this_run). Historical artifacts never count.
"""

from __future__ import annotations

import json
import os
import random
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from providers.muse.protocol.constants import (
    AGE_VERIFY_JS,
    BIRTHDAY_JS,
    CODE_JS,
    EMAIL_JS,
    GEO,
    LANDING_BLOCKED,
    LANDING_ONBOARDING,
    LANDING_READY,
    LANDING_SETUP,
    LANDING_TIMEOUT_S,
    LANDING_WAITLIST,
    MONTHS,
    MUSE_TARGET,
    PROFILE_JS,
    SHOTS_DIR,
    OUTPUT_DIR,
    OTP_TIMEOUT_S,
    UI_LOCALE,
)
from providers.muse.protocol.browser import (
    TempBrowser,
    apply_fp,
    apply_fp_runtime,
    cdp_alive,
    rand_identity,
)
from providers.muse.protocol.landing import (
    classify_landing,
    ensure_landed,
    finish_onboarding,
    recheck_access,
    refused_reason,
)
from providers.muse.protocol.mailbox import (
    append_ledger,
    fission_local_part,
    mail_domain,
    rand_local_part,
    used_local_parts,
)
from providers.muse.protocol.shifter import (
    get_exit_ip,
    handle_gate,
    muse_frame,
    target_url,
)

LogFn = Callable[[str], None]


def _noop(_msg: str) -> None:
    return None


class MuseFlowError(Exception):
    """Flow failure with a normalize_error_kind-ready kind and step tag."""

    def __init__(self, step: str, message: str, kind: str) -> None:
        super().__init__(message)
        self.step = step
        self.message = message
        self.kind = kind


# ---------------------------------------------------------------- typing helpers

def type_exact(page, loc, target: str, rounds: int = 3,
               log: LogFn = _noop) -> bool:
    """Per-character key events with per-character verification.

    fill() writes get silently reordered by the page's formatting logic; only
    real key events are trusted. Esc + backspace clears IME composition state.
    """
    for r in range(rounds):
        try:
            loc.click()
            page.wait_for_timeout(250)
            page.keyboard.press("Escape")
            page.wait_for_timeout(120)
            page.keyboard.press("Control+A")
            page.keyboard.press("Delete")
            page.wait_for_timeout(120)
            for _ in range(3):
                if loc.input_value() == "":
                    break
                page.keyboard.press("Backspace")
                page.wait_for_timeout(40)
            if loc.input_value() != "":
                try:
                    loc.fill("")
                except Exception:
                    pass
                page.wait_for_timeout(120)
        except Exception:
            pass

        bad = False
        for i, ch in enumerate(target):
            page.keyboard.type(ch, delay=0)
            page.wait_for_timeout(70)
            v = loc.input_value()
            if v != target[: i + 1]:
                log(f"WARN 第{r+1}轮第{i+1}字符后变成 {v!r}")
                bad = True
                break
        if bad:
            page.wait_for_timeout(400)
            continue
        if loc.input_value() == target:
            log(f"逐字校验通过（第{r+1}轮）")
            return True
    return False


def type_slow(page, loc, text: str, tries: int = 3, log: LogFn = _noop) -> bool:
    """Real keyboard input with value verification + native-setter fallback."""
    for attempt in range(tries):
        try:
            # Bounded waits: a submit-on-last-digit field navigates away while
            # we read back, so default 60s locator timeouts would burn minutes
            # on an element that no longer exists (muse_live_us4.log).
            loc.click(timeout=8000)
            page.wait_for_timeout(250)
            page.keyboard.press("Control+A")
            page.keyboard.press("Delete")
            page.wait_for_timeout(150)
            page.keyboard.type(text, delay=random.randint(70, 130))
            page.wait_for_timeout(400)
            got = loc.input_value(timeout=3000)
            if got == text:
                return True
            log(f"WARN 第{attempt+1}次输入不一致: {got!r}")
            try:
                loc.evaluate(
                    """(el, v) => {
                        const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                        setter.call(el, v);
                        el.dispatchEvent(new Event('input', {bubbles: true}));
                        el.dispatchEvent(new Event('change', {bubbles: true}));
                    }""", text)
                page.wait_for_timeout(300)
                if loc.input_value(timeout=3000) == text:
                    log("用 input 事件兜底成功")
                    return True
            except Exception:
                pass
        except Exception as e:
            log(f"输入异常: {e}")
    return False


def _otp_step_advanced(page, timeout_s: float = 10.0) -> bool:
    """True when the code step already advanced to the profile step.

    muse auto-submits the OTP on the 6th digit: on a fast egress the page
    navigates before type_slow's read-back lands, so input_value() times out on
    a detached element even though the OTP was accepted (muse_live_us4.log:
    `[code-form] 就绪（2s）` then a 60s input_value timeout, screenshot shows the
    birthday page). Returns False while the code form is still up.
    """
    try:
        if _find_frame(page.main_frame, lambda fr: bool(fr.evaluate(CODE_JS))):
            return False
    except Exception:
        pass
    deadline = time.time() + timeout_s
    while True:
        for probe in (PROFILE_JS, BIRTHDAY_JS):
            try:
                if _find_frame(page.main_frame, lambda fr, p=probe: bool(fr.evaluate(p))):
                    return True
            except Exception:
                continue
        if time.time() >= deadline:
            return False
        page.wait_for_timeout(500)


def _code_confirm_clickable(frame) -> bool:
    """True when the code step's Confirm actually exists and is enabled.

    Right after the 6th digit the button flips to "Confirming…" (disabled);
    clicking it then is a no-op at best. And once the step advanced, the
    *profile* page carries an enabled "Confirm" too — callers must check
    `_otp_step_advanced` first so this never submits an empty profile.
    """
    try:
        btn = frame.locator('button:has-text("Confirm")').first
        return bool(btn.count()) and btn.is_enabled()
    except Exception:
        return False


def _confirm_code_step(page, frame, log: LogFn = _noop, timeout_s: float = 90.0) -> bool:
    """Survive Meta's transient code-step bounce; True once the step advanced.

    muse auto-submits the OTP on the 6th digit, but Meta can also bounce the
    form back with "We couldn't complete your login. Try again." while keeping
    the code filled (OCR of reg_fail_profile_form.png, muse_live_us6; the
    Confirm button spent ~40s in "Confirming…" before reverting). The flow
    used to sit in wait_profile for 120s and then blame a missing profile
    page. Re-submit at most twice with a settle gap instead.
    """
    retries = 0
    deadline = time.time() + timeout_s
    # Settle first: the click that brought us here may still be in flight; a
    # retry before the server flips the button would double-submit.
    page.wait_for_timeout(1500)
    while time.time() < deadline:
        if _otp_step_advanced(page, timeout_s=0.0):
            return True
        if not _code_confirm_clickable(frame):
            page.wait_for_timeout(1500)
            continue
        if retries >= 2:
            page.wait_for_timeout(1500)
            continue
        retries += 1
        log(f"验证码页仍可提交，重试 Confirm（第{retries}次；Meta 提示 Try again）")
        try:
            frame.locator('button:has-text("Confirm")').first.click(force=True)
        except Exception as e:
            log(f"验证码 Confirm 重试点击失败: {e}")
        page.wait_for_timeout(2500)
    return _otp_step_advanced(page, timeout_s=0.0)


def continue_disabled(frame) -> bool:
    try:
        btn = frame.get_by_role("button", name="Continue", exact=True).first
        if not btn.count():
            return True
        return not btn.is_enabled()
    except Exception:
        return True


def fill_email_until_ready(page, frame, email_addr: str, rounds: int = 6,
                           log: LogFn = _noop) -> bool:
    """Type the email, wait for Continue to enable; retype if the page clears it."""
    inp = frame.locator('input[placeholder*="Mobile number or email"]').first
    for r in range(rounds):
        if not type_exact(page, inp, email_addr, log=log):
            log(f"第{r+1}轮：输入没成功")
            page.wait_for_timeout(1500)
            continue
        for i in range(15):
            if not continue_disabled(frame):
                log(f"Continue 已可用（第{r+1}轮，等待 {i*2}s）")
                return True
            page.wait_for_timeout(2000)
            if inp.input_value() != email_addr:
                log(f"第{r+1}轮：等待期间输入被清空，重填")
                break
        else:
            log(f"第{r+1}轮：等了 30s 仍是禁用")
    return False


def pick_option(page, frame, combo, value: str, scroll: bool = False) -> bool:
    """Open a combobox and click the exact option; scroll virtual lists (Year).

    The click carries a short timeout: when Meta's refusal dialog covers the
    form, the default 30s per click would stall a whole retry loop for minutes.
    """
    try:
        combo.click(timeout=4000)
    except Exception:
        return False
    page.wait_for_timeout(300)

    js = """(v) => {
        const opts = [...document.querySelectorAll('[role="option"],[role="menuitem"],li')];
        const el = opts.find(e => (e.innerText || '').trim() === v);
        if (el) { el.scrollIntoView({block: 'center'}); el.click(); return 'clicked'; }
        const lb = [...document.querySelectorAll('[role="listbox"],div,ul')]
            .find(e => e.scrollHeight > e.clientHeight + 30 && e.querySelector('[role="option"]'));
        if (lb) { lb.scrollTop += Math.max(120, lb.clientHeight * 0.8); return 'scrolled'; }
        return 'none';
    }"""

    rounds = 30 if scroll else 3
    for _ in range(rounds):
        try:
            r = frame.evaluate(js, value)
        except Exception:
            r = "none"
        if r == "clicked":
            page.wait_for_timeout(300)
            return True
        page.wait_for_timeout(200)

    try:
        page.keyboard.type(value, delay=80)
        page.wait_for_timeout(400)
        page.keyboard.press("Enter")
        page.wait_for_timeout(300)
        page.keyboard.press("Escape")
        return True
    except Exception:
        page.keyboard.press("Escape")
        return False


def read_combos(frame) -> list[str | None]:
    return frame.evaluate("""() => ['Month','Day','Year'].map(a => {
        const e = document.querySelector(`[aria-label="${a}"]`);
        return e ? (e.innerText || '').trim() : null;
    })""")


def fill_birthday(page, frame, month: str, day: str, year: str,
                  log: LogFn = _noop) -> bool:
    """Pick the three birthday comboboxes and read them back (3 attempts)."""
    want = {"Month": month, "Day": day, "Year": year}
    for attempt in range(3):
        reason = page_refusal(page)
        if reason:
            raise refusal_error(page, reason)
        for key, idx in (("Month", 0), ("Day", 1), ("Year", 2)):
            combos = frame.locator('[aria-label="Month"], [aria-label="Day"], [aria-label="Year"]')
            if idx < combos.count():
                pick_option(page, frame, combos.nth(idx), want[key], scroll=True)
        page.wait_for_timeout(700)
        got = read_combos(frame)
        log(f"回读 {got} (第{attempt+1}次)")
        if got == [month, day, year]:
            return True
    return False


# Advance button on a split profile step ("Continue"/"Next"/"Confirm"/"Save").
ADVANCE_TXT = re.compile(r"^(continue|next|confirm|save|agree|done)$", re.I)


def click_advance(frame, log: LogFn = _noop) -> str:
    """Click the first visible enabled advance button; return its label."""
    try:
        btns = frame.locator("button, [role=button]")
        n = min(btns.count(), 40)
    except Exception:
        return ""
    for i in range(n):
        b = btns.nth(i)
        try:
            if not b.is_visible() or b.is_disabled():
                continue
            txt = (b.inner_text() or "").strip()
            if not ADVANCE_TXT.match(txt):
                continue
            b.click(timeout=5000)
            log(f"拆分资料页：点 {txt!r}")
            return txt
        except Exception:
            continue
    return ""


def step_controls(frame, limit: int = 10) -> str:
    """Visible inputs + buttons of the current step (diagnostics)."""
    try:
        return frame.evaluate("""(n) => {
            const vis = e => { const r = e.getBoundingClientRect();
                               return r.width > 0 && r.height > 0; };
            const inputs = [...document.querySelectorAll('input')].filter(vis)
                .map(e => (e.getAttribute('aria-label') || e.placeholder || e.type || 'input')
                          + (e.disabled ? '(disabled)' : ''));
            const btns = [...document.querySelectorAll('button')].filter(vis)
                .map(e => ((e.innerText||'').trim().slice(0,18)) + (e.disabled ? '(disabled)' : ''));
            return 'inputs=' + JSON.stringify(inputs.slice(0, n))
                 + ' buttons=' + JSON.stringify(btns.slice(0, n));
        }""", limit)
    except Exception as e:
        return f"<controls err {str(e)[:60]}>"


def wait_profile(page, timeout: float = 120.0, log: LogFn = _noop):
    """Wait for either profile shape: ("name", frame) or ("birthday", frame).

    Meta A/B-splits the profile: some sessions get one page with name +
    birthday ("Finish creating your account"), others get a birthday-only page
    ("What's your birthday?") followed by the name page. Accept both, stay on
    the lookout for the refusal dialog, and dump the controls every 20s so a
    third shape still yields exact evidence.
    """
    t0 = time.time()
    hits: dict[str, int] = {"name": 0, "birthday": 0}
    last_dump = 0.0
    while time.time() - t0 < timeout:
        reason = page_refusal(page)
        if reason:
            raise refusal_error(page, reason)
        if page_age_verify(page):
            raise age_verify_error("profile")
        f = muse_frame(page)
        if f:
            kind = ""
            try:
                if f.evaluate(PROFILE_JS):
                    kind = "name"
                elif f.evaluate(BIRTHDAY_JS):
                    kind = "birthday"
            except Exception:
                kind = ""
            if kind:
                hits[kind] += 1
                if hits[kind] >= 2:
                    log(f"[profile-{kind}] 就绪（{time.time()-t0:.0f}s）")
                    return kind, f
            else:
                hits = {k: 0 for k in hits}
                if time.time() - last_dump > 20:
                    last_dump = time.time()
                    log(f"[profile] 等资料页，当前控件 {step_controls(f)}")
        page.wait_for_timeout(1500)
    if muse_frame(page):
        log(f"[profile] 超时现场控件 {step_controls(muse_frame(page))}")
    raise TimeoutError("[profile-form] 超时未出现")


def page_refusal(page) -> str:
    """Scan the page and every frame for Meta's signup-refusal sentence.

    The refusal is not guaranteed to live in the muse /service/ frame (seen
    missing there during the OTP→profile transition), so scan everything.
    """
    roots = [page]
    try:
        roots.extend(list(page.frames))
    except Exception:
        pass
    for root in roots:
        r = refused_reason(root)
        if r:
            return r
    return ""


def refusal_body(page, limit: int = 240) -> str:
    """Normalized text of the frame that carries the refusal.

    Preferred source is Meta's `role=dialog` modal (that is where the refusal
    sentence lives); falls back to the whole body of the offending frame. Kept
    short: the point is to record *which* refusal wording Meta used, so the
    next run can tell a per-IP daily cap from a domain/device rejection.
    """
    roots = [page]
    try:
        roots.extend(list(page.frames))
    except Exception:
        pass
    for root in roots:
        try:
            if not refused_reason(root):
                continue
        except Exception:
            continue
        txt = ""
        try:
            dlg = root.locator('[role="dialog"]').first
            if dlg.count():
                txt = dlg.inner_text() or ""
        except Exception:
            txt = ""
        if not txt:
            try:
                txt = root.inner_text("body") or ""
            except Exception:
                txt = ""
        txt = " ".join(txt.replace("\u2019", "'").split())
        return txt[:limit]
    return ""


def page_age_verify(page) -> bool:
    """True when Meta's "Confirm your age" identity gate is on screen.

    That page (muse.ai/access/verification) has no skip control — it wants ID
    photos, a credit card, or a linked Instagram/Facebook profile — so no
    amount of clicking finishes the signup. Scanning every frame matches
    `page_refusal`: the gate can render outside the muse /service/ frame.
    """
    roots = [page]
    try:
        roots.extend(list(page.frames))
    except Exception:
        pass
    for root in roots:
        try:
            if root.evaluate(AGE_VERIFY_JS):
                return True
        except Exception:
            continue
    return False


def age_verify_error(step: str = "profile") -> "MuseFlowError":
    """Fail fast, with a greppable message, on Meta's age verification.

    Oracle: muse_live_us5 — birthday Confirm hopped straight to
    /access/verification (name page never appeared); the name fill burned 6×8s
    on a detached frame and surfaced as the misleading "Confirm 未启用".

    Kind stays `provider` (the documented bucket for profile/landing issues);
    normalize_error_kind() downgrades anything unknown to it anyway, and the
    exact wording is what ops needs to grep.
    """
    return MuseFlowError(
        step,
        "Meta 年龄验证网关（Confirm your age：需身份证件/信用卡/社交账号，无法自动通过）",
        "provider",
    )


def refusal_error(page, reason: str = "") -> "MuseFlowError":
    """Refusal error that carries Meta's full dialog wording, not just a marker.

    Which sentence Meta uses is diagnostic: "create a new account right now"
    reads as a temporary/per-IP cap, while "based on the information you
    provided" points at the domain/device/identity signals instead. Recording
    the dialog text lets later runs tell those apart without a re-run.
    """
    reason = reason or page_refusal(page) or "unknown"
    detail = f"Meta 拒绝建号（{reason}）"
    body = refusal_body(page)
    if body and body.lower() not in detail.lower():
        detail += f" — 弹窗原文：{body}"
    return MuseFlowError("landing", detail, "registration_disallowed")


def _find_frame(fr, pred):
    """Depth-first search over child frames (patchright's page.frames list
    misses cross-process OOPIFs, so walk child_frames instead)."""
    try:
        if pred(fr):
            return fr
    except Exception:
        pass
    for child in list(fr.child_frames):
        found = _find_frame(child, pred)
        if found is not None:
            return found
    return None


def _await_checkpoint(page, log: LogFn = _noop, timeout_s: float = 90.0) -> bool:
    """Wait (bounded) until the Meta checkpoint is visible or we're back on muse.

    Returns True when "Confirm you're human" is on screen, False when the
    OIDC round-trip already landed on muse.ai (no checkpoint this time).
    """
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            text = page.evaluate("document.body ? document.body.innerText : ''") or ""
        except Exception:
            text = ""
        if "confirm you" in text.lower():
            log("[muse] 检查点页面已渲染")
            return True
        try:
            url = page.url
        except Exception:
            url = ""
        if "muse.ai" in url and "auth.meta.com" not in url:
            log("[muse] OIDC 已回到 muse.ai，未出现检查点")
            return False
        page.wait_for_timeout(2000)
    log("[muse] 等待检查点超时（视为无检查点）")
    return False


# Checkbox locators tried inside every reCAPTCHA frame. #recaptcha-anchor is
# the canonical one; the others cover layouts where the visible box is wrapped.
_CHECKBOX_SELECTORS = (
    "#recaptcha-anchor",
    ".recaptcha-checkbox",
    "label#recaptcha-anchor-label",
    "div[role=checkbox]",
)


def handle_meta_checkpoint(page, log: LogFn = _noop, timeout_s: float = 120.0) -> bool:
    """Clear Meta's post-signup 'Confirm you're human' checkpoint, bounded.

    Fresh accounts (especially from datacenter egress) get a reCAPTCHA
    checkpoint before the OIDC session completes. Aborting the run on it is
    worse than trying once: we click the checkbox, wait for the token to be
    injected, then click Continue. If Google escalates to the image grid we
    stop and report — solving grids automatically is out of scope.
    Returns True when no checkpoint is present or it was cleared.
    """
    try:
        text = page.evaluate("document.body ? document.body.innerText : ''") or ""
    except Exception:
        return True
    if "confirm you" not in text.lower():
        # one short settle window: the checkpoint can render a few seconds
        # after the profile step even when _await_checkpoint missed it.
        try:
            page.wait_for_timeout(6000)
            text = page.evaluate("document.body ? document.body.innerText : ''") or ""
        except Exception:
            text = ""
        if "confirm you" not in text.lower():
            return True

    log("[muse] 检测到 Meta 检查点（Confirm you're human）")

    def _anchor():
        return _find_frame(page.main_frame,
                           lambda f: "recaptcha/api2/anchor" in f.url)

    def _bframe():
        return _find_frame(page.main_frame,
                           lambda f: "recaptcha/api2/bframe" in f.url)

    def _token() -> str:
        sel = ('(document.querySelector(\'textarea[name="g-recaptcha-response"],'
               ' #g-recaptcha-response\')||{}).value || \'\')')
        for fr in [page.main_frame, _anchor()]:
            if fr is None:
                continue
            try:
                tok = fr.evaluate(sel) or ""
            except Exception:
                tok = ""
            if tok:
                return tok
        return ""

    # The widget is typically already injected on auth.meta.com checkpoints
    # (anchor frame present before any click), while muse-embedded checkpoints
    # need one Continue click to inject it. So this click is best-effort only:
    # a disabled/covered Continue must not abort the run.
    try:
        page.locator("button:has-text('Continue')").first.click(force=True, timeout=3000)
        log("[muse] 已点检查点 Continue（注入 reCAPTCHA 控件）")
    except Exception as exc:
        log(f"[muse] 检查点 Continue 首次点击异常: {type(exc).__name__}（不致命）")

    deadline = time.time() + timeout_s

    # Wait (bounded) for the anchor frame to actually appear.
    anchor = None
    while time.time() < deadline and anchor is None:
        page.wait_for_timeout(1000)
        anchor = _anchor()
    if anchor is None:
        log("[muse] 检查点未注入 reCAPTCHA anchor 帧")
        cdp_shot(page, SHOTS_DIR / "checkpoint_unsolved.png", log=log)
        return False

    # Click the "I'm not a robot" checkbox. The checkbox may live in the
    # anchor frame itself or in a frame nested under it (fbsbx -> anchor);
    # scanning every reCAPTCHA frame covers both. The anchor frame URL shows
    # up before its DOM is loaded, so the scan is retried until the element
    # actually exists — but a successful click happens exactly once (a second
    # click would toggle the box back off).
    def _frame_origin(fr):
        """Absolute page offset of a frame's viewport (sum the iframe chain)."""
        x = y = 0.0
        cur = fr
        while True:
            try:
                fb = cur.frame_element().bounding_box()
            except Exception:
                fb = None
            if not fb:
                break
            x += fb["x"]
            y += fb["y"]
            parent = cur.parent_frame
            if parent is None:
                break
            cur = parent
        return x, y

    def _diag_anchor():
        for fr in list(page.frames):
            try:
                url = fr.url or ""
                txt = (fr.inner_text("body") or "")[:100].replace("\n", " ")
                html = fr.evaluate("document.body ? document.body.innerHTML : ''") or ""
                if "recaptcha" not in url.lower() and "recaptcha" not in html.lower():
                    continue
                counts = {}
                for sel in _CHECKBOX_SELECTORS:
                    try:
                        counts[sel] = fr.locator(sel).count()
                    except Exception:
                        counts[sel] = -1
                log(f"[muse] 诊断帧 {url[:50]} counts={counts} "
                    f"text={txt!r} html={html[:300]!r}")
            except Exception as exc:
                log(f"[muse] 诊断帧异常: {type(exc).__name__}")

    def _click_checkbox() -> str:
        """'clicked' | 'found' | 'absent'.

        'absent' means the reCAPTCHA frame URL exists but the checkbox DOM
        hasn't loaded yet — retry later. 'found' means the element exists but
        both click paths failed — retrying risks toggling, so stop.
        """
        found_any = False
        for fr in list(page.frames):
            try:
                counts = {}
                for sel in _CHECKBOX_SELECTORS:
                    try:
                        counts[sel] = fr.locator(sel).count()
                    except Exception:
                        counts[sel] = -1
                if not any(c > 0 for c in counts.values()):
                    continue
                found_any = True
                log(f"[muse] 勾选框帧 {(fr.url or '')[:50]} counts={counts}")
            except Exception:
                continue
            for sel in _CHECKBOX_SELECTORS:
                try:
                    el = fr.locator(sel).first
                    if el.count() == 0:
                        continue
                except Exception:
                    continue
                try:
                    el.click(force=True, timeout=4000)
                    log(f"[muse] 已点检查点勾选框（{sel}）")
                    return "clicked"
                except Exception as exc:
                    log(f"[muse] 勾选框 force 点击异常（{sel}）: {type(exc).__name__}")
                try:
                    box = el.bounding_box()
                    ox, oy = _frame_origin(fr)
                    if box:
                        page.mouse.click(ox + box["x"] + box["width"] / 2,
                                         oy + box["y"] + box["height"] / 2)
                        log(f"[muse] 已点检查点勾选框（{sel} 坐标兜底）")
                        return "clicked"
                except Exception as exc2:
                    log(f"[muse] 勾选框坐标点击异常（{sel}）: {type(exc2).__name__}")
        return "found" if found_any else "absent"

    attempted = False
    absent_rounds = 0

    while time.time() < deadline:
        page.wait_for_timeout(1500)

        token = _token()
        if token:
            log("[muse] 检查点已通过（token 已填充）")
            try:
                page.locator("button:has-text('Continue')").first.click(force=True, timeout=5000)
                log("[muse] 已点检查点 Continue")
            except Exception as exc:
                log(f"[muse] 检查点 Continue 点击异常: {type(exc).__name__}")
            page.wait_for_timeout(3000)
            return True

        if not attempted:
            res = _click_checkbox()
            if res == "clicked":
                attempted = True
            elif res == "found":
                # Element exists but the click didn't register (disabled/
                # overlay); a second click could toggle the box, so stop.
                attempted = True
                log("[muse] 勾选框已找到但点击未生效，停止重复点击")
            else:
                absent_rounds += 1
                if absent_rounds in (3, 10, 20):
                    _diag_anchor()

        bframe = _bframe()
        if bframe is not None:
            try:
                ct = bframe.evaluate("document.body ? document.body.innerText : ''") or ""
            except Exception:
                ct = ""
            low = ct.lower()
            if any(w in low for w in ("select all", "click verify",
                                      "press and hold", "images with")):
                log(f"[muse] 检查点升级为图像挑战，放弃自动求解（bframe 文本: {ct[:160]!r}）")
                cdp_shot(page, SHOTS_DIR / "checkpoint_image_challenge.png", log=log)
                return False

    log("[muse] 检查点未在时限内通过")
    cdp_shot(page, SHOTS_DIR / "checkpoint_unsolved.png", log=log)
    return False


def frame_dump(page, limit: int = 10) -> str:
    """One-line fingerprint of every frame, for timeout diagnostics."""
    parts = []
    try:
        for fr in list(page.frames)[:limit]:
            try:
                t = (fr.inner_text("body") or "")[:70].replace("\n", " ")
            except Exception:
                t = "<no body>"
            parts.append(f"{fr.url[:55]} :: {t}")
    except Exception:
        pass
    return " | ".join(parts)


def wait_frame(page, js: str, label: str, timeout: float = 180,
               log: LogFn = _noop):
    """Wait until the muse /service/ frame exists and the probe passes twice.

    Meta's "You can't create a new account right now" dialog can land at any
    step (seen at the OTP→profile transition), so every poll also checks for a
    refusal and fails fast instead of burning the full timeout.
    """
    t0 = time.time()
    hits = 0
    while time.time() - t0 < timeout:
        reason = page_refusal(page)
        if reason:
            raise refusal_error(page, reason)
        f = muse_frame(page)
        if f:
            try:
                ok = f.evaluate(js)
            except Exception:
                ok = False
            if ok:
                hits += 1
                if hits >= 2:
                    log(f"[{label}] 就绪（{time.time()-t0:.0f}s）")
                    return f
            else:
                hits = 0
        page.wait_for_timeout(1500)
    log(f"[{label}] 超时现场 frames: {frame_dump(page)}")
    raise TimeoutError(f"[{label}] 超时未出现")


def cdp_shot(page, path, log: LogFn = _noop) -> None:
    """Best-effort screenshot (page.screenshot has a timeout; CDP fallback)."""
    import base64
    from pathlib import Path as _P

    path = _P(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        page.screenshot(path=str(path), timeout=20000, animations="disabled")
        log(f"截图 {path}")
        return
    except Exception as e:
        log(f"page.screenshot 失败 {str(e)[:90]}，改用 CDP")
    try:
        c = page.context.new_cdp_session(page)
        path.write_bytes(base64.b64decode(
            c.send("Page.captureScreenshot", {"format": "png"})["data"]))
        c.detach()
        log(f"截图 {path}")
    except Exception as e:
        log(f"截图失败 {e}")


# ---------------------------------------------------------------- addresses

def mint_address(style: str = "random") -> str:
    """Random alias (default) or fission main style (3 upper + 2 digits)."""
    domain = mail_domain()
    if style == "fission":
        local = fission_local_part(used_local_parts())
    else:
        used = used_local_parts()
        local = rand_local_part()
        for _ in range(50):
            if local.lower() not in used:
                break
            local = rand_local_part()
    return f"{local}@{domain}"


# ---------------------------------------------------------------- flow

@dataclass
class FlowOptions:
    country: str = "hk"
    email_style: str = "random"          # random | fission
    invite_mode: str = ""                # "" | pool | own_code_only
    redeem_code: str = ""                # explicit code to redeem (fission child)
    unique_ip: bool = False              # rotate shifter session until fresh IP
    proxy: str = ""                      # upstream egress (socks5://host:port
                                         # or http://user:pass@gateway:9101)
    keep_browser: bool = False
    ws_or_port: str | int = ""           # reuse an existing CDP endpoint
    otp_timeout_s: float = OTP_TIMEOUT_S
    log: LogFn = field(default_factory=lambda: _noop)


def register_muse_account(
    address: str,
    otp_fn: Callable[[str, float], str],
    opts: FlowOptions,
) -> dict:
    """Run one full registration; returns a raw result dict.

    Raises MuseFlowError on failure. The caller (adapter) maps this to
    RegisterResult and releases the mailbox.
    """
    log = opts.log
    tz = GEO.get(opts.country.lower(), GEO["hk"])
    locale = UI_LOCALE
    proxy = str(opts.proxy or "").strip()
    url = target_url(MUSE_TARGET, opts.country, proxy)
    first, last, month, day, year = rand_identity()
    log(f"本次账号: {address} / {first} {last} / {month} {day}, {year}")
    if proxy:
        from proxy_bridge import proxy_log_label

        log(f"出口: 上游代理 {proxy_log_label(proxy)}（直连 muse.ai，不经 Shifter）")

    with TempBrowser(country=opts.country, keep=opts.keep_browser,
                     ws_or_port=opts.ws_or_port, proxy=proxy) as tb:
        session_tag = tb.session_tag()
        return _run_in_browser(tb, session_tag, address, otp_fn, opts,
                               url, (first, last, month, day, year), tz, locale, log)


def _run_in_browser(tb, session_tag, address, otp_fn, opts, url,
                    identity, tz, locale, log) -> dict:
    first, last, month, day, year = identity
    try:
        from patchright.sync_api import sync_playwright
    except ImportError:
        from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(tb.endpoint)
        ctx = browser.contexts[0]
        direct = bool(str(opts.proxy or "").strip())
        if direct:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
        else:
            page = next((p for p in ctx.pages if "shifter.io" in p.url), None)
            if page is None:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.set_default_timeout(60000)
        cover = None
        if not tb.reused:  # local Chrome: apply fingerprint ourselves
            # MUSE_FP=0 disables the whole cover layer (JS init-script patch +
            # CDP tz/locale/UA overrides) — a control arm for A/B testing the
            # anti-abuse signal. Default on.
            if os.environ.get("MUSE_FP", "1").strip() not in ("0", "false", "False", "off"):
                cover = apply_fp(page, tz, locale, log=log)
            else:
                log("[muse] MUSE_FP=0：跳过指纹覆盖层（对照组）")

        # 1. open the target page (Shifter-wrapped, or muse.ai direct)
        if url not in page.url and (direct or "shifter.io" not in page.url):
            log(f"打开 {url[:80]}…")
            page.goto(url, wait_until="domcontentloaded", timeout=90000)
            page.wait_for_timeout(3000)
        else:
            log(f"沿用当前页面: {page.url[:80]}")
        # The pre-navigation hook never fires on a connect_over_cdp context
        # (see browser.apply_fp_runtime), so re-apply to the loaded document —
        # including any iframe the signup UI lives in.
        if cover:
            apply_fp_runtime(page, cover, log=log)

        # 2. Turnstile gate → muse email form. Direct mode has no gate: muse.ai
        # renders the email form inline in the top frame (probe-verified).
        if not direct:
            if not handle_gate(page, timeout=180.0, log=log):
                cdp_shot(page, SHOTS_DIR / "reg_fail_gate.png", log=log)
                raise MuseFlowError("gate", "没进到登录表单（Turnstile/代理守门失败）", "captcha")

        # 3. record the egress IP (inside the browser session)
        exit_ip = ""
        info = get_exit_ip(page)
        if info and info.get("ip"):
            exit_ip = str(info.get("ip"))
            log(f"出口 IP: {info.get('ip')} / {info.get('city')} / {info.get('org')}")

        if cover:  # the gate may have swapped in a fresh document/frame
            apply_fp_runtime(page, cover, log=log)

        frame = wait_frame(page, EMAIL_JS, "email-form", 60, log=log)

        # 4. fill email; wait until Continue is really enabled
        if not fill_email_until_ready(page, frame, address, log=log):
            cdp_shot(page, SHOTS_DIR / "reg_fail_disabled.png", log=log)
            raise MuseFlowError("email_input", "Continue 一直不可用", "provider")
        submitted = _submit_email(page, frame, log=log)
        if not submitted:
            cdp_shot(page, SHOTS_DIR / "reg_fail_submit.png", log=log)
            raise MuseFlowError("submit", "提交邮箱后没进验证码页", "provider")

        # 5. code form + OTP
        frame = wait_frame(page, CODE_JS, "code-form", 30, log=log)
        try:
            code = otp_fn(address, opts.otp_timeout_s)
        except Exception as e:
            cdp_shot(page, SHOTS_DIR / "reg_fail_otp.png", log=log)
            raise MuseFlowError("otp", f"没收到验证码: {e}", "mail_miss") from e
        # Same three matchers as CODE_JS (aria-label / placeholder / numeric
        # inputMode). The old locator missed the placeholder branch, so direct
        # mode (no Shifter iframe) hit "Locator.input_value: Timeout 60000ms"
        # even though CODE_JS saw the form (muse_live_us3.log).
        cinp = frame.locator(
            'input[aria-label*="code" i], input[placeholder*="code" i], '
            'input[inputmode="numeric"]'
        ).first
        filled = type_slow(page, cinp, code, log=log)
        auto_submitted = False
        if not filled and _otp_step_advanced(page):
            # The 6th digit auto-submits the OTP; on a fast egress the code
            # page is gone before type_slow can read the value back. The
            # advance IS the success proof — and the code-step Confirm must
            # not be clicked now, because the birthday page carries the same
            # "Confirm" label and would submit an unfilled birthday.
            log("验证码已自动提交，页面已进入下一步（填码视为成功）")
            filled = True
            auto_submitted = True
        if not filled:
            # JS fallback with the exact CODE_JS element test: native setter +
            # input/dispatch so React picks it up; keeps one bad DOM from
            # burning repeated locator timeouts.
            log("locator 未填中，JS 兜底注入验证码")
            ok = frame.evaluate(
                """(code) => {
                    const el = [...document.querySelectorAll('input')].find(e =>
                        e.getBoundingClientRect().width > 0 &&
                        (/code/i.test(e.getAttribute('aria-label') || '') ||
                         /code/i.test(e.placeholder || '') ||
                         e.inputMode === 'numeric'));
                    if (!el) return false;
                    const setter = Object.getOwnPropertyDescriptor(
                        window.HTMLInputElement.prototype, 'value').set;
                    setter.call(el, code);
                    el.dispatchEvent(new Event('input', {bubbles: true}));
                    return el.value === code;
                }""",
                code,
            )
            if not ok:
                cdp_shot(page, SHOTS_DIR / "reg_fail_code_input.png", log=log)
                raise MuseFlowError("otp", "验证码输入框 locator 与 JS 兜底都未填中", "provider")
            log(f"JS 兜底已填验证码 {code}")
        elif not auto_submitted:
            log(f"已填验证码 {code} -> {cinp.input_value(timeout=3000)!r}")
        if auto_submitted:
            log("跳过验证码 Confirm（已自动提交）")
        elif _otp_step_advanced(page, timeout_s=0.0):
            log("验证码已自动提交（表单已离开），跳过 Confirm")
        elif _code_confirm_clickable(frame):
            page.wait_for_timeout(800)
            frame.locator('button:has-text("Confirm")').first.click(force=True)
            log("已点 Confirm（验证码）")
        else:
            # The 6th digit already submitted; clicking "Confirming…" is a
            # no-op and the disabled button is not evidence of failure.
            log("验证码 Confirm 已禁用（自动提交/提交中），跳过点击")

        # Meta can bounce the code step back with "Try again" while keeping the
        # code filled — resubmit (bounded) instead of sitting 120s in
        # wait_profile and reporting a missing profile page (muse_live_us6).
        if not _otp_step_advanced(page, timeout_s=0.0):
            if _confirm_code_step(page, frame, log=log):
                log("验证码步骤提交成功（重试后前进）")

        # 6. profile — Meta A/B-splits this into one page (name + birthday) or
        # two (birthday-only → name). wait_profile accepts both shapes.
        try:
            kind, frame = wait_profile(page, 120, log=log)
        except TimeoutError as e:
            cdp_shot(page, SHOTS_DIR / "reg_fail_profile_form.png", log=log)
            raise MuseFlowError("profile", str(e), "provider") from e

        if kind == "birthday":
            if not fill_birthday(page, frame, month, day, year, log=log):
                cdp_shot(page, SHOTS_DIR / "reg_fail_birthday.png", log=log)
                raise MuseFlowError("birthday", "生日三项没选对", "provider")
            if not click_advance(frame, log=log):
                cdp_shot(page, SHOTS_DIR / "reg_fail_birthday_next.png", log=log)
                raise MuseFlowError("birthday", "拆分资料页找不到前进按钮", "provider")
            try:
                kind, frame = wait_profile(page, 120, log=log)
            except TimeoutError as e:
                cdp_shot(page, SHOTS_DIR / "reg_fail_name_form.png", log=log)
                raise MuseFlowError("profile", str(e), "provider") from e

        # Birthday Confirm can skip the name page entirely and land on Meta's
        # age gate; checking here avoids six 8s locator timeouts on a frame
        # that no longer carries any input (muse_live_us5).
        if page_age_verify(page):
            raise age_verify_error("profile")

        type_slow(page, frame.locator('input[aria-label="First name"]').first, first, log=log)
        type_slow(page, frame.locator('input[aria-label="Last name"]').first, last, log=log)

        # the combined shape also carries the birthday comboboxes
        if frame.locator('[aria-label="Month"], [aria-label="Year"]').count() >= 2:
            if not fill_birthday(page, frame, month, day, year, log=log):
                cdp_shot(page, SHOTS_DIR / "reg_fail_birthday.png", log=log)
                raise MuseFlowError("birthday", "生日三项没选对，不点 Confirm", "provider")

        conf = frame.locator('button:has-text("Confirm")').first
        try:
            enabled = conf.is_enabled()
        except Exception:
            enabled = False
        if not enabled:
            if not click_advance(frame, log=log):
                cdp_shot(page, SHOTS_DIR / "reg_fail_profile.png", log=log)
                if page_age_verify(page):
                    # The name step never existed: birthday Confirm hopped to
                    # /access/verification. Report the real gate, not the
                    # misleading missing-button symptom (muse_live_us5).
                    raise age_verify_error("profile")
                raise MuseFlowError("profile", "Confirm 未启用", "provider")
            log("已点前进按钮（资料）")
        else:
            conf.click()
            log("已点 Confirm（资料）")

        # Meta answers a refused signup with a modal dialog ("Something went
        # wrong / You can't create a new account right now") that also covers
        # the button — detect it within seconds instead of burning the landing
        # + recheck timeouts on a page that will never move.
        for _ in range(8):
            page.wait_for_timeout(1000)
            reason = page_refusal(page)
            if reason:
                append_ledger(address, "failed")
                cdp_shot(page, SHOTS_DIR / "reg_fail_refused.png", log=log)
                raise refusal_error(page, reason)
            try:
                if not frame.evaluate(PROFILE_JS):  # profile page gone = accepted
                    break
            except Exception:
                break

        # 7. onboarding tail + Meta checkpoint. The final Continue on the
        # landing page is what triggers Meta's post-signup checkpoint
        # (verified live: sampling before that click reads "no checkpoint",
        # then "Confirm you're human" appears right after the landing Continue
        # is consumed). So drive both in a loop until the landing settles:
        # consume the boarding tail, clear whatever checkpoint it revealed,
        # repeat. Bounded so a stuck page fails instead of spinning.
        for _ in range(4):
            finish_onboarding(page, timeout=90.0, max_clicks=4, log=log)
            state, _txt = classify_landing(page)
            if state in (LANDING_READY, LANDING_WAITLIST, LANDING_SETUP,
                         LANDING_BLOCKED):
                break
            if not handle_meta_checkpoint(page, log=log):
                append_ledger(address, "failed")
                raise MuseFlowError(
                    "checkpoint", "Meta 新号检查点（reCAPTCHA）未通过", "checkpoint_unsolved")
            page.wait_for_timeout(3000)
        ensure_landed(page, timeout=150.0, log=log)
        finish_onboarding(page, timeout=60.0, log=log)

        # 8. landing classification — waitlist != success
        state, page_text = _await_landing(page, opts.country, log=log)
        if state == LANDING_ONBOARDING:
            finish_onboarding(page, timeout=60.0, max_clicks=3, log=log)
            state, page_text = classify_landing(page)
        log(f"落地判定: {state} | 文字: {page_text[:120]}")

        if state == LANDING_WAITLIST:
            append_ledger(address, "waitlist")
            cdp_shot(page, SHOTS_DIR / "landing_waitlist.png", log=log)
            raise MuseFlowError(
                "landing", "进了 waitlist 等候区（不算成功）", "registration_disallowed")
        if state == LANDING_BLOCKED:
            append_ledger(address, "failed")
            cdp_shot(page, SHOTS_DIR / "landing_blocked.png", log=log)
            raise refusal_error(page, "You can't create a new account right now")
        if state != LANDING_READY:
            state2, txt2 = recheck_access(page, opts.country, log=log,
                                          proxy=str(opts.proxy or "").strip())
            if state2 == "login":
                append_ledger(address, "failed")
                raise MuseFlowError("landing", "复核后是登录页 ⇒ 账号未建成", "provider")
            if state2 == LANDING_BLOCKED:
                append_ledger(address, "failed")
                cdp_shot(page, SHOTS_DIR / "landing_blocked.png", log=log)
                raise MuseFlowError(
                    "landing", "复核页仍被拒（You can't create a new account right now）",
                    "registration_disallowed")
            if state2 == LANDING_SETUP:
                # Account exists but the backend never finished provisioning
                # inside the recheck window — not a waitlist, not a success.
                append_ledger(address, "unknown")
                cdp_shot(page, SHOTS_DIR / "landing_setup_timeout.png", log=log)
                raise MuseFlowError(
                    "landing", "账号仍在 provisioning（超过复核窗口）", "provider")
            if state2 not in (LANDING_READY, LANDING_WAITLIST):
                append_ledger(address, "unknown")
                cdp_shot(page, SHOTS_DIR / "landing_unknown.png", log=log)
                raise MuseFlowError("landing", "落地页未知，看截图", "provider")
            if state2 == LANDING_WAITLIST:
                append_ledger(address, "waitlist")
                raise MuseFlowError(
                    "landing", "复核后进 waitlist（不算成功）", "registration_disallowed")
            state, page_text = state2, txt2

        # 9. invite ops (never change the registration outcome)
        inv: dict[str, str] = {}
        if opts.redeem_code or opts.invite_mode:
            fr = muse_frame(page)
            if fr is None:
                log("[invite] 没找到 muse 子框架，跳过")
            else:
                try:
                    from providers.muse.protocol import invite as invite_mod
                    if opts.redeem_code:
                        if not invite_mod.is_live(fr):
                            log("[invite] 账号不是活号，跳过兑换")
                        else:
                            ok, reason = invite_mod.redeem(fr, opts.redeem_code)
                            log(f"[invite] 兑换指定码 {opts.redeem_code}: "
                                f"{'成功' if ok else '失败 ' + str(reason)}")
                            if ok or reason == "already_redeemed":
                                inv["redeemed_with"] = opts.redeem_code
                    elif opts.invite_mode == "own_code_only":
                        own = invite_mod.own_code(fr)
                        log(f"[invite] 只取本号邀请码: {own or '拿不到'}")
                        if own:
                            inv["own_code"] = own
                    else:  # pool
                        inv = invite_mod.run_for_page(fr, address, log)
                except Exception as e:
                    log(f"[invite] 出错（不影响账号）: {e}")

        birthday = f"{year}-{MONTHS.get(month, '00')}-{int(day):02d}"
        append_ledger(address, "ready")
        artifact = _save_artifact(
            address=email_addr_norm(address), first=first, last=last,
            birthday=birthday, otp_code=code, country=opts.country,
            landing=state, page_text=page_text, own_code=inv.get("own_code", ""),
            redeemed_with=inv.get("redeemed_with", ""), exit_ip=exit_ip,
            session_tag=session_tag)
        cdp_shot(page, SHOTS_DIR / "landing_ready.png", log=log)
        log(f"结果: ready，artifact={artifact}")

        return {
            "ok": True,
            "email": email_addr_norm(address),
            "first": first,
            "last": last,
            "birthday": birthday,
            "otp_code": code,
            "country": opts.country,
            "landing": state,
            "page_text": page_text[:120],
            "own_code": inv.get("own_code", ""),
            "redeemed_with": inv.get("redeemed_with", ""),
            "exit_ip": exit_ip,
            "session_tag": session_tag,
            "artifact": str(artifact) if artifact else "",
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        }


def email_addr_norm(address: str) -> str:
    return (address or "").strip().lower()


def _submit_email(page, frame, log: LogFn = _noop) -> bool:
    """Submit the email form: Enter first, then coordinate-click Continue."""
    inp = frame.locator('input[placeholder*="Mobile number or email"]').first
    try:
        inp.press("Enter")
        log("已按回车提交")
        if _code_form_visible(page, 12):
            return True
    except Exception as e:
        log(f"回车失败: {e}")

    btn = frame.get_by_role("button", name="Continue", exact=True).first
    try:
        # Bounded: the default 60s locator timeout burned a full minute on
        # slow tunnel egresses where Enter had already worked and only the
        # form render lagged (muse_live_us7 / muse_live_uk3).
        box = btn.bounding_box(timeout=8000)
        if box:
            log(f"回车没进验证码页，改点按钮 "
                f"({box['x']+box['width']/2:.0f},{box['y']+box['height']/2:.0f})")
            page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        else:
            btn.click(force=True, timeout=8000)
            log("没有坐标，直接 click(force)")
    except Exception as e:
        log(f"点 Continue 失败: {e}")
    return _code_form_visible(page, 12)


def _code_form_visible(page, polls: int) -> bool:
    from providers.muse.protocol.constants import CODE_JS as _CJS

    for _ in range(polls):
        page.wait_for_timeout(1000)
        f = muse_frame(page)
        if f:
            try:
                if f.evaluate(_CJS):
                    return True
            except Exception:
                pass
    return False


def _await_landing(page, country: str, log: LogFn = _noop) -> tuple[str, str]:
    """Poll the landing classification; top up leftover Continue clicks.

    ``setup`` (still provisioning) is a neutral state: keep polling, never
    treat it as terminal — muse's "Setting up Muse / Preparing…" can hold for
    several minutes before the account flips to ready.
    """
    state, page_text = "unknown", ""
    t0 = time.time()
    last_setup_log = 0.0
    while time.time() - t0 < LANDING_TIMEOUT_S:
        state, page_text = classify_landing(page)
        if state == LANDING_ONBOARDING:
            log("落地页还有 Continue 没点，补点")
            finish_onboarding(page, timeout=60.0, max_clicks=3, log=log)
            continue
        if state == LANDING_SETUP:
            now = time.time()
            if now - last_setup_log > 30:
                last_setup_log = now
                log("账号 provisioning 中（Setting up Muse），继续等")
            page.wait_for_timeout(5000)
            continue
        if state in (LANDING_READY, LANDING_WAITLIST, LANDING_BLOCKED):
            break
        page.wait_for_timeout(3000)
    return state, page_text


def _save_artifact(*, address: str, first: str, last: str, birthday: str,
                   otp_code: str, country: str, landing: str, page_text: str,
                   own_code: str, redeemed_with: str, exit_ip: str,
                   session_tag: str):
    """This-run deliverable: one 0600 json per ready account."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    try:
        OUTPUT_DIR.chmod(0o700)
    except Exception:
        pass
    safe = address.replace("@", "_at_").replace("/", "_")
    out = OUTPUT_DIR / f"muse-{safe}-{time.time_ns()}-{uuid.uuid4().hex[:8]}.json"
    payload = {
        "ok": True,
        "provider": "muse",
        "email": address,
        "name": f"{first} {last}",
        "birthday": birthday,
        "otp_code": otp_code,
        "country": country,
        "landing": landing,
        "page_text": page_text[:200],
        "own_code": own_code,
        "redeemed_with": redeemed_with,
        "exit_ip": exit_ip,
        "session_tag": session_tag,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    try:
        fd = os.open(str(out), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
    except Exception:
        return None
    return out


# ---------------------------------------------------------------- this-run gate

def validate_this_run(result) -> bool:
    """Hard rule: ok=True requires this-run markers on the result artifacts.

    - artifacts.session_tag present (this browser session ran)
    - artifacts.email == result.email (identity consistency)
    - artifacts.landing == "ready" (waitlist never counts)
    - secret consistency: own_code on the result iff artifacts carry it
    """
    art = getattr(result, "artifacts", None) or {}
    if not art.get("session_tag"):
        return False
    if art.get("email") != getattr(result, "email", ""):
        return False
    if art.get("landing") != LANDING_READY:
        return False
    if getattr(result, "ok", False) is not True:
        return False
    secret = getattr(result, "secret", "")
    own = art.get("own_code", "")
    if own and secret != own:
        return False
    if not own and secret:
        return False
    return True
