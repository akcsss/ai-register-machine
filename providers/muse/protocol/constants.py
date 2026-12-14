"""muse.ai register constants: targets, selectors, JS probes, fingerprints, identity pools.

Battle semantics ported from the standalone muse toolkit (muse_register.py /
shifter_proxy.py / mail_watch.py). Selectors and text probes are the
production-tested surface — change only with a live re-verification.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

# ---------------------------------------------------------------- targets

MUSE_TARGET = "https://muse.ai/"
MUSE_ACCESS = "https://muse.ai/access"

# Shifter free web proxy — the ONLY supported egress for the muse flow (the
# browser talks to shifter.io directly; muse traffic rides inside shifter's
# frame, so per-attempt country isolation comes from `country=`, not from a
# local upstream proxy).
SHIFTER_BASE = os.environ.get("MUSE_SHIFTER_BASE", "https://shifter.io/cn/web-proxy")

# ---------------------------------------------------------------- paths

PROTOCOL_DIR = Path(__file__).resolve().parents[1]
OUTPUT_DIR = PROTOCOL_DIR / "output"
PROFILE_ROOT = OUTPUT_DIR / "profiles"
SHOTS_DIR = OUTPUT_DIR / "shots"
# Append-only ledger for this-run email dedupe (fission email style).
LEDGER_FILE = OUTPUT_DIR / "accounts_ledger.jsonl"
INVITE_POOL_FILE = OUTPUT_DIR / "invite_pool.json"

# ---------------------------------------------------------------- env keys

ENV_MAIL_USER = "GMAIL_USER"
ENV_MAIL_PASSWORD = "GMAIL_APP_PASSWORD"
ENV_MAIL_DOMAIN = "MUSE_MAIL_DOMAIN"  # fallback: MAIL_DOMAIN (toolkit compat)
ENV_IMAP_PROXY = "IMAP_HTTP_PROXY"

# Self-hosted cloudflare_temp_email Worker (muse toolkit mail_watch.py style).
ENV_CF_MAIL_URL = "CF_MAIL_URL"
ENV_CF_MAIL_ADMIN = "CF_MAIL_ADMIN_PASSWORD"
ENV_CF_MAIL_AUTH = "CF_MAIL_CUSTOM_AUTH"
ENV_CF_MAIL_CREATE = "CF_MAIL_CREATE_ADDRESS"

DEFAULT_COUNTRY = os.environ.get("MUSE_COUNTRY", "hk")

# ---------------------------------------------------------------- fingerprints

# country → CDP timezone override (tracks the exit IP). The browser locale is
# NOT the region's native language: every DOM probe and text matcher in this
# provider is English-only (EMAIL_JS / CODE_JS / PROFILE_JS / BIRTHDAY_JS /
# refusal_reason), while muse.ai localizes its UI from Accept-Language. A
# zh-HK browser gets 「手機號碼或電郵地址」/「繼續」, the English selectors never
# match, and the run dies at the first form (observed 2026-12-13:
# `[email-form] 超时未出现`, page rendered 繁體中文). tz follows the exit region,
# the UI stays English — a very common en-US-UI / HK-tz desktop.
GEO: dict[str, str] = {
    "hk": "Asia/Hong_Kong",
    "mo": "Asia/Macau",
    "tw": "Asia/Taipei",
    "jp": "Asia/Tokyo",
    "kr": "Asia/Seoul",
    "sg": "Asia/Singapore",
    "us": "America/New_York",
    "uk": "Europe/London",
}

# UI/locale language presented to muse.ai. See the GEO comment above: the flow
# is English-only, so this must stay English for any exit region.
UI_LOCALE = os.environ.get("MUSE_UI_LOCALE", "").strip() or "en-US"

FP_INIT = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'languages', {get: () => %s});
"""

# ---------------------------------------------------------------- form probes

# muse.ai is rendered inside a /service/ iframe (OIDC-hosted signup); all form
# probes evaluate against that frame, never the top page.
EMAIL_JS = """() => {
    const i = document.querySelector('input[placeholder*="Mobile number or email"]');
    const b = [...document.querySelectorAll('button')]
        .some(e => (e.innerText||'').trim() === 'Continue' && e.getBoundingClientRect().width > 0);
    return !!(i && b);
}"""
CODE_JS = """() => {
    const t = document.body ? document.body.innerText : '';
    const i = [...document.querySelectorAll('input')].find(e => e.getBoundingClientRect().width > 0 &&
        (/code/i.test(e.getAttribute('aria-label') || '') || /code/i.test(e.placeholder || '') || e.inputMode === 'numeric'));
    return (/Enter your code|6-digit/i.test(t) && !!i);
}"""
PROFILE_JS = """() => {
    const t = document.body ? document.body.innerText : '';
    const i = document.querySelector('input[aria-label="First name"], input[placeholder="First name"]');
    return /Finish creating your account/i.test(t) && !!i;
}"""
# Meta A/B-splits the profile into two steps: first "What's your birthday?"
# (three comboboxes only), then the name page. Both shapes are accepted.
BIRTHDAY_JS = """() => {
    const t = document.body ? document.body.innerText : '';
    const n = document.querySelectorAll('[aria-label="Month"], [aria-label="Day"], [aria-label="Year"]').length;
    return /(your birthday|birthday)/i.test(t) && n >= 2;
}"""
# Meta's identity/age gate: muse.ai/access/verification renders "Confirm your
# age" with "Upload ID photos" / "Use a credit card" / social-profile options.
# Seen on the VM-native US exit right after the birthday step (muse_live_us5);
# no skip control, so the flow cannot proceed and must say why.
AGE_VERIFY_JS = """() => {
    const t = document.body ? document.body.innerText : '';
    return /Confirm your age/i.test(t) && /(Upload ID|credit card)/i.test(t);
}"""

# Onboarding "continue" buttons — the last step MUST be clicked, otherwise the
# server parks the account on the waitlist (battle rule; see README).
CONTINUE_TXT = re.compile(
    r"^(continue|continue to muse|get started|get started with muse|"
    r"agree and continue|accept and continue|next)$", re.I)

# ---------------------------------------------------------------- identity pools

FIRST_NAMES = (
    "Daniel", "Emily", "Michael", "Sarah", "James", "Olivia",
    "Ethan", "Chloe", "Ryan", "Grace", "Kevin", "Alice", "Noah", "Sophie",
)
LAST_NAMES = (
    "Hayes", "Carter", "Miller", "Bennett", "Collins", "Foster",
    "Reed", "Walker", "Brooks", "Turner", "Parker", "Bailey",
)
BIRTH_MONTHS = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November",
)

MONTHS: dict[str, str] = {
    "January": "01", "February": "02", "March": "03", "April": "04",
    "May": "05", "June": "06", "July": "07", "August": "08",
    "September": "09", "October": "10", "November": "11", "December": "12",
}

# ---------------------------------------------------------------- landing

# Landing states: ready / waitlist / login / onboarding / setup / unknown.
LANDING_READY = "ready"
LANDING_WAITLIST = "waitlist"
LANDING_LOGIN = "login"
LANDING_ONBOARDING = "onboarding"
# Account created but still provisioning ("Setting up Muse / Preparing…");
# neutral state: keep polling, never fail and never click anything.
LANDING_SETUP = "setup"
# Meta refused the signup outright ("Something went wrong / You can't create a
# new account right now") — usually a per-IP rate limit after a few accounts.
# Terminal for this attempt: no retry inside the same session.
LANDING_BLOCKED = "blocked"
LANDING_UNKNOWN = "unknown"

# ---------------------------------------------------------------- timing defaults

GATE_TIMEOUT_S = 180.0
EMAIL_READY_TIMEOUT_S = 60.0
OTP_TIMEOUT_S = 180.0
LANDING_TIMEOUT_S = 300.0
FINISH_ONBOARDING_TIMEOUT_S = 180.0
ROUND_TIMEOUT_S = 900.0
FISSION_SUBS = 30
