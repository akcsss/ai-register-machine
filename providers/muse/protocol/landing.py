"""Landing page classification + onboarding finish (Continue clicks).

Ported from muse_register.classify_landing / finish_onboarding / ensure_landed.
All DOM helpers are pure functions on Playwright frames/pages — offline-testable.
"""

from __future__ import annotations

import re
import time
from typing import Callable

from providers.muse.protocol.constants import (
    LANDING_LOGIN,
    LANDING_ONBOARDING,
    LANDING_READY,
    LANDING_UNKNOWN,
    LANDING_WAITLIST,
    CONTINUE_TXT,
)
from providers.muse.protocol.shifter import build_url, human_click, muse_frame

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
    if "join the waitlist" in low or "isn't available in your country" in low:
        return LANDING_WAITLIST, txt
    if "log in or create an account" in low or "mobile number or email" in low:
        return LANDING_LOGIN, txt
    if find_continue(f):
        return LANDING_ONBOARDING, txt
    if "access/disclosure" in url or "get started with muse" in low:
        return LANDING_READY, txt
    if "open chat" in low or "new chat" in low or "search chats" in low:
        return LANDING_READY, txt
    return LANDING_UNKNOWN, txt


def recheck_access(page, country: str, timeout: float = 180.0,
                   log: LogFn = _noop) -> tuple[str, str]:
    """When the landing is unclear, go to /access and re-evaluate login state."""
    from providers.muse.protocol.constants import MUSE_ACCESS

    finish_onboarding(page, timeout=45, max_clicks=3, log=log)
    state, txt = classify_landing(page)
    if state in (LANDING_READY, LANDING_WAITLIST):
        log(f"当前页已是 {state}，无需再跳 /access")
        return state, txt
    log("落地未知，复核 /access …")
    try:
        page.goto(build_url(MUSE_ACCESS, country),
                  wait_until="domcontentloaded", timeout=90000)
    except Exception as e:
        log(f"复核跳转失败: {e}")
    state, txt = classify_landing(page)
    if state in (LANDING_READY, LANDING_WAITLIST):
        log(f"复核结果: {state}")
        return state, txt
    from providers.muse.protocol.shifter import handle_gate
    handle_gate(page, timeout=timeout, log=log)
    t0 = time.time()
    while time.time() - t0 < 90:
        state, txt = classify_landing(page)
        if state == LANDING_ONBOARDING:
            log("复核页还有 Continue 没点，补点")
            finish_onboarding(page, timeout=45, max_clicks=3, log=log)
            continue
        if state in (LANDING_READY, LANDING_WAITLIST, LANDING_LOGIN):
            log(f"复核结果: {state}")
            return state, txt
        page.wait_for_timeout(3000)
    return LANDING_UNKNOWN, ""
