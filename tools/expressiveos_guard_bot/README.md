# ExpressiveOS Guard Bot

A standalone, zero-LLM deterministic Cloudflare Worker (`expressiveos-guard-bot`) that watches every topic in Expressive Group Chat (`-1004427242312`) and automatically **deletes + permanently bans + purges** (`banChatMember` with `revoke_messages: true`, or `banChatSenderChat` for external channels) strictly on high-confidence phishing, scam, and malware lures.

It runs alongside a hardened Miss Rose configuration ([ROSE_SETUP.md](ROSE_SETUP.md)) without any Claude, OpenAI, or external paid API calls (`$0/mo` Workers + R2).

> **Deployment gate:** Do not run `./setup.sh`, `cf deploy`, add the bot to the live group, or change live Miss Rose settings until Daryl explicitly approves deployment.

## How it works

- **Watches all topics & bypass paths:** Scans both `message` and `edited_message`, captions, `text_link` URLs, `reply_markup` / `web_app` / `login_url` buttons, `link_preview_options.url`, `via_bot`, `sender_chat`, and `external_reply`. Ignores `reply_to_message` and `quote` text so members quoting or replying to a scam are never blamed for the quoted message.
- **Deterministic scoring (`src/rules.ts`):**
  - Score `>= MIN_BAN_SCORE` (`100`): deletes message, permanently bans + purges (`banChatMember({ revoke_messages: true })` or `banChatSenderChat`), records evidence in R2 `recent-actions.json` (last 50), and posts a card to `LOG_CHAT_ID` with `Unban + Allow` / `Unban` buttons.
  - Score `>= ALERT_SCORE` (`60`) and `< 100`: leaves the message alone, records the event, and posts an alert card to `LOG_CHAT_ID` with `Ban & Delete` / `Ignore` buttons.
  - Score `< 60` or exempt (group creator/admins, `sender_chat.id === CHAT_ID`, `ALLOW_CHANNEL_IDS`, `ALLOW_BOT_IDS`, or R2 `allow:<userId>`): ignored.
- **Zero-LLM multi-language coverage (honest boundary):**
  - **Layer 1 (language-independent — all languages):** Matches the live cached group title or `@username` paired with a non-allowlisted inline/`web_app` button, `t.me/.../startapp`, or `via_bot` (`R1b`); catches ClickFix OS run-dialog execution lures (`Win+R` + `Ctrl+V`/`powershell`/`mshta`/`cmd.exe`/`iex`/`irm`); and catches currency/ROI + `wa.me`/`t.me/+` payload combos.
  - **Layer 2 (15 declarative phrase packs in `src/lexicon.ts`):** `en`, `es`, `pt`, `fr`, `de`, `it`, `ru`, `uk`, `tr`, `id` (incl. `ms`), `ar`, `fa`, `hi` (Devanagari + Hinglish), `zh` (Simplified + Traditional), and `vi`.
  - Languages outside these 15 packs rely on Layer 1 structural detection and Miss Rose locks rather than guessing from unknown prose or risking false bans.
- **Operational caveat (`@gif` / `R1b`):** If a member sends an inline-bot result (such as `@gif`) whose text/caption includes the exact live group title or `@ExpressiveLauncherFeedback` (e.g., searching `@ExpressiveLauncherFeedback` via an inline GIF bot, which sets `via_bot`), `R1b` (`+100`) will trigger because exact group identity + `via_bot` is a structural impersonation signal. If the community relies on a specific inline bot, add its numeric user ID to `ALLOW_BOT_IDS` in `cloudflare.config.ts` (note: Miss Rose `/lock inline` also deletes inline-bot posts unless allowlisted).

## Kill-Switch & Admin Commands

All `/guard*` commands verify that the sender is a current administrator or creator of `-1004427242312` via Telegram.

### Kill-switch (`/guardmode dry`)

Send `/guardmode dry` in private DM to the bot to switch enforcement to dry-run immediately (persisted in R2 `config.json`, no redeploy needed). In `dry` mode, hits that would ban (`>= 100`) do not delete or ban; instead they log `🧪 DRY RUN — WOULD BAN` cards and `dry_ban` records in `/guardlog`. Send `/guardmode live` to resume enforcement.

### Commands (private DM with the bot)

| Command | Effect |
|---|---|
| `/guardstatus` | Reports live vs `dry` mode, `CAS_MODE`, thresholds, `LOG_CHAT_ID` status, admin cache age, recent action count, and live bot permissions (`can_restrict_members`, `can_delete_messages`). |
| `/guardmode live\|dry` | Toggles runtime enforcement mode in R2 without redeploying. |
| `/guardtest <text>` | Dry-run evaluation of `<text>` returning verdict action, score, matched rule IDs, extracted URLs, and folded text (read-only). |
| `/guardlog [N]` | Prints the last `N` actions (`1..20`, default `10`, from the 50-entry R2 ring buffer). |
| `/guardallow <user_id>` | Adds `<user_id>` to the R2 allowlist (`allow:<user_id>`). |
| `/guardunallow <user_id>` | Removes `<user_id>` from the R2 allowlist. |
| `/guardunban <user_id>` | Calls `unbanChatMember` (`only_if_banned: true`) in `-1004427242312`. |

### Group & Mod-Log Actions

- **In Expressive Group Chat:** Admins can run `/guardunban <user_id>` or reply `/guardunban` to a user's message.
- **In `LOG_CHAT_ID` cards:** Admins can tap `Unban + Allow` / `Unban` on ban cards, or `Ban & Delete` / `Ignore` on alert cards.

## Configuration (`cloudflare.config.ts`)

| Binding / Var | Type | Default | Purpose |
|---|---|---|---|
| `STATE` | R2 | `expressiveos-guard-bot` | Dedup (`seen:*`), retry counts, chat/admin caches, 7-day CAS cache, allowlist, runtime `config.json`, and 50-entry `recent-actions.json`. |
| `CHAT_ID` | text | `"-1004427242312"` | Expressive Group Chat ID. |
| `LOG_CHAT_ID` | text | `""` | Optional private mod-log channel ID (shared with Miss Rose `/setlog`). Empty stores actions only in `recent-actions.json` (`/guardlog`). |
| `ALLOW_HOSTS` | text | `"github.com,raw.githubusercontent.com,gist.github.com,xdaforums.com,forum.xda-developers.com,sourceforge.net,pastebin.com,paste.rs,dpaste.com,del.dog,hastebin.com,termbin.com,ghostbin.com,gitlab.com,expressiveos.org,daryldenson-apps.workers.dev"` | Trusted hosts excluded from suspicious-link scoring (exact host or subdomain match only). |
| `ALLOW_TG_HANDLES` | text | `"expressivegroup,expressivelauncherfeedback"` | Official Telegram usernames (lowercase, no `@`). |
| `ALLOW_CHANNEL_IDS` | text | `"-1004337009139"` | Official `@ExpressiveGroup` channel ID exempt from external-channel bans. |
| `ALLOW_BOT_IDS` | text | `""` | Extra comma-separated bot user IDs to exempt alongside group admins and `sender_chat.id === CHAT_ID`. |
| `MIN_BAN_SCORE` | text | `"100"` | Minimum score for instant delete + ban + purge. |
| `ALERT_SCORE` | text | `"60"` | Minimum score for a mod-log alert card (no delete, no ban). |
| `CAS_MODE` | text | `"alert"` | `"off"` \| `"alert"` \| `"ban"`. Default `"alert"` sends a 7-day-deduped CAS alert and adds `+50` on messages so CAS + suspicious payload reaches `100`. |
| `DRY_RUN` | text | `"false"` | Fallback mode when R2 `config.json` has no `mode` override. |
| `TELEGRAM_BOT_TOKEN` | secret | — | BotFather token (set via `./setup.sh`). |
| `TELEGRAM_WEBHOOK_SECRET` | secret | — | 64-hex webhook secret generated by `./setup.sh`. |

## Setup & Deployment (Approval Required)

1. Create a bot via [@BotFather](https://t.me/BotFather) (`/newbot`), add it to Expressive Group Chat (`-1004427242312`) as an administrator with **Delete messages** (`can_delete_messages`) and **Ban users** (`can_restrict_members`) enabled.
2. *(Recommended)* Create or reuse the private `Expressive Mod Log` channel, add the bot as an admin with **Post messages**, set `LOG_CHAT_ID` in `cloudflare.config.ts`, and pair Miss Rose using [ROSE_SETUP.md](ROSE_SETUP.md).
3. Once Daryl explicitly approves live deployment, run from this directory:

   ```sh
   ./setup.sh
   ```

   *(Optionally pass `LOG_CHAT_ID=-100... ./setup.sh` to probe channel permissions before deploying.)*

Later code updates deploy with `npm ci && npm run deploy` (after explicit approval), preserving existing secrets.

## Endpoints & Development

- `GET /` — plain health banner (`ExpressiveOS guard bot`).
- `GET /health` — checks Telegram `getMe` + `getChatMember` and returns `{ ok, bot, status, can_restrict_members, can_delete_messages, log_chat_configured, mode, cas_mode }` (never secrets).
- `POST /telegram` — Telegram webhook authenticated by `X-Telegram-Bot-Api-Secret-Token` (`max_connections=1`, `allowed_updates=["message","edited_message","chat_member","callback_query"]`).

```sh
npm ci
npm run typecheck
npm test
npm run build
```
