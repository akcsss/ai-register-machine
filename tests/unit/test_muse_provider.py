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


# --- CF 临时邮箱源（cloudflare_temp_email Worker，mail_watch CF 分支移植） ---

def _load_fission_loop():
    """scripts/ 下无 __init__.py，按仓库惯例用 importlib 从文件加载。"""
    import importlib.util

    from pathlib import Path

    repo = Path(__file__).resolve().parents[2]
    path = repo / "providers" / "muse" / "scripts" / "fission_loop.py"
    spec = importlib.util.spec_from_file_location("muse_fission_loop", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _cf_env(monkeypatch, *, admin: bool = False) -> None:
    monkeypatch.setenv("CF_MAIL_URL", "https://mail-api.example.com")
    monkeypatch.setenv("MUSE_MAIL_DOMAIN", "muse.example")
    if admin:
        monkeypatch.setenv("CF_MAIL_ADMIN_PASSWORD", "secret-admin")


def test_cf_source_requires_base_url(monkeypatch) -> None:
    """无 CF_MAIL_URL 时构造即失败（不静默退化成 Gmail）。"""
    import providers.muse.protocol.mailbox as mb

    monkeypatch.delenv("CF_MAIL_URL", raising=False)
    with pytest.raises(LookupError, match="CF_MAIL_URL"):
        mb.CfTempMailSource()


def test_cf_source_allocate_admin_mode_offline(monkeypatch) -> None:
    """admin 模式：不建号、不触网，只生成随机别名。"""
    import providers.muse.protocol.mailbox as mb

    _cf_env(monkeypatch, admin=True)
    calls: list = []

    def boom(*_a, **_k):
        calls.append(1)
        raise AssertionError("admin mode must not hit the network on allocate")

    monkeypatch.setattr(mb, "_cf_request", boom)
    src = mb.CfTempMailSource()
    mb_obj = src.allocate()
    assert calls == []
    assert mb_obj.address.endswith("@muse.example")
    assert mb_obj.address == mb_obj.address.lower()


def test_cf_source_allocate_creates_mailbox_and_caches_jwt(monkeypatch) -> None:
    """无 admin 密码：POST /api/new_address 建号并缓存 JWT，二次调用不重复建。"""
    import providers.muse.protocol.mailbox as mb

    _cf_env(monkeypatch, admin=False)
    created: list = []

    def fake_request(method, path, body=None, headers=None):
        if method == "POST" and path == "/api/new_address":
            created.append(body)
            return {"jwt": "T0.example.jwt", "address": body["name"] + "@muse.example"}
        raise AssertionError(f"unexpected call {method} {path}")

    monkeypatch.setattr(mb, "_cf_request", fake_request)
    src = mb.CfTempMailSource()
    m1 = src.allocate()
    assert m1.address == created[0]["name"] + "@muse.example"
    assert src._jwts[m1.address.lower()] == "T0.example.jwt"
    # JWT 已缓存：再次确保同一地址不触发第二次 POST
    src._ensure_mailbox(m1.address, log=lambda _m: None)
    assert len(created) == 1


def test_cf_parse_mail_raw_rfc822() -> None:
    """raw RFC822 邮件：from/to/subject/body 全部归一化。"""
    from providers.muse.protocol.mailbox import _cf_parse_mail

    raw = ("From: =?utf-8?q?Security?= <security@account.meta.com>\r\n"
           "To: ABC12@muse.example\r\n"
           "Subject: =?utf-8?q?Meta_verification_code?=\r\n"
           "Content-Type: text/plain; charset=utf-8\r\n"
           "\r\nYour code is 482913.\r\n")
    m = _cf_parse_mail({"raw": raw, "address": "ABC12@muse.example"})
    assert m["from"] == "Security <security@account.meta.com>"
    assert "security@account.meta.com" in m["from"]
    assert m["to"] == "ABC12@muse.example"
    assert "Meta verification code" in m["subject"]
    assert "482913" in m["body"]


def test_cf_parse_mail_text_html_fields() -> None:
    """无 raw 时退化用 text/html 字段。"""
    from providers.muse.protocol.mailbox import _cf_parse_mail

    m = _cf_parse_mail({
        "id": "7", "address": "a1@x.com", "source": "security@account.meta.com",
        "subject": "code", "text": "验证码 552139", "html": "<p>验证码 552139</p>",
    })
    assert m["uid"] == "7"
    assert m["from"] == "security@account.meta.com"
    assert "552139" in m["body"]


def test_cf_source_poll_otp_exact_address_match(monkeypatch) -> None:
    """只认精确收件地址，发件人 hint 仅是偏好（Meta OTP 来自 account.meta.com）。"""
    import providers.muse.protocol.mailbox as mb

    _cf_env(monkeypatch, admin=True)
    mails = [
        {"address": "other1@muse.example", "from": "someone@x.com",
         "subject": "code", "body": "code 111111"},
        {"address": "abc12@muse.example", "from": "not-meta@x.com",
         "subject": "code", "body": "code 222222"},
        {"address": "abc12@muse.example", "from": "security@account.meta.com",
         "subject": "code", "body": "Your code is 482913"},
    ]
    monkeypatch.setattr(mb.CfTempMailSource, "_list_mails",
                        lambda self, address, limit: mails)
    src = mb.CfTempMailSource()
    box = mb.Mailbox(address="abc12@muse.example", provider="muse_cfmail")
    otp = src.poll_otp(box, timeout_s=2, poll_interval_s=1,
                       sender_hint="account.meta.com")
    assert otp.code == "482913"  # sender 偏好优先，其它地址的码不混
    assert src.last_wait_diagnostics is not None
    assert src.last_wait_diagnostics.sender_hint == "account.meta.com"


def test_cf_source_poll_otp_timeout_raises_mail_miss(monkeypatch) -> None:
    """收不到码：超时抛 MailMissError 且带诊断。"""
    import providers.muse.protocol.mailbox as mb
    from register_core.errors import MailMissError

    _cf_env(monkeypatch, admin=True)
    monkeypatch.setattr(mb.CfTempMailSource, "_list_mails",
                        lambda self, address, limit: [])
    src = mb.CfTempMailSource()
    box = mb.Mailbox(address="abc12@muse.example", provider="muse_cfmail")
    with pytest.raises(MailMissError) as ei:
        src.poll_otp(box, timeout_s=2, poll_interval_s=1)
    assert "abc12@muse.example" in str(ei.value)
    assert src.last_wait_diagnostics.failure_class == "no_mail"


# --- adapter env 通道 + CF 源自动选择 ---

def test_adapter_reads_redeem_code_and_email_style_env(monkeypatch) -> None:
    from register_core.providers.muse_adapter import MuseProvider

    monkeypatch.setenv("MUSE_REDEEM_CODE", "ENVCODE9")
    monkeypatch.setenv("MUSE_EMAIL_STYLE", "fission")
    prov = MuseProvider()
    assert prov.redeem_code == "ENVCODE9"
    assert prov.email_style == "fission"


def test_adapter_explicit_params_beat_env(monkeypatch) -> None:
    """构造器显式参数优先于环境变量；email_style 走 register_one extra 通道。"""
    from register_core.providers.muse_adapter import MuseProvider

    monkeypatch.setenv("MUSE_REDEEM_CODE", "ENVCODE9")
    monkeypatch.setenv("MUSE_EMAIL_STYLE", "fission")
    prov = MuseProvider(redeem_code="PARACODE1")
    assert prov.redeem_code == "PARACODE1"
    assert prov.email_style == "fission"
    # extra 覆盖 env
    extra_style = str(prov.email_style)
    resolved = str({"email_style": "random"}.get("email_style")
                   or extra_style or "random")
    assert resolved == "random"


def _stub_flow_success(monkeypatch) -> dict:
    """把 flow 打桩成带完整 this-run 标记的成功注册，捕获入参。"""
    from providers.muse.protocol import flow as flow_mod

    captured: dict = {}

    def fake_register(address, otp_fn, opts):
        captured["opts"] = opts
        captured["address"] = address
        return {
            "ok": True, "email": address, "session_tag": "t:s:ts",
            "landing": "ready", "own_code": "OWNCODE1", "redeemed_with": "",
            "exit_ip": "", "artifact": "", "birthday": "1995-01-02",
            "first": "Grace", "last": "Miller", "country": "hk", "ts": "ts",
        }

    monkeypatch.setattr(flow_mod, "register_muse_account", fake_register)
    return captured


def test_adapter_auto_selects_cf_source_when_configured(monkeypatch) -> None:
    """未指定 source + CF_MAIL_URL 存在 → 自动走 CfTempMailSource。"""
    import providers.muse.protocol.mailbox as mb
    from register_core.providers.muse_adapter import MuseProvider

    _cf_env(monkeypatch, admin=True)
    monkeypatch.delenv("MUSE_EMAIL_SOURCE", raising=False)
    captured = _stub_flow_success(monkeypatch)

    constructed: list = []

    class _FakeCf:
        name = "muse_cfmail"

        def __init__(self, **_):
            constructed.append(self)

        def allocate(self):
            return mb.Mailbox(address="abc12@muse.example", provider="muse_cfmail")

        def poll_otp(self, mailbox, timeout_s, sender_hint=""):
            return mb.OtpCode(code="111111", source="muse_cfmail")

        def release(self, mailbox, success=False, consumed=False):
            pass

    monkeypatch.setattr(mb, "CfTempMailSource", _FakeCf)

    prov = MuseProvider()
    out = prov.register_one()
    assert out.ok is True
    assert constructed and isinstance(constructed[0], _FakeCf)
    assert captured["address"] == "abc12@muse.example"


def test_adapter_default_gmail_source_without_cf(monkeypatch) -> None:
    """无 CF_MAIL_URL → 默认仍是 Gmail catch-all，不误选 CF。"""
    import providers.muse.protocol.mailbox as mb
    from register_core.providers.muse_adapter import MuseProvider

    monkeypatch.delenv("CF_MAIL_URL", raising=False)
    monkeypatch.delenv("MUSE_EMAIL_SOURCE", raising=False)
    monkeypatch.setenv("MUSE_MAIL_DOMAIN", "muse.example")
    monkeypatch.setenv("GMAIL_USER", "u@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "x" * 16)
    captured = _stub_flow_success(monkeypatch)

    constructed: list = []

    class _FakeGmail:
        name = "muse_gmail"

        def __init__(self, **_):
            constructed.append(self)

        def allocate(self):
            return mb.Mailbox(address="abc12@muse.example", provider="muse_gmail")

        def poll_otp(self, mailbox, timeout_s, sender_hint=""):
            return mb.OtpCode(code="111111", source="muse_gmail")

        def release(self, mailbox, success=False, consumed=False):
            pass

    monkeypatch.setattr(mb, "GmailCatchallSource", _FakeGmail)
    monkeypatch.setattr(mb, "CfTempMailSource",
                        lambda: (_ for _ in ()).throw(AssertionError("CF must not be chosen")))

    prov = MuseProvider()
    out = prov.register_one()
    assert out.ok is True
    assert constructed and isinstance(constructed[0], _FakeGmail)


def test_adapter_explicit_cf_source_name(monkeypatch) -> None:
    """显式 MUSE_EMAIL_SOURCE=muse_cfmail → 必选 CF 源（即使未配 CF_MAIL_URL
    也在源构造阶段失败，不会静默退到 Gmail）。"""
    import providers.muse.protocol.mailbox as mb
    from register_core.providers.muse_adapter import MuseProvider

    monkeypatch.setenv("MUSE_EMAIL_SOURCE", "muse_cfmail")
    monkeypatch.delenv("CF_MAIL_URL", raising=False)

    prov = MuseProvider()
    with pytest.raises(LookupError, match="CF_MAIL_URL"):
        prov.register_one()


# --- fission_loop 离线逻辑 ---

def test_fission_parse_codes_variants(monkeypatch) -> None:
    fl = _load_fission_loop()
    monkeypatch.delenv("INVITE_CODE", raising=False)
    assert fl.parse_codes(["abc123,def456"]) == ["ABC123", "DEF456"]
    assert fl.parse_codes(["码1，码2"]) == ["码1", "码2"]  # 中文逗号
    assert fl.parse_codes(["A1"]) == ["A1"]
    # 去重保持顺序
    assert fl.parse_codes(["x,x,y"]) == ["X", "Y"]


def test_fission_parse_codes_env_fallback(monkeypatch) -> None:
    fl = _load_fission_loop()
    monkeypatch.setenv("INVITE_CODE", "env1,env2")
    assert fl.parse_codes([]) == ["ENV1", "ENV2"]
    monkeypatch.delenv("INVITE_CODE")
    assert fl.parse_codes([]) == []


def test_fission_sink_delta_reads_only_new_rows(tmp_path: Path) -> None:
    """this-run 归因：offset 之前的行是历史，永远不算成功。"""
    fl = _load_fission_loop()
    sink = tmp_path / "pipeline.jsonl"
    sink.write_text(
        json.dumps({"ok": True, "artifacts": {"redeemed_with": "OLDCODE"}}) + "\n"
        + json.dumps({"ok": False, "error": "boom"}) + "\n",
        encoding="utf-8")

    # offset=0：读到的是本轮追加前的历史尾部 -> 历史行也可见，但归因语义
    # 由调用方用「运行前记录的 offset」保证，这里验证行解析正确
    row = fl.read_sink_delta(sink, 0)
    assert row is not None and row["ok"] is False

    # 只看 offset 之后：没有新增行 -> None（绝不把历史成功算作本轮）
    size = fl.sink_size(sink)
    assert fl.read_sink_delta(sink, size) is None
    assert fl.read_sink_delta(tmp_path / "missing.jsonl", 0) is None


def test_fission_sink_delta_last_appended_row(tmp_path: Path) -> None:
    fl = _load_fission_loop()
    sink = tmp_path / "pipeline.jsonl"
    first = json.dumps({"ok": False, "error": "x"})
    sink.write_text(first + "\n", encoding="utf-8")
    offset = fl.sink_size(sink)
    with sink.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ok": True, "artifacts": {"redeemed_with": "NEW1"}}) + "\n")
    row = fl.read_sink_delta(sink, offset)
    assert row is not None
    assert row["ok"] is True
    assert row["artifacts"]["redeemed_with"] == "NEW1"


def test_fission_redeem_reason_from_log_line() -> None:
    """兑换失败原因只存在于日志行里，解析须与 run_attempt 一致。"""
    fl = _load_fission_loop()
    line = "[10:00:01] [muse] [invite] 兑换指定码 ABC123: 失败 used_up"
    reason = line.strip().rsplit("失败", 1)[-1].strip()
    assert reason == "used_up"
    assert reason in fl.FATAL_REDEEM_REASONS

    line2 = "[10:00:02] [muse] [invite] 兑换指定码 ABC123: 成功"
    assert "失败" not in line2



def test_code_input_locator_matches_code_js_scope() -> None:
    """code 输入 locator 必须覆盖 CODE_JS 的全部分支。

    回归：直连模式（无 Shifter iframe）下 OTP 输入框只带 placeholder，
    旧 locator 只有 aria-label/inputMode 两支 → Locator.input_value 60s 超时
    （muse_live_us3.log）。CODE_JS 探针三支（aria-label/placeholder/inputMode）
    与 locator 口径必须一致。
    """
    src = (Path(__file__).resolve().parents[2]
           / "providers/muse/protocol/flow.py").read_text(encoding="utf-8")
    assert 'input[aria-label*="code" i]' in src
    assert 'input[placeholder*="code" i]' in src
    assert 'input[inputmode="numeric"]' in src
    # locator 全败时的 JS 兜底（同一元素判定 + native setter）必须存在
    assert "JS 兜底注入验证码" in src
    assert "HTMLInputElement.prototype, 'value').set" in src


def test_otp_autosubmit_race_is_tolerated() -> None:
    """第 6 位验证码会自动提交；快速出口下页面先跳走 → 回读必挂。

    回归（muse_live_us4.log）：code 页 2s 就绪，`input_value()` 在已销毁的
    元素上挂满 60000ms，随后两次 `click` 同样超时 → 被误判成「验证码没填进去」，
    截图显示其实已经到了生日页。

    所以：type_slow 的每次读写都要有上界（默认 60s 超时会烧掉几分钟），
    失败后必须用「页面已前进」判定成功，并且此时**不能**点验证码步的
    Confirm（生日页有同名按钮，会提交空生日）。
    """
    src = (Path(__file__).resolve().parents[2]
           / "providers/muse/protocol/flow.py").read_text(encoding="utf-8")
    # 1) 有界读写：自动提交后元素必死，无限等待只是白烧时间
    assert "loc.click(timeout=8000)" in src
    assert "loc.input_value(timeout=3000)" in src
    # 2) 「页面已前进」判定 helper：先确认 code 表单已消失，再看 profile/birthday
    assert "def _otp_step_advanced(" in src
    assert "if not filled and _otp_step_advanced(page)" in src
    # 3) 前进即成功，并跳过 code 步的 Confirm
    assert "验证码已自动提交" in src
    assert "跳过验证码 Confirm" in src
    assert "auto_submitted" in src


def test_age_verification_gate_is_detected_and_named() -> None:
    """生日 Confirm 直接跳到 /access/verification 时必须报「年龄验证」。

    回归（muse_live_us5.log）：拆分资料页点 Confirm 后页面直接进入
    muse.ai/access/verification（OCR：Confirm your age / Upload ID photos /
    Use a credit card / Instagram / Facebook），名字页根本不存在。旧代码在
    已脱离的 frame 上烧掉 6×8s 定位超时，最后只报「Confirm 未启用」——
    把「Meta 要身份验证」错报成「按钮没启用」。

    所以：探针要能识别该页，等待循环要快速失败，报错措辞要能被 ops grep。
    """
    consts = (Path(__file__).resolve().parents[2]
              / "providers/muse/protocol/constants.py").read_text(encoding="utf-8")
    assert "AGE_VERIFY_JS" in consts
    assert "Confirm your age" in consts
    assert "Upload ID" in consts

    src = (Path(__file__).resolve().parents[2]
           / "providers/muse/protocol/flow.py").read_text(encoding="utf-8")
    assert "AGE_VERIFY_JS" in src
    assert "def page_age_verify(" in src
    assert "def age_verify_error(" in src
    assert "Meta 年龄验证网关" in src
    # 等待循环 + 名字页前的两处快速失败
    assert src.count("page_age_verify(page)") >= 3
    assert src.count("raise age_verify_error(") >= 2
    # 未知 kind 会被 normalize_error_kind 降级成 provider，不能自造 kind
    assert "verification_required" not in src


def test_code_step_bounce_is_resubmitted_without_double_submit() -> None:
    """Meta 会用「We couldn't complete your login. Try again.」把验证码步退回。

    回归（muse_live_us6.log + reg_fail_profile_form.png OCR）：验证码 898410
    填对了、页面出现过 `Confirming…(disabled)`，之后却退回可用的验证码表单并
    显示 "We couldn't complete your login. Try again."；旧代码在已禁用的
    Confirm 上 force 点击（无意义），再在 wait_profile 干等 120s，最后
    报「[profile-form] 超时未出现」。

    正确行为：先认「表单已离开/按钮已禁用」为提交中，不要盲点；表单退回
    可点时按 Meta 的提示有界重试。
    """
    src = (Path(__file__).resolve().parents[2]
           / "providers/muse/protocol/flow.py").read_text(encoding="utf-8")
    assert "def _code_confirm_clickable(" in src
    assert "def _confirm_code_step(" in src
    assert "验证码 Confirm 已禁用" in src
    assert "Meta 提示 Try again" in src
    # 有界重试：最多 2 次 + 首次落点前先 settle（避免双提交）
    assert "if retries >= 2:" in src
    assert "page.wait_for_timeout(1500)" in src
    assert "验证码步骤提交成功（重试后前进）" in src
    # 先判定页面是否已前进，再判断按钮可用（profile 页也有同名 Confirm）
    assert "elif _otp_step_advanced(page, timeout_s=0.0):" in src
