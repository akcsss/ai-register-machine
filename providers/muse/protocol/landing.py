"""Landing page classification + onboarding finish (Continue clicks).

Ported from muse_register.classify_landing / finish_onboarding / ensure_landed.
All DOM helpers are pure functions on Playwright frames/pages — offline-testable.
"""

from __future__ import annotations

import re
import time
from typing import Callable

from providers.muse.protocol.constants import (
    LANDING_BLOCKED,
    LANDING_LOGIN,
    LANDING_ONBOARDING,
    LANDING_READY,
    LANDING_SETUP,
    LANDING_UNKNOWN,
    LANDING_WAITLIST,
    CONTINUE_TXT,
)
from providers.muse.protocol.shifter import (
    captcha_rect,
    click_captcha,
    cmp_visible,
    dismiss_cmp,
    human_click,
    is_blocked,
    muse_frame,
    try_turnstile_inframe,
    turnstile_ready,
)

LogFn = Callable[[str], None]


def _noop(_msg: str) -> None:
    return None


def find_continue(root, offset: tuple[float, float] = (0.0, 0.0)):
    """Find a visible, enabled Continue button in a frame/page.

    Returns (locator, text, box) or None. The box is absolute page coordinates.
    """
    try:
        btns = root.locator('button, [role="button"], a[role="button"], a')
        n = min(btns.count(), 80)
    except Exception:
        return None
    for i in range(n):
        b = btns.nth(i)
        try:
            if not b.is_visible():
                continue
            txt = (b.inner_text() or "").strip()
            if not CONTINUE_TXT.match(txt):
                continue
            if b.is_disabled():
                continue
            box = b.bounding_box()
            if box and box["width"] > 2 and box["height"] > 2:
                return b, txt, {"x": offset[0] + box["x"], "y": offset[1] + box["y"],
                                "width": box["width"], "height": box["height"]}
        except Exception:
            continue
    return None


def _page_sig(page) -> tuple[str, int, int]:
    """Lightweight signature: frame URL + visible text length + Continue count."""
    try:
        f = muse_frame(page)
        url = f.url if f else page.url
    except Exception:
        url = ""
    try:
        root = muse_frame(page) or page
        body = root.locator("body").first
        n = len(body.inner_text(timeout=3000))
    except Exception:
        n = -1
    cnt = 0
    try:
        if find_continue(muse_frame(page) or page):
            cnt = 1
    except Exception:
        cnt = 0
    return (url, n, cnt)


def click_continue(page, loc, txt: str, box: dict, log: LogFn = _noop) -> bool:
    """Click a Continue button once; return whether the page really changed."""
    before = _page_sig(page)
    ok = False
    how = ""
    try:
        loc.scroll_into_view_if_needed(timeout=3000)
    except Exception:
        pass
    try:
        loc.click(force=True, timeout=5000)
        ok = True
        how = "locator"
    except Exception as e:
        log(f"收尾 locator.click 失败 {txt!r}: {str(e)[:90]}")
    if not ok:
        try:
            human_click(page, box)
            ok = True
            how = "坐标"
        except Exception as e:
            log(f"收尾 坐标点击失败 {txt!r}: {str(e)[:90]}")
    page.wait_for_timeout(2500)
    after = _page_sig(page)
    if after != before:
        log(f"收尾 {txt!r} 点击生效（{how}）")
        return True
    log(f"收尾 {txt!r} 点击后页面没变化，换坐标点击重试")
    try:
        human_click(page, box)
    except Exception as e:
        log(f"收尾 二次坐标点击失败 {txt!r}: {str(e)[:90]}")
    page.wait_for_timeout(2500)
    changed = _page_sig(page) != before
    log(f"收尾 {txt!r} 二次点击{'生效' if changed else '仍无效'}")
    return changed


def frame_offset(frame) -> tuple[float, float]:
    """iframe position inside the top page (frame-local + offset = page coords)."""
    try:
        el = frame.frame_element()
        box = el.bounding_box()
        if box:
            return box["x"], box["y"]
    except Exception:
        pass
    return 0.0, 0.0


def finish_onboarding(page, timeout: float = 150.0, max_clicks: int = 8,
                      log: LogFn = _noop) -> int:
    """Click the final Continue until the onboarding page is fully consumed.

    Battle rule: skipping the last Continue parks the account on the waitlist.
    Returns the number of Continue clicks performed.
    """
    t0 = time.time()
    clicks = 0
    quiet = 0
    while time.time() - t0 < timeout and clicks < max_clicks:
        hit = None
        for root, off in ((muse_frame(page), None), (page, (0.0, 0.0))):
            if root is None:
                continue
            if off is None:
                off = frame_offset(root)
            hit = find_continue(root, off)
            if hit:
                break
        if not hit:
            quiet += 1
            if quiet >= 4:  # ~10s with no button = done
                log(f"收尾完成：共点 Continue {clicks} 次（{time.time()-t0:.0f}s）")
                return clicks
            if quiet == 2:
                try:
                    root = muse_frame(page) or page
                    texts = []
                    for el in root.locator("button, [role='button'], a").all()[:10]:
                        try:
                            t = (el.inner_text(timeout=1000) or "").strip().replace("\n", " ")
                            if t:
                                texts.append(t[:20])
                        except Exception:
                            continue
                    if texts:
                        log(f"收尾：当前可见按钮 {texts}")
                except Exception:
                    pass
            page.wait_for_timeout(2500)
            continue
        quiet = 0
        loc, txt, box = hit
        log(f"收尾：点 {txt!r}")
        if click_continue(page, loc, txt, box, log=log):
            clicks += 1
        else:
            clicks += 1
            if clicks >= max_clicks:
                break
        page.wait_for_timeout(1200)
    left = False
    try:
        left = bool(find_continue(muse_frame(page) or page))
    except Exception:
        pass
    if left:
        log("警告：收尾结束但页面上还留着 Continue 没点掉，账号可能仍被判成「等候」")
    log(f"收尾结束：clicks={clicks}，用时 {time.time()-t0:.0f}s")
    return clicks


def body_text(page) -> str:
    try:
        return page.inner_text("body") or ""
    except Exception:
        return ""


def click_back(page) -> bool:
    """Click the browser back button only when it is enabled."""
    btn = page.locator('button[aria-label="后退"]').first
    if not btn.count():
        return False
    try:
        if btn.is_disabled():
            return False
    except Exception:
        pass
    btn.click()
    return True


def ensure_landed(page, timeout: float = 120.0, log: LogFn = _noop) -> bool:
    """Wait for the muse frame to reach disclosure/app; back out of dead OIDC pages."""
    t0 = time.time()
    backs = 0
    while time.time() - t0 < timeout:
        f = muse_frame(page)
        if f and "access/disclosure" in f.url:
            log("已落地 disclosure 页")
            return True

        callback = next((fr for fr in page.frames if "auth.meta.com" in fr.url), None)
        if callback:
            try:
                txt = callback.inner_text("body")
            except Exception:
                txt = ""
            if "something went wrong" in txt.lower() or "Sorry" in txt:
                if backs < 2:
                    log("检测到 OIDC 回调死页面 -> 点返回")
                    if click_back(page):
                        backs += 1
                        page.wait_for_timeout(6000)
                        continue
            else:
                log("OIDC 回调页还在加载，等待")
            page.wait_for_timeout(3000)
            continue

        text = body_text(page)
        if "正在加载您的网站" in text or "正在通过Shifter" in text:
            log("代理正在切换页面，等待")
            page.wait_for_timeout(3000)
            continue

        if f and "muse.ai" in f.url:
            log(f"muse 页面: {f.url[:70]}")
            return True

        if time.time() - t0 > 60 and backs < 2:
            log("状态不明 -> 点一次返回")
            if click_back(page):
                backs += 1
                page.wait_for_timeout(6000)
                continue
        page.wait_for_timeout(3000)
    log("ensure_landed 超时")
    return False


# Meta phrases a refused signup differently per rejection reason (seen live):
#   "You can't create a new account right now."
#   "You aren't able to create an account based on the information you provided."
# Kept as substrings of the normalized (curly apostrophes -> ') body text.
REFUSAL_MARKERS = (
    "create a new account right now",
    "able to create an account",     # aren't/not able to create an account
    "unable to create an account",
    "cannot create an account",
    "can't create an account",
)


def refused_reason(root) -> str:
    """Signup refused outright? Returns the matched marker, else "".

    Meta answers a rejected signup with a modal dialog that also covers the
    Confirm button. Seen on the profile page right after Confirm when one exit
    IP has minted too many accounts that day, and at the OTP→profile step.
    The wording varies, so match a small marker set rather than one sentence.
    """
    try:
        txt = root.inner_text("body") or ""
    except Exception:
        return ""
    low = " ".join(txt.replace("\u2019", "'").lower().split())
    for m in REFUSAL_MARKERS:
        if m in low:
            return m
    return ""


def classify_landing(page) -> tuple[str, str]:
    """Inspect the muse frame: ready / waitlist / login / onboarding / unknown.

    Battle rule: waitlist != success. onboarding means a Continue remains.
    """
    f = muse_frame(page)
    if not f:
        return LANDING_UNKNOWN, ""
    try:
        txt = re.sub(r"\s+", " ", f.inner_text("body"))
    except Exception:
        txt = ""
    url = f.url
    low = txt.lower()
    if refused_reason(f):
        return LANDING_BLOCKED, txt
    if "join the waitlist" in low or "isn't available in your country" in low:
        return LANDING_WAITLIST, txt
    if "log in or create an account" in low or "mobile number or email" in low:
        return LANDING_LOGIN, txt
    # Account exists and is being provisioned ("Setting up Muse / Preparing…
    # This may take a few minutes"). Neutral: neither fail nor click.
    if ("setting up muse" in low or "preparing" in low
            or "this may take a few minutes" in low):
        return LANDING_SETUP, txt
    if find_continue(f):
        return LANDING_ONBOARDING, txt
    if "access/disclosure" in url or "get started with muse" in low:
        return LANDING_READY, txt
    if "open chat" in low or "new chat" in low or "search chats" in low:
        return LANDING_READY, txt
    return LANDING_UNKNOWN, txt


def pass_gate(page, timeout: float = 120.0, log: LogFn = _noop) -> bool:
    """Clear the Shifter gate (cookie CMP + captcha) without waiting for a form.

    Signup uses ``handle_gate()``, which waits for the email form. The
    ``/access`` recheck has no form (the account is already logged in), so
    waiting for EMAIL_JS there burns the whole timeout. This variant returns
    as soon as the muse frame renders real content.
    """
    t0 = time.time()
    clicks = 0
    cmp_tries = 0
    while time.time() - t0 < timeout:
        f = muse_frame(page)
        if f:
            try:
                txt = f.inner_text("body")
            except Exception:
                txt = ""
            txt = (txt or "").strip()
            if txt and "正在加载您的网站" not in txt and "正在通过Shifter" not in txt:
                return True
        if cmp_tries < 3 and cmp_visible(page):
            cmp_tries += 1
            dismiss_cmp(page, log)
            page.wait_for_timeout(2000)
            continue
        if is_blocked(page) and clicks < 3:
            clicked = turnstile_ready(page) and try_turnstile_inframe(page, log)
            if not clicked:
                r = captcha_rect(page)
                if r:
                    log(f"验证框 {r['kind']} {r['x']:.0f},{r['y']:.0f} -> 点一次")
                    click_captcha(page, r)
            clicks += 1
            page.wait_for_timeout(8000)
            continue
        page.wait_for_timeout(1500)
    return False


def recheck_access(page, country: str, timeout: float = 180.0,
                   log: LogFn = _noop, proxy: str = "") -> tuple[str, str]:
    """When the landing is unclear, go to /access and re-evaluate login state.

    `proxy` set = direct mode: the browser is already on the target egress, so
    /access is opened plainly and there is no Shifter gate to clear.
    """
    from providers.muse.protocol.constants import MUSE_ACCESS
    from providers.muse.protocol.shifter import target_url

    finish_onboarding(page, timeout=45, max_clicks=3, log=log)
    state, txt = classify_landing(page)
    if state in (LANDING_READY, LANDING_WAITLIST, LANDING_SETUP, LANDING_BLOCKED):
        log(f"当前页已是 {state}，无需再跳 /access")
        return state, txt
    log("落地未知，复核 /access …")
    try:
        page.goto(target_url(MUSE_ACCESS, country, proxy),
                  wait_until="domcontentloaded", timeout=90000)
    except Exception as e:
        log(f"复核跳转失败: {e}")
    state, txt = classify_landing(page)
    if state in (LANDING_READY, LANDING_WAITLIST):
        log(f"复核结果: {state}")
        return state, txt
    # New proxy session: clear its own CMP + captcha, but don't wait for a
    # form that this page will never show.
    if not proxy:
        pass_gate(page, timeout=min(timeout, 120.0), log=log)
    deadline = time.time() + 300.0  # provisioning can take a few minutes
    while time.time() < deadline:
        state, txt = classify_landing(page)
        if state == LANDING_ONBOARDING:
            log("复核页还有 Continue 没点，补点")
            finish_onboarding(page, timeout=45, max_clicks=3, log=log)
            continue
        if state == LANDING_SETUP:
            log("复核页显示账号 provisioning 中，继续等")
            page.wait_for_timeout(5000)
            continue
        if state in (LANDING_READY, LANDING_WAITLIST, LANDING_LOGIN, LANDING_BLOCKED):
            log(f"复核结果: {state}")
            return state, txt
        page.wait_for_timeout(3000)
    return LANDING_UNKNOWN, ""
