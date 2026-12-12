"""Gmail catch-all mailbox: IMAP (app password) per-address OTP + EmailSource.

Ported from the toolkit's mail_watch.py. Registration emails use random
`<prefix>@MUSE_MAIL_DOMAIN` catch-all addresses that the domain forwards into
one Gmail inbox; OTP polling matches the **To:** header exactly so concurrent
attempts never cross-read each other's mail.
"""

from __future__ import annotations

import email as email_lib
import email.utils
import imaplib
import os
import random
import re
import string
import time
from email.header import decode_header, make_header
from pathlib import Path
from typing import Callable

from register_core.contracts import Mailbox, OtpCode, OtpWaitDiagnostics
from register_core.errors import MailMissError

from providers.muse.protocol.constants import (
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
