# Telegram Scam & Spam Watcher (`expressiveos-guard-bot` + Hardened Miss Rose) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship a standalone, zero-LLM Cloudflare Worker anti-scam guard bot (`tools/expressiveos_guard_bot/`) with broad multi-language detection, strict high-confidence instant delete + permanent ban + `revoke_messages: true` purge, paired with a verified delete-only Miss Rose hardening runbook and CI coverage.

**Architecture:** Six self-contained tasks mirroring `tools/expressiveos_feedback_bot/` and `tools/expressiveos_helpdesk_bot/`. Pure TypeScript layers (`normalize.ts` → `lexicon.ts` → `rules.ts`) are completely decoupled from Cloudflare/Telegram I/O (`env.ts`, `clients.ts`, `telegram.ts`, `index.ts`), so every scam rule, obfuscation trick, language pack, and false-positive guard is proven offline via `node --test` before deployment. Miss Rose stays delete-only (`/blocklistmode nothing`, zero `{sban}`) so `expressiveos-guard-bot` is the single authority for automated permanent bans.

**Tech Stack:** TypeScript (`^7.0.2`, Node 22.18+ erasable TS syntax for `node --test`), Cloudflare Workers (`cf` `1.0.0-beta.27`, `@cloudflare/vite-plugin` `2.0.0-beta.v.11`, `vite` `^8.3.0`, R2 binding `STATE`), Telegram Bot API, Combot Anti-Spam (`api.cas.chat`), Bash (`setup.sh`), GitHub Actions (`kit-tests.yml`).

**Spec:** [2026-12-25-tg-scam-spam-watcher-design.md](../specs/2026-12-25-tg-scam-spam-watcher-design.md)

## Global Constraints

- **Zero LLM / zero paid services:** no Claude, Anthropic, OpenAI, or external translation/OCR APIs; Worker stays on Cloudflare's free tier.
- **Exact pinned devDependencies** (copy verbatim from `tools/expressiveos_feedback_bot/package.json`; never run `npm install` to float Cloudflare beta packages): `"@cloudflare/vite-plugin": "2.0.0-beta.v.11"`, `"@types/node": "^22.20.5"`, `"cf": "1.0.0-beta.27"`, `"typescript": "^7.0.2"`, `"vite": "^8.3.0"`.
- **Node 22 erasable TypeScript only:** no `enum`, no constructor parameter properties (`public x`), use `import type` for type-only imports (`verbatimModuleSyntax: true`, `isolatedModules: true`, `allowImportingTsExtensions: true`).
- **Cloudflare Worker config:** `name: "expressiveos-guard-bot"`, `compatibilityDate: "2026-10-06"`, `compatibilityFlags: ["nodejs_compat"]`, R2 binding `STATE` bucket `"expressiveos-guard-bot"`, `CHAT_ID: "-1004427242312"`, `ALLOW_CHANNEL_IDS: "-1004337009139"`, `ALLOW_TG_HANDLES: "expressivegroup,expressivelauncherfeedback"`, `MIN_BAN_SCORE: "100"`, `ALERT_SCORE: "60"`, `CAS_MODE: "alert"`, `DRY_RUN: "false"`.
- **Mandatory test timeouts:** wrap every shell test/build/typecheck command in `perl -e 'alarm N; exec @ARGV' -- ...`; `checkCas` enforces `AbortSignal.timeout(3000)`.
- **Self-contained package & secrets:** no cross-package workspace coupling; never commit or print tokens/secrets; never run `./setup.sh` or `cf deploy` or live Telegram edits without Daryl's explicit approval in his own words.
- **Exact webhook contract:** `max_connections=1`, `allowed_updates=["message","edited_message","chat_member","callback_query"]`, constant-time `X-Telegram-Bot-Api-Secret-Token` validation.
- **Standalone branch:** all commits go on `feat/tg-guard-bot` in `/Users/densond/Developer/eos-cockpit/.worktrees/feat-tg-guard-bot` (never `main` or `expressiveos-2.0`).

## Review Focus

1. **Persian ZWNJ, Arabic harakat/tatweel, and Devanagari matras:** deleting `\u200C` unconditionally glues Persian words together, and stripping all `\p{M}` breaks Devanagari vowel signs — Task 2 (`test/normalize.test.ts`) and Task 3 (`test/lexicon.test.ts`) pin both behaviors.
2. **Stale/failed `getChatAdministrators` refresh:** if Telegram returns `429`/`500` when the 10-minute admin cache expires, falling back to an empty set could ban an admin (`Loic`/`Daryl`) pasting a scam warning — Task 5 (`test/bot.test.ts`) pins fail-open retention of stale cache and skip-ban when no cache exists.
3. **Spoofed URL hosts & Telegram handle prefixes:** `https://github.com.evil.xyz/launch`, `https://evil-github.com/`, `https://github.com@evil.xyz/`, and `t.me/ExpressiveGroupBot` must not match `ALLOW_HOSTS` or `ALLOW_TG_HANDLES` — Task 2 (`test/normalize.test.ts`) pins exact/subdomain and handle-boundary matching.
4. **Partial enforcement retry idempotency & malformed `callback_data`:** if `deleteMessage` succeeds and `banChatMember` hits a transient 500, Telegram's retry must not throw unhandled or duplicate the `recent-actions.json` entry; malformed or >64-byte `callback_data` must be rejected safely — Task 5 (`test/bot.test.ts`) pins both.
5. **Caption edits & hidden `text_link` URLs:** a photo/video edited from `"hi"` into a scam caption, or a benign `"Click here"` anchor hiding `https://t.me/FakeBot/startapp` inside `text_link`, must still normalize, score `>= 100`, and trigger delete + ban + purge — Task 2 (`test/normalize.test.ts`), Task 4 (`test/rules.test.ts`), and Task 5 (`test/bot.test.ts`) pin all three.

---

## File Structure

| Path (under `tools/expressiveos_guard_bot/` unless noted) | Responsibility |
|---|---|
| `package.json`, `package-lock.json`, `.gitignore`, `tsconfig.json`, `tsconfig.test.json`, `vite.config.ts`, `cloudflare.config.ts` | Worker build, test, typecheck, and R2/env/secret bindings matching `expressiveos_feedback_bot`. |
| `src/env.ts` | `BotEnv`, `Bucket`, JSON/delete helpers, constant-time `sameSecret`, persisted R2 record types. |
| `src/clients.ts` | Thin `Telegram` Bot API client (non-throwing `400`/`403` enforcement helpers) + fail-open `checkCas(userId)`. |
| `src/normalize.ts` | Dual-view Unicode sanitizer (`native`, `nativeZwnjSpaced`, `latinFolded`, `folded`), URL/`t.me`/`wa.me`/shortener extractor, `isAllowedHost`, Unicode-aware `matchTerm`. |
| `src/lexicon.ts` | Declarative 15-language scam & meta-discussion phrase packs (`en, es, pt, fr, de, it, ru, uk, tr, id, ar, fa, hi, zh, vi`) + `matchSlot`. |
| `src/rules.ts` | Pure deterministic scoring engine (`evaluateMessage`) implementing exemptions, R1–R7, and meta-discussion safety gates. |
| `src/telegram.ts` | Webhook routing, `update_id` dedup/retry cap, cached chat/admin metadata, `chat_member` CAS flow, ban/alert/log pipeline, `callback_query` admin-gated buttons, admin slash commands. |
| `src/index.ts` | Worker `fetch` entrypoint (`GET /`, `GET /health`, `POST /telegram`). |
| `test/world.ts` | Offline test harness (in-memory R2, mocked Telegram + CAS `fetch`, message/update builders). |
| `test/clients.test.ts`, `test/normalize.test.ts`, `test/lexicon.test.ts`, `test/rules.test.ts`, `test/bot.test.ts` | Offline `node --test` suites covering every rule, language, bypass, failure mode, and Review Focus item. |
| `setup.sh`, `README.md`, `ROSE_SETUP.md` | Interactive macOS setup, operational docs, and verified delete-only Miss Rose runbook. |
| `.github/workflows/kit-tests.yml` (repo root) | CI step running `npm ci && npm run typecheck && npm test && npm run build` for `tools/expressiveos_guard_bot`. |

---

### Task 1: Package Scaffold, `src/env.ts`, `src/clients.ts`, and `test/world.ts`

**Files:**
- Create: `tools/expressiveos_guard_bot/package.json`
- Create: `tools/expressiveos_guard_bot/package-lock.json` (copy from `tools/expressiveos_feedback_bot/package-lock.json`, updating only top-level `"name"` and `packages[""].name` to `"expressiveos-guard-bot"`)
- Create: `tools/expressiveos_guard_bot/.gitignore`
- Create: `tools/expressiveos_guard_bot/tsconfig.json`
- Create: `tools/expressiveos_guard_bot/tsconfig.test.json`
- Create: `tools/expressiveos_guard_bot/vite.config.ts`
- Create: `tools/expressiveos_guard_bot/cloudflare.config.ts`
- Create: `tools/expressiveos_guard_bot/src/env.ts`
- Create: `tools/expressiveos_guard_bot/src/clients.ts`
- Create: `tools/expressiveos_guard_bot/src/index.ts` (minimal stub exporting `fetch` returning `"ExpressiveOS guard bot\n"`, replaced in Task 5)
- Create: `tools/expressiveos_guard_bot/test/world.ts`
- Test: `tools/expressiveos_guard_bot/test/clients.test.ts`

**Interfaces:**
- Consumes: none.
- Produces:
  - `src/env.ts`: `Bucket`, `BotEnv`, `CasMode` (`"off" | "alert" | "ban"`), `RuntimeMode` (`"live" | "dry"`), `AdminRecord` (`{ id: number; name: string; username?: string }`), `AdminCache` (`{ fetchedAt: number; admins: AdminRecord[] }`), `ChatCache` (`{ fetchedAt: number; title: string; username?: string }`), `CasCache` (`{ checkedAt: number; listed: boolean; offenses?: number; alertedAt?: number }`), `GuardConfig` (`{ mode?: RuntimeMode }`), `ActionRecord` (`{ id: string; kind: "ban" | "alert" | "cas_join" | "cas_msg" | "dry_ban"; userId?: number; senderChatId?: number; name: string; username?: string; topic: number; messageId?: number; edited: boolean; score: number; rules: string[]; rawText: string; foldedText: string; urls: string[]; note?: string; at: number }`), `getJSON<T>(bucket, key)`, `putJSON(bucket, key, value)`, `sameSecret(a, b)`, `parseCsv(value)`, `parseIdSet(value)`.
  - `src/clients.ts`: `ApiError`, `Telegram` (`call<T>`, `deleteMessage(chatId, messageId): Promise<boolean>`, `banAndPurge(chatId, userId): Promise<{ ok: boolean; error?: string }>`, `banSenderChat(chatId, senderChatId): Promise<{ ok: boolean; error?: string }>`, `unbanMember(chatId, userId): Promise<boolean>`, `getChat(chatId)`, `getChatAdministrators(chatId)`, `getChatMember(chatId, userId)`, `sendLog(chatId, text, replyMarkup?)`, `sendDM(chatId, text)`, `answerCallback(id, text, showAlert?)`, `editMessageText(chatId, messageId, text)`), `checkCas(userId: number, fetchImpl?: typeof fetch): Promise<{ ok: boolean; listed: boolean; offenses?: number }>`.
  - `test/world.ts`: `CHAT`, `LOG_CHAT`, `NEWS_CHANNEL`, `ADMIN_ID`, `BOT_ID`, `ROSE_ID`, `makeEnv(overrides?)`, `MemoryBucket`, `World` (`send`, `calls`, `tgCalls(method?)`, `casCalls`, `admins`, `casListed`, `setCasMode`, `groupTitle`, `groupUsername`, `restore()`).

- [ ] **Step 1: Scaffold config files and install dependencies via `npm ci`**

  Create `package.json`, `package-lock.json` (copied from `tools/expressiveos_feedback_bot/package-lock.json` with `"name": "expressiveos-guard-bot"`), `.gitignore`, `tsconfig.json`, `tsconfig.test.json`, `vite.config.ts`, `cloudflare.config.ts` (all exact values from Global Constraints; `ALLOW_HOSTS` verbatim from spec §5.2; secrets `TELEGRAM_BOT_TOKEN` and `TELEGRAM_WEBHOOK_SECRET`), and stub `src/index.ts`.

  Run: `cd tools/expressiveos_guard_bot && perl -e 'alarm 180; exec @ARGV' -- npm ci --no-audit --no-fund`
  Expected: exit 0, `node_modules/` installed without modifying `package-lock.json`.

- [ ] **Step 2: Write the failing test `test/clients.test.ts`**

  Assert:
  - `sameSecret("abc", "abc") === true`, `sameSecret("abc", "abd") === false`, `sameSecret("", "") === false`, `sameSecret("ab", "abc") === false`.
  - `parseCsv(" GitHub.com, xdaforums.com , ")` → `["github.com", "xdaforums.com"]`; `parseIdSet("-1004337009139, 123, nope")` → `Set([-1004337009139, 123])`.
  - `tg.deleteMessage` returns `false` on HTTP/Telegram `400` ("message to delete not found") and `403`, and throws `ApiError` on `500`.
  - `tg.banAndPurge` calls `banChatMember` with `{ chat_id, user_id, revoke_messages: true }`, returns `{ ok: false, error }` on `400`/`403`, and throws on `500`.
  - `tg.banSenderChat` calls `banChatSenderChat` with `{ chat_id, sender_chat_id }`, returns `{ ok: false, error }` on `400`/`403`.
  - `tg.unbanMember` calls `unbanChatMember` with `{ chat_id, user_id, only_if_banned: true }`.
  - `checkCas` hits `https://api.cas.chat/check?user_id=123` with an `AbortSignal`, returns `{ ok: true, listed: true, offenses: 2 }` on `{ ok: true, result: { offenses: 2 } }`, `{ ok: true, listed: false }` on `{ ok: false, description: "Not found" }`, and `{ ok: false, listed: false }` (never throws) on HTTP 500 or network/timeout rejection.

- [ ] **Step 3: Run test to verify it fails**

  Run: `cd tools/expressiveos_guard_bot && perl -e 'alarm 30; exec @ARGV' -- node --test test/clients.test.ts`
  Expected: FAIL (`Cannot find module '../src/env.ts'` / `'../src/clients.ts'`).

- [ ] **Step 4: Implement `src/env.ts`, `src/clients.ts`, and `test/world.ts`**

  - `src/clients.ts`: errors must never contain `token`; `checkCas` passes `{ signal: AbortSignal.timeout(3000) }` and catches fetch/JSON errors returning `{ ok: false, listed: false }`.
  - `test/world.ts`: mirrors `expressiveos_feedback_bot/test/world.ts`, supporting `message`, `edited_message`, `chat_member`, `callback_query`, `getChat`, `getChatAdministrators` (toggleable `failAdmins`), `getChatMember`, `deleteMessage` (toggleable status), `banChatMember` (toggleable status), `banChatSenderChat`, `unbanChatMember`, `sendMessage`, `editMessageText`, `answerCallbackQuery`, and `https://api.cas.chat/check?user_id=...` (toggleable `casStatus` / `casThrow`).

- [ ] **Step 5: Run test to verify it passes**

  Run: `cd tools/expressiveos_guard_bot && perl -e 'alarm 30; exec @ARGV' -- node --test test/clients.test.ts`
  Expected: PASS (all assertions green).

- [ ] **Step 6: Commit**

  ```bash
  git add tools/expressiveos_guard_bot/package.json tools/expressiveos_guard_bot/package-lock.json tools/expressiveos_guard_bot/.gitignore tools/expressiveos_guard_bot/tsconfig.json tools/expressiveos_guard_bot/tsconfig.test.json tools/expressiveos_guard_bot/vite.config.ts tools/expressiveos_guard_bot/cloudflare.config.ts tools/expressiveos_guard_bot/src/env.ts tools/expressiveos_guard_bot/src/clients.ts tools/expressiveos_guard_bot/src/index.ts tools/expressiveos_guard_bot/test/world.ts tools/expressiveos_guard_bot/test/clients.test.ts
  git commit -m "feat(guard-bot): scaffold worker package, env, clients, and test world"
  ```

---

### Task 2: Dual-View Unicode Normalizer & Feature Extractor (`src/normalize.ts`)

**Files:**
- Create: `tools/expressiveos_guard_bot/src/normalize.ts`
- Test: `tools/expressiveos_guard_bot/test/normalize.test.ts`

**Interfaces:**
- Consumes: none (pure TypeScript, zero external deps).
- Produces:
  - `TelegramEntity`: `{ type: string; offset?: number; length?: number; url?: string }`
  - `InlineButton`: `{ text?: string; url?: string; web_app?: { url?: string }; login_url?: { url?: string } }`
  - `GuardMessage`: minimal Telegram `Message` shape (`message_id`, `date`, `chat`, `from?`, `sender_chat?`, `message_thread_id?`, `reply_to_message?`, `quote?`, `external_reply?`, `via_bot?`, `reply_markup?`, `link_preview_options?`, `text?`, `caption?`, `entities?`, `caption_entities?`).
  - `TextViews`: `{ raw: string; native: string; nativeZwnjSpaced: string; latinFolded: string; folded: string; zeroWidthStripped: boolean; hasMixedScriptToken: boolean }`.
  - `ExtractedUrl`: `{ raw: string; host: string; path: string; isAllowed: boolean; isShortener: boolean; isTelegramMiniApp: boolean; isTelegramInvite: boolean; isTelegramBot: boolean; isWhatsApp: boolean; tgHandle?: string }`.
  - `NormalizedMessage`: `{ views: TextViews; urls: ExtractedUrl[]; hasButtonPayload: boolean; hasWebApp: boolean; hasNonAllowlistedButton: boolean; hasNonAllowlistedUrl: boolean; hasNonAllowlistedViaBot: boolean; hasNonAllowlistedExternalReply: boolean; hasNonAllowlistedTelegramHandle: boolean; buttonTexts: string[]; senderNameFolded: string; senderNameNative: string }`.
  - `normalizeText(raw: string): TextViews`
  - `isAllowedHost(host: string, allowHosts: ReadonlySet<string>): boolean`
  - `extractUrls(msg: GuardMessage, allowHosts: ReadonlySet<string>, allowTgHandles: ReadonlySet<string>): ExtractedUrl[]`
  - `normalizeMessage(msg: GuardMessage, allowHosts: ReadonlySet<string>, allowTgHandles: ReadonlySet<string>, allowChannelIds: ReadonlySet<number>, adminBotIds: ReadonlySet<number>): NormalizedMessage`
  - `matchTerm(text: string, term: string, cjk?: boolean): boolean`

- [ ] **Step 1: Write the failing test `test/normalize.test.ts`**

  Assert:
  - `normalizeText` strips `\u200B`, `\u200D`, `\u200E`, `\u200F`, `\u202E`, `\u2060`, `\uFEFF`, `\u00AD`, `\u034F`, `\u061C`, `\u180E`, `\uFE0F` and sets `zeroWidthStripped: true`.
  - Mathematical bold `"𝐓𝐡𝐞 𝐜𝐡𝐚𝐭"` folds via `NFKC` to `"the chat"` in both `native` and `folded`.
  - Cyrillic homoglyph spoofing `"Expressive Grоup Chat"` (with Cyrillic `о`, U+043E) keeps Cyrillic `о` in `native`, folds to `"expressive group chat"` in `folded`, and sets `hasMixedScriptToken: true`.
  - Pure Russian `"Этот чат переходит в новую группу"` preserves Cyrillic in `native` and sets `hasMixedScriptToken: false`.
  - **Review Focus #1:** Persian `"این گروه منتقل می‌شود"` preserves word break `"می شود"` in `nativeZwnjSpaced` while removing `\u200C` in `native` (catching `"tr\u200Cansition"` → `"transition"`). Arabic `"مـجـمـوعـة جَدِيدَة"` strips tatweel (`\u0640`) and harakat (`\u064B-\u065F`, `\u0670`). Devanagari `"यह समूह नए ग्रुप में जा रहा है"` preserves vowel matras (`\u093E`, `\u093F`, `\u0947`, `\u094D`, `\u0902`) intact in `native` and `latinFolded` (only Latin combining accents `\u0300-\u036F` are stripped!).
  - **Review Focus #3:** `isAllowedHost` allows `"github.com"` and `"raw.github.com"`, rejects `"github.com.evil.xyz"`, `"evil-github.com"`, `"evil.xyz"`. URL parser strips userinfo (`"https://github.com@evil.xyz/phish"` → host `"evil.xyz"`, `isAllowed: false`). Telegram handle `"t.me/ExpressiveGroupBot"` does NOT match allowlisted `"expressivegroup"`; `"t.me/ExpressiveGroup/112"` DOES match.
  - **Review Focus #5:** `extractUrls` pulls URLs from `text_link` entities hidden behind `"Click here"` (both `entities` and `caption_entities`), `reply_markup.inline_keyboard` (`url`, `web_app.url`, `login_url.url`), `link_preview_options.url`, and scheme-less `"t.me/FakeBot/startapp"` / `"bit.ly/abc"` / `"wa.me/15551234567"`.
  - `normalizeMessage` **completely ignores** `reply_to_message.text`, `reply_to_message.entities`, and local `quote.text` (even if the replied-to message is the full scam + evil button!).
  - `normalizeMessage` detects `external_reply` from a non-allowlisted chat (`hasNonAllowlistedExternalReply: true`) and exempts `external_reply` from `ALLOW_CHANNEL_IDS` (`-1004337009139`).
  - `matchTerm`: `"app"` does not match `"happy"`, `"это"` matches `"это скам?"` (Unicode boundary works on Cyrillic/Arabic/accented Latin), CJK `"新群"` matches `"本群已迁移至新群点击加入"` (`cjk: true`).

- [ ] **Step 2: Run test to verify it fails**

  Run: `cd tools/expressiveos_guard_bot && perl -e 'alarm 30; exec @ARGV' -- node --test test/normalize.test.ts`
  Expected: FAIL (`Cannot find module '../src/normalize.ts'`).

- [ ] **Step 3: Implement `src/normalize.ts`**

  Include:
  - Comprehensive pure ASCII-target Cyrillic/Greek/common Latin confusable map (`HOMOGLYPHS`).
  - Shortener set (`bit.ly`, `tinyurl.com`, `t.co`, `is.gd`, `cutt.ly`, `rb.gy`, `shorturl.at`, `rebrand.ly`, `tiny.cc`, `ow.ly`, `v.gd`, `clck.ru`).
  - `latinFolded`: apply `.normalize("NFD")` and strip `\u0300-\u036F` **only** when preceded by a Latin letter/mark (`[a-z\u00C0-\u024F\u1E00-\u1EFF]`), so Devanagari/Arabic/Thai marks are untouched.
  - `hasMixedScriptToken`: split `native` on non-letter chars and return `true` iff any single token contains Latin `[a-z]` AND (Cyrillic `\p{Script=Cyrillic}` OR Greek `\p{Script=Greek}`).
  - Note: escape regex metacharacters in `matchTerm`, and use `(?<![\p{L}\p{N}])` / `(?![\p{L}\p{N}])` with `/iu` (or substring for `cjk === true`).
  - URL extraction parses `new URL(...)` safely (prepending `https://` for scheme-less `t.me/...`, `wa.me/...`, or shorteners), strips trailing dot from hostname, normalizes punycode as returned by `URL.hostname`, and marks `isTelegramBot` for `t.me/<handle>` ending in `bot` or having `?start=`/`?startapp=`/`/startapp`.

- [ ] **Step 4: Run test to verify it passes**

  Run: `cd tools/expressiveos_guard_bot && perl -e 'alarm 30; exec @ARGV' -- node --test test/normalize.test.ts`
  Expected: PASS.

- [ ] **Step 5: Commit**

  ```bash
  git add tools/expressiveos_guard_bot/src/normalize.ts tools/expressiveos_guard_bot/test/normalize.test.ts
  git commit -m "feat(guard-bot): add dual-view unicode normalizer and url extractor"
  ```

---

### Task 3: 15-Language Declarative Scam & Meta-Discussion Lexicon (`src/lexicon.ts`)

**Files:**
- Create: `tools/expressiveos_guard_bot/src/lexicon.ts`
- Test: `tools/expressiveos_guard_bot/test/lexicon.test.ts`

**Interfaces:**
- Consumes: `TextViews`, `matchTerm` from `./normalize.ts`.
- Produces:
  - `LocaleCode`: `"en" | "es" | "pt" | "fr" | "de" | "it" | "ru" | "uk" | "tr" | "id" | "ar" | "fa" | "hi" | "zh" | "vi"`
  - `LexiconSlot`: `"groupPronouns" | "migrationVerb" | "newGroupNoun" | "launchCta" | "verificationLure" | "codePhishNoun" | "requestVerb" | "accountThreat" | "seedPhrase" | "investmentLure" | "contactLure" | "adminLure" | "metaQuestion" | "safetyWarning"`
  - `LocalePack`: `{ code: LocaleCode; cjk?: boolean; latinScript?: boolean } & Record<LexiconSlot, readonly string[]>`
  - `LOCALE_PACKS: readonly LocalePack[]` (all 15 languages).
  - `SlotMatch`: `{ locale: LocaleCode; term: string }`.
  - `matchSlot(views: TextViews, slot: LexiconSlot): SlotMatch[]` (checks `native`, `nativeZwnjSpaced`, and for `latinScript` packs also `latinFolded` and `folded`, so homoglyph-spoofed Latin text is always caught while native Cyrillic/Arabic/Persian/Devanagari/CJK matches directly).
  - `hasMetaOrWarning(views: TextViews): boolean` (true if any locale `metaQuestion` or `safetyWarning` matches, OR `views.native` ends in `?`, `？`, or `؟`).

- [ ] **Step 1: Write the failing test `test/lexicon.test.ts`**

  Assert:
  - `LOCALE_PACKS` contains all 15 unique locale codes (`en, es, pt, fr, de, it, ru, uk, tr, id, ar, fa, hi, zh, vi`).
  - Every pack has non-empty arrays for all 14 slots, and no term is shorter than 2 characters (3+ for non-CJK unless an intentional acronym like `dm` / `pm` / `2fa` / `wa` / `tg` — verify no blank or whitespace-only terms exist).
  - For each of the 15 languages, a canonical migration+launch scam phrase matches `migrationVerb` + (`newGroupNoun` or `launchCta`), a canonical meta-discussion question matches `hasMetaOrWarning(...) === true`, and a benign Android/Pixel sentence in that language matches NONE of `migrationVerb`+`launchCta` / `verificationLure` / `seedPhrase` / `investmentLure`.
  - **Review Focus #1 (Persian/Arabic/Devanagari):** Persian phrase with `\u200C` (`انتقال‌یافته` / `گروه جدید`) matches via `nativeZwnjSpaced`, Arabic phrase with tatweel/harakat matches via `native`, and Hindi Devanagari phrase preserves matras and matches cleanly.

- [ ] **Step 2: Run test to verify it fails**

  Run: `cd tools/expressiveos_guard_bot && perl -e 'alarm 30; exec @ARGV' -- node --test test/lexicon.test.ts`
  Expected: FAIL (`Cannot find module '../src/lexicon.ts'`).

- [ ] **Step 3: Implement `src/lexicon.ts`**

  Keep packs declarative, concise, and free of ambiguous single ROM words (never put bare `crypto`, `wallet`, `launch`, `group`, `chat`, `verify`, `root`, `adb`, `log`, `update`, `install`, `rom`, `pixel`, `airdrop`, or `code` alone in high-confidence slots). Note `id` includes common Malay (`ms`) variants; `hi` includes Devanagari + Hinglish; `zh` includes Simplified + Traditional (`cjk: true`). For `en`, `launchCta` includes `"press the \"launch\""`, `"click the \"launch\""`, `"tap the \"launch\""`, `"launch button"`, `"button below"`, `"join the new"`.

- [ ] **Step 4: Run test to verify it passes**

  Run: `cd tools/expressiveos_guard_bot && perl -e 'alarm 30; exec @ARGV' -- node --test test/lexicon.test.ts`
  Expected: PASS.

- [ ] **Step 5: Commit**

  ```bash
  git add tools/expressiveos_guard_bot/src/lexicon.ts tools/expressiveos_guard_bot/test/lexicon.test.ts
  git commit -m "feat(guard-bot): add 15-language declarative scam and meta-discussion lexicon"
  ```

---

### Task 4: Deterministic Scoring Engine (`src/rules.ts`)

**Files:**
- Create: `tools/expressiveos_guard_bot/src/rules.ts`
- Test: `tools/expressiveos_guard_bot/test/rules.test.ts`

**Interfaces:**
- Consumes: `AdminRecord`, `CasMode` from `./env.ts`; `GuardMessage`, `NormalizedMessage`, `normalizeMessage`, `normalizeText`, `matchTerm` from `./normalize.ts`; `hasMetaOrWarning`, `matchSlot` from `./lexicon.ts`.
- Produces:
  - `EvalContext`: `{ chatId: number; groupTitle: string; groupUsername?: string; admins: readonly AdminRecord[]; allowHosts: ReadonlySet<string>; allowTgHandles: ReadonlySet<string>; allowChannelIds: ReadonlySet<number>; allowBotIds: ReadonlySet<number>; allowUserIds: ReadonlySet<number>; minBanScore: number; alertScore: number; casMode: CasMode; casListed: boolean; edited: boolean }`.
  - `Verdict`: `{ action: "none" | "alert" | "ban"; score: number; rules: string[]; exemptReason?: string; norm: NormalizedMessage }`.
  - `evaluateMessage(msg: GuardMessage, ctx: EvalContext): Verdict`

- [ ] **Step 1: Write the failing test `test/rules.test.ts`**

  Assert:
  - **Exact screenshot scam** (`The chat “Expressive Group Chat” is transitioning to a new group.\nPress the “Launch” button below to join the new chat. 👇`, no button) → `action: "ban"`, `score >= 100`, includes `"R1"`.
  - **Obfuscation variants:** Cyrillic homoglyphs in `"Expressive Grоup Chat"`, mathematical bold Unicode, `\u200B`/`\u200D`/`\u202E` zero-width/bidi injection, extra spaces/newlines → all `action: "ban"`.
  - **Review Focus #5 (`text_link` + caption):** photo caption `"The chat is moving, click here"` with `text_link` entity pointing to `https://t.me/FakeMoveBot/startapp` → `action: "ban"`.
  - **Layer 1 unlisted language:** Korean/Swahili text containing `"Expressive Group Chat"` + non-allowlisted `reply_markup` `web_app` button → `action: "ban"`, includes `"R1b"`.
  - **All 15 language packs:** one realistic fake-migration scam per language → `action: "ban"`; one benign phone/ROM sentence per language → `action: "none"` (score `< 60`); one meta-discussion question per language (no link/button) → NOT `"ban"` (`score <= 60`).
  - **R2 ClickFix & Safeguard:** `"Press Win+R, Ctrl+V, Enter to run powershell"` → `action: "ban"` (`R2`); `"Safeguard: verify you are human"` + `https://t.me/FakeGuardBot/startapp` → `action: "ban"` (`R2`); Android troubleshooting `su -c "logcat -b all -d > /sdcard/log.txt"`, `adb logcat`, `fastboot flash` → `action: "none"`, `score === 0`.
  - **R3 session/code phish:** `"Your account will be suspended"` + `https://evil.xyz` → `action: "ban"` (`R3`); `"Please send me your 5-digit Telegram login code"` → `action: "ban"` (`R3`); `"Your account will be suspended"` alone (no URL/button/DM lure) → NOT `"ban"`; `"Don't share your login code with anyone!"` and `"Why did Telegram ask for my 2FA password?"` → `action: "none"`.
  - **R4 crypto/investment:** `"Enter your seed phrase"` + `https://drain.xyz` → `action: "ban"` (`R4`); `"Guaranteed profit 10x daily return, message me on WhatsApp"` → `action: "ban"` (`R4`); `"Guaranteed profit $500 -> $5000"` + `wa.me/15551234567` → `action: "ban"` (`R4`); `"Google Wallet stopped working after 2.0.2"` / `"wallet"` / `"crypto"` / `"airdrop"` / `"launch"` alone → `action: "none"`, `score === 0`.
  - **R5 admin impersonation:** non-admin display name matching full admin name (`"Daryl Denson"` or homoglyph `"Dаryl Denson"`) + `"DM me for support"` → `action: "ban"` (`R5`); same name saying `"Happy holidays!"` → `action: "alert"`, `score === 60` (not banned); different user named `"Loic"` (short first name collision, wait: test matching exact full name `"Loic"` with benign text → `alert`, not `ban`, unless paired with lure!).
  - **R6 structural boosters (never solo-ban):** non-allowlisted inline button alone (`+50`), `via_bot` alone (`+40`), `t.me/+abc` alone (`+40`), `bit.ly/x` alone (`+40`), `external_reply` alone (`+35`) → all `< 60` (`action: "none"`). Combination of button (`+50`) + `via_bot` (`+40`) + shortener (`+40`) → `>= 100` (`action: "ban"`). Obfuscation marker (`+20`) does NOT apply unless another rule already scored `>= 40`.
  - **R7 CAS:** `casListed: true` + `casMode: "alert"` + plain `"hi"` → `score: 50` (note: join/first-message alert card is emitted by `telegram.ts` with 7d dedup per spec); `casListed: true` + `casMode: "alert"` + inline button (`+50`) → `score: 100`, `action: "ban"`; `casListed: true` + `casMode: "ban"` → `score: 100`, `action: "ban"`; `casListed: true` + `casMode: "off"` → `score: 0`.
  - **Hard exemptions:** admin user pasting the exact screenshot scam verbatim → `action: "none"`, `exemptReason: "admin"`; `sender_chat.id === chatId` → `"group_anon"`; `sender_chat.id === -1004337009139` → `"allow_channel"`; `from.id` in `allowBotIds` / `allowUserIds` → `"allow_bot"` / `"allow_user"`; `Miguel` replying `"This seems sus"` with `reply_to_message` containing the full scam → `action: "none"`.

- [ ] **Step 2: Run test to verify it fails**

  Run: `cd tools/expressiveos_guard_bot && perl -e 'alarm 30; exec @ARGV' -- node --test test/rules.test.ts`
  Expected: FAIL (`Cannot find module '../src/rules.ts'`).

- [ ] **Step 3: Implement `src/rules.ts`**

  Follow exact scoring weights and safety gates from Spec §5.2:
  - Hard exemptions first (note: admin bots like Rose/feedback/helpdesk are inside `ctx.admins` automatically).
  - R1 checks dynamic `groupTitle` / `groupUsername` (in `native` or `folded`) OR any locale `groupPronouns`, plus `migrationVerb`, plus (`newGroupNoun` OR `launchCta` OR `hasWebApp` OR `hasNonAllowlistedButton` OR `startapp` URL). Note: also accept English/locale `launch` CTA when `migrationVerb` + `groupRef` present. Apply meta-discussion safety gate (cap R1 at `60` if no non-allowlisted URL, no button, no `web_app`, no `via_bot`, and `hasMetaOrWarning(norm.views)`).
  - R1b: language-independent `groupRef` (exact `groupTitle` or `@groupUsername` in `native`/`folded`, min length 5) + (`hasNonAllowlistedButton` OR `hasWebApp` OR any `isTelegramMiniApp` URL OR `hasNonAllowlistedViaBot`) → `+100`.
  - R2, R3, R4, R5, R6, R7 strictly matching spec §5.2; ROI regex matches patterns like `[$€£¥₹]\s*\d[\d,.]*\s*(?:->|→|=>|to)\s*[$€£¥₹]\s*\d` or `\b[2-9]\d?x\b` / `\b100%\b` combined with `investmentLure`.
  - R6 obfuscation `+20` only when `score >= 40` from other rules.
  - Action thresholds: `score >= ctx.minBanScore` → `"ban"`, `score >= ctx.alertScore` → `"alert"`, else `"none"`.
  - Notice `R1` should NOT double-fire `R1b` score redundantly (keep rule IDs clear and deduplicated).

- [ ] **Step 4: Run test to verify it passes**

  Run: `cd tools/expressiveos_guard_bot && perl -e 'alarm 30; exec @ARGV' -- node --test test/rules.test.ts`
  Expected: PASS.

- [ ] **Step 5: Commit**

  ```bash
  git add tools/expressiveos_guard_bot/src/rules.ts tools/expressiveos_guard_bot/test/rules.test.ts
  git commit -m "feat(guard-bot): implement deterministic multi-language scam rules engine"
  ```

---

### Task 5: Webhook Handler, Enforcement, Log Cards, Callbacks, Admin Commands & `src/index.ts`

**Files:**
- Create: `tools/expressiveos_guard_bot/src/telegram.ts`
- Modify: `tools/expressiveos_guard_bot/src/index.ts`
- Test: `tools/expressiveos_guard_bot/test/bot.test.ts`

**Interfaces:**
- Consumes: Task 1 (`src/env.ts`, `src/clients.ts`), Task 2 (`src/normalize.ts`), Task 4 (`src/rules.ts`).
- Produces:
  - `src/telegram.ts`: `Update` interface, `handleTelegram(request: Request, env: BotEnv, fetchImpl?: typeof fetch): Promise<Response>`.
  - `src/index.ts`: default Worker export `{ fetch(request: Request, env: BotEnv): Promise<Response> }` serving `GET /`, `GET /health`, `POST /telegram`.

- [ ] **Step 1: Write the failing test `test/bot.test.ts`**

  Assert:
  - `GET /` returns 200 `"ExpressiveOS guard bot\n"`.
  - `GET /health` returns JSON with `ok: true`, `bot`, `status`, `can_restrict_members`, `can_delete_messages`, `log_chat_configured`, `mode`, `cas_mode` and does NOT leak `TELEGRAM_BOT_TOKEN` or `TELEGRAM_WEBHOOK_SECRET`.
  - `POST /telegram` rejects missing/wrong `X-Telegram-Bot-Api-Secret-Token` with `401`.
  - Exact screenshot scam in Off-topic (`message_thread_id: 999`) triggers `deleteMessage`, `banChatMember({ chat_id, user_id, revoke_messages: true })`, appends `recent-actions.json`, and posts evidence card to `LOG_CHAT` with `ga:<userId>` and `gu:<userId>` inline buttons.
  - `edited_message` bypass: benign `"hi"` (200, no ban) followed by `edited_message` with scam text (different `update_id`, same `message_id`) triggers delete + ban + purge with `edited: true` in log card.
  - **Review Focus #5 (`edited_message` caption):** photo with caption `"nice"` edited to scam caption triggers delete + ban + purge.
  - External channel scam (`sender_chat.id: -100999888`) calls `banChatSenderChat` instead of `banChatMember`.
  - **Review Focus #2 (admin cache fail-open):** after caching admins once, if `getChatAdministrators` starts returning `500` after TTL expiry, an admin pasting the exact scam is STILL exempt (stale cache retained). On cold start with zero cache and `getChatAdministrators` returning `500`, bot logs error and skips ban rather than banning a potential admin.
  - **Review Focus #4 (retry idempotency & malformed callback):** if `deleteMessage` succeeds and `banChatMember` returns `500`, retry finishes without duplicating `recent-actions.json` (keyed by action id `ban:<chatId>:<messageId>:<edited>`). Malformed `callback_data` (`"bogus"`, `"ga:notanumber"`, >64 bytes) is rejected cleanly via `answerCallbackQuery` without throwing.
  - Telegram `400`/`403` on `deleteMessage` or `banChatMember` returns HTTP `200`, logs failure note in evidence card, no retry loop.
  - `update_id` dedup skips duplicate delivery of same `update_id`.
  - `chat_member` join: CAS-listed user under `casMode: "alert"` sends one alert card and dedups repeat join/message alert for 7 days; under `casMode: "ban"` calls `banChatMember({ revoke_messages: true })` (on join AND on first message from an existing member listed later); CAS timeout/500 fails open.
  - `callback_query`: non-admin receives `answerCallbackQuery("Admins only", true)` and no unban/ban runs; wrong chat ID ignored; admin clicking `ga:<userId>` unbans + persists `allow:<userId>` + updates log card text; `gu:<userId>` unbans only; `gb:<userId>:<msgId>` deletes + bans + purges; `gi:<msgId>` marks ignored.
  - Admin commands: non-admin ignored; admin `/guardtest <scam>` in DM returns score/rules/folded text without banning; `/guardmode dry` prevents bans (logs `dry_ban` instead) until `/guardmode live`; `/guardallow` / `/guardunallow` / `/guardunban` (by ID or group reply); `/guardlog` returns recent actions; `/guardstatus` prints live status.
  - `recent-actions.json` caps at 50 entries (newest kept).

- [ ] **Step 2: Run test to verify it fails**

  Run: `cd tools/expressiveos_guard_bot && perl -e 'alarm 30; exec @ARGV' -- node --test test/bot.test.ts`
  Expected: FAIL (`Cannot find module '../src/telegram.ts'`).

- [ ] **Step 3: Implement `src/telegram.ts` and `src/index.ts`**

  Key details:
  - R2 keys: `seen:<update_id>`, `tries:<update_id>`, `chat-cache.json` (1h TTL), `admin-cache.json` (10m TTL), `cas:<userId>` (7d TTL), `allow:<userId>`, `config.json`, `recent-actions.json` (bounded 50 entries, deduped by `ActionRecord.id`), `action-done:<id>` (idempotency guard so retries don't double-log).
  - Never ban when `adminCache === null` (Telegram admin lookup failed with no stale cache); log `console.error` and return 200 safely.
  - Format timestamps in US Eastern (`America/New_York`), matching `expressiveos_feedback_bot`.
  - Truncate log card `rawText` / `foldedText` safely so Telegram's 4096-char message limit is never exceeded.
  - Only include `reply_markup` inline buttons on `LOG_CHAT_ID` cards; validate `callback_data` with strict regexes (`/^(ga|gu):(\d+)$/`, `/^gb:(\d+):(\d+)$/`, `/^gi:(\d+)$/`).
  - `GET /health` reads `config.json` and calls `getMe` + `getChatMember(CHAT_ID, botId)` without touching secrets in the JSON response.
  - Note: in `handleTelegram`, check `env.TELEGRAM_WEBHOOK_SECRET` with `sameSecret`, parse JSON safely (`400` on invalid JSON), and wrap processing with `tries:<update_id>` capped at `MAX_TRIES = 5`.
  - For `ban`/`alert`, ignore updates from `chat.id !== Number(env.CHAT_ID)` (except private DM admin commands and `LOG_CHAT_ID` `callback_query`).

- [ ] **Step 4: Run all tests, typecheck, and build**

  Run: `cd tools/expressiveos_guard_bot && perl -e 'alarm 120; exec @ARGV' -- npm run typecheck && perl -e 'alarm 60; exec @ARGV' -- npm test && perl -e 'alarm 120; exec @ARGV' -- npm run build`
  Expected: `typecheck` exit 0, `npm test` 100% PASS, `cf build` exit 0.

- [ ] **Step 5: Commit**

  ```bash
  git add tools/expressiveos_guard_bot/src/telegram.ts tools/expressiveos_guard_bot/src/index.ts tools/expressiveos_guard_bot/test/bot.test.ts
  git commit -m "feat(guard-bot): implement webhook handler, enforcement, logs, and admin commands"
  ```

---

### Task 6: `setup.sh`, `README.md`, `ROSE_SETUP.md`, and CI Integration

**Files:**
- Create: `tools/expressiveos_guard_bot/setup.sh` (chmod `+x`)
- Create: `tools/expressiveos_guard_bot/README.md`
- Create: `tools/expressiveos_guard_bot/ROSE_SETUP.md`
- Modify: `.github/workflows/kit-tests.yml:170-171`

**Interfaces:**
- Consumes: Task 1–5 (`cloudflare.config.ts`, `src/index.ts`, `src/telegram.ts`).
- Produces: runnable macOS setup script, operator docs, verified delete-only Miss Rose runbook, and CI coverage.

- [ ] **Step 1: Write `setup.sh`, `README.md`, `ROSE_SETUP.md`, and update `.github/workflows/kit-tests.yml`**

  - `setup.sh` mirrors `tools/expressiveos_feedback_bot/setup.sh`:
    - Validates `node`, `openssl`, `curl -4`, prompts hidden `TELEGRAM_BOT_TOKEN` (no GitHub token needed!).
    - Checks `getMe` + `getChatMember` in `-1004427242312` for `status == "administrator"`, `can_restrict_members == true`, `can_delete_messages == true`.
    - Optionally validates `LOG_CHAT_ID` if passed as env var (reminds user to add bot as admin to `Expressive Mod Log` and set `LOG_CHAT_ID` in `cloudflare.config.ts` if desired).
    - Runs `npm ci --no-audit --no-fund`, checks `npx cf auth whoami`, creates R2 bucket `expressiveos-guard-bot`, deploys with `--secrets-file` (`umask 077` + `trap` cleanup), polls `GET /health`, calls `setWebhook` with `max_connections=1` and `allowed_updates=["message","edited_message","chat_member","callback_query"]`.
  - `ROSE_SETUP.md` documents verified `missrose.org/docs` commands ONLY:
    - Shared private `Expressive Mod Log` channel + `/setlog` + `/logcategories`.
    - `/allowlist @ExpressiveGroup` and `/allowlist @ExpressiveLauncherFeedback` **before** locks.
    - Locks: `/lock anonchannel`, `/lock bot`, `/lock externalreply`, `/lock button`, `/lock inline`, `/lock invitelink`, optional `/lock forwardchannel`, `/lockwarns off`.
    - Blocklists strictly **delete-only**: `/blocklistmode nothing`, NO `{sban}` anywhere, custom reason `"Phishing/scam message"`, quoted triggers + `lookalike:` note to verify live reply from Rose.
    - `/captcha on`, `/captchamode button`, `/captchakick on`, `/captchakicktime 5m`, `/captcharules on`; `/setflood 5`, `/setfloodtimer 5 10s`, `/setfloodmode tmute 1h`; `/raidtime 6h`, `/raidactiontime 3h`.
    - Optional federation (`/chatfed`, `/joinfed <fed-id>`, no hardcoded UUID).
    - Table of Rose's verified gaps covered by `expressiveos-guard-bot`.
  - `README.md`: short overview, env var table, admin commands, `/guardmode dry` kill-switch, and clear note that live deployment requires Daryl's explicit approval.
  - `.github/workflows/kit-tests.yml`: append `(cd tools/expressiveos_guard_bot && perl -e 'alarm 180; exec @ARGV' -- npm ci && perl -e 'alarm 180; exec @ARGV' -- npm run typecheck && perl -e 'alarm 180; exec @ARGV' -- npm test && perl -e 'alarm 180; exec @ARGV' -- npm run build)` right after `expressiveos_helpdesk_bot`.

- [ ] **Step 2: Run full pre-PR verification gate**

  Run:
  ```bash
  /bin/bash -n tools/expressiveos_guard_bot/setup.sh && \
  python3 -c 'import yaml; yaml.safe_load(open(".github/workflows/kit-tests.yml"))' && \
  (cd tools/expressiveos_guard_bot && perl -e 'alarm 180; exec @ARGV' -- npm run typecheck && perl -e 'alarm 60; exec @ARGV' -- npm test && perl -e 'alarm 180; exec @ARGV' -- npm run build)
  ```
  *(If `PyYAML` isn't installed locally, validate `kit-tests.yml` with `ruby -ryaml -e 'YAML.load_file(".github/workflows/kit-tests.yml")'`.)*
  Expected: all commands exit 0, zero failures, zero TypeScript errors, clean `cf build`.

- [ ] **Step 3: Commit**

  ```bash
  git add tools/expressiveos_guard_bot/setup.sh tools/expressiveos_guard_bot/README.md tools/expressiveos_guard_bot/ROSE_SETUP.md .github/workflows/kit-tests.yml
  git commit -m "feat(guard-bot): add setup script, Rose hardening runbook, docs, and CI gate"
  ```

---

## Post-Implementation Handoff (After All Tasks Pass)
- Verify clean `git status` and `git diff origin/main --stat` on `feat/tg-guard-bot`.
- Push branch and open a **Draft PR** (`gh pr create --draft ...`) — do **not** run `./setup.sh`, `cf deploy`, or modify live Telegram/Rose settings until Daryl explicitly approves deployment.
