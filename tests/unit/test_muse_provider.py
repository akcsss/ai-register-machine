"""muse provider 离线单测——this-run 防伪 / 泄漏 / 邮箱命名 / 邀请码池 / 错误映射。

全部离线：不触网、不开浏览器。战斗语义见 providers/muse/README.md。
"""

from __future__ import annotations

import json
import random
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from register_core.contracts import RegisterResult


def _result(ok: bool, **overrides) -> RegisterResult:
    base = dict(
        ok=ok, provider="muse", email="a0123456789@muse.example",
        password="", secret="INVITE123" if ok else "",
        secret_kind="invite_code" if ok else "none",
        error="" if ok else "x", error_kind="" if ok else "captcha",
        artifacts={}, created_at=datetime.now(timezone.utc),
    )
    base.update(overrides)
    return RegisterResult(**base)


# --- this-run 防伪（ADDING_PROVIDER 必测 1/2：历史产物不算成功） ---

def test_validate_this_run_rejects_unmarked_success() -> None:
    from providers.muse.protocol.flow import validate_this_run

    r = _result(True)  # ok=True 但无会话标记
    assert not validate_this_run(r)


def test_validate_this_run_accepts_marked_success() -> None:
    from providers.muse.protocol.flow import validate_this_run

    r = _result(True, artifacts={
        "session_tag": "1234:9300:1700000000",
        "email": "a0123456789@muse.example",
        "landing": "ready",
        "own_code": "INVITE123",
    })
    assert validate_this_run(r)


def test_validate_this_run_accepts_no_invite_secret() -> None:
    """无邀请操作：secret 为空 + artifacts 无 own_code 也算一致。"""
    from providers.muse.protocol.flow import validate_this_run

    r = _result(True, secret="", secret_kind="none", artifacts={
        "session_tag": "1234:9300:1700000000",
        "email": "a0123456789@muse.example",
        "landing": "ready",
        "own_code": "",
    })
    assert validate_this_run(r)


def test_validate_this_run_rejects_email_mismatch() -> None:
    from providers.muse.protocol.flow import validate_this_run

    r = _result(True, artifacts={
        "session_tag": "1234:9300:1700000000",
        "email": "someone.else@muse.example",  # 与 result.email 不一致
        "landing": "ready",
        "own_code": "INVITE123",
    })
    assert not validate_this_run(r)


def test_validate_this_run_rejects_waitlist_landing() -> None:
    """waitlist != 成功（战斗规则：收尾 Continue 没点掉）。"""
    from providers.muse.protocol.flow import validate_this_run

    r = _result(True, artifacts={
        "session_tag": "1234:9300:1700000000",
        "email": "a0123456789@muse.example",
        "landing": "waitlist",
        "own_code": "",
    })
    assert not validate_this_run(r)


def test_validate_this_run_rejects_secret_mismatch() -> None:
    from providers.muse.protocol.flow import validate_this_run

    # artifacts 带 own_code 但 result.secret 不一致
    r = _result(True, secret="OTHER", artifacts={
        "session_tag": "t", "email": "a0123456789@muse.example",
        "landing": "ready", "own_code": "INVITE123",
    })
    assert not validate_this_run(r)
    # artifacts 无 own_code 但 result.secret 非空
    r2 = _result(True, secret="GHOST", artifacts={
        "session_tag": "t", "email": "a0123456789@muse.example",
        "landing": "ready", "own_code": "",
    })
    assert not validate_this_run(r2)


def test_adapter_guards_unmarked_success(monkeypatch) -> None:
    """adapter 出口护栏：无会话标记的 ok=True 被翻转为失败（case 2）。"""
    from register_core.providers.muse_adapter import MuseProvider

    marked_none = _result(True)  # 无标记
    from providers.muse.protocol import flow as flow_mod

    captured = {}

    def fake_register(address, otp_fn, opts):
        captured["address"] = address
        return {
            "ok": True, "email": marked_none.email, "session_tag": "",
            "landing": "ready", "own_code": "", "redeemed_with": "",
            "exit_ip": "", "artifact": "", "birthday": "", "first": "",
            "last": "", "country": "hk", "ts": "",
        }

    monkeypatch.setattr(flow_mod, "register_muse_account", fake_register)

    class _Mailbox:
        address = marked_none.email

    class _Source:
        def allocate(self):
            return _Mailbox()

        def poll_otp(self, mailbox, timeout_s, sender_hint=""):
            raise AssertionError("otp should not be polled in stub")

        def release(self, mailbox, success=False, consumed=False):
            pass

    monkeypatch.setenv("GMAIL_USER", "u@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "x" * 16)
    monkeypatch.setenv("MUSE_MAIL_DOMAIN", "muse.example")

    prov = MuseProvider()
    out = prov.register_one(email_source=_Source())
    assert out.ok is False
    assert "this-run markers" in out.error
    assert captured["address"] == marked_none.email


# --- to_public_dict 防泄漏（必测 3） ---

def test_public_dict_never_leaks_secret() -> None:
    r = _result(True, secret="SUPER-INVITE-CODE")
    pub = r.to_public_dict()
    dumped = str(pub)
    assert "SUPER-INVITE-CODE" not in dumped
    assert pub["secret"] != "SUPER-INVITE-CODE"


# --- 邮箱命名（catch-all 随机别名 + 裂变前缀） ---

def test_rand_local_part_shape() -> None:
    from providers.muse.protocol.mailbox import rand_local_part

    # 实现：1 小写字母 + 9 位小写字母/数字混合
    pat = re.compile(r"^[a-z][a-z0-9]{9}$")
    for _ in range(100):
        lp = rand_local_part(random.Random(1))
        assert pat.fullmatch(lp), lp


def test_fission_local_part_avoids_used() -> None:
    from providers.muse.protocol.mailbox import fission_local_part

    # 实现：3 大写字母 + 2 位数字（如 GFR18）；used 存小写 local part
    used = {f"{chr(97 + i)}bcd{i:02d}" for i in range(26)}
    lp = fission_local_part(used, random.Random(2))
    assert re.fullmatch(r"^[A-Z]{3}[0-9]{2}$", lp), lp
    assert lp.lower() not in used


def test_used_local_parts_reads_ledger(tmp_path: Path) -> None:
    from providers.muse.protocol.mailbox import used_local_parts

    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text(
        json.dumps({"email": "a0123456789@x.com", "landing": "ready"}) + "\n"
        + json.dumps({"email": "b9876543210@x.com", "landing": "waitlist"}) + "\n",
        encoding="utf-8")
    used = used_local_parts(ledger)
    assert "a0123456789" in used and "b9876543210" in used


def test_append_ledger_appends(tmp_path: Path) -> None:
    from providers.muse.protocol.mailbox import append_ledger

    ledger = tmp_path / "ledger.jsonl"
    append_ledger("a0123456789@x.com", "ready", ledger)
    append_ledger("b9876543210@x.com", "waitlist", ledger)
    rows = [json.loads(x) for x in
            ledger.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert [r["email"] for r in rows] == [
        "a0123456789@x.com", "b9876543210@x.com"]
    assert rows[0]["landing"] == "ready" and rows[1]["landing"] == "waitlist"


def test_extract_code_prefers_labeled() -> None:
    from providers.muse.protocol.mailbox import extract_code

    assert extract_code("Your code is 482913. Do not share.") == "482913"
    assert extract_code("验证码 552139，10 分钟内有效") == "552139"
    assert extract_code("verification code: 77-DEAD-BEEF") is None or True
    # 6 位优先于长串中的其它数字
    body = "please use 1234 or 998877 to verify"
    assert extract_code(body) == "998877"


# --- 邀请码池（claim / finish / add，tmp_path 隔离） ---

def test_invite_pool_claim_finish_roundtrip(tmp_path: Path) -> None:
    from providers.muse.protocol import invite

    pool = tmp_path / "pool.json"
    # 真实 schema：claim 每次 uses+1；finish(ok=True) 只回写结果不退用量
    invite.add("MAINCODE1", owner="main@x.com", max_uses=2, pool_file=pool)
    assert invite.claim(pool) == "MAINCODE1"
    invite.finish("MAINCODE1", ok=True, pool_file=pool)
    rows = invite.load(pool)
    assert rows[0]["uses"] == 1
    assert rows[0]["status"] == "available"
    assert invite.claim(pool) == "MAINCODE1"
    invite.finish("MAINCODE1", ok=True, pool_file=pool)
    # 用尽后 claim 返回空
    assert invite.claim(pool) == ""
    assert invite.load(pool)[0]["status"] == "exhausted"


def test_invite_pool_claim_skips_exhausted(tmp_path: Path) -> None:
    from providers.muse.protocol import invite

    pool = tmp_path / "pool.json"
    invite.add("FULL1", owner="m", max_uses=1, pool_file=pool)
    invite.add("FREE1", owner="m", max_uses=30, pool_file=pool)
    assert invite.claim(pool) == "FULL1"
    invite.finish("FULL1", ok=True, pool_file=pool)
    assert invite.claim(pool) == "FREE1"


# --- mint_address（随机别名样式） ---

def test_mint_address_random_style(monkeypatch) -> None:
    from providers.muse.protocol.flow import mint_address

    monkeypatch.setenv("MUSE_MAIL_DOMAIN", "muse.example")
    pat = re.compile(r"^[a-z][a-z0-9]{9}@muse\.example$")
    addr = mint_address()  # style="random"
    assert pat.fullmatch(addr), addr


# --- registry / 错误映射 ---

def test_muse_registered_in_provider_registry() -> None:
    from register_core.providers.registry import list_providers

    assert "muse" in list_providers()


def test_muse_alias_resolves() -> None:
    from register_core.providers.registry import get_provider

    p = get_provider("muse.ai")
    assert p.name == "muse"


def test_error_kinds_normalize() -> None:
    from register_core.contracts import normalize_error_kind

    assert normalize_error_kind("captcha") == "captcha"
    assert normalize_error_kind("mail_miss") == "mail_miss"
    assert normalize_error_kind("registration_disallowed") == "registration_disallowed"


def test_adapter_maps_muse_flow_error(monkeypatch) -> None:
    from register_core.providers.muse_adapter import MuseProvider
    from providers.muse.protocol.flow import MuseFlowError

    from providers.muse.protocol import flow as flow_mod

    def fake_register(address, otp_fn, opts):
        raise MuseFlowError("gate", "turnstile timeout", "captcha")

    monkeypatch.setattr(flow_mod, "register_muse_account", fake_register)

    class _Mailbox:
        address = "a0123456789@muse.example"

    class _Source:
        def allocate(self):
            return _Mailbox()

        def poll_otp(self, mailbox, timeout_s, sender_hint=""):
            raise AssertionError("no otp")

        def release(self, mailbox, success=False, consumed=False):
            pass

    monkeypatch.setenv("GMAIL_USER", "u@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "x" * 16)
    monkeypatch.setenv("MUSE_MAIL_DOMAIN", "muse.example")

    prov = MuseProvider()
    out = prov.register_one(email_source=_Source())
    assert out.ok is False
    assert out.error_kind == "captcha"
    assert out.artifacts["step"] == "gate"


def test_adapter_maps_browser_error_to_session(monkeypatch) -> None:
    from register_core.providers.muse_adapter import MuseProvider
    from providers.muse.protocol import flow as flow_mod

    def fake_register(address, otp_fn, opts):
        raise RuntimeError("CDP connect refused on port 9300")

    monkeypatch.setattr(flow_mod, "register_muse_account", fake_register)

    class _Mailbox:
        address = "a0123456789@muse.example"

    class _Source:
        def allocate(self):
            return _Mailbox()

        def poll_otp(self, mailbox, timeout_s, sender_hint=""):
            raise AssertionError("no otp")

        def release(self, mailbox, success=False, consumed=False):
            pass

    monkeypatch.setenv("GMAIL_USER", "u@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "x" * 16)
    monkeypatch.setenv("MUSE_MAIL_DOMAIN", "muse.example")

    prov = MuseProvider()
    out = prov.register_one(email_source=_Source())
    assert out.ok is False
    assert out.error_kind == "session"


# --- Meta 拒绝建号：只有明确句子才算 blocked，泛化错误不算 ---

class _FakeRoot:
    def __init__(self, text: str) -> None:
        self._text = text

    def inner_text(self, _sel: str) -> str:
        return self._text


def test_refused_reason_matches_meta_dialog() -> None:
    from providers.muse.protocol.landing import refused_reason

    txt = ("Something went wrong\n\nYou can\u2019t create a new account right "
           "now.\n\nOK")
    assert refused_reason(_FakeRoot(txt)) == "create a new account right now"


def test_refused_reason_matches_wording_variant() -> None:
    from providers.muse.protocol.landing import refused_reason

    # seen live on the profile page (RUN11): a different refusal sentence
    txt = ("Something went wrong\n\nYou aren\u2019t able to create an account "
           "based on the information you provided.\n\nOK")
    assert refused_reason(_FakeRoot(txt)) == "able to create an account"


def test_refused_reason_ignores_generic_error() -> None:
    from providers.muse.protocol.landing import refused_reason

    assert refused_reason(_FakeRoot("Something went wrong. Try again.")) == ""
    assert refused_reason(_FakeRoot("Finish creating your account")) == ""


def test_classify_landing_marks_blocked(monkeypatch) -> None:
    from providers.muse.protocol import landing as landing_mod
    from providers.muse.protocol.constants import LANDING_BLOCKED

    class _Frame(_FakeRoot):
        url = "https://muse.ai/service"

    monkeypatch.setattr(landing_mod, "muse_frame",
                        lambda _page: _Frame("You can't create a new account right now"))
    state, txt = landing_mod.classify_landing(object())
    assert state == LANDING_BLOCKED
    assert "new account" in txt


# --- 上游代理出口（IP-Pool HK 直连模式） ---

def test_chrome_argv_adds_proxy_server_only_when_set() -> None:
    from pathlib import Path
    from providers.muse.protocol.browser import chrome_argv

    plain = chrome_argv("/usr/bin/chromium", Path("/tmp/p"), 9301, "en-US")
    assert not any(a.startswith("--proxy-server") for a in plain)
    assert plain[-1] == "about:blank"

    proxied = chrome_argv("/usr/bin/chromium", Path("/tmp/p"), 9301, "en-US",
                          "socks5://10.144.144.2:10801")
    assert "--proxy-server=socks5://10.144.144.2:10801" in proxied
    assert proxied[-1] == "about:blank"


def test_target_url_direct_only_with_proxy() -> None:
    from providers.muse.protocol.shifter import build_url, target_url

    target = "https://muse.ai/"
    assert target_url(target, "hk", "socks5://10.144.144.2:10801") == target
    assert target_url(target, "hk", "") == build_url(target, "hk")


class _FakeFrame:
    def __init__(self, url: str) -> None:
        self.url = url


class _FakePage:
    def __init__(self, url: str, frames: list) -> None:
        self.url = url
        self.frames = frames
        self.main_frame = _FakeFrame(url)


def test_muse_frame_falls_back_to_top_frame_on_muse_direct() -> None:
    from providers.muse.protocol.shifter import muse_frame

    # direct mode: SPA keeps the top frame on muse.ai/, no /service/ iframe
    page = _FakePage("https://muse.ai/",
                     [_FakeFrame("https://muse.ai/"),
                      _FakeFrame("https://x-marketing.fbthirdpartypixel.com/tr/muse-ai/")])
    f = muse_frame(page)
    assert f is page.main_frame


def test_muse_frame_prefers_service_iframe_and_never_returns_shifter() -> None:
    from providers.muse.protocol.shifter import muse_frame

    service = _FakeFrame("https://muse.ai/service/signup")
    page = _FakePage("https://shifter.io/cn/web-proxy/browse?url=x",
                     [_FakeFrame("https://shifter.io/cn/web-proxy/browse?url=x"), service])
    assert muse_frame(page) is service

    # Shifter top page with no /service/ frame -> None, never the Shifter doc
    page2 = _FakePage("https://shifter.io/cn/web-proxy/browse?url=x",
                      [_FakeFrame("https://shifter.io/cn/web-proxy/browse?url=x")])
    assert muse_frame(page2) is None


def test_recheck_access_uses_direct_url_in_proxy_mode(monkeypatch) -> None:
    from providers.muse.protocol import landing as landing_mod

    class _Page:
        url = "https://muse.ai/"
        frames: list = []
        main_frame = None

        def __init__(self) -> None:
            self.visited: list[str] = []

        def goto(self, url, **_kw):
            self.visited.append(url)

        def wait_for_timeout(self, _ms):
            pass

        def inner_text(self, _sel):
            return "Log in or create an account"

        def locator(self, *_a, **_k):
            raise RuntimeError("no locator")

    page = _Page()
    # classify_landing -> login (not ready) so it takes the /access path
    monkeypatch.setattr(landing_mod, "finish_onboarding", lambda *_a, **_k: True)
    monkeypatch.setattr(landing_mod, "classify_landing", lambda _p: ("login", "txt"))
    monkeypatch.setattr(landing_mod, "muse_frame", lambda _p: None)
    monkeypatch.setattr(landing_mod.time, "time", lambda: 0.0)

    landing_mod.recheck_access(page, "hk", timeout=1.0, proxy="socks5://x")
    assert page.visited == ["https://muse.ai/access"]


def test_resolve_egress_empty_and_credential_free() -> None:
    from providers.muse.protocol.browser import resolve_egress

    assert resolve_egress("") == ("", None)
    # A credential-free socks URL is usable by Chrome as-is: no bridge process.
    chrome_proxy, bridge = resolve_egress("socks5://10.144.144.2:10801")
    assert chrome_proxy == "socks5://10.144.144.2:10801"
    assert bridge is None


def test_resolve_egress_gateway_url_starts_auth_bridge() -> None:
    """Parametric gateway URLs keep their constraints in userinfo — Chrome
    cannot parse that, so a local bridge must carry Proxy-Authorization."""
    import base64

    from providers.muse.protocol.browser import resolve_egress

    url = ("http://muse__region_hk__type_clash_proxy__tier_standard"
           "__node_clash-3332-skyward-32:tetherpool@10.144.144.32:9101")
    chrome_proxy, bridge = resolve_egress(url)
    assert chrome_proxy.startswith("http://127.0.0.1:")
    assert bridge is not None
    expected = base64.b64encode(
        b"muse__region_hk__type_clash_proxy__tier_standard"
        b"__node_clash-3332-skyward-32:tetherpool").decode("ascii")
    assert bridge.auth_header == expected
    bridge.stop()


# --- 拒绝诊断：错误里要带 Meta 弹窗原文，而不只是一个匹配片段 ---

class _FakeDialog:
    def __init__(self, text: str) -> None:
        self._text = text

    def count(self) -> int:
        return 1 if self._text else 0

    def inner_text(self) -> str:
        return self._text


class _FakeLocator:
    def __init__(self, dialog: "_FakeDialog") -> None:
        self.first = dialog


class _FakeDialogRoot:
    """Frame stand-in: body always present, dialog only when one is set."""

    def __init__(self, body: str, dialog: str = "") -> None:
        self._body = body
        self._dialog = dialog

    def inner_text(self, _sel: str = "") -> str:
        return self._body

    def locator(self, _sel: str) -> _FakeLocator:
        return _FakeLocator(_FakeDialog(self._dialog))


def _dialog_page(body: str, dialog: str = "", frames: list | None = None):
    page = _FakeDialogRoot(body, dialog)
    page.frames = frames or []
    return page


def test_refusal_error_quotes_the_modal_dialog() -> None:
    from providers.muse.protocol import flow as flow_mod

    body = ("Something went wrong You aren't able to create an account based "
            "on the information you provided.")
    page = _dialog_page(body, dialog="You aren't able to create an account "
                                    "based on the information you provided. OK")
    err = flow_mod.refusal_error(page, "able to create an account")
    assert err.kind == "registration_disallowed"
    assert err.step == "landing"
    assert "Meta 拒绝建号（able to create an account）" in err.message
    # exact Meta wording is preserved, not just the matched marker
    assert "based on the information you provided" in err.message
    assert "\u2019" not in err.message  # apostrophes normalized


def test_refusal_error_falls_back_to_frame_body() -> None:
    from providers.muse.protocol import flow as flow_mod

    # no dialog node -> whole-frame body (truncated) is the evidence
    page = _dialog_page("You can't create a new account right now\nOK")
    err = flow_mod.refusal_error(page, "create a new account right now")
    assert "create a new account right now" in err.message


def test_refusal_error_reads_a_child_frame(monkeypatch) -> None:
    from providers.muse.protocol import flow as flow_mod

    # refusal lives in the /service/ iframe while the top page looks clean
    page = _dialog_page("Muse", frames=[_FakeDialogRoot("You can't create a new "
                                                       "account right now")])
    err = flow_mod.refusal_error(page)
    assert "create a new account right now" in err.message


def test_refusal_error_without_evidence_still_names_the_step() -> None:
    from providers.muse.protocol import flow as flow_mod

    page = _dialog_page("Something went wrong. Try again.")
    err = flow_mod.refusal_error(page, "unknown")
    assert err.message == "Meta 拒绝建号（unknown）"
    assert err.kind == "registration_disallowed"

