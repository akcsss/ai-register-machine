# muse.ai provider

In-process browser register for **muse.ai** accounts. Rides the **Shifter free
web proxy** (per-attempt country isolation via the `country=` param), clears
the Cloudflare Turnstile on the proxy gate, signs up with a catch-all domain
email, reads the OTP over Gmail IMAP (exact-To match, concurrency-safe),
completes the profile (name + birthday), and — battle rule — **clicks the
final onboarding Continue**, without which the server parks the account on
the waitlist (waitlist != success).

## Stack

| Layer | Choice |
|-------|--------|
| Style | **In-process** (consumes `EmailSource`) |
| Browser | Real Chrome over CDP (Playwright/patchright sync), fresh profile per attempt |
| Egress | **Shifter web proxy** (browser → shifter.io directly; muse rides inside) |
| Mail | `one_mail` admin catch-all (`profiles/muse-onemail.example.yaml`) or the internal `muse_gmail` source (IMAP) |
| Secret | invite `own_code` (30 uses) when invite ops run; else the account artifact |

## Host requirements

- **Headed-capable host**: a real Chrome/Chromium build on disk
  (`CHROME_PATH` overrides). On headless Linux use Xvfb — the browser is
  launched with a real window (anti-fingerprint), not `--headless`.
- The catch-all domain must forward `*@domain` into the Gmail inbox, and the
  inbox needs 2FA + an **app password**.
- No Clash / nodes.json needed — country isolation is Shifter's job.

## Env

| Var | Default | Meaning |
|-----|---------|---------|
| `MUSE_MAIL_DOMAIN` (or `MAIL_DOMAIN`) | — | **required** catch-all domain |
| `MUSE_EMAIL_SOURCE` | empty | empty/`muse_gmail` → internal Gmail source; else a `register_core` source name (e.g. `one_mail`) |
| `ONEMAIL_API_BASE` / `ONEMAIL_ADMIN_KEY` / `ONEMAIL_DOMAINS` | — | one-mail admin channel (with `profiles/muse-onemail.example.yaml`) |
| `GMAIL_USER` | — | **required** Gmail inbox address (internal source only) |
| `GMAIL_APP_PASSWORD` | — | **required** 16-char app password |
| `IMAP_HTTP_PROXY` | empty | HTTP CONNECT tunnel for IMAP when direct is blocked |
| `MUSE_COUNTRY` | `hk` | Shifter exit country (`hk/mo/tw/jp/kr/sg/us/uk`) |
| `MUSE_INVITE_MODE` | empty | `pool` (redeem from pool + own_code回流) or `own_code_only` |
| `MUSE_OTP_TIMEOUT` | `180` | OTP poll window (seconds) |
| `MUSE_SHIFTER_BASE` | shifter.io/cn | Override the proxy base |
| `MUSE_KEEP_BROWSER` | `0` | `1` = keep the window (attended debug) |
| `CHROME_PATH` | auto | Pin the Chrome binary |

Credentials live in `providers/muse/.env` (gitignored) — copy
`.env.example`.

## Run

```bash
./register.sh muse [count]          # hub → register_core pipeline
./register.sh core run -p muse -n 1 # explicit layered path
./register.sh smoke muse            # static shape + env check (LIVE=1 for n=1)
```

Serial only (`--threads 1`): each attempt owns a real Chrome window.
Batch concurrency comes from multiple runner processes (see
`scripts/fission_loop.py` for the 1 main + 30 children invite pipeline).

## Artifacts

- `providers/muse/output/` (0700)
- `providers/muse/output/muse-<email>-<ts>.json` (0600) — this-run deliverable
  (email / name / birthday / otp_code / own_code / exit_ip / session_tag)
- `providers/muse/output/pipeline.jsonl` — sink (0600)
- `providers/muse/output/accounts_ledger.jsonl` — submitted-email ledger
  (fission address dedupe)
- `providers/muse/output/invite_pool.json` — invite code pool (file-locked)

## Gate quirks (sandbox-verified 2026-12-12)

- **The Shifter cookie consent overlay intercepts every click.** While
  `#shifter-cmp-backdrop` is up (full-screen, `z-index: 2147483646`,
  `pointer-events: auto`), `elementFromPoint` at any widget coordinate returns
  the backdrop — the captcha is never touched. `handle_gate` therefore calls
  `dismiss_cmp()` first (「全部允许」, falling back to 「允许所选」/「拒绝」/close)
  on every attempt.
- **The Turnstile widget is not a `challenges.cloudflare.com` iframe.** It is
  a shadow-DOM custom element `<cap-widget>` (260×58, checkbox column ~30px
  from its left edge). `captcha_rect` probes `cap-widget` first, a real CF
  iframe second, and legacy text offsets last. `try_turnstile_inframe()` only
  runs when a CF iframe actually exists.
- **The OTP sender is `security@account.meta.com`** (muse.ai is a Meta
  property). `one_mail.poll_otp` treats `sender_hint` as a hard sender
  substring filter — hinting `"muse"` silently drops every code and always
  ends in a 180s `mail_miss`. The adapter passes `"account.meta.com"`.

## Error kinds

| Flow step | kind |
|-----------|------|
| Turnstile / gate timeout | `captcha` |
| OTP timeout | `mail_miss` |
| waitlist landing | `registration_disallowed` |
| browser/CDP launch | `session` |
| form/profile/landing issues | `provider` |

## Non-goals

- BitBrowser engine (Windows-only local API) — not ported.
- No CPA path: muse accounts are end-user accounts, nothing to inject.
