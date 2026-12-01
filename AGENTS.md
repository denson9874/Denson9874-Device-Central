# ExpressiveOS Workspace Invariants

## 1. Repository & Worktree Safety
- **Pinned Root (`/Users/densond/Developer/ExpressiveOS`):** Intentionally pinned on `evolution/kodiak-port` with local handoff/triage files (`HANDOFF.md`, `bugfix.md`, `COMMUNITY_TRIAGE.md`). **NEVER** run `git pull`, `git reset --hard`, `git stash`, `git checkout`, `git switch`, `git restore`, or `git clean` here. For active kit/CI/Workers work, create an isolated worktree off `origin/main` (`git -C /Users/densond/Developer/ExpressiveOS worktree add -b <branch> rom_build/<name> origin/main`) — do not reuse `rom_build/kit-silk-aurora` (active feature branch) or local `main` (checked out in `ExpressiveOS-sukisu`).
- **Multi-org layout (`ExpressiveOS/manifest`, branch `expressiveos-2.0`, AOSP `android-17.0.0_r1` + ASB):**
  - `ExpressiveOS` (`remote="expressiveos"`): `manifest`, `blobs` (Git LFS store — never move), core/frameworks/apps/vendor/GMS.
  - `ExpressiveOS-Devices` (`remote="expressiveos-devices"`): `device_google_*`, `hardware_google_*`, `vendor_google_{cheetah,husky}`.
  - `ExpressiveOS-ASB` (`remote="expressiveos-asb"`): monthly AOSP security-patch forks.
  - `ExpressiveOS-Legacy`: read-only EOS 1.x archive.
  - Personal `denson9874` repos: `Denson9874-Device-Central` (kit/CI/flasher/bots), `expressiveos_ota` (live Updater feed — never rename), `ExpressiveLauncher`, `expressiveos-feedback`.
- **Never commit or print secrets:** `keybox.xml`, `custom.pif.prop`, `*.pk8`, `*.jks`, `*.keystore`, `*.p12`, `.dev.vars`, `.env`, tokens. Always inspect `git diff --cached` before pushing.

## 2. Standing Consent & Scope Rules
- **Never merge PRs or push directly to `main`.** Open Draft PRs with `--draft` first (`gh pr create --draft ...`); Daryl merges every repo himself.
- **Explicit approval in Daryl's own words is required before:** flashing any phone, `eos-pack.sh --upload` / `--testers`, `eos-ota.sh --upload`, OTA feed merges, `cf deploy` / `npm run deploy`, `server-cleanup`, `eos-keys-move.sh move`, or any XDA/Telegram post.
- **No root / no keybox sourcing:** No KernelSU/root in the ROM; maintain existing ROM code only; never source keyboxes, tune spoofing for DEVICE/STRONG, or claim Wallet/Play Integrity in release notes.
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
