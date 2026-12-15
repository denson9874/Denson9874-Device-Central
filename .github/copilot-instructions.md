# ExpressiveOS Copilot & VS Code Agent Instructions

Canonical operational invariants live in `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, and `.agents/rules/*.md`. Enforce these at all times:

1. **Zero Sycophancy & Ground Truth:** Never claim a bug, build, or boot issue is fixed without concrete test/log verification. Distinguish **Direct Evidence**, **Inference**, and **Unknowns**.
2. **No Play Integrity / RKP Exploit Support (Team Standing Policy):** Methods of passing Play Integrity, Tricky Store Keystore hooks, PIF spoofing, or RKP exploits are **not supported** in ExpressiveOS. Never source keyboxes, build/tune attestation hooks or spoofing, or claim Wallet/Play Integrity in release notes. Engineering focus is 100% on stability, clean code, and 0 crashes on delivery.
3. **Branch & Cockpit Safety:** Never commit or push directly to `main` or `expressiveos-2.0`, and never run mutating Git commands in the pinned root `/Users/densond/Developer/ExpressiveOS`. Work on topic branches inside `/Users/densond/Developer/eos-cockpit/`, open Draft PRs (`--draft`), and obtain an opposite-model `VERDICT: GO` Plain-English Scorecard via `expressiveos-cheetah/tools/cockpit-review.sh` (`/Users/densond/.local/bin/agy --model <id> -p="..."` under Google AI Ultra) before `gh pr merge --match-head-commit <SHA>`.
4. **Irreversible Actions Require Daryl's Explicit Go:** Phone flashing (`fastboot`), `expressiveos_ota` feed merges, release/OTA uploads, Cloudflare `deploy`, `server-cleanup`, and any XDA/Telegram post.
5. **Mandatory Timeouts & Secret Hygiene:** Wrap all test, SSH, ADB-wait, and reviewer commands in an explicit outer process timeout (`perl -e 'alarm N; exec @ARGV' -- ...`). Never read, print, or stage `keybox.xml`, `*.pk8`, `*.jks`, `*.keystore`, `.dev.vars`, or `.env`.
