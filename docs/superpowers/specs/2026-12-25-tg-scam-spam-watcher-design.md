# Telegram Scam & Spam Watcher (`expressiveos-guard-bot` + Hardened Miss Rose) — Design

**Date:** 2026-12-25 (America/New_York)  
**Target Chat:** Expressive Group Chat (`@ExpressiveLauncherFeedback`, `-1004427242312`)  
**Repository / Path:** `denson9874/Denson9874-Device-Central` (`tools/expressiveos_guard_bot/`)  
**Status:** Approved by Daryl (2026-12-25)

## 1. Intent and Why

On 2026-12-25 at 10:37 AM ET, an account (`DemonLordZeus`) posted a fake group-migration / Mini App phishing scam in the **Off-topic** topic of Expressive Group Chat:

> The chat “Expressive Group Chat” is transitioning to a new group.  
> Press the “Launch” button below to join the new chat. 👇

Nothing caught it automatically:
- `expressiveos_feedback_bot` only processes Bugs (`753`) and Ideas (`751`) (plus replies to tracked posts and `/track`).
- `expressiveos_helpdesk_bot` only watches support topics (`755, 754, 752, 753`) and depends on the Claude API (which Daryl does not want to rely on).
- Miss Rose was not locked down against this scam class, and `missrose.org/docs` does not document scanning `edited_message` edits, stripping zero-width characters, dynamic group-title matching, or automatic `revoke_messages: true` purging on blocklist/lock bans.

Daryl wants a robust, **zero-LLM / zero-Claude** scam and spam watcher combining a hardened **Miss Rose** setup with a standalone deterministic guard bot enforcing **delete + instant permanent ban + message purge** strictly on high-confidence scams.

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
1. **Harden Miss Rose** via a verified, pasteable setup runbook (`tools/expressiveos_guard_bot/ROSE_SETUP.md`) covering locks, `lookalike:` + quoted phrase blocklists, CAPTCHA, antiflood, antiraid, admin log channel, and optional federation guidance.
2. **Build standalone `expressiveos-guard-bot`** (`tools/expressiveos_guard_bot/`) as a pure deterministic TypeScript Cloudflare Worker (`$0/mo` tier, zero LLM/Claude calls) matching the repo conventions of `expressiveos_feedback_bot` and `expressiveos_helpdesk_bot`.
3. **Cover every topic, language, and bypass vector:** watch all topics (including Off-topic and General), scan both new and edited messages, captions, `text_link` URLs, `reply_markup` / WebApp buttons, `via_bot`, `sender_chat`, and `external_reply`; run **broad multi-language detection** (script-independent structural rules + 15-language declarative phrase packs + mixed-script homoglyph/zero-width normalization); dynamically match the live group title/username and admin names.
4. **Enforce strict high-confidence instant bans in one place:** `expressiveos-guard-bot` is the **sole** automated permanent-ban engine — auto-delete + `banChatMember({ revoke_messages: true })` (or `banChatSenderChat` for external channels) only when deterministic scoring reaches `>= 100`. Lower-confidence hits (`60..99`) send an alert card to the private mod log without banning. Miss Rose blocklists stay delete-only so Rose never bypasses the bot's safety gates or kill-switch.
5. **Maintain recoverability and auditability:** record every action with full raw text and matched rules in the private mod log channel (`LOG_CHAT_ID`, shared with Rose's `/setlog`) with admin-only inline **Unban** / **Unban & Allow** buttons, plus a bounded R2 ring buffer exposed via `/guardlog`.
6. **Verify offline before deploy:** comprehensive `node --test` unit and end-to-end simulation suite (scams + obfuscation + false-positive corpus) wired into `.github/workflows/kit-tests.yml`.

### Non-Goals
- No Claude, Anthropic, OpenAI, or any LLM API dependency.
- Not replacing Miss Rose (FAQ filters, `/rules`, `/bug`, CAPTCHA, antiflood, antiraid, general locks stay in Rose).
- Not merging into or modifying `expressiveos_feedback_bot` or `expressiveos_helpdesk_bot`.
- No OCR on images/stickers/videos, and no fetching/following external URLs from the Worker.
- No changes to ExpressiveOS Play Integrity / keybox policy or ROM code.

### Anti-Goals (Failure Conditions)
- **False-banning real community members**, including:
  - Someone replying to or quoting a scam message (e.g., `Miguel` replying `"This seems sus"`).
  - Someone asking whether a DM or migration message is real without pushing a link/button/scam CTA.
  - Group admins/creator (`Daryl`, `Loic`, etc.) pasting an example scam to warn members.
  - Non-English community chat (Telegram translation was active in the screenshot).
  - ExpressiveOS troubleshooting posts (`su -c`, `adb logcat`, `fastboot`, `Google Wallet`, `.apk`/`.zip`/`.log`/`.txt` attachments, KernelSU/Magisk modules, GitHub/XDA/SourceForge/paste links, `@ExpressiveGroup`, `@ExpressiveLauncherFeedback`).
  - Existing whitelisted bots (Miss Rose, `expressiveos_feedback_bot`, `expressiveos_helpdesk_bot`) or anonymous posts made as the group itself.
- **Retry storms** from returning HTTP 500 on expected Telegram `400`/`403` errors (already-deleted messages, left users, missing rights).
- **Losing evidence** when a message is purged (must capture raw content and metadata in log output before/alongside deletion).
- **Leaking secrets** (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`) in code, logs, or error strings.

## 3. Constraints
- **Stack & version pinning:** Match `tools/expressiveos_feedback_bot/package.json` (`cf: "1.0.0-beta.27"`, `@cloudflare/vite-plugin: "2.0.0-beta.v.11"`, `typescript: "^7.0.2"`, `vite: "^8.3.0"`, `@types/node: "^22.20.5"`). Never run `npm install` to float Cloudflare beta packages.
- **Runtime:** Cloudflare Workers (`compatibilityDate: "2026-10-06"`, `compatibilityFlags: ["nodejs_compat"]`), single R2 binding `STATE` (bucket `expressiveos-guard-bot`), zero external paid services.
- **Standing consent gates (`AGENTS.md`):** Implementing and opening a Draft PR is allowed once this spec and plan are approved; running `./setup.sh` or `cf deploy`, adding the bot to the live group, or modifying live Miss Rose settings requires Daryl's explicit go.
- **Telegram admin permissions required for `expressiveos-guard-bot`:** `administrator` with **Delete messages** (`can_delete_messages`) and **Ban users** (`can_restrict_members`) in `-1004427242312`. Plus post permission in the private `LOG_CHAT_ID` channel if configured.
- **Webhook security:** `max_connections=1`, `X-Telegram-Bot-Api-Secret-Token` validated with constant-time `sameSecret`, `allowed_updates=["message","edited_message","chat_member","callback_query"]`.
- **Single-group scope:** Process moderation only for `CHAT_ID` (`-1004427242312`) plus admin commands from group admins in private chat and `callback_query` actions from `LOG_CHAT_ID` (verified against group admin status).

## 4. Approaches Considered

| Approach | Summary | Tradeoff | Decision |
|---|---|---|---|
| **1. Rose only** | Locks, `lookalike:` + quoted blocklists, CAPTCHA, antiflood, antiraid, `/setlog`, optional federation. | Fastest, no code. Misses documented `edited_message` scanning, zero-width stripping, dynamic group-title matching, automatic `revoke_messages: true` purge on blocklist/lock ban, and offline false-positive tests. | Rejected — gaps remain open. |
| **2. Rose + zero-LLM guard inside `expressiveos_feedback_bot`** | Add `src/guard.ts` to the existing feedback Worker (already receives `edited_message` and has `can_restrict_members`). | Reuses existing bot/bucket/token, only needs `can_delete_messages` ticked. Couples GitHub feedback handling with permanent-ban/delete rights in one bot. | Rejected by Daryl — prefers isolated rights. |
| **3. Rose + standalone zero-LLM `expressiveos-guard-bot` Worker** | Hardened Miss Rose plus dedicated Cloudflare Worker bot (`tools/expressiveos_guard_bot/`) with isolated delete/ban permissions and `$0/mo` deterministic rules. | Cleanest permission isolation and independent lifecycle/kill-switch. Costs one new BotFather token, one R2 bucket, and one `./setup.sh` run. | **Selected by Daryl.** |

## 5. Architecture & Detailed Design

### 5.1 Part A — Miss Rose Hardening Runbook (`tools/expressiveos_guard_bot/ROSE_SETUP.md`)

All commands below were checked against `missrose.org/docs` (note: live replies should still be checked when pasting into the group, especially multi-word `lookalike:` entries, which the docs illustrate separately from quoted `"exact:..."` triggers):

1. **Private Mod Log Channel (shared with `expressiveos-guard-bot`):**
   - Create a private channel (e.g., `Expressive Mod Log`), add both Miss Rose and `expressiveos-guard-bot` as admins.
   - Run `/setlog` in the channel and forward Rose's prompt to Expressive Group Chat. Leave all `/logcategories` enabled (`settings`, `admin`, `user`, `automated`, `reports`, `other`).
2. **Allowlists before locks:**
   - `/allowlist @ExpressiveGroup`
   - `/allowlist @ExpressiveLauncherFeedback`
3. **Locks (aligned with "strict high-confidence only" — delete on general link/bot/forward locks, NOT instant permaban):**
   - `/lock anonchannel ### Posting as an anonymous channel is not allowed.` *(Admins posting as `@ExpressiveGroup` are allowlisted/exempt; verify with one test post.)*
   - `/lock bot ### Only admins may add bots.`
   - `/lock externalreply ### Cross-chat reply ads are not allowed.`
   - `/lock button ### Button links are not allowed.`
   - `/lock inline ### Inline bots are not allowed.`
   - `/lock invitelink ### Telegram invite links are not allowed.`
   - Optional: `/lock forwardchannel ### Forwarded channel posts are not allowed.` (only after `/allowlist @ExpressiveGroup`).
   - Keep `/lockwarns off` so deletions stay quiet and don't clutter topics.
4. **High-confidence phishing blocklists (delete-only — Daryl's approved call):**
   - Keep `/blocklistmode nothing` (delete only, **no `{sban}`** in Miss Rose). Because Rose has no meta-discussion safety gate, no URL/button inspection, no `Unban & Allow` log card, and ignores `/guardmode dry`, keeping Rose blocklists delete-only makes `expressiveos-guard-bot` the single safe authority for instant permanent bans + `revoke_messages: true` purges.
   - Add delete-only triggers (with a clean custom reason like `Phishing/scam message` so Rose never leaks trigger text) covering core migration/Launch/Safeguard phrases across quoted triggers and `lookalike:` entries where supported. Include explicit instructions in `ROSE_SETUP.md` to verify Rose accepts each command line (and fallback without `lookalike:` if Rose rejects spaces inside `lookalike:`).
5. **Join, flood, and raid defense:**
   - `/captcha on`, `/captchamode button` *(or `text` / `text2` if bots bypass button)*, `/captchakick on`, `/captchakicktime 5m`, `/captcharules on`.
   - `/setflood 5`, `/setfloodtimer 5 10s`, `/setfloodmode tmute 1h`.
   - `/raidtime 6h`, `/raidactiontime 3h` (ready to trigger `/antiraid on` during raids).
6. **Federation (optional):**
   - Document `/chatfed` and `/joinfed <fed-id>` without hardcoding any unverified third-party federation UUID.
7. **Known Rose limits (why Part B exists):**
   - `missrose.org/docs` does not document scanning `edited_message`, stripping zero-width/bidi characters, dynamic group-title/admin-name matching, automatic `revoke_messages: true` purge on blocklist/lock ban, or offline testability.

### 5.2 Part B — Standalone `expressiveos-guard-bot` Worker

#### Directory Layout (`tools/expressiveos_guard_bot/`)
- `cloudflare.config.ts` — Worker `expressiveos-guard-bot`, R2 binding `STATE` (`expressiveos-guard-bot`), non-secret vars, and secrets `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`.
- `package.json`, `package-lock.json`, `tsconfig.json`, `tsconfig.test.json`, `vite.config.ts` — matching `expressiveos_feedback_bot`.
- `setup.sh` — interactive macOS setup script mirroring `expressiveos_feedback_bot/setup.sh`: checks `getMe`, `getChatMember` (`administrator`, `can_restrict_members`, `can_delete_messages`), optional `LOG_CHAT_ID` post access, creates R2 bucket, deploys with `--secrets-file` (`umask 077` + `trap` cleanup), sets webhook (`max_connections=1`, `allowed_updates=["message","edited_message","chat_member","callback_query"]`), polls `GET /health`.
- `src/index.ts` — `GET /`, `GET /health` (reports bot username, admin status, `can_restrict_members`, `can_delete_messages`, `log_chat_configured`, `mode`, `cas_mode` — never secrets), `POST /telegram`.
- `src/env.ts` — `BotEnv`, `Bucket`, JSON helpers, constant-time `sameSecret`, and persisted R2 record types.
- `src/clients.ts` — thin `Telegram` client (`call`, `deleteMessage`, `banAndPurge`, `banSenderChat`, `unbanMember`, `getChat`, `getChatAdministrators`, `getChatMember`, `sendLog`, `answerCallback`, `editMessageReplyMarkup`, `sendDM`) plus optional `checkCas(userId)` (`https://api.cas.chat/check?user_id=<id>`, 3s `AbortSignal.timeout(3000)`, fail-open).
- `src/normalize.ts` — pure multi-script text normalization & feature extraction (preserving native scripts alongside a confusable-folded Latin shadow view).
- `src/lexicon.ts` — declarative multi-language scam & meta-discussion phrase packs (`en`, `es`, `pt`, `fr`, `de`, `it`, `ru`, `uk`, `tr`, `id`, `ar`, `fa`, `hi`, `zh`, `vi`, with modular slots for additional packs).
- `src/rules.ts` — pure deterministic scoring engine (`evaluateMessage`).
- `src/telegram.ts` — webhook handler, dedup/retry cap, enforcement pipeline, mod-log cards, `callback_query` handler, admin commands.
- `test/world.ts`, `test/normalize.test.ts`, `test/lexicon.test.ts`, `test/rules.test.ts`, `test/bot.test.ts` — offline `node --test` suite (fake Telegram, fake CAS, in-memory R2, multi-language scam + benign-chatter fixtures).
- `README.md`, `ROSE_SETUP.md`.

#### Environment Configuration (`cloudflare.config.ts`)
| Binding / Var | Type | Default / Value | Purpose |
|---|---|---|---|
| `STATE` | R2 | `expressiveos-guard-bot` | Dedup, retry counters, cached chat/admin list, CAS cache (7d), allowlist, mode switch, bounded recent-actions ring buffer (last 50). |
| `CHAT_ID` | text | `"-1004427242312"` | Expressive Group Chat. |
| `LOG_CHAT_ID` | text | `""` | Optional private mod log channel ID (shared with Rose `/setlog`). If empty, actions are stored only in `recent-actions.json` (read via `/guardlog`). |
| `ALLOW_HOSTS` | text | `"github.com,raw.githubusercontent.com,gist.github.com,xdaforums.com,forum.xda-developers.com,sourceforge.net,pastebin.com,paste.rs,dpaste.com,del.dog,hastebin.com,termbin.com,ghostbin.com,gitlab.com,expressiveos.org,daryldenson-apps.workers.dev"` | Trusted hosts excluded from suspicious-link scoring. *(Note: `ALLOW_HOSTS` is a builder-tunable starting list; matches exact host or subdomain only, never substring.)* |
| `ALLOW_TG_HANDLES` | text | `"expressivegroup,expressivelauncherfeedback"` | Official Telegram usernames (lowercase, no `@`). |
| `ALLOW_CHANNEL_IDS` | text | `"-1004337009139"` | Official news channel `@ExpressiveGroup` (exempt from external-channel ban). |
| `ALLOW_BOT_IDS` | text | `""` | Extra bot user IDs to exempt alongside admins and `sender_chat.id === CHAT_ID`. *(Rose, feedback bot, and helpdesk bot are already admins, so the admin cache exempts them automatically.)* |
| `MIN_BAN_SCORE` | text | `"100"` | Score threshold for instant delete + ban + purge. |
| `ALERT_SCORE` | text | `"60"` | Score threshold for log-only alert card (no delete, no ban). |
| `CAS_MODE` | text | `"alert"` | `"off"` \| `"alert"` \| `"ban"`. Default `"alert"` avoids blind permanent bans from a third-party list while boosting suspicious messages (`+50`). |
| `DRY_RUN` | text | `"false"` | Can be flipped to `"true"` in config or at runtime via `/guardmode dry`. |
| `TELEGRAM_BOT_TOKEN` | secret | — | BotFather token. |
| `TELEGRAM_WEBHOOK_SECRET` | secret | — | Random 64-hex webhook secret generated by `setup.sh`. |

#### Normalization & Extraction (`src/normalize.ts`)
1. **Only scan sender-owned fields:** `text`, `caption`, `entities` / `caption_entities` (`url`, `text_link`), `reply_markup.inline_keyboard` (`url`, `web_app.url`, `login_url.url`), `link_preview_options.url`, `via_bot`, `sender_chat`, and `external_reply` metadata (`chat.id`, `chat.username`, `origin`). **Explicitly ignore `reply_to_message` text and local `quote` text** so someone replying to or quoting a scam (like `Miguel`) is never blamed for the quoted text.
2. **Dual-view Unicode sanitization (raw text preserved for logs; never corrupts native scripts):**
   - Strip invisible/bidi/format obfuscators (`\u00AD`, `\u034F`, `\u061C`, `\u180E`, `\u200B`, `\u200D-\u200F`, `\u202A-\u202E`, `\u2060-\u206F`, `\uFE00-\uFE0F`, `\uFEFF`). Strip Arabic tatweel (`\u0640`) and harakat (`\u064B-\u065F`, `\u0670`). For ZWNJ (`\u200C`), emit two forms: removed (catches obfuscated English/Latin like `tr\u200Cansition`) and space-separated (preserves Persian word separation).
   - Apply `.normalize("NFKC")` (folds mathematical bold/italic/script/fullwidth letters into standard glyphs).
   - **`native` view:** lowercased, curly quotes/dashes normalized, whitespace collapsed, **preserving native Cyrillic, Greek, Arabic, Persian, Devanagari, CJK, and Hangul** so multi-language packs match real non-English text cleanly. Also provide a `latinFolded` sub-view that strips Latin combining accents (`\u0300-\u036F` after `NFD` on Latin letters only — never stripping Devanagari/Arabic/Thai marks!).
   - **`folded` view:** `native` + deterministic confusable homoglyph map (Cyrillic, Greek, and common Latin-lookalike glyphs → ASCII Latin) to catch mixed-script spoofing inside Latin/English words (e.g., Cyrillic `о`/`а`/`е` in `Expressive Grоup Chat`). Flag `hasMixedScriptToken` only when a **single token** mixes Latin with Cyrillic/Greek (pure non-Latin sentences never trigger it).
3. **Unicode-aware matching:** Never use ASCII `\b` (which breaks on Cyrillic, Arabic, Devanagari, accented Latin, and CJK). Match non-CJK terms with Unicode letter/number boundaries (`(?<![\p{L}\p{N}])...(?![\p{L}\p{N}])` with `/u`), and CJK (`zh`) terms via normalized substring matching (since Chinese has no word spaces).
4. **URL extraction:** parse all URLs from plain text + `text_link` + `reply_markup` + `link_preview_options`, lowercase hostname (handling punycode / trailing dot / scheme-less `t.me/...`), detect `t.me` Mini App (`startapp`, `attach=`), invite (`t.me/+`, `t.me/joinchat/`), WhatsApp lures (`wa.me/`, `api.whatsapp.com/`), and known shorteners (`bit.ly`, `tinyurl.com`, `t.co`, `is.gd`, `cutt.ly`, `rb.gy`, `shorturl.at`, `rebrand.ly`, `tiny.cc`, `ow.ly`). Check `ALLOW_HOSTS` strictly by `host === allowed || host.endsWith("." + allowed)`.

#### Multi-Language Detection Strategy (`src/lexicon.ts` + `src/rules.ts`)
Without an LLM or translation API, broad multi-language coverage combines two deterministic layers:
1. **Layer 1 — Language-independent structural detection (works in ANY language, even unlisted ones):**
   - Live group title (`Expressive Group Chat`) or live `@username` (`@ExpressiveLauncherFeedback`) matched in `native` or `folded` view **paired with** a high-risk payload (non-allowlisted inline/`web_app` button, `t.me/.../startapp`, `via_bot`, `external_reply`, shortener, or `t.me/+` invite) → `+100` (even if the surrounding prose is in a language outside the lexicon).
   - ClickFix OS run-dialog execution lures (`win+r` / `windows+r` + `ctrl+v` / `powershell` / `mshta` / `cmd.exe` / `iex` / `irm`) — universal ASCII regardless of prose language.
   - `wa.me/` / `api.whatsapp.com/` / `t.me/+` + currency/ROI patterns (`$500 -> $5000`, `10x`, `100%`) + suspicious payload combinations.
2. **Layer 2 — Declarative 15-language phrase packs (`src/lexicon.ts`):**
   - Covers the highest-volume Telegram spam languages: **`en`, `es`, `pt`, `fr`, `de`, `it`, `ru`, `uk`, `tr`, `id` (incl. `ms`), `ar`, `fa`, `hi` (Devanagari + Hinglish), `zh` (Simplified + Traditional), and `vi`**, organized by semantic slot (`migrationVerb`, `newGroupNoun`, `launchCta`, `verificationLure`, `codePhishNoun`, `requestVerb`, `accountThreat`, `seedPhrase`, `investmentLure`, `contactLure`, `adminLure`, `metaQuestion`, `safetyWarning`).
   - Adding a new language or phrasing seen in `LOG_CHAT_ID` requires only adding strings to `src/lexicon.ts` + a test fixture.
   - **Honest zero-LLM boundary:** Languages outside the 15-pack table are still protected by Layer 1 (group-title + payload, ClickFix, URL/MiniApp/ROI combos) and Miss Rose locks, rather than guessing from unknown text or risking false bans.

#### Deterministic Scoring Rules (`src/rules.ts`)
Hard exemptions run first:
1. Creator / administrator of `CHAT_ID` (R2-cached `getChatAdministrators`, 10-minute TTL; refreshed on cache miss or admin command).
2. `sender_chat.id === CHAT_ID` (anonymous group admin / `GroupAnonymousBot` `1087968824`) or `sender_chat.id` in `ALLOW_CHANNEL_IDS` (`-1004337009139`).
3. `from.id` in `ALLOW_BOT_IDS` or manual allowlist (`allow:<userId>` in R2).
4. Pure `from.is_bot` messages? Wait: **do NOT blindly exempt unknown bots** — only exempt bots that are group admins (Rose, feedback bot, helpdesk bot) or listed in `ALLOW_BOT_IDS`.

Scoring rules (additive, capped report per rule ID; `>= 100` bans, `60..99` alerts, `< 60` ignores; all phrase checks consult both Layer 1 structural cues and Layer 2 multi-language `src/lexicon.ts` slots):
- **R1 — Fake group migration / "Launch" phishing (`+100`):**
  - Matches dynamic live group title (R2-cached from `getChat`, 1h TTL, fallback `"Expressive Group Chat"`), live `@username`, or locale `"this/the/our chat/group"` **AND** a `migrationVerb` **AND** a `newGroupNoun` / `launchCta` / `startapp` / `web_app` / non-allowlisted inline button.
  - **Language-independent R1b (`+100`):** live group title or live `@username` matched (in `native` or `folded` view) **AND** a non-allowlisted `reply_markup` button / `web_app` / `t.me/.../startapp` / `via_bot` (catches migration scams in unlisted languages too).
  - **Meta-discussion safety gate:** if the message has **no** non-allowlisted URL, **no** `reply_markup` button, **no** `web_app`, and **no** `via_bot`, and matches any locale `metaQuestion` / `safetyWarning` cue (or ends in `?` / `？` / `؟`), cap R1 at `+60` (`alert` only, never auto-ban). Imperative phishing text like the 2026-12-25 screenshot (`Press the "Launch" button below to join the new chat.`) has no question/warning cue and hits `+100` even with no visible button.
- **R2 — Fake Safeguard / verification / ClickFix malware (`+100`):**
  - ClickFix OS run-dialog execution lure (universal ASCII): `(win|windows)\s*\+\s*r` + `(ctrl\s*\+\s*v|powershell|mshta|cmd\.exe|iex|irm)`, OR
  - Any locale `verificationLure` (`safeguard`, `verify you are human`, etc.) paired with a non-allowlisted `t.me` bot / `startapp` / `web_app` / inline button / shortener / external URL.
  - Explicitly never triggers on Android commands (`adb`, `logcat`, `su -c`, `fastboot`).
- **R3 — Telegram session / account-takeover phishing (`+100` — settled call):**
  - `accountThreat` (`account will be deleted/suspended/banned/restricted` + locale equivalents) **requires** a non-allowlisted URL / button / `t.me` bot / DM-contact lure to hit `+100`.
  - `codePhishNoun` (`5-digit code`, `login code`, `telegram code`, `session string`, `2fa password`, `cloud password` + locale equivalents) hits `+100` either when paired with a non-allowlisted URL / button / `t.me` bot **OR** when paired with a direct second-person/imperative `requestVerb` (`send me`, `share your`, `enter your`, `type your`, `reply with`, `provide your` + locale equivalents) **and** no `metaQuestion` / `safetyWarning` cue (e.g., `"don't share your login code"` or `"why did Telegram ask for my 2FA password?"` never bans).
- **R4 — Crypto drainer / investment / task-scam template (`+100` only when 2+ strong components combine):**
  - Any locale `seedPhrase` (`seed phrase`, `recovery phrase`, `private key`, `connect wallet`, etc.) + (non-allowlisted URL | button | `contactLure`), OR
  - Any locale `investmentLure` (`guaranteed profit`, `daily return`, `passive income`, `crypto signal`, `double your`, `10x`, `airdrop claim`, etc.) + (`contactLure` | `wa.me` | `t.me/+` | `joinchat` | non-allowlisted URL | ROI pattern like `$N -> $M`).
  - Single words (`crypto`, `wallet`, `google wallet`, `usdt`, `airdrop`, `launch`, `verify`) score `0`.
- **R5 — Admin-name impersonation + lure (`+100` with lure, `+60` alert without lure):**
  - Sender's folded full display name matches a cached admin's full name (exact match, length >= 5 or matching an admin's `@username` with confusable folding, different `user_id`) **AND** sends a DM/payment/code/non-allowlisted link lure → `+100`. Without a lure → `+60` alert only (avoids banning legitimate members sharing a first name like `Loic` or `Daryl`).
- **R6 — Structural payload boosters (never solo-ban):**
  - Non-allowlisted `reply_markup` button / `web_app` / `t.me/.../startapp`: `+50`
  - `via_bot` (non-admin bot): `+40`
  - Non-allowlisted `t.me/+` or `joinchat/` invite link: `+40`
  - URL shortener: `+40`
  - `external_reply` from a non-allowlisted chat: `+35`
  - Obfuscation marker (zero-width chars stripped or `hasMixedScriptToken` detected inside a suspicious phrase): `+20` (applied only when another rule already scored `>= 40` so normal multilingual/emoji text never gets penalized).
- **R7 — Combot Anti-Spam (`api.cas.chat`) booster/join check (settled call):**
  - On `chat_member` join (status transitioning to `member`/`restricted`) and on first seen message from an unexempt user (7-day R2 cache `cas:<userId>`, 3s timeout, fail-open):
    - `CAS_MODE="off"`: skipped.
    - `CAS_MODE="alert"` (default): sends a **7-day-deduped** alert card (`cas_alerted:<userId>`) to `LOG_CHAT_ID` once per CAS-listed user on join **or** first message (so existing members listed later still surface once without spamming per message), **and** on messages adds `+50` so CAS + any suspicious payload (`>= 50`) reaches `100` and instant-bans.
    - `CAS_MODE="ban"`: instant-bans (`banChatMember({ revoke_messages: true })`) and logs both on join **and** on first message (`+100`) from an unexempt CAS-listed user (catching spammers who joined before the bot was added or were CAS-listed later).

#### Enforcement & Failure Handling (`src/telegram.ts`)
- On `verdict.action === "ban"` (and runtime mode is `live`, not `dry`):
  1. Build the full evidence record **first** (raw text/caption, folded text, URLs/buttons/`via_bot`/`sender_chat`, `new` vs `edited`, topic ID, message link, rule IDs + score, sender ID/name/username).
  2. Call `deleteMessage(CHAT_ID, message_id)` (best-effort; tolerates `400` already deleted).
  3. If `sender_chat` is present and not `CHAT_ID` / allowlisted channel, call `banChatSenderChat(CHAT_ID, sender_chat.id)`. Otherwise call `banChatMember(CHAT_ID, from.id, { revoke_messages: true })`.
  4. Handle Telegram `400`/`403` without throwing (records failure reason in log card + `console.error`, returns HTTP 200 to prevent webhook retry storms).
  5. Record in R2 `recent-actions.json` (last 50 entries) and post the formatted evidence card to `LOG_CHAT_ID` (if configured) with inline buttons: **`Unban & Allow`** (`ga:<userId>`) and **`Unban Only`** (`gu:<userId>`), or for `alert` cards: **`Ban & Purge`** (`gb:<userId>:<msgId>`), **`Allow User`** (`ga:<userId>`), and **`Ignore`** (`gi:<msgId>`).
- On `callback_query`:
  - Verify `query.message?.chat.id === Number(LOG_CHAT_ID)` and verify `query.from.id` is a current group admin of `CHAT_ID` via `getChatMember` (not just relying on cached list). Non-admins receive `answerCallbackQuery("Admins only", true)` and nothing executes.
  - Execute the action, answer the callback, update the log message buttons/status line to record who acted and when (ET).
- On admin commands (private DM only for `/guardstatus`, `/guardtest`, `/guardlog`, `/guardmode`; DM or group reply for `/guardunban`, `/guardallow`, `/guardunallow`):
  - Verify sender is a current admin/creator of `CHAT_ID`.
  - `/guardtest <text>` returns dry-run score, matched rules, normalized text, and extracted URLs (read-only).
  - `/guardmode live|dry` stores runtime mode override in R2 `config.json` (instant kill-switch without redeploying).
- Webhook dedup & retry cap:
  - Identical `update_id` dedup (`seen:<update_id>` or `last_update_id` check) and `MAX_TRIES = 5` matching `expressiveos_feedback_bot`.
  - Note: on `edited_message`, always re-evaluate even if the original `message_id` was seen cleanly before (dedup is per `update_id`, never per `message_id`).

#### CI & Verification
- Add `(cd tools/expressiveos_guard_bot && perl -e 'alarm 180; exec @ARGV' -- npm ci && perl -e 'alarm 180; exec @ARGV' -- npm run typecheck && perl -e 'alarm 180; exec @ARGV' -- npm test && perl -e 'alarm 180; exec @ARGV' -- npm run build)` to `.github/workflows/kit-tests.yml` alongside `expressiveos_feedback_bot` and `expressiveos_helpdesk_bot`.
- Offline `node --test` tests cover: verbatim screenshot scam, homoglyphs, mathematical Unicode bold, zero-width/bidi/ZWNJ injection, `edited_message` bypass, inline/WebApp button + `via_bot` + `text_link` + `external_reply` + `sender_chat` channel ban, ClickFix/Safeguard, Telegram login-code phish (URL-paired and direct-request without URL, plus `"don't share your code"` / `?` safe cases), crypto drainer/ROI+WhatsApp, admin impersonation with and without lure, **all 15 language packs** (scam + benign chatter + meta-discussion question per language, plus Layer 1 unlisted-language group-title+button catch and pure-Cyrillic non-trigger of `hasMixedScriptToken`), CAS `alert` (7-day dedup on join & message + `+50` boost), `ban` (join & message), `off`, and timeout fail-open, `reply_to_message`/quote exemption (`Miguel`), meta-discussion question exemption, admin exemption, bot/anonymous-group exemption, ExpressiveOS technical posts (0 false bans), `400`/`403` no-retry-storm, `callback_query` admin gating, `/guardtest`, `/guardmode live|dry`, `/guardlog`, `/health`, and webhook secret validation.

## 6. Left to the Builder
- Exact Cyrillic/Greek/Latin-confusable lookup table entries in `src/normalize.ts` (keep pure ASCII-target map, zero runtime deps) and exact phrase wording inside the 15 declarative locale packs in `src/lexicon.ts` (every phrase must pass both scam-catch and benign-chatter tests).
- Exact R2 key naming, TTL cleanup strategy (lazy overwrite on write; bounded ring buffer of 50 entries for `recent-actions.json`), and human-readable log-card formatting (US Eastern timestamps, matching `expressiveos_feedback_bot`).
- Keep `tools/expressiveos_guard_bot/` self-contained (mirroring `expressiveos_feedback_bot` / `expressiveos_helpdesk_bot` with no shared workspace monorepo coupling).
- Generating `package-lock.json` while keeping the exact pinned `cf` / `@cloudflare/vite-plugin` / `vite` / `typescript` versions from `expressiveos_feedback_bot/package.json`.
- Notice: if `callback_query` `callback_data` exceeds Telegram's 64-byte limit (it won't for `gb:<userId>:<msgId>`), keep payloads compact and validate strictly with regexes.
