# Miss Rose Hardening Runbook (`@MissRose_bot`)

Runbook for hardening Miss Rose in Expressive Group Chat (`@ExpressiveLauncherFeedback`, `-1004427242312`) alongside `expressiveos-guard-bot`.

> **Standing rule:** Do not apply these commands in the live group until Daryl explicitly approves. All commands below are checked against `missrose.org/docs` (verify Rose's live reply after pasting each line).

## Design Principle: Delete-Only Blocklists in Rose (No `{sban}`)

`expressiveos-guard-bot` is the **sole** automated permanent-ban engine for scam/phishing text. Miss Rose blocklists MUST stay **delete-only** (`/blocklistmode nothing`, **no `{sban}`** anywhere) because Miss Rose:
- has **no meta-discussion safety gate** (someone quoting or asking about a scam text could be banned),
- has **no URL / inline-button / Mini-App URL inspection**,
- provides **no `Unban + Allow` mod-log evidence card**, and
- **ignores `/guardmode dry`** (the instant kill-switch on `expressiveos-guard-bot`).

Keeping Rose on delete-only locks + delete-only blocklists stops drive-by spam without bypassing `expressiveos-guard-bot`'s safety gates.

---

## 1. Shared Private Mod Log Channel

Create a private channel (e.g., `Expressive Mod Log`), add both `@MissRose_bot` and `expressiveos-guard-bot` as admins (with **Post messages**), then:

1. In the private log channel, send:
   ```text
   /setlog
   ```
2. Forward Rose's confirmation message from that channel into Expressive Group Chat.
3. Verify all log categories are enabled in Expressive Group Chat:
   ```text
   /logcategories
   ```
   *(Keep `settings`, `admin`, `user`, `automated`, `reports`, and `other` enabled.)*

---

## 2. Allowlists (Run BEFORE Enabling Locks)

Run these first so official channel posts and group cross-references are not deleted by locks:

```text
/allowlist @ExpressiveGroup
/allowlist @ExpressiveLauncherFeedback
```

---

## 3. Locks (Delete-Only, Quiet)

Run in Expressive Group Chat as an admin:

```text
/lockwarns off
/lock anonchannel ### Posting as an anonymous channel is not allowed.
/lock bot ### Only admins may add bots.
/lock externalreply ### Cross-chat reply ads are not allowed.
/lock button ### Button links are not allowed.
/lock inline ### Inline bots are not allowed.
/lock invitelink ### Telegram invite links are not allowed.
```

Optional (only **after** `/allowlist @ExpressiveGroup` is verified with a test post):

```text
/lock forwardchannel ### Forwarded channel posts are not allowed.
```

*(Note: Admins posting anonymously as `@ExpressiveGroup` are exempt; verify with one test post after enabling `anonchannel`.)*

---

## 4. High-Confidence Phishing Blocklists (Strictly Delete-Only)

Ensure blocklist mode stays delete-only (**NO `{sban}`**):

```text
/blocklistmode nothing
```

Add quoted triggers with a generic custom reason (`### Phishing/scam message`) so Rose never echoes trigger patterns into chat:

```text
/addblocklist "transitioning to a new group" ### Phishing/scam message
/addblocklist "press the launch button" ### Phishing/scam message
/addblocklist "join the new chat" ### Phishing/scam message
/addblocklist "moving to a new group" ### Phishing/scam message
/addblocklist "migrating to a new group" ### Phishing/scam message
/addblocklist "group is closing" ### Phishing/scam message
/addblocklist "verify you are human" ### Phishing/scam message
/addblocklist "safeguard" ### Phishing/scam message
```

Optional `lookalike:` entries (check Rose's live reply on multi-word `lookalike:` triggers — `missrose.org/docs` illustrates `lookalike:` separately from quoted triggers; if Rose rejects spaces inside `lookalike:`, keep the plain quoted triggers above and single-word `lookalike:` entries):

```text
/addblocklist lookalike:safeguard ### Phishing/scam message
/addblocklist "lookalike:join the new chat" ### Phishing/scam message
```

---

## 5. Join CAPTCHA, Antiflood, and Antiraid

```text
/captcha on
/captchamode button
/captchakick on
/captchakicktime 5m
/captcharules on

/setflood 5
/setfloodtimer 5 10s
/setfloodmode tmute 1h

/raidtime 6h
/raidactiontime 3h
```

During an active join raid, an admin can run:

```text
/antiraid on
```

---

## 6. Optional Federation

If Expressive Group Chat joins or creates a Rose federation, inspect and join explicitly using the federation ID (never trust an unverified third-party federation UUID):

```text
/chatfed
/joinfed <fed-id>
```

---

## 7. Verified Rose Documentation Gaps Covered by `expressiveos-guard-bot`

| Capability | Miss Rose (`missrose.org/docs`) | `expressiveos-guard-bot` |
|---|---|---|
| Scan `edited_message` edits (clean post edited into scam later) | Not documented | Re-evaluates every `edited_message` independently |
| Invisible char / ZWNJ / bidi stripping & mixed-script folding | `lookalike:` covers basic homoglyphs only | Full NFKC + zero-width/bidi stripping + dual-view (`native` & `folded`) mixed-script token detection |
| Dynamic live group-title & admin-name matching | Static triggers only | Caches live `getChat` title/username (1h TTL) and `getChatAdministrators` (10m TTL) for R1/R1b/R5 |
| Automatic `revoke_messages: true` purge on scam ban | Not documented on blocklist/lock actions | `deleteMessage` + `banChatMember({ revoke_messages: true })` (or `banChatSenderChat`) |
| Meta-discussion & `reply_to_message` / `quote` safety gate | None on blocklists | Ignores `reply_to_message`/`quote` text; caps meta-questions/warnings without external payloads at `60` (alert only) |
| Reversible `Unban + Allow` mod-log cards & instant dry-run kill-switch | Standard log lines only | Interactive `Unban + Allow` / `Unban` / `Ban & Delete` / `Ignore` buttons + `/guardmode dry` |
| Offline regression & false-positive test suite | None | Automated `node --test` suite in `.github/workflows/kit-tests.yml` |
