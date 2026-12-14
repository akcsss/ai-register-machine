# muse.ai provider

In-process browser register for **muse.ai** accounts. Rides the **Shifter free
web proxy** (per-attempt country isolation via the `country=` param), clears
the Cloudflare Turnstile on the proxy gate, signs up with a catch-all domain
email, reads the OTP from one of the two mail channels (cloudflare_temp_email
Worker admin/JWT, or Gmail IMAP — exact-To match, concurrency-safe),
completes the profile (name + birthday), and — battle rule — **clicks the
final onboarding Continue**, without which the server parks the account on
the waitlist (waitlist != success).

## Stack

| Layer | Choice |
|-------|--------|
| Style | **In-process** (consumes `EmailSource`) |
| Browser | Real Chrome over CDP (Playwright/patchright sync), fresh profile per attempt |
| Egress | **Shifter web proxy** (browser → shifter.io directly; muse rides inside) |
| Mail | Dual channel: self-hosted **cloudflare_temp_email** (`muse_cfmail`, admin/JWT over HTTP) or the internal `muse_gmail` source (Gmail catch-all IMAP); `one_mail` admin catch-all also works (`profiles/muse-onemail.example.yaml`) |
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
| `MUSE_EMAIL_SOURCE` | empty | empty → auto: `CF_MAIL_URL` set → `muse_cfmail`, else `muse_gmail`; `muse_cfmail` forces the CF channel; any other value is a `register_core` source name (e.g. `one_mail`) |
| `CF_MAIL_URL` | — | cloudflare_temp_email **Worker backend** base (channel A). Set → beats the Gmail channel |
| `CF_MAIL_ADMIN_PASSWORD` | — | Worker admin password → list via `/admin/mails?address=` (no per-run mailbox creation) |
| `CF_MAIL_CUSTOM_AUTH` | — | Site-wide access password (`PASSWORDS`), if enabled |
| `CF_MAIL_CREATE_ADDRESS` | — | `1` = force `POST /api/new_address` even with an admin password (backend only accepts created addresses) |
| `ONEMAIL_API_BASE` / `ONEMAIL_ADMIN_KEY` / `ONEMAIL_DOMAINS` | — | one-mail admin channel (with `profiles/muse-onemail.example.yaml`) |
| `GMAIL_USER` | — | **required** Gmail inbox address (internal source only) |
| `GMAIL_APP_PASSWORD` | — | **required** 16-char app password |
| `IMAP_HTTP_PROXY` | empty | HTTP CONNECT tunnel for IMAP when direct is blocked |
| `MUSE_COUNTRY` | `hk` | Shifter exit country (`hk/mo/tw/jp/kr/sg/us/uk`) |
| `MUSE_INVITE_MODE` | empty | `pool` (redeem from pool + own_code回流) or `own_code_only` |
| `MUSE_REDEEM_CODE` | empty | Invite code to redeem for this account (fission child accounts) |
| `MUSE_EMAIL_STYLE` | `random` | `random` alias, or `fission` (main-account naming: 3 upper + 2 digits) |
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

## Fission (`providers/muse/scripts/fission_loop.py`)

Shell-outs to `register_core run` per attempt; success is attributed by
reading only the sink rows appended **after** the pre-run byte offset
(`read_sink_delta`) — the historical tail never counts. Subprocess timeout
kills the whole process group (Chrome never outlives the loop).

```bash
python providers/muse/scripts/fission_loop.py --code ABC123 --subs 1   # trial
python providers/muse/scripts/fission_loop.py --code ABC123 --subs 30  # 30 children
python providers/muse/scripts/fission_loop.py --code 码1,码2 --subs 30 # several codes
python providers/muse/scripts/fission_loop.py                # auto: 1 main → 30 children, loop
python providers/muse/scripts/fission_loop.py --rounds 1 --subs 5      # debug round
```

- Child success = sink row `ok=True` **and** `artifacts.redeemed_with == code`.
- `used_up` / `invalid` redeem reasons stop the code early (no wasted runs).
- Main accounts mint `MUSE_EMAIL_STYLE=fission` addresses (e.g. `GFR18@domain`)
  with `MUSE_INVITE_MODE=own_code_only`; their `artifacts.own_code` seeds the
  next 30 child attempts.
- Records: `accounts_fission.json` (completed rounds), `fission_attempts.jsonl`
  (every attempt), stop early with a `STOP` file in `providers/muse/output/`.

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
- **`country=` does not change the exit IP.** Shifter's free tier runs one
  fixed egress (85.195.109.194 / Frankfurt / AS29066) whatever `country=` says;
  the parameter only swaps locale + timezone. Per-country IP isolation is
  therefore impossible on the free proxy — useful to know before "try another
  country" is proposed as a fix for a per-IP wall.
- **Meta refuses signups with a modal dialog once the exit IP has minted too
  many accounts that day.** Wording varies: `You can't create a new account
  right now.` and `You aren't able to create an account based on the information
  you provided.` (~640×177, `role=dialog`, covers Confirm — `elementFromPoint`
  at the button returns the dialog). It can appear at OTP→profile or right
  after Confirm. `refused_reason()` normalises curly apostrophes and matches a
  marker set (`cannot/can't/unable/aren't able … create a new account`), never
  bare `Something went wrong`; the flow fails fast as
  `registration_disallowed` (RUN12: ~20s, `CONTRACT_EXIT:2`). It clears
  on Meta's own schedule — retry later or from a different egress.
- **The limit is not per-IP only — 2026-12-13 counter-evidence.** After the
  first 3 accounts (2026-12-12 12:26/13:52/15:13 UTC) every attempt was refused
  at profile Confirm regardless of: 12 distinct HK exits (`clash-*` proxy nodes,
  `proxy=true`; Tomorin/Komi/AWS HK; the dedicated `azure-hk-native-v4`
  native IP `104.208.65.233`), a clean DE `velia.net`-class exit, 8 email
  domains (tinyhost temp-mail **and** the one-mail catch-all `dengyie.tech`
  that produced the only success), all 4 device classes, and per-run canvas
  noise. So don't read "fresh IP" as "fresh identity": the refusal tracks a
  broader client/app signal. Practical consequence: **a fresh HK exit is not
  sufficient** — stop after 1–2 refusals, they harden the risk score.
- **IP-pool egress: only `type_clash_proxy` + `__node_<name>` actually pins.**
  On gateway `10.144.144.32:9101` the parametric username is
  `muse__region_<r>__type_clash_proxy__tier_standard[__node_<n>]`; any other
  `type_*` (`warp_ipv6`, `native_ipv4`, `residential`, …) is **silently
  ignored** and falls back to the region default exit (HK: `103.99.60.40`, a
  `proxy=true` IP). Use `GET :9100/v1/allocation/status` (no auth) for
  `node_stats` (node name / region / exit_ip / account_count) and
  `ip-api.com/json/<ip>` for the proxy flag. HK HKT/HKBN nodes
  (`clash-2697*`, `clash-2696*`) are TLS-broken for HTTPS through the gateway
  (`unexpected eof while reading`) — exclude them.
- **Fingerprint cover requirements (see `protocol/fingerprint.py`).** The
  launcher **must** start Xvfb at `1920x1080x24` (`xvfb-run -s "-screen 0
  1920x1080x24"`) — every device class targets that geometry, and a
  1280×1024 screen would clip the window and contradict the profile. Device
  UA/Client Hints/hardware are randomized per run; the **UI language is pinned
  to `en-US`** (`constants.UI_LOCALE`) while the **timezone follows the exit
  country** (`constants.GEO`), because muse.ai localizes its DOM from
  `Accept-Language` and every selector/word matcher here is English-only —
  a zh-HK browser gets `手機號碼或電郵地址` / `繼續` and the first form times
  out.
- **`add_init_script` never fires over `connect_over_cdp`.** patchright routes
  it through `install_inject_route()`, which only exists for Playwright-owned
  contexts; a raw CDP `Page.addScriptToEvaluateOnNewDocument` does not fire
  either (verified on example.com and muse.ai). `apply_fp_runtime()` patches
  every frame with `frame.evaluate` and must be re-run after navigation and
  after gate handling. `init_script` returns a bare IIFE expression with no
  trailing `;` — `evaluate(string)` wraps its argument in parentheses, so a
  statement form is a SyntaxError.
- **The profile is A/B-split into one or two steps.** Shape A: one
  `Finish creating your account` page with name + birthday. Shape B:
  `What's your birthday?` (three comboboxes only) → advance → name page.
  `wait_profile()` accepts both; B runs `fill_birthday` → `click_advance`
  (`Continue/Next/Confirm/Save/Agree/Done`) → wait for the name page.
- **Provisioning is a real state, not a failure.** After Confirm the funnel
  can sit on `Setting up Muse / Preparing… This may take a few minutes`.
  `classify_landing` returns the neutral `LANDING_SETUP`; `_await_landing`
  polls up to `LANDING_TIMEOUT_S=300s` and `/access` recheck keeps waiting too.
  Only a setup state that outlives that window fails (`provider`).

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
