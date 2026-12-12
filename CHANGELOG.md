# Changelog

All notable changes to this project are documented in this file.

Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
project versioning follows [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- **muse.ai provider（`providers/muse/`）**：in-process 浏览器注册（真实
  Chrome CDP + patchright，每轮独立 profile），出口走 Shifter 免费网页代理
  （`country=` 参数按轮隔离国家），Turnstile 守门拟人点击；邮箱为内置
  `muse_gmail` EmailSource（catch-all 域转发 Gmail + 应用专用密码 IMAP，
  UID SEARCH TO 精确匹配防串号）；资料页姓名+生日下拉回读校验；**收尾
  Continue 必须点掉（waitlist ≠ 成功）**。邀请码 1 主号拉 30 子号裂变
  （`scripts/fission_loop.py`，池文件锁）。secret：邀请 `own_code`（30 次）→
  `invite_code`，否则 `none`（账号本体在 0600 artifact）。错误分类：
  gate→`captcha` / OTP 超时→`mail_miss` / waitlist→`registration_disallowed` /
  浏览器→`session`。this-run 硬规则：`validate_this_run` 要求
  `session_tag` + email 一致 + `landing=="ready"`，无标记 ok=True 一律翻转
  为 fatal。hub `./register.sh muse [count]`（`MUSE_LEGACY=1` 回滚旧
  runner），smoke 静态检查 + `MUSE_SMOKE_LIVE=1` 实测 n=1。
- **通用 Cloudflare 盾求解层 `register_core/cf_solver.py`**：接入 slidex
  打码站（captcha.run 兼容 v2 协议）新增的 `turnstile` / `cf_clearance`
  任务类型。`solve_turnstile_token()` 返回 token，
  `solve_cf_clearance()` 返回绑定了出口 IP + UA 的 `CFClearanceResult`。
  站点默认走自建主站 `10.144.144.9:8077`，连接失败自动切冷备
  `10.144.144.88:8077`（`CAPTCHA_RUN_BASE` / `CF_SOLVER_BASE` 可覆盖）；
  key 走 `CAPTCHA_RUN_KEY`。**同出口 IP 铁律**：调用方必须传注册浏览器
  同一条上游代理串（带凭据），不是本地代理桥。失败分类：求解侧失败 →
  `kind="captcha"`（永不隔离出口 IP，与 `util/proxy.py` 既有语义一致）、
  传输失败 → `kind="network"`；401 确定性不可重试。
- **grok 遗留路径主动求解接线（默认关闭）**：`getTurnstileToken()` 开头新增
  `cf_solver_enabled` 门控分支——开启且 `CAPTCHA_RUN_KEY` 已配置时，从
  DOM 抓 `[data-sitekey]` 主动求解并回填 `cf-turnstile-response`（React
  native setter，与既有二次复用同款）；求解失败/超时/无 sitekey/本地代理
  端口一律原样回落既有被动轮询，现有逻辑一行未动。新配置键
  `cf_solver_enabled`（默认 `false`）、`cf_solver_timeout`（默认 120s，
  钳制 15-150s），env `CF_SOLVER_ENABLED` / `CF_SOLVER_TIMEOUT` 可覆盖。
  关闭时行为零变更。

### Added

- **console.nace.ai provider** (in-process browser): referral invite →
  Cloudflare Turnstile (invisible/PRIME CONTROL) → Supabase email OTP →
  `/dashboard` → reveal a fresh `nace_sk_…` **API key**. Hub
  `./register.sh nace [count]`, aliases `nace-ai` / `nace.ai` / `drex`. Drives
  DrissionPage with a bundled **MV3** Turnstile patch (the repo-root
  `turnstilePatch/` is MV2 and crashes Chrome 149+). Default mailbox is
  `hotmail` — a real inbox is required because Cloudflare Email Routing drops
  nace.ai OTP for the project temp domains. Serial only (each attempt owns a
  browser); requires a browser-capable host with a display/Xvfb. Success =
  this-run `secret_kind=api_key` + new `0600` `nace-*.json`. No CPA inject.
  Key is minted on `/dashboard/api-keys` via the **Create key** modal (revealed
  once in a readonly `input[aria-label="New API key"]`). Full provider run
  verified 2026-10-11: `ok=True`, `secret_kind=api_key`, live key
  `POST https://console.nace.ai/v1/systemone` (model `drex-v1.5`) → HTTP 200.
- **z.ai (ZCode Coding Plan) provider** (in-process, `providers/zai/`): two-stage
  email signup (signup → verify-link → Complete Registration) producing a chat.z.ai
  JWT (`secret_kind="jwt"`). Mailbox = one-mail catch-all prefix invention read via
  unified admin API with client-side `to_addr` filtering (decoupled from address-row
  name alignment). Receipt chain immune to slidex false-success (signup POST NET tap
  → fresh-link baseline dedup → JWT email-claim gate); fresh-session rotation with
  cookie_id churn and per-session hard timeouts. Operator-explicit hub join
  (`./register.sh zai-join`) with pool-verify gate (`register_core/verify/zai_hub.py`).
  Handles are natural-word alnum-only (dot-blackhole lesson) with dual uniqueness
  preflight. Tests: `tests/unit/test_zai_provider.py`.

- **typesafe.ai / jev console provider** (in-process): Stytch magic-link →
  `/api/auth/callback` → `/api/api-keys`. Hub `./register.sh typesafe [count]`,
  aliases `jev` / `typesafe-ai`. Default mailbox is tinyhost (full body).
  Success = this-run `secret_kind=api_key`. Does **not** copy the original
  512/256 farm defaults. No CPA inject. pxed smoke 2026-09-22: `./register.sh
  typesafe 1` → `CONTRACT_EXIT:0` this-run `api_key` (rsync to `/data/grok-register`;
  not GitHub CI — §7 only deploys SPA).
- **typesafe probe-before-allocate**: GET+parse `console.typesafe.ai/login`
  before tinyhost allocate (Clash preflight is skipped for `egress=clash`).
  Hub `./register.sh smoke typesafe` is probe-only; `TYPESAFE_SMOKE_LIVE=1`
  for n=1. Control-plane `StartRunRequest.product` accepts `typesafe`.

### Changed

- typesafe no longer appends full `api_key` to `accounts.jsonl`. Deliverable is
  this-run `0600` `typesafe-*.json` under a `0700` output dir. Session parse
  failures attach a short `$ACTION` HTML snippet.
- typesafe console probe now classifies 5xx as `network` / 4xx as `session`
  (same as login GET) and forwards the parsed `$ACTION` into `register_one`,
  so allocate is not followed by a second login GET unless magic-link POST
  needs a refresh. Mailbox timeout stays `mail_miss`. Verifier `live=True`
  is still shape-only (no spend). Magic-link extract parses query order.

### Fixed

- **muse 落地页把「provisioning 中」误判成未知（2026-12-12 沙盒实测修复）**：
  Confirm 之后账号会出现 `Setting up Muse / Preparing… This may take a few
  minutes` 页，旧逻辑不认这一态，落 `unknown` 后 60s 就收工。现新增中性态
  `LANDING_SETUP`（既不判失败也不点击），`_await_landing` 轮询上限提到
  `LANDING_TIMEOUT_S=300s`，`recheck_access` 里 `/access` 复核同样按 5s 节奏
  继续等；300s 仍是 setup 才按 `provider` 失败并落
  `landing_setup_timeout.png`（此前 RUN6 就是在这里误杀）。
- **muse 被 Meta 拒绝建号时白烧超时（2026-12-12 实测修复）**：同一出口 IP
  当天建号过多后，Meta 用模态框回绝——
  `Something went wrong / You can't create a new account right now.`（另一
  变体 `You aren't able to create an account based on the information you
  provided.`）。旧逻辑把它当成普通页面，`landing=unknown` 后两个超时
  （120s + 300s）全部烧完才失败。现 `refused_reason()` 按标记集归一识别
  （弯引号先归一成 `'`，只认建号相关措辞，不碰 `Something went wrong. Try
  again.` 这类瞬态错误），`classify_landing` 首判 `LANDING_BLOCKED`；
  `wait_frame` 每次轮询、`fill_birthday` 每次尝试、Confirm 之后 8s 窗口都
  扫全帧拒绝语，命中即 `registration_disallowed` + ledger `failed` + 截图。
  实测 RUN12 约 20s 报 `muse[landing]: Meta 拒绝建号（…）`，`CONTRACT_EXIT:2`
  （此前 RUN7/RUN8/RUN9 各烧 2–6 分钟）。**甩锅边界**：拒绝是 Meta 侧对
  出口 IP 的当天限额，`country=` 只改 locale/时区**不换出口 IP**（Shifter
  免费层固定 85.195.109.194 / Frankfurt / AS29066），换国家绕不过去。
- **muse 资料页 Meta A/B 拆成两步时必然 timeout（2026-12-12 实测修复）**：
  一部分会话不是单页 `Finish creating your account`（姓名 + 生日），而是先
  `What's your birthday?`（仅三个下拉）再姓名页。旧 `wait_frame(PROFILE_JS)`
  只认单页形状，于是 RUN10 稳定 `[profile-form] 超时未出现`。现新增
  `BIRTHDAY_JS` + `wait_profile()`（返回 `("name"|"birthday", frame)`，
  两形状都连中两次才算就绪），拆分布 shape 走 `fill_birthday` → `click_advance`
  （`Continue/Next/Confirm/Save/Agree/Done` 首个可见可用按钮）→ 再等姓名页；
  单页 shape 仍按原路径，只是生日回读复用 `fill_birthday`。
- **muse 资料页点击被拒绝弹窗盖住时每次白等 30s（2026-12-12）**：`pick_option`
  的 `combo.click()` 默认 30s 超时，被模态框挡住时 3 轮 × 3 下拉会卡几分钟。
  现点击带 `timeout=4000`，被盖时立刻落到 `page_refusal` 判定。
- **muse 超时现场无取证（2026-12-12）**：`wait_frame` 超时前多打一行
  `frames: <url :: 文本>` 全帧指纹，`wait_profile` 每 20s 及超时打
  `step_controls`（可见 input/button + disabled 标记）。以后 Meta 再改页面
  形状，日志本身带证据，不用再临时写 CDP 探针。
- **muse gate 永远点不过：Shifter Cookie 同意遮罩吃掉全部点击（2026-12-12
  沙盒实测修复）**：验证弹层之下还有 `#shifter-cmp-backdrop`——1280×900、
  z-index 2147483646、`pointer-events: auto` 的全屏遮罩；`elementFromPoint`
  证明三次拟人点击全落在遮罩上，Turnstile 根本没被碰到。现在 gate 每轮先
  `dismiss_cmp()` 点「全部允许」（回退「允许所选」/「拒绝」/关闭钮），再点
  验证控件。同时确认真实控件不是 `challenges.cloudflare.com` iframe，而是
  shadow-DOM 自定义元素 `<cap-widget>`（260×58，checkbox 在左缘约 30px）：
  `captcha_rect` 改为 cap-widget 优先、CF iframe 次之、文本坐标最后兜底，
  `try_turnstile_inframe()` 仅在页面确有 CF iframe 时启用。修复后 gate 11s
  通过（此前 RUN2/RUN3 三次点击必超时）。
- **muse OTP 永远匹配不到：sender_hint 与实际发件域不符（2026-12-12 实测
  修复）**：muse.ai 是 Meta 产品，注册验证码由
  `security@account.meta.com` 发出；`one_mail.poll_otp` 的 `sender_hint`
  是硬过滤（发件人子串匹配），旧值 `"muse"` 让每封码都被跳过，必然 180s
  `mail_miss`（实测 one-mail 里码就在，流程却超时）。改为
  `sender_hint="account.meta.com"`，RUN5 正常收码并完成注册。
- **grok CF 主动求解的 sitekey 抓取走错路径（2026-11-16 实测修正）**：
  真实 x.ai 注册页在浏览器 `innerHTML` 里的 RSC flight payload 是**转义**
  形态 `sitekey\":\"0x4…`（引号前带反斜杠），而旧主正则要求未转义引号，
  **从未命中**——实际是靠兜底的「整页任意 0x4 令牌」兜住的。页面上一旦出现
  第二个 0x4 形状 token（nonce 等），兜底就会抓错。主正则改为引号前允许
  一个可选反斜杠（`sitekey\\?["']\s*:\s*\\?["'](0x…)`），转义/未转义两种
  形态都命中。sitekey 模式提为 `_SITEKEY_RSC_PATTERN` / `_SITEKEY_SCRIPT`
  共享常量（JS 字面量与 Python `re` 同源，避免两边漂移），并新增 5 条离线
  回归测试（转义/未转义/decoy 优先/无 sitekey/脚本与常量一致）。
  验证方式：真 Chrome + 真实页面存档实测主正则命中（非兜底）。
- **one-mail admin 通道别名查询的 gmail 归一（2026-11-16）**：x.ai 把验证码
  投给聚合账号底址，one-mail D1 入库也是底址，注册侧只有自己造的
  `u+grk1@gmail.com`。查询候选现按 gmail 三件套归一（剥 `+tag`、剥 `.`、
  `googlemail.com`→`gmail.com`），别名查询空结果后退回规范底址再查。
  注：点号变体**绕不开** x.ai 的同地址 rate-limit（x.ai 限流前同样归一
  gmail 地址），本归一只解决查询侧对齐。
- **one-mail 收件人大小写契约（2026-11-16，客户端侧复核）**：one-mail 的
  `emails.to_addr` 读侧已改 `COLLATE NOCASE`（one-mail PR #180），写侧归一
  成小写；worker 的 `buildVerifAddrClause` 会把 `addr` 入参统一 `lower()`。
  **客户端因此不需要自己造小写候选**——多打一个候选只是白花一次 HTTP，
  且会掩盖「服务端没归一」的真实故障。`_subaddress_variants` 保持只做
  gmail 底址归一，`addr` 按原样发送；新增 2 条离线回归测试锁死该契约
  （不产生重复小写候选 / `addr` 原样发送）。
- typesafe batch (`./register.sh typesafe N` with N>1): continue on
  `mail_miss`/`network` (hard kinds still stop), in-process workers default 8
  capped at 32, unique `typesafe-*.json` names. Pipeline fan-out is only for
  typesafe/chatgpt — grok `--threads` still belongs to the child runner.
  pxed this-run 2026-09-22: `./register.sh typesafe 100` → `CONTRACT_EXIT:0`
  ok=97 fail=3 (`mail_miss`×3) `stopped_reason=""`; 97 new `0600`
  `typesafe-*.json`; no `accounts.jsonl` append; no CPA inject.
- typesafe mail poll with `sender_hint=typesafe` returns the Stytch URL
  before any OTP-shaped token in the same body. Mail-miss diagnostics come
  from this attempt's `MailMissError`, not the shared EmailSource slot
  (n=100 workers were overwriting each other's wait stats). Deployment drift
  is logged once per process.
- pxed this-run 2026-09-22 (after the mail-parse fix): `./register.sh typesafe
  100` → `CONTRACT_EXIT:0` ok=98 fail=2 (`session` / send_magic_link HTTP 500).
  Then `./register.sh typesafe 1000` (8 workers, `--no-fail-fast`,
  `rotate=off`) → `CONTRACT_EXIT:0` ok=976 fail=24
  (`mail_miss`×17, `session`×5, `oauth_callback`×2); 976 new `0600`
  `typesafe-*.json`; no `accounts.jsonl` append; no CPA inject.
- README acknowledges the [LINUX DO](https://linux.do/) community.
- **muse 指纹覆盖层 `providers/muse/protocol/fingerprint.py`（2026-12-13 新增）**：
  Xvfb 下的 Chromium 每轮都是同一个自动化签名（X11 UA、SwiftShader
  Vulkan renderer、1280×1024 屏、字体宽度全同、`navigator.webdriver` 未清），
  正是 Meta 按设备聚类的前提。新增 4 个自洽的消费级设备类
  （`win-intel-uhd630` / `win-nvidia-gtx1660` / `win-amd-rx6600` / `mac-m1`），
  每轮随机取一个；UA 按 Chrome UA-reduction 冻结为 `154.0.0.0`，
  Sec-CH-UA brand 表含 branded `Google Chrome`（不是 Chromium-only），
  `platform`/`hardwareConcurrency`/`deviceMemory`/WebGL1+2 的 UNMASKED
  vendor+renderer 全部互相一致；`fullVersion` 用真实构建 `154.0.8037.57`
  （`MUSE_CHROME_VERSION` 可覆盖）。canvas 读回按轮写 ±1 噪声（同一机器
  字体/光栅器逐字节相同，否则每次聚成同一台设备）。12 项单测含
  `node --check` 校验生成的 JS。
- **muse 指纹注入通道修正**：patchright 的 `add_init_script` 在
  `connect_over_cdp` 上下文里是空操作（走 `install_inject_route()`，该函数
  只对 Playwright 自有 context 存在；裸 CDP `Page.addScriptToEvaluateOnNewDocument`
  同样不触发，已在 example.com / muse.ai 实测）。新增
  `apply_fp_runtime()` 逐帧 `frame.evaluate` 注入，导航后与 gate 处理后各
  重打一次（muse.ai 保持单一 document，`?aymh_complete=1` 是 history 改写，
  故运行时补丁不会丢）。`init_script` 生成裸 IIFE 表达式、无尾 `;`
  （`evaluate(string)` 会包进括号，语句式会 SyntaxError）。
- **muse 界面语言必须固定英文（2026-12-13 实测修复）**：muse.ai 按
  `Accept-Language` 本地化，而本流程的 DOM 探针与文案匹配全是英文
  （`EMAIL_JS` / `CODE_JS` / `PROFILE_JS` / `BIRTHDAY_JS` /
  `refused_reason`）。指纹层开始真正下发 `acceptLanguage` 后，`zh-HK`
  让页面渲染成繁体（`手機號碼或電郵地址` / `繼續`），`[email-form]` 直接
  超时。现 `constants.GEO` 只保留 country→tz（跟出口地区），UI 语言由
  `UI_LOCALE` 固定 `en-US`（`MUSE_UI_LOCALE` 可覆盖），`navigator.languages`
  按 `[locale, base, en]` 去重（英文时不会出现 `["en-US","en","en"]`）。
- **tinyhost 无时区时间戳被误判为过期（2026-12-13 实测修复）**：Meta 的
  注册邮件时间戳是 PST，tinyhost 重排成 ISO 时**丢掉 offset**
  （`2026-12-12T11:15:23` 实为 19:15 UTC 到达）。旧逻辑按 UTC 解释后读成
  8 小时前，`since = started - 15` 的新鲜度阈值直接把它丢掉 → 码明明在
  邮箱里却报 `mail_miss`（`tln1pc4ekq@novasub.click` 码 748382 即此）。
  现 `_parse_mail_ts()` 返回 `(epoch, tz_known)`，**只有带显式 offset/Z 的
  时间戳才参与新鲜度裁剪**；地址每轮新铸、`used_codes` 已做去重，缺 offset
  时宁可多收一封也不漏码。9 项单测覆盖 naive/Z/+08:00/epoch/空值。

## [1.6.4] - 2026-07-16

### Added

- **Register ↔ nodes adaptation**: preflight probe gate before batch registration
  - `NodeManager.preflight` / `mark_result` / quarantine after `REGISTER_NODES_MAX_FAIL`
  - `preflight_nodes_for_register` seeds healthy-only `proxy_list` for list/auto
  - `report_attempt_proxy_result` feeds register outcomes back into catalog + live rotator
  - Pipeline runs preflight once, then marks/drops dead proxies per attempt
- Heuristic `is_proxy_network_failure` — never quarantines mail_miss / captcha / registration_disallowed
- Fail-fast when `egress=list` has zero healthy nodes after probe
- Tests: preflight, quarantine, pipeline skip-dead, pool drop

### Changed

- `enabled_nodes(healthy_only=True)` now means `last_ok is True` only (register path)
- Hard-failed nodes excluded from rotation until they pass probe again

## [1.6.3] - 2026-07-16

### Changed

- **Purity pass for egress UX**
  - `nodes import` **merges by URL** into `nodes.json` (add/update/keep); `--replace` for full overwrite
  - Clash Verge profile scan is **opt-in** (`--from-clash-verge`), not default
  - `nodes list` prints a **sample summary** by default (`--all` for full dump)
  - `nodes clear --yes` empties HTTP catalog without touching protocol runtime
  - `auto` egress only uses **known-healthy** (`last_ok=true`) catalog entries; unprobed bulk no longer blocks core
  - Docs/CLI primary backends: `list|core|direct` (auto/clash advanced)
  - Canonical script: `scripts/import_nodes.py`; `import_clash_to_nodes.py` deprecated alias

### Added

- Merge plan in import/dry-run JSON (`added`/`updated`/`kept`/`dropped`)
- Tests for merge/replace and auto healthy-list behavior

## [1.6.2] - 2026-07-16

### Added

- **Light node convert pipeline** (`register_core/nodes/convert/`): parse → validate → split → pack
- Inputs: Clash/mihomo YAML, V2Ray/Xray JSON outbounds, share URI lines (ss/vmess/vless/trojan/http/socks)
- CLI: `python -m register_core nodes import|validate` (dry-run, format force, no register-path weight)
- Legality report rejects missing type/server/port/uuid/…; dialable → `nodes.json`, protocol → `runtime.yaml`
- Compat: `scripts/import_clash_to_nodes.py` is a thin wrapper over the same pipeline
- Tests: `test_nodes_convert.py`

### Notes

- mihomo remains optional runtime for protocol nodes only; HTTP/SOCKS path needs no core
- Conversion is opt-in CLI — register pipeline only consumes artifacts

## [1.6.1] - 2026-07-16

### Added

- **Egress backend switch**: `core` | `clash` | `list` | `direct` | `auto`
- CLI: `python -m register_core nodes egress show|set|which`
- CLI/env: `--egress` / `REGISTER_EGRESS` / `CHATGPT_EGRESS`
- Persist preference: `.nodes/config/egress.mode`
- Tests cover clash vs core isolation and direct no-proxy

## [1.6.0] - 2026-07-16

### Added

- **Embedded mihomo mini-core** under `.nodes/bin/mihomo` + `.nodes/config/runtime.yaml`
- `register_core/nodes/core_runtime.py` + CLI: `nodes core start|stop|status|select|proxies|url`
- `scripts/import_clash_to_nodes.py` — copy Clash Verge YAMLs into project path and pack runtime
- `scripts/bootstrap_nodes_core.sh` — download official MetaCubeX mihomo for the host arch
- `util/proxy.py` can auto-start core and use `http://127.0.0.1:17897` when HTTP catalog empty

### Notes

- Protocol nodes (vless/ss/vmess/trojan/…) live in project runtime YAML; dialable HTTP/SOCKS still in `nodes.json`
- No dependency on Clash Verge UI / system TUN / `:7897` for ChatGPT path
- `.nodes/` is gitignored (binary + credentials)

## [1.5.0] - 2026-07-16

### Added

- **Project-owned node runtime** (`register_core/nodes/`): catalog (`nodes.json` / `nodes.txt`), health probe (`curl_cffi` → ipify), `NodeManager` rotation, CLI `python -m register_core nodes list|check|add|urls`
- `register_core/util/proxy.py` seeds list-mode pool from nodes catalog when `PROXY_LIST` empty
- Examples: `nodes.example.json`, `nodes.example.txt`; gitignore for credential catalogs
- Tests: `test_register_core_nodes.py` (catalog, manager, proxy util, pipeline wiring)

### Changed

- ChatGPT runner / adapter: **no default Clash `127.0.0.1:7897`** — egress from `nodes.json` / `PROXY_LIST` / explicit `CHATGPT_PROXY`
- Docs: ARCHITECTURE egress section; ChatGPT README + hub help describe nodes-first path

### Notes

- Operators supply HTTP/SOCKS proxy endpoints they control; Clash mode remains optional legacy for Grok browser only

## [1.4.1] - 2026-07-15

### Added

- **Self-controlled egress for layered providers**: `register_core/util/proxy.py` wires existing `proxy_rotate` **list** mode into `Pipeline` + `register_core` CLI + ChatGPT runner
- CLI: `--proxy`, `--proxy-list`, `--proxy-rotate {off,list,clash}`, `--proxy-rotate-every`, `--proxy-rotate-required`
- Env: `CHATGPT_PROXY_LIST` / `PROXY_LIST` auto-enables list mode (no Clash node selection)

### Notes

- Preferred path is **list** of explicit upstream URLs — register machine owns the node pool; Clash may only be a local forwarder, not a selector dependency
- Clash domain-group mode remains available for Grok browser paths; ChatGPT docs steer operators to list mode

## [1.4.0] - 2026-07-15

### Added

- **ChatGPT / OpenAI platform provider** (`providers/chatgpt/`): in-process protocol register via `curl_cffi` + Sentinel PoW + `EmailSource` (default `gmail_imap`); hub `./register.sh chatgpt`
- `register_core/providers/chatgpt_adapter.py` + `verify/chatgpt_token.py` (offline token shape gate)
- Unit tests: `test_chatgpt_provider.py` (attribution, redact, verifier, registry)
- Gmail OTP extractor: HTML strip + OpenAI “temporary verification code” patterns (was poisoned by CSS hex numbers)

### Notes

- ChatGPT path does **not** auto-inject tebi/CPA; secrets land in `providers/chatgpt/output/` (0600, gitignored)
- Live path verified through authorize → OTP validate; final `create_account` may still return `registration_disallowed` (IP/domain risk) — Manual-required

## [1.3.0] - 2026-07-15

### Added

- **Desktop GUI deep polish**: thread-safe `ui_queue` pump, form lock while running, validation focus/tab jump, log cap, copy log / open results, persist `register_count`
- **Desktop GUI redesign** (`grok_register_ttk.py`): Notebook tabs (基础 / 邮箱 / 进阶)、邮箱服务商字段动态显隐、右侧进度条与彩色日志
- **Multi-provider hub**: `./register.sh` (`grok` / `mimo` / `core` / `smoke`)
- **`register_core/`** layered framework: contracts, email sources, provider adapters, verify, sink, pipeline, CLI
- **`providers/mimo/`**: Xiaomi MiMo API Key registration (Node/Playwright `register-one.js`, Geetest slide, tinyhost OTP)
- MiMo → CPA OpenAI-compat helper (optional, local): `providers/mimo/inject_cpa_openai.py` (does **not** touch production by default)
- Unit tests: `test_register_core_layers.py`, `test_mimo_cpa_openai_inject.py`
- Grok Gmail IMAP: HTTP CONNECT via configured proxy (container/no-public egress)
- Positioning docs vs [ThinkerWen/ai-register](https://github.com/ThinkerWen/ai-register): higher production usability, richer pipeline, **TTK UI** (form input + live log/status)
- **Monorepo skeleton** (inspired by ai-register product dirs + LiteLLM-style ARCHITECTURE/Makefile):
  - `ARCHITECTURE.md`, `docs/LAYOUT.md`, `docs/ADDING_PROVIDER.md`
  - `providers/_template/`, `providers/grok/README.md`, `providers/README.md`
  - `apps/{cli,gui}/`, `examples/minimal_pipeline.py`, `tests/unit/`, `Makefile`

### Changed

- Project rename path: **`grok-register` → `register-machine` → `ai-register-machine`** (GitHub + package metadata)
- README highlights desktop UI (`grok_register_ttk.py`): count/threads/mail/proxy form, start/stop, status, scrolling logs, tutorial
- Fail-fast + this-run result attribution (no historical tail as success); public redact password/secret
- pytest `pythonpath` + `tests/` tree; gitignore all `providers/*/output|node_modules`

### Fixed

- Align `sk-` patterns across adapter / verifier / inject / redaction (hyphen & underscore vendor keys)
- Grok adapter no longer reports `ok=True` with empty SSO (`pending`); default Grok verifier requires SSO
- `inject_cpa_openai.py` no longer defaults to production CPA path; requires `--config`/`CPA_CONFIG` and `--i-understand-production` for prod
- `register.sh` / MiMo clash starter resolve monorepo root via `GROK_CODE_ROOT` and multi-name candidates (not hard-only `/personal/grok-register`)
- README no longer links a non-existent `v1.3.0` GitHub Release tag

### Security

- Jsonl sink `O_CREAT|0600`; black-box providers reject fake external `--email-source`
- Ignore MiMo runtime output / node_modules; never commit keys or mail ledgers
- Production CPA inject is opt-in with explicit ack (no silent default path)

## [1.2.3] - 2026-07-13

### Added

- `scripts/doctor_secrets.sh` — local secret hygiene (tracked paths, modes, cloud-sync path warn; never prints contents)
- CI: `bash -n` on setup/doctor scripts; py_compile quality scripts; run doctor_secrets in guard step
- README education banner + local secret hygiene; CONTRIBUTING ttk refactor caution + chat-gate rule

### Changed

- Package description emphasizes OIDC + chat gate (not Hotmail-only / not a quota farm)

## [1.2.2] - 2026-07-13

### Fixed

- Simple default email channel is **duckmail** (not hotmail four-segment) for lower onboarding friction
- `setup_simple.sh` doctor: Python/Chrome/proxy port, duckmail key / hotmail placeholder warnings; `uv sync` failure no longer aborts bootstrap
- README honest **最短路径** timing, 常见卡点 table, production inject key checklist
- Packaging tests: `bash -n`, setup smoke in temp dir (no overwrite)

## [1.2.1] - 2026-07-13

### Added

- Outsider-friendly packaging: `config.simple.example.json` + `scripts/setup_simple.sh`
- README quickstart (simple local path; tebi inject off by default)
- Product success table: chat probe required; `entitlement_denied` ≠ remint

## [1.2.0] - 2026-07-13

### Added

- One-click CPA chain: `cpa_auth_priority` end-to-end, multi remote auth-dirs (live + inventory)
- `cpa_remote_live_dir` / `cpa_remote_live_required` — **live inject is the product success gate**
- Free Build **chat entitlement gate**: default-on `/v1/responses` probe; 403 → `entitlement_denied`, skip live inject, remint ledger skip
- Transient chat probe retries + `chat_retryable` auth stamps; `entitlement_denied.jsonl`
- Auth proxy bridge for Chromium `user:pass` proxies; browser recycle modes; account slot retry
- `scripts/remint_expired_and_sync_authdir.py` for inventory remint without starting registration
- Offline tests for one-click dirs/priority, live-gate, and chat entitlement

### Fixed

- `account_slot_retry=0` no longer coerced to 3; no outer worker × slot multiplicative alias burn
- Mint browser no longer double-applies `--proxy-server`
- Proxy bridge failure hard-fails (no silent direct)
- Inventory-only remote inject no longer counts as one-click success when live was targeted
- Models-only 200 no longer counts as usable free Build when chat probe is on
- CI `py_compile` covers `proxy_bridge.py` and remint script

### Security

- Runtime mail/auth assets remain gitignored (`mail_credentials.txt`, `mail_assets/`)

## [1.1.3] - 2026-07-12

### Fixed

- Hard resource/config failures (Hotmail alias exhaustion, missing mail credentials, unconfigured providers) now **stop the whole batch immediately** instead of empty-loop retries
- `FatalRegisterError` + `_fatal_stop` event: workers exit without further account retries; process exit code `2`

### Added

- `classify_email_stage_failure` returns `fatal` for unrecoverable markers
- Offline tests for fatal classification and stop wiring

## [1.1.2] - 2026-07-12

### Added

- Startup cleanup of orphan Drission Chromes reparented to init/launchd (PPID=1)
- `tab_pool.cleanup_orphan_drission_chromes` / `TabPool.cleanup_orphans` with protect list
- Offline tests for Drission Chrome cmdline matching and dry-run cleanup

### Notes

- Success path still **reuses** the register browser (`clear_session`); cleanup only targets crashed leftovers, not the live worker Chrome.

## [1.1.1] - 2026-07-12

### Fixed

- SSO leading-dash normalize now applies at mint core, protocol extract/set, GUI ledger write, and shared `format_account_line`
- `existing_cpa_emails` / skip-existing match Hotmail plus-aliases against sanitized CPA filenames
- Official backfill script routes through `cpa_export` (remote inject + hooks); `--local-only` / `--no-remote` opt out
- Config booleans in `cpa_export` use `_config_bool` so string `"false"` is not truthy
- CI syntax-checks `grok_register_ttk.py`

### Added

- `format_account_line`, `email_match_keys`, `email_in_existing` helpers
- Offline tests for cookie extract normalize, plus-alias skip keys, `_config_bool`

## [1.1.0] - 2026-07-12

### Added

- Public project packaging for open-source release
- `LICENSE` (MIT), `DISCLAIMER.md`, `SECURITY.md`, `CONTRIBUTING.md`
- GitHub Actions CI (syntax + offline tests)
- Local account backup helpers (`account_backup.py`, `scripts/backup_registered_accounts.py`)
- Optional remote CPA auth inject after successful OIDC mint
- Hotmail/Outlook Office REST code fetch with IMAP fallback
- Protocol-first CPA OIDC mint (`cpa_xai/protocol_mint.py`) with browser fallback

### Changed

- README rebranded as **Grok 注册机** with full setup / ops docs
- Live Hotmail REST test gated behind `GROK_REGISTER_LIVE=1`
- Project package name aligned to `grok-register`

### Security

- Runtime secrets remain gitignored (`config.json`, accounts, CPA auths, backups, logs)

## [1.0.0] - 2026-07-11

### Added

- Chromium + DrissionPage registration core
- Hotmail four-field credential pool and plus-alias registration
- CPA export hook and `cpa_xai` OIDC tooling
- CLI (`register_cli.py`) and GUI (`grok_register_ttk.py`) entrypoints
