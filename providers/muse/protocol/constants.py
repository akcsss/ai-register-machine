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

DEFAULT_COUNTRY = os.environ.get("MUSE_COUNTRY", "hk")

# ---------------------------------------------------------------- fingerprints

# country → (CDP timezone override, browser locale)
GEO: dict[str, tuple[str, str]] = {
    "hk": ("Asia/Hong_Kong", "zh-HK"),
    "mo": ("Asia/Macau", "zh-MO"),
    "tw": ("Asia/Taipei", "zh-TW"),
    "jp": ("Asia/Tokyo", "ja-JP"),
    "kr": ("Asia/Seoul", "ko-KR"),
    "sg": ("Asia/Singapore", "en-SG"),
    "us": ("America/New_York", "en-US"),
    "uk": ("Europe/London", "en-GB"),
}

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
