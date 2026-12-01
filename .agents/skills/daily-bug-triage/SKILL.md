---
name: daily-bug-triage
description: Runs the daily ExpressiveOS bug check across GitHub feedback issues, Telegram @ExpressiveLauncherFeedback, and XDA threads, investigates root causes across EOS 2.0 and 1.3.1, prepares verified Draft PRs, and updates /Users/densond/Developer/ExpressiveOS/bugfix.md.
---

# Daily ExpressiveOS Bug Triage & Fix Runbook

1. **Recover Cursor State:** Read `/Users/densond/Developer/ExpressiveOS/bugfix.md` first (Telegram last message ID, GitHub feedback cursor, already-tracked items). Initialize Telegram cursor to `1812` if absent.
2. **GitHub Feedback & Telegram Scan (Timeout-Wrapped):**
   - `perl -e 'alarm 25; exec @ARGV' -- gh issue list -R denson9874/expressiveos-feedback --state open --limit 30`
   - Fetch newly attached `.txt`/`.log` files under `attachments/` via `perl -e 'alarm 25; exec @ARGV' -- gh api -H 'Accept: application/vnd.github.raw' repos/denson9874/expressiveos-feedback/contents/attachments/...`.
   - Scan new public Telegram message IDs past cursor via `https://t.me/ExpressiveLauncherFeedback/<id>?embed=1` (never `/<topic>/<id>?embed=1`). Log unmirrored attachments outside Bugs (topic `753`) under `Open Triage / Needs Logs` as needing an admin `/track` reply (never bypass browser download limits).
3. **XDA Read-Only Check (Zero Anti-Bot Bypass):**
   - Check threads `4807488` (`cheetah`), `4807490` (`husky`), `4807493` (`cubs`), `4807494` (`grizzly`/`kodiak`/`yogi`) via `perl -e 'alarm 15; exec @ARGV' -- curl -sS -m 8 -A 'Mozilla/5.0'`.
   - On HTTP 403 / BunnyCDN Shield (`/.bunny-shield/assets/challenge`), stop immediately without bypass and record `XDA: BLOCKED (BunnyCDN Shield)`.
4. **Root-Cause Investigation (EOS 2.0 & 1.3.1):**
   - Try `perl -e 'alarm 45; exec @ARGV' -- ssh -o ConnectTimeout=10 build@157.180.50.152 ...`; if port 22 resets (Cato VPN), use the `voltage-build` remote-control fallback on `https://antigravity.google.com` (requires `read_url` + `execute_url` grants for `antigravity.google.com` and `antigravity.static.usercontent.goog`) or record the block clearly.
   - Separate Direct Evidence, Inferences, and Unknowns.
5. **Draft Fixes Only on Direct Evidence:**
   - Create an isolated branch in a clean worktree (`fix/triage-YYYYMMDD-<slug>`), run timeout-wrapped checks, and open a Draft PR with **`--draft` as the FIRST flag** (required by strict prefix grant `command(gh pr create --draft)`):
     `perl -e 'alarm 30; exec @ARGV' -- gh pr create --draft -R <owner/repo> --title "<title>" --body "<body>"`
   - NEVER merge PRs, push directly to `main`, touch live OTA/R2, flash devices, or print/commit secrets.
6. **Update `/Users/densond/Developer/ExpressiveOS/bugfix.md`:** Preserve exact 4 sections (`## Release-Ready Verified Fixes`, `## Pending Device Verification (Draft PRs)`, `## Open Triage / Needs Logs`, `## Daily Run Log & Cursor State` in US Eastern).
