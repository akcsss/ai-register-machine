"""muse.ai provider — in-process browser register via Shifter web proxy."""

from __future__ import annotations

import os
from typing import Any

from register_core.contracts import RegisterResult, normalize_error_kind
from register_core.email.base import EmailSource
from register_core.errors import FailFastError, ProviderError

__all__ = ["MuseProvider"]


def _default_log(msg: str) -> None:
    """Flow-stage logs (gate clicks, OTP waits) go to stdout — never silent."""
    try:
        print(f"[muse] {msg}", flush=True)
    except Exception:
        pass


class MuseProvider:
    """In-process muse.ai signup (browser + Shifter web proxy + Gmail catch-all).

    Consumes an ``EmailSource`` (default internal ``muse_gmail`` — the catch-all
    domain forwarded into one Gmail inbox). Primary deliverable is the account
    itself (0600 artifact json); when invite ops run, the invite ``own_code``
    (30 uses) doubles as the secret. Never injects production CPA.
    """

    name = "muse"

    def __init__(
        self,
        *,
        email_source_name: str | None = None,
        country: str | None = None,
        invite_mode: str | None = None,
        redeem_code: str | None = None,
        unique_ip: bool = False,
        keep_browser: bool = False,
        otp_timeout_s: float = 180,
        proxy: str | None = None,
        **_: Any,
    ) -> None:
        self.email_source_name = (
            email_source_name or os.environ.get("MUSE_EMAIL_SOURCE") or ""
        ).strip()
        self.country = (country or os.environ.get("MUSE_COUNTRY") or "hk").strip().lower()
        self.invite_mode = (invite_mode or os.environ.get("MUSE_INVITE_MODE") or "").strip()
        self.redeem_code = (
            redeem_code or os.environ.get("MUSE_REDEEM_CODE") or ""
        ).strip()
        self.email_style = (
            os.environ.get("MUSE_EMAIL_STYLE") or "random"
        ).strip().lower()
        self.unique_ip = unique_ip
        self.keep_browser = keep_browser
        self.proxy = (proxy or os.environ.get("MUSE_PROXY") or "").strip()
        self.otp_timeout_s = float(os.environ.get("MUSE_OTP_TIMEOUT") or otp_timeout_s)

    # ------------------------------------------------------------------

    def register_one(
        self,
        *,
        email_source: EmailSource | None = None,
        extra: dict[str, Any] | None = None,
    ) -> RegisterResult:
        extra = dict(extra or {})
        try:
            from providers.muse.protocol.flow import FlowOptions, register_muse_account
        except Exception as exc:
            raise FailFastError(f"muse flow import failed: {exc}") from exc

        source = email_source
        if source is None:
            name = self.email_source_name
            if name in ("", "muse_gmail", "gmail_catchall"):
                # Auto-detect the toolkit's channel priority: a configured
                # cloudflare_temp_email Worker beats the Gmail catch-all.
                from providers.muse.protocol.mailbox import cf_base_url

                if name == "" and cf_base_url():
                    from providers.muse.protocol.mailbox import CfTempMailSource

                    source = CfTempMailSource()
                else:
                    from providers.muse.protocol.mailbox import GmailCatchallSource

                    source = GmailCatchallSource()
            elif name in ("muse_cfmail", "cf_temp_email", "cfmail",
                          "cloudflare_temp_email"):
                from providers.muse.protocol.mailbox import CfTempMailSource

                source = CfTempMailSource()
            else:
                from register_core.email.registry import get_email_source

                source = get_email_source(name)

        country = str(extra.get("country") or self.country or "hk").lower()
        invite_mode = str(extra.get("invite_mode") or self.invite_mode or "").strip()
        redeem_code = str(extra.get("redeem_code") or self.redeem_code or "").strip()
        email_style = str(
            extra.get("email_style") or self.email_style or "random"
        ).strip().lower()
        unique_ip = bool(extra.get("unique_ip", self.unique_ip))
        keep_browser = bool(extra.get("keep_browser", self.keep_browser))
        ws_or_port = str(extra.get("ws_or_port") or "").strip()
        proxy = str(extra.get("proxy") or self.proxy or "").strip()
        log = extra.get("_log") or _default_log

        mailbox = source.allocate()
        address = str(extra.get("email") or mailbox.address).strip()
        if not address:
            raise FailFastError("muse: mailbox allocated an empty address")

        opts = FlowOptions(
            country=country,
            email_style=email_style,
            invite_mode=invite_mode,
            redeem_code=redeem_code,
            unique_ip=unique_ip,
            proxy=proxy,
            keep_browser=keep_browser,
            ws_or_port=ws_or_port,
            otp_timeout_s=float(extra.get("otp_timeout_s") or self.otp_timeout_s),
            log=log,
        )

        def _otp(addr: str, timeout_s: float) -> str:
            # muse.ai is a Meta property: the signup OTP arrives from
            # security@account.meta.com, NOT a muse.ai sender. Hinting "muse"
            # made one_mail's sender filter drop every code → 180s timeout.
            otp = source.poll_otp(
                mailbox, timeout_s=timeout_s, sender_hint="account.meta.com"
            )
            return otp.code

        submitted = False
        try:
            raw = register_muse_account(address, _otp, opts)
            submitted = True  # flow only returns after the full signup path
        except Exception as exc:
            result = self._error_result(address, exc, extra)
            self._release(source, mailbox, result, submitted)
            return result

        own_code = str(raw.get("own_code") or "")
        artifacts: dict[str, Any] = {
            "session_tag": raw.get("session_tag", ""),
            "email": raw.get("email", ""),
            "landing": raw.get("landing", ""),
            "own_code": own_code,
            "redeemed_with": raw.get("redeemed_with", ""),
            "exit_ip": raw.get("exit_ip", ""),
            "artifact": raw.get("artifact", ""),
            "birthday": raw.get("birthday", ""),
            "name": f"{raw.get('first', '')} {raw.get('last', '')}".strip(),
            "country": raw.get("country", ""),
            "ts": raw.get("ts", ""),
        }
        result = RegisterResult(
            ok=True,
            provider=self.name,
            email=raw.get("email", address),
            password="",
            secret=own_code,
            secret_kind="invite_code" if own_code else "none",
            error="",
            error_kind="",
            artifacts=artifacts,
        )
        from providers.muse.protocol.flow import validate_this_run

        if not validate_this_run(result):
            # Guard rail: never publish an unmarked "success".
            result = RegisterResult(
                ok=False,
                provider=self.name,
                email=result.email,
                error="muse: success missing this-run markers",
                error_kind="fatal",
                artifacts=artifacts,
            )
        self._release(source, mailbox, result, submitted=True)
        return result

    # ------------------------------------------------------------------

    def _error_result(self, address: str, exc: Exception,
                      extra: dict[str, Any]) -> RegisterResult:
        from providers.muse.protocol.flow import MuseFlowError

        if isinstance(exc, MuseFlowError):
            kind = normalize_error_kind(exc.kind)
            error = f"muse[{exc.step}]: {exc.message}"
            artifacts = {"step": exc.step, "email": address}
        else:
            msg = str(exc) or type(exc).__name__
            kind = normalize_error_kind("")  # unknown → provider
            if any(t in msg.lower() for t in ("cdp", "chrome", "browser")):
                kind = "session"
            error = f"muse: {msg[:300]}"
            artifacts = {"step": "unexpected", "email": address}
        return RegisterResult(
            ok=False,
            provider=self.name,
            email=address,
            error=error,
            error_kind=kind,
            artifacts=artifacts,
        )

    def _release(self, source: EmailSource, mailbox, result: RegisterResult,
                 submitted: bool) -> None:
        try:
            source.release(
                mailbox,
                success=bool(result.ok),
                consumed=submitted and not result.ok,
            )
        except Exception:
            return
