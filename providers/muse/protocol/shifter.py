"""Shifter free web proxy: URL builder, Turnstile gate, humanized clicking.

Ported from shifter_proxy.py + muse_register.handle_gate. The browser talks to
shifter.io directly; muse rides inside the `/service/` frame, so per-attempt
country isolation is the `country=` query param.
"""

from __future__ import annotations

import json
import random
import time
from typing import Callable
from urllib.parse import quote

from providers.muse.protocol.constants import SHIFTER_BASE


def log_factory(log: Callable[[str], None]) -> Callable[[str], None]:
    return log


def build_url(target: str, country: str) -> str:
    return f"{SHIFTER_BASE}/browse?url={quote(target, safe='')}&country={quote(country)}"


def target_url(target: str, country: str, proxy: str = "") -> str:
    """Direct URL when an upstream egress proxy is set, else the Shifter wrap.

    With a proxy the browser's own exit IP is the target egress, so Shifter's
    `country=` (which never moved the IP anyway) buys nothing and its Turnstile
    gate is one more failure surface.
    """
    return target if proxy else build_url(target, country)


def host_of(url: str) -> str:
    try:
        return url.split("//", 1)[1].split("/", 1)[0]
    except IndexError:
        return ""


def human_click(page, box) -> None:
    """Real mouse-event click with an arced, jittered approach."""
    x = box["x"] + box["width"] * random.uniform(0.35, 0.65)
    y = box["y"] + box["height"] * random.uniform(0.35, 0.65)
    sx, sy = x - random.uniform(120, 260), y - random.uniform(60, 140)
    page.mouse.move(sx, sy)
    steps = random.randint(12, 22)
    for i in range(1, steps + 1):
        t = i / steps
        mx = sx + (x - sx) * t + random.uniform(-3, 3)
        my = sy + (y - sy) * t + random.uniform(-3, 3)
        page.mouse.move(mx, my)
        page.wait_for_timeout(random.randint(6, 18))
    page.wait_for_timeout(random.randint(120, 380))
    page.mouse.down()
    page.wait_for_timeout(random.randint(60, 140))
    page.mouse.up()


CAPTCHA_TEXTS = [
    "Verify you're human", "确认你是真人", "私は人間です", "본인입니다", "사람입니다",
    "Je suis humain", "Ich bin ein Mensch", "Soy humano", "Sono umano",
]

CAPTCHA_JS = """(texts) => {
    const norm = s => (s || '')
        .replace(/[\\u2018\\u2019\\u02BC\\u2032]/g, "'")
        .replace(/\\s+/g, ' ').trim();
    const boxes = [...document.querySelectorAll('input[type="checkbox"],[role="checkbox"]')]
        .filter(e => { const r = e.getBoundingClientRect(); return r.width > 4 && r.height > 4; });
    if (boxes.length) {
        const r = boxes[0].getBoundingClientRect();
        return {x: r.x + r.width / 2, y: r.y + r.height / 2, width: r.width, height: r.height, kind: 'box'};
    }
    const want = texts.map(norm);
    for (const el of document.querySelectorAll('label,div,span,p')) {
        if (!el.childElementCount && want.includes(norm(el.innerText))) {
            const r = el.getBoundingClientRect();
            if (r.width > 4) {
                return {x: r.x - 22, y: r.y + r.height / 2, width: r.width, height: r.height, kind: 'row'};
            }
        }
    }
    for (const el of document.querySelectorAll('label,div,span,p')) {
        const t = norm(el.innerText);
        if (t && want.some(w => t.includes(w))) {
            const r = el.getBoundingClientRect();
            if (r.width > 4 && r.height < 200) {
                return {x: r.x + 20, y: r.y + r.height / 2, width: r.width, height: r.height, kind: 'container'};
            }
        }
    }
    return null;
}"""


TURNSTILE_BOX_JS = """() => {
    // The Turnstile widget renders in a same-page-positioned iframe; its
    // checkbox input is unreachable cross-origin, but the widget container
    // leaves a recognizable footprint: an iframe whose src hosts challenges
    // (cloudflare/turnstile) — click target = its left padding column where
    // the checkbox sits (~28px from the iframe left edge, vertically centered).
    const fr = [...document.querySelectorAll('iframe')].find(f => {
        const src = f.src || '';
        return src.includes('challenges.cloudflare.com') || src.includes('turnstile');
    });
    if (fr) {
        const r = fr.getBoundingClientRect();
        if (r.width > 20 && r.height > 20) {
            return {x: r.x + 28, y: r.y + r.height / 2, width: r.width, height: r.height, kind: 'iframe'};
        }
    }
    return null;
}"""


CAP_WIDGET_JS = """() => {
    // Shifter's Turnstile widget is a shadow-DOM custom element
    // <cap-widget> (260x58); there is no challenges.cloudflare.com iframe in
    // the top document. Click its checkbox column: 14px padding + half of the
    // 25px checkbox = ~30px from the left edge, vertically centered.
    const w = document.querySelector('cap-widget');
    if (!w) return null;
    const r = w.getBoundingClientRect();
    if (r.width < 20 || r.height < 20) return null;
    return {x: r.x + 30, y: r.y + r.height / 2, width: r.width, height: r.height, kind: 'cap-widget'};
}"""


def cmp_visible(page) -> bool:
    """Shifter's cookie-consent backdrop is up (it swallows every click)."""
    try:
        return bool(page.evaluate(
            """() => {
                const b = document.querySelector('#shifter-cmp-backdrop');
                if (!b) return false;
                const s = getComputedStyle(b);
                if (s.display === 'none' || s.visibility === 'hidden') return false;
                const r = b.getBoundingClientRect();
                return r.width > 100 && r.height > 100;
            }"""
        ))
    except Exception:
        return False


def dismiss_cmp(page, log: Callable[[str], None] = lambda _m: None) -> bool:
    """Accept the cookie consent dialog so the verification dialog is clickable."""
    for label in ("全部允许", "允许所选", "拒绝"):
        try:
            btn = page.locator("button", has_text=label).first
            if btn.count() and btn.is_visible():
                btn.click(timeout=5000)
                log(f"已关闭 Cookie 弹层（{label}）")
                return True
        except Exception:
            continue
    # last resort: the X on the CMP card
    try:
        xbtn = page.locator("#shifter-cmp-root [aria-label*='close' i], #shifter-cmp-root button").last
        if xbtn.count() and xbtn.is_visible():
            xbtn.click(timeout=5000)
            log("已关闭 Cookie 弹层（关闭按钮）")
            return True
    except Exception:
        pass
    return False


def try_turnstile_inframe(page, log: Callable[[str], None] = lambda _m: None) -> bool:
    """Click inside the challenges.cloudflare.com iframe via a frame locator.

    Playwright resolves cross-origin frame geometry itself, so this is more
    precise than aiming at the widget rect from outside (the checkbox column
    offset shifts with widget variants). From muse-dream shifter_proxy.
    """
    for f in page.frames:
        if "challenges.cloudflare.com" not in f.url:
            continue
        for sel in ('input[type="checkbox"]', "label", "#challenge-stage", "body"):
            try:
                loc = f.locator(sel).first
                if not loc.count():
                    continue
                rect = loc.bounding_box()
                if not rect or rect.get("width", 0) <= 0:
                    continue
                if sel == "body":
                    # body covers the whole widget; aim at its checkbox column
                    rect = {**rect, "x": rect["x"] + 14, "width": 30}
                human_click(page, rect)
                log(f"已在 Turnstile iframe 内点击: {sel}")
                return True
            except Exception:
                continue
        break
    return False


def captcha_rect(page):
    # 1. Shifter's actual widget: shadow-DOM <cap-widget> (no iframe exists).
    try:
        rect = page.evaluate(CAP_WIDGET_JS)
        if rect:
            return rect
    except Exception:
        pass
    # 2. A real challenges.cloudflare.com iframe, if this page variant has one.
    try:
        rect = page.evaluate(TURNSTILE_BOX_JS)
        if rect:
            return rect
    except Exception:
        pass
    # 3. Text-probe fallback (widget row minus 22px historically aims left of
    #    the label; keep as a last resort only).
    for t in CAPTCHA_TEXTS:
        try:
            loc = page.get_by_text(t, exact=True).first
            if not loc.count():
                continue
            box = loc.bounding_box()
            if box and box.get("width", 0) > 4:
                return {"x": box["x"] - 22, "y": box["y"] + box["height"] / 2,
                        "width": box["width"], "height": box["height"], "kind": "text"}
        except Exception:
            continue
    try:
        return page.evaluate(CAPTCHA_JS, CAPTCHA_TEXTS)
    except Exception:
        return None


def click_captcha(page, rect) -> None:
    x = rect["x"] + random.uniform(-2, 2)
    y = rect["y"] + random.uniform(-2, 2)
    page.mouse.move(x - random.uniform(80, 160), y - random.uniform(40, 90))
    steps = random.randint(10, 18)
    page.mouse.move(x, y, steps=steps)
    page.wait_for_timeout(random.randint(120, 320))
    page.mouse.down()
    page.wait_for_timeout(random.randint(60, 140))
    page.mouse.up()


def turnstile_ready(page) -> bool:
    try:
        return bool(page.evaluate(
            "() => !!document.querySelector('iframe[src*=\"challenges.cloudflare.com\"],"
            " iframe[src*=\"turnstile\"]')"))
    except Exception:
        return False


def wait_captcha_ready(page, timeout: int = 25, min_delay: float = 3.0,
                       log: Callable[[str], None] = lambda _m: None):
    t0 = time.time()
    last = None
    stable = 0
    while time.time() - t0 < timeout:
        if time.time() - t0 < min_delay:
            page.wait_for_timeout(400)
            continue
        rect = captcha_rect(page)
        if rect:
            if last and abs(rect["x"] - last["x"]) < 1 and abs(rect["y"] - last["y"]) < 1:
                stable += 1
            else:
                stable = 0
            last = rect
            if stable >= 2 and (turnstile_ready(page) or stable >= 4):
                log(f"验证框已就绪（稳定 {stable} 次）")
                return rect
        page.wait_for_timeout(500)
    log("WARN: 验证框 25s 内没稳定出现，按当前状态尝试一次")
    return last


def is_blocked(page) -> bool:
    """Turnstile challenge visible (by text or by locatable checkbox)."""
    for sel in ("text=One quick check", "text=Verify you're human", "text=确认你是真人"):
        try:
            loc = page.locator(sel).first
            if loc.count() and loc.is_visible():
                return True
        except Exception:
            continue
    return captcha_rect(page) is not None


def target_loaded(page, host: str) -> bool:
    for f in page.frames:
        if host and host in f.url and "shifter.io" not in f.url:
            return True
    return False


def handle_gate(page, timeout: float = 180.0,
                log: Callable[[str], None] = lambda _m: None) -> bool:
    """Gate loop: click challenges, reload broken proxy pages, wait for muse form.

    Returns True once the muse email form probe (EMAIL_JS via the caller's
    frame check) would pass — i.e. the /service/ frame exists and renders.
    """
    from providers.muse.protocol.constants import EMAIL_JS

    t0 = time.time()
    clicks = 0
    reloads = 0
    cmp_tries = 0
    while time.time() - t0 < timeout:
        f = muse_frame(page)
        if f:
            try:
                if f.evaluate(EMAIL_JS):
                    log(f"登录表单已就绪（{time.time()-t0:.0f}s）")
                    return True
            except Exception:
                pass

        # Cookie consent backdrop sits at z-index 2^31-2 over the whole page
        # and intercepts every mouse event — dismiss it before touching the
        # verification dialog, otherwise all clicks land on the backdrop.
        if cmp_tries < 3 and cmp_visible(page):
            cmp_tries += 1
            dismiss_cmp(page, log)
            page.wait_for_timeout(2000)
            continue

        try:
            body = page.inner_text("body")
        except Exception:
            body = ""
        if "could not be established" in body or "Select Reload" in body:
            if reloads < 3:
                reloads += 1
                btn = page.locator('button[aria-label="重新加载"]').first
                log(f"代理报连接失败，点重新加载 第{reloads}次")
                if btn.count():
                    btn.click()
                page.wait_for_timeout(8000)
                continue

        if is_blocked(page):
            if clicks < 3:
                # 首选：进 challenges.cloudflare.com iframe 内部点 checkbox
                # （cross-origin frame 几何交给 Playwright 解析，比外部取整列
                # 偏移更准）。该页面 variant 不存在 CF iframe 时跳过。
                clicked = turnstile_ready(page) and try_turnstile_inframe(page, log)
                if not clicked:
                    r = captcha_rect(page)
                    if r:
                        log(f"验证框 {r['kind']} {r['x']:.0f},{r['y']:.0f} -> 点一次")
                        click_captcha(page, r)
                clicks += 1
                page.wait_for_timeout(8000)
                continue
            if clicks >= 3:
                log("点了 3 次仍未过")
                return False
        page.wait_for_timeout(1500)
    log(f"守门超时（{timeout:.0f}s）")
    return False


def muse_frame(page):
    """The muse.ai signup funnel root.

    Shifter mode: the muse `/service/` iframe the proxy renders.
    Proxy mode: muse.ai is opened directly and the SPA keeps the top frame on
    `muse.ai/` the whole time (url never changes), so the top frame IS the
    funnel. Never fall back to Shifter's own top document.
    """
    try:
        for f in page.frames:
            if "/service/" in f.url and "muse.ai" in f.url:
                return f
        top = page.url or ""
        if "shifter.io" not in top and "muse.ai" in top:
            return page.main_frame
        return None
    except Exception:
        return None


def get_exit_ip(page) -> dict | None:
    """Egress IP as seen inside the shifter session (same-session ipinfo)."""
    f = muse_frame(page)
    if f is None:
        for cand in page.frames:
            if "/service/" in cand.url:
                f = cand
                break
    if f is None:
        return None
    try:
        raw = f.evaluate(
            """async () => {
                const r = await fetch('https://ipinfo.io/json', {cache: 'no-store'});
                return await r.text();
            }""")
        return json.loads(raw)
    except Exception:
        return None
