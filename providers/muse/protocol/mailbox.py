"""Mailbox channels for muse.ai registration OTP.

Two ports of the standalone muse toolkit's ``mail_watch.py``:

- ``GmailCatchallSource``  — catch-all domain forwarded into one Gmail inbox
  (``MUSE_MAIL_DOMAIN`` + ``GMAIL_USER`` / ``GMAIL_APP_PASSWORD``), polled over
  IMAP with an exact-To match.
- ``CfTempMailSource``     — self-hosted ``cloudflare_temp_email`` Worker
  (``CF_MAIL_URL`` + ``MUSE_MAIL_DOMAIN``), polled over its admin API
  (``/admin/mails``) or per-address JWT (``/api/mails``). Needs no Gmail.

Registration emails use random ``<prefix>@MUSE_MAIL_DOMAIN`` catch-all
addresses; OTP polling matches the **To:** header (or CF ``address`` field)
exactly so concurrent attempts never cross-read each other's mail.
"""

from __future__ import annotations

import email as email_lib
import email.utils
import imaplib
import json
import os
import random
import re
import string
import time
import urllib.error
import urllib.parse
import urllib.request
from email.header import decode_header, make_header
from pathlib import Path
from typing import Callable

from register_core.contracts import Mailbox, OtpCode, OtpWaitDiagnostics
from register_core.errors import MailMissError

from providers.muse.protocol.constants import (
    ENV_CF_MAIL_ADMIN,
    ENV_CF_MAIL_AUTH,
    ENV_CF_MAIL_CREATE,
    ENV_CF_MAIL_URL,
    ENV_IMAP_PROXY,
    ENV_MAIL_DOMAIN,
    ENV_MAIL_PASSWORD,
    ENV_MAIL_USER,
    LEDGER_FILE,
    OUTPUT_DIR,
)

HOST = "imap.gmail.com"
PORT = 993

# Load providers/muse/.env once at import (cwd-independent), same contract as
# the toolkit: GMAIL_USER / GMAIL_APP_PASSWORD / MUSE_MAIL_DOMAIN|MAIL_DOMAIN.
ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


def load_env() -> None:
    here = ENV_FILE
    for envf in (Path.cwd() / ".env", here):
        if not envf.exists():
            continue
        for line in envf.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
        return


load_env()


def mail_domain() -> str:
    raw = (os.environ.get(ENV_MAIL_DOMAIN) or os.environ.get("MAIL_DOMAIN") or "").strip()
    if not raw:
        raise LookupError(
            f"missing {ENV_MAIL_DOMAIN} (or MAIL_DOMAIN): set the catch-all domain "
            "that forwards into the Gmail inbox"
        )
    return raw.lstrip("@").rstrip(".").lower()


def mail_credentials() -> tuple[str, str]:
    user = (os.environ.get(ENV_MAIL_USER) or "").strip()
    pwd = (os.environ.get(ENV_MAIL_PASSWORD) or "").replace(" ", "").strip()
    if not user or not pwd:
        raise LookupError(
            f"missing {ENV_MAIL_USER}/{ENV_MAIL_PASSWORD}: Gmail app password required"
        )
    return user, pwd


class ProxiedIMAP(imaplib.IMAP4_SSL):
    """IMAP over a local HTTP CONNECT tunnel (when direct egress is blocked)."""

    def __init__(self, host: str = HOST, port: int = PORT, proxy: str = ""):
        self._proxy = proxy
        super().__init__(host, port)

    def _create_socket(self, timeout=None):  # type: ignore[override]
        import socket
        import ssl as _ssl

        ph, _, pp = self._proxy.partition(":")
        s = socket.create_connection((ph, int(pp)), timeout or 25)
        req = (
            f"CONNECT {self.host}:{self.port} HTTP/1.1\r\n"
            f"Host: {self.host}:{self.port}\r\n\r\n"
        )
        s.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = s.recv(1024)
            if not chunk:
                break
            buf += chunk
        if b" 200 " not in buf.split(b"\r\n")[0]:
            raise OSError(f"proxy CONNECT failed: {buf[:80]!r}")
        ctx = _ssl.create_default_context()
        return ctx.wrap_socket(s, server_hostname=self.host)


def connect() -> imaplib.IMAP4_SSL:
    user, pwd = mail_credentials()
    proxy = (os.environ.get(ENV_IMAP_PROXY) or "").strip()
    conn: imaplib.IMAP4_SSL
    if proxy:
        try:
            conn = ProxiedIMAP(HOST, PORT, proxy)
        except Exception:
            conn = imaplib.IMAP4_SSL(HOST, PORT, timeout=25)
    else:
        conn = imaplib.IMAP4_SSL(HOST, PORT, timeout=25)
    conn.login(user, pwd)
    return conn


def _decode(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def fetch_message(conn: imaplib.IMAP4_SSL, uid: bytes) -> dict | None:
    typ, data = conn.uid("FETCH", uid, "(RFC822)")
    raw = data[0][1] if data and data[0] else b""
    if not raw:
        return None
    msg = email_lib.message_from_bytes(raw)
    body = ""
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() in ("text/plain", "text/html"):
                try:
                    body += part.get_payload(decode=True).decode(  # type: ignore[union-attr]
                        part.get_content_charset() or "utf-8", "ignore")
                except Exception:
                    pass
    else:
        try:
            body = msg.get_payload(decode=True).decode(  # type: ignore[union-attr]
                msg.get_content_charset() or "utf-8", "ignore")
        except Exception:
            body = str(msg.get_payload())
    return {
        "uid": uid.decode(),
        "from": _decode(msg.get("From")),
        "to": _decode(msg.get("To")),
        "subject": _decode(msg.get("Subject")),
        "date": msg.get("Date"),
        "body": body,
    }


def extract_code(text: str) -> str | None:
    """Pull the OTP out of a mail body: 4–8 digit runs, code-labelled first."""
    t = re.sub(r"<[^>]+>", " ", text)
    for pat in (
        r"(?:code|验证码|verification)[^0-9]{0,20}(\d{4,8})",
        r"\b(\d{6})\b",
        r"\b(\d{4,8})\b",
    ):
        m = re.search(pat, t, re.I)
        if m:
            return m.group(1)
    return None


def wait_code(
    address: str,
    timeout: int = 180,
    *,
    log: Callable[[str], None] = lambda _m: None,
) -> str | None:
    """Poll IMAP until a mail addressed exactly to `address` yields a code.

    Concurrent-safe: UID SEARCH TO "<address>" + To-header recheck; reconnects
    on transport errors; falls back to a recent-mail scan when Gmail's TO
    index misses forwarded mail.
    """
    log(f"等验证码邮件 -> {address}（最多 {timeout}s）")
    conn = connect()
    conn.select("INBOX", readonly=True)
    t0 = time.time()
    last_err = ""
    while time.time() - t0 < timeout:
        uids: list[bytes] = []
        try:
            # UID SEARCH only: plain SEARCH returns sequence numbers and the
            # later UID FETCH would fetch the wrong mail.
            typ, data = conn.uid("SEARCH", None, "TO", f'"{address}"')
            uids = (data[0] or b"").split()[-6:]
        except Exception as e:
            msg = f"{type(e).__name__}: {e}"[:120]
            if msg != last_err:
                log(f"IMAP 搜索异常: {msg}")
                last_err = msg
            try:
                conn.logout()
            except Exception:
                pass
            try:
                conn = connect()
                conn.select("INBOX", readonly=True)
            except Exception as e2:
                log(f"重连失败: {e2}")

        if not uids and time.time() - t0 > 20:
            try:
                typ, data = conn.uid("SEARCH", None, "ALL")
                uids = (data[0] or b"").split()[-15:]
            except Exception:
                uids = []

        for uid in reversed(uids):
            try:
                m = fetch_message(conn, uid)
            except Exception:
                continue
            if not m:
                continue
            to = (m.get("to") or "").lower()
            if address.lower() not in to:
                continue
            code = extract_code(m["body"])
            if code:
                try:
                    conn.logout()
                except Exception:
                    pass
                log(f"收到验证码 {code}（{(m['subject'] or '')[:40]}）")
                return code
        time.sleep(3)
    try:
        conn.logout()
    except Exception:
        pass
    log("收码超时")
    return None


# ---------------------------------------------------------------- address minting

def rand_local_part(rng: random.Random | None = None) -> str:
    """1 lowercase letter + 9 lowercase/digits (toolkit format)."""
    rnd = rng or random
    head = rnd.choice(string.ascii_lowercase)
    return head + "".join(rnd.choice(string.ascii_lowercase + string.digits) for _ in range(9))


def fission_local_part(used: set[str], rng: random.Random | None = None) -> str:
    """Fission main accounts: 3 uppercase letters + 2 digits, e.g. GFR18."""
    rnd = rng or random
    for _ in range(2000):
        cand = "".join(rnd.choice(string.ascii_uppercase) for _ in range(3))
        cand += f"{rnd.randint(0, 99):02d}"
        if cand.lower() not in used:
            return cand
    raise RuntimeError("裂变邮箱连续 2000 次都撞车，检查 accounts ledger")


def used_local_parts(ledger: Path = LEDGER_FILE) -> set[str]:
    used: set[str] = set()
    if not ledger.exists():
        return used
    try:
        for line in ledger.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                import json

                row = json.loads(line)
            except Exception:
                continue
            addr = str(row.get("email") or "")
            if "@" in addr:
                used.add(addr.split("@", 1)[0].lower())
    except Exception:
        return used
    return used


def append_ledger(address: str, landing: str, ledger: Path = LEDGER_FILE) -> None:
    import json

    ledger.parent.mkdir(parents=True, exist_ok=True)
    try:
        ledger.chmod(0o700)
    except Exception:
        pass
    row = {"email": address, "landing": landing, "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
    with open(ledger, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


class GmailCatchallSource:
    """EmailSource over the Gmail catch-all: allocate random alias, poll exact-TO OTP."""

    name = "muse_gmail"

    def __init__(self, **_: object) -> None:
        self.last_wait_diagnostics: OtpWaitDiagnostics | None = None
        mail_domain()  # fail fast on missing env at construction

    def allocate(self) -> Mailbox:
        domain = mail_domain()
        used = used_local_parts()
        for _ in range(50):
            local = rand_local_part()
            if local.lower() not in used:
                return Mailbox(address=f"{local}@{domain}", provider=self.name)
        return Mailbox(address=f"{rand_local_part()}@{domain}", provider=self.name)

    def poll_otp(
        self,
        mailbox: Mailbox,
        *,
        timeout_s: float = 180,
        poll_interval_s: float = 3,
        used_codes: set[str] | None = None,
        newer_than_epoch: float | None = None,
        sender_hint: str | None = None,
    ) -> OtpCode:
        started = time.time()
        diag = OtpWaitDiagnostics(
            timeout_s=float(timeout_s),
            provider=self.name,
            sender_hint=(sender_hint or ""),
            notes="gmail catch-all UID SEARCH TO exact match",
        )
        self.last_wait_diagnostics = diag
        code = wait_code(mailbox.address, int(timeout_s))
        diag.elapsed_seconds = time.time() - started
        diag.poll_count = max(1, int(diag.elapsed_seconds // max(poll_interval_s, 1)))
        if not code:
            diag.failure_class = "no_mail"
            self.last_wait_diagnostics = diag
            raise MailMissError(
                f"gmail catch-all OTP timeout for {mailbox.address}", diagnostics=diag
            )
        if used_codes and code in used_codes:
            diag.failure_class = "stale_code"
            self.last_wait_diagnostics = diag
            raise MailMissError(
                f"gmail catch-all OTP already used for {mailbox.address}", diagnostics=diag
            )
        diag.matched_at = time.time()
        diag.matched_after_seconds = diag.matched_at - started
        self.last_wait_diagnostics = diag
        return OtpCode(code=code, source=self.name)

    def release(self, mailbox: Mailbox, *, success: bool, consumed: bool = False) -> None:
        # Catch-all aliases are free and single-use by construction; the ledger
        # already records every submitted address for fission dedupe.
        return None


# ------------------------------------------------ cloudflare_temp_email port

def cf_base_url() -> str:
    """Worker backend base (``CF_MAIL_URL``); empty = CF channel disabled."""
    return (os.environ.get(ENV_CF_MAIL_URL) or "").strip().rstrip("/")


def cf_admin_password() -> str:
    return (os.environ.get(ENV_CF_MAIL_ADMIN) or "").strip()


def _cf_http_opener():
    proxy = (os.environ.get(ENV_IMAP_PROXY) or "").strip()
    if proxy:
        if "://" not in proxy:
            proxy = "http://" + proxy
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener()


def _cf_request(method: str, path: str, body: dict | None = None,
                headers: dict[str, str] | None = None) -> dict | list:
    """One JSON call against the cloudflare_temp_email Worker backend."""
    base = cf_base_url()
    if not base:
        raise RuntimeError(f"missing {ENV_CF_MAIL_URL}")
    hdrs = {
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    }
    custom_auth = (os.environ.get(ENV_CF_MAIL_AUTH) or "").strip()
    if custom_auth:
        hdrs["x-custom-auth"] = custom_auth
    if headers:
        hdrs.update(headers)
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, headers=hdrs, method=method)
    try:
        with _cf_http_opener().open(req, timeout=25) as resp:
            raw = resp.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        err_body = ""
        try:
            err_body = e.read().decode("utf-8", "ignore")[:200]
        except Exception:
            pass
        raise RuntimeError(f"HTTP {e.code} {path}: {err_body}") from e
    return json.loads(raw) if raw.strip() else {}


def _cf_parse_mail(item: dict) -> dict:
    """Normalise one Worker mail row (raw RFC822 or plain text/html fields)."""
    raw = item.get("raw") or ""
    parsed = {"from": "", "to": "", "subject": "", "body": ""}
    if raw:
        msg = email_lib.message_from_bytes(raw.encode("utf-8", "ignore")
                                           if isinstance(raw, str) else raw)
        body = ""
        if msg.is_multipart():
            for part in msg.walk():
                if part.get_content_type() in ("text/plain", "text/html"):
                    try:
                        payload = part.get_payload(decode=True)
                        if payload is not None:
                            body += payload.decode(part.get_content_charset() or "utf-8", "ignore")
                    except Exception:
                        pass
        else:
            try:
                payload = msg.get_payload(decode=True)
                if payload is not None:
                    body = payload.decode(msg.get_content_charset() or "utf-8", "ignore")
                else:
                    body = str(msg.get_payload())
            except Exception:
                body = str(msg.get_payload())
        parsed = {
            "from": _decode(msg.get("From")),
            "to": _decode(msg.get("To")),
            "subject": _decode(msg.get("Subject")),
            "body": body,
        }
    extra_body = " ".join(str(item.get(k) or "") for k in ("text", "html") if item.get(k))
    body = parsed["body"]
    if extra_body and extra_body not in body:
        body = body + ("\n" + extra_body if body else extra_body)
    return {
        "uid": str(item.get("id") or ""),
        "from": parsed["from"] or str(item.get("source") or ""),
        "to": parsed["to"] or str(item.get("address") or ""),
        "address": str(item.get("address") or ""),
        "subject": parsed["subject"] or str(item.get("subject") or ""),
        "body": body,
    }


class CfTempMailSource:
    """EmailSource over a self-hosted cloudflare_temp_email Worker.

    toolkit parity (mail_watch.py CF branch):

    - admin password set → list via ``GET /admin/mails?address=`` (no mailbox
      creation; the domain is catch-all on the Worker side).
    - no password → ``POST /api/new_address`` mints the mailbox and caches the
      per-address JWT; mail is listed via ``GET /api/mails`` with that JWT.
    - `CF_MAIL_CREATE_ADDRESS=1` forces creation even with a password (needed
      when the backend only accepts mail for created addresses).
    """

    name = "muse_cfmail"

    def __init__(self, **_: object) -> None:
        self.last_wait_diagnostics: OtpWaitDiagnostics | None = None
        self._jwts: dict[str, str] = {}
        if not cf_base_url():
            raise LookupError(f"missing {ENV_CF_MAIL_URL}: cloudflare_temp_email "
                              "Worker backend base required")
        mail_domain()  # fail fast on missing domain at construction

    # -- mailbox provisioning ------------------------------------------

    def _ensure_mailbox(self, address: str, log) -> str:
        """Create the address on the Worker when required; returns the actual
        address to register with (the Worker may adjust it)."""
        admin = cf_admin_password()
        force = (os.environ.get(ENV_CF_MAIL_CREATE) or "").strip().lower() in ("1", "true", "yes")
        if admin and not force:
            return address
        if address.lower() in self._jwts:
            return address
        local_part, _, host = address.partition("@")
        payload: dict = {"name": local_part}
        if host:
            payload["domain"] = host
        res = _cf_request("POST", "/api/new_address", body=payload)
        if not isinstance(res, dict) or not res.get("jwt"):
            raise RuntimeError(f"创建临时邮箱失败: {res}")
        actual = (res.get("address") or address).strip()
        self._jwts[actual.lower()] = res["jwt"]
        if actual.lower() != address.lower():
            self._jwts[address.lower()] = res["jwt"]
        log(f"[mail] 已通过 cloudflare_temp_email 创建邮箱: {actual}")
        return actual

    def _list_mails(self, address: str, limit: int) -> list[dict]:
        admin = cf_admin_password()
        if admin:
            qs = f"limit={limit}&offset=0"
            if address:
                qs += "&address=" + urllib.parse.quote(address)
            res = _cf_request("GET", f"/admin/mails?{qs}",
                              headers={"x-admin-auth": admin})
        else:
            jwt = self._jwts.get(address.lower(), "")
            if not jwt:
                raise RuntimeError(
                    f"no JWT for {address}: call _ensure_mailbox first")
            res = _cf_request("GET", f"/api/mails?limit={limit}&offset=0",
                              headers={"Authorization": f"Bearer {jwt}"})
        rows = res.get("results", []) if isinstance(res, dict) else (
            res if isinstance(res, list) else [])
        return [_cf_parse_mail(r) for r in rows if isinstance(r, dict)]

    # -- EmailSource protocol ------------------------------------------

    def allocate(self) -> Mailbox:
        domain = mail_domain()
        used = used_local_parts()
        address = ""
        for _ in range(50):
            local = rand_local_part()
            if local.lower() not in used:
                address = f"{local}@{domain}"
                break
        if not address:
            address = f"{rand_local_part()}@{domain}"
        actual = self._ensure_mailbox(address, log=lambda _m: None)
        return Mailbox(address=actual, provider=self.name)

    def poll_otp(
        self,
        mailbox: Mailbox,
        *,
        timeout_s: float = 180,
        poll_interval_s: float = 3,
        used_codes: set[str] | None = None,
        newer_than_epoch: float | None = None,
        sender_hint: str | None = None,
    ) -> OtpCode:
        started = time.time()
        diag = OtpWaitDiagnostics(
            timeout_s=float(timeout_s),
            provider=self.name,
            sender_hint=(sender_hint or ""),
            notes="cloudflare_temp_email admin/JWT poll, exact address match",
        )
        self.last_wait_diagnostics = diag
        # Ensure the mailbox exists before the site sends to it (no-admin mode).
        if not cf_admin_password():
            try:
                self._ensure_mailbox(mailbox.address, log=lambda _m: None)
            except Exception:
                pass
        target = mailbox.address.lower()
        t0 = time.time()
        last_err = ""
        while time.time() - t0 < timeout_s:
            mails: list[dict] = []
            try:
                mails = self._list_mails(mailbox.address, limit=10)
                if not mails and cf_admin_password() and time.time() - t0 > 20:
                    mails = self._list_mails("", limit=15)
            except Exception as e:
                msg = f"{type(e).__name__}: {e}"[:160]
                if msg != last_err:
                    diag.notes = f"poll error: {msg}"
                    self.last_wait_diagnostics = diag
                    last_err = msg
            # Candidates addressed exactly to our alias; sender_hint is a soft
            # preference (Meta OTP comes from security@account.meta.com).
            cands: list[tuple[int, dict]] = []
            for m in mails:
                addr_blob = f"{m.get('address', '')} {m.get('to', '')}".lower()
                if target not in addr_blob:
                    continue
                pref = 0 if (not sender_hint or sender_hint.lower() in (m.get("from") or "").lower()) else 1
                cands.append((pref, m))
            for _pref, m in sorted(cands, key=lambda c: c[0]):
                code = extract_code(m["body"])
                if not code:
                    continue
                if used_codes and code in used_codes:
                    continue
                diag.matched_at = time.time()
                diag.matched_after_seconds = diag.matched_at - started
                diag.poll_count = max(1, int(diag.matched_after_seconds // max(poll_interval_s, 1)))
                self.last_wait_diagnostics = diag
                return OtpCode(code=code, source=self.name)
            time.sleep(max(poll_interval_s, 1))
        diag.elapsed_seconds = time.time() - started
        diag.failure_class = "no_mail"
        self.last_wait_diagnostics = diag
        raise MailMissError(
            f"cloudflare_temp_email OTP timeout for {mailbox.address}", diagnostics=diag
        )

    def release(self, mailbox: Mailbox, *, success: bool, consumed: bool = False) -> None:
        # Worker addresses are disposable; the ledger records the submission.
        return None
