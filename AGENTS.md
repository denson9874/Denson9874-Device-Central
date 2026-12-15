# ExpressiveOS Workspace Invariants

## 1. Repository & Worktree Safety
- **Pinned Root (`/Users/densond/Developer/ExpressiveOS`):** Intentionally pinned on `evolution/kodiak-port` with local handoff/triage files (`HANDOFF.md`, `bugfix.md`, `COMMUNITY_TRIAGE.md`). **NEVER** run `git pull`, `git reset --hard`, `git stash`, `git checkout`, `git switch`, `git restore`, or `git clean` here. Active work runs in the clean multi-root VS Code cockpit (`/Users/densond/Developer/eos-cockpit/` via `/Users/densond/Developer/ExpressiveOS-Cockpit.code-workspace`) or an isolated worktree off `origin/main` — never commit directly on `main` or `expressiveos-2.0`.
- **Multi-org layout (`ExpressiveOS/manifest`, branch `expressiveos-2.0`, AOSP `android-17.0.0_r1` + ASB):**
  - `ExpressiveOS` (`remote="expressiveos"`): `manifest`, `blobs` (Git LFS store — never move), core/frameworks/apps/vendor/GMS.
  - `ExpressiveOS-Devices` (`remote="expressiveos-devices"`): `device_google_*`, `hardware_google_*`, `vendor_google_{cheetah,husky}`.
  - `ExpressiveOS-ASB` (`remote="expressiveos-asb"`): monthly AOSP security-patch forks.
  - `ExpressiveOS-Legacy`: read-only EOS 1.x archive.
  - Personal `denson9874` repos: `Denson9874-Device-Central` (kit/CI/flasher/bots), `expressiveos_ota` (live Updater feed — never rename), `ExpressiveLauncher`, `expressiveos-feedback`.
- **Never commit or print secrets:** `keybox.xml`, `custom.pif.prop`, `*.pk8`, `*.jks`, `*.keystore`, `*.p12`, `.dev.vars`, `.env`, tokens. Always inspect `git diff --cached` before pushing.

## 2. Standing Consent & Scope Rules
- **Two-Model Scorecard Gate on PRs:** Never push or commit directly to `main` or `expressiveos-2.0`. Open Draft PRs with `--draft` first (`gh pr create --draft ...`). Before merging any component PR (`gh pr merge --match-head-commit <SHA>`), run `expressiveos-cheetah/tools/cockpit-review.sh` to generate a clean-tree, commit-SHA-matched opposite-model `VERDICT: GO` Plain-English Scorecard (`.reference/reports/latest-scorecard.json` + `.md`). `expressiveos_ota` live feed merges **always** require Daryl's explicit approval in his own words.
- **Ultra Subscription Model Routing (`agy` & `Antigravity IDE.app`):** Daryl accesses Claude (`claude-opus-5-5-high`, `claude-sonnet-5-5-high`) and Gemini (`gemini-4-carbon-high`, `gemini-4-neon-xhigh`) exclusively through `/Users/densond/.local/bin/agy --model <id>` and `/Applications/Antigravity IDE.app` under Google AI Ultra — never assume a separate paid `/opt/homebrew/bin/claude` login or ask for `claude auth login`. When invoking `agy` non-interactively, attach the prompt with `=` (`-p="<prompt>"`) after other flags.
- **Explicit approval in Daryl's own words is required before:** flashing any phone, `eos-pack.sh --upload` / `--testers`, `eos-ota.sh --upload`, `expressiveos_ota` feed merges, `cf deploy` / `npm run deploy`, `server-cleanup`, `eos-keys-move.sh move`, local `disk-reclaim`, or any XDA/Telegram post.
- **No Play Integrity / RKP Exploit Support (Daryl, Matt, and Loïc Aligned):** No KernelSU/root in the ROM. Methods of passing Play Integrity, Tricky Store Keystore hooks, PIF spoofing, or RKP exploits are **not supported** in ExpressiveOS (users seeking those must use external solutions). Never source keyboxes, tune spoofing for verdicts, or claim Wallet/Play Integrity in release notes. Engineering focus is 100% on stability, clean code, and 0 crashes on delivery.
- **Operations:** All times/ETAs in US Eastern (`TZ=America/New_York date`). Never suggest disabling work VPN or ask for PINs/passwords. Fork changes happen via a fork commit + manifest bump, never a kit patch against our own fork.

## 3. Verification Gates (Mandatory Timeouts)
- Wrap every test, SSH, ADB-wait, or network command in an outer process timeout watchdog (`perl -e 'alarm N; exec @ARGV' -- ...` or `timeout N ...`).
- **Incremental (`<1s`):** `/bin/bash -n` (`.sh`), `python3 -B` AST parse (`.py`), `xmllint --noout` (`.xml`), `check-boot-safety.py` (`.kt`/`.java`), `tsc --noEmit` (`.ts` when `node_modules` + `.cloudflare/types` exist).
- **Pre-PR Gate (macOS):** Fast kit Python suites (`test_eos_progress`, `test_brand_check`, `test_firmware_tools`, `dex-refs-test`, `test_eos_org_organize`, `test_eos_integrity`, `test_check_boot_safety`) + `update-aosp.py lint` + package `npm ci && npm run typecheck && NODE_OPTIONS=--no-warnings npm test && npm run build`. Never run `npm install` on Cloudflare beta packages.
- **Linux-Only Tests:** `expressiveos-cheetah/tools/tests/*.sh` and `expressiveos-cheetah/sources/tests/run.sh` require GNU `sed`/`stat` + Bash 4+ `mapfile` + `tmux`/`flock`/`runuser`. Verify via GitHub Actions `kit-tests.yml` or Linux (`voltage-build`), never locally on macOS Bash 3.2.

## 4. Native Tools, Subagent Boundaries & Closed-Loop Learning
- Use `read_file`, `edit_file`, and `write_file` for local files — never `sed -i`, `perl -i`, `awk -i inplace`, or `cat`/`echo`/`tee` local overwrites via `run_command` (remote `ssh`/`adb shell` exempted). Use `rg` (never `rg -E`, which sets encoding in ripgrep) for read-only search.
- **Parallel subagents:** Assign strictly disjoint file/package ownership per worker (never let two subagents concurrently edit the same `package.json`, `tsconfig*.json`, `manifest/default.xml`, or shared types).
- **Closed-loop learning:** Invoke `.agents/skills/self-improve/SKILL.md` (compatible with `/learn`) whenever verification fails twice for the same root cause, a non-obvious CLI/OS workaround is discovered, or the user corrects an assumption.
