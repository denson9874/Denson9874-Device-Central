# Sprint 1: Sync Matt's Changes + Local Feature Branches, Two-Model Crash Audit & `cheetah` Candidate OTA Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Update `Denson9874-Device-Central` standing policy & Pixel 11 `6.12.81` WildKernel pin, back up and merge Matt's `manifest` `3b64825` changes with the 3 local feature branches (`Pie Controls` / `Liquid Glass` / `QS Studio` / `What's New Tour`), pass deterministic + `Claude Opus 5.5 (High)` crash audits, and build a verified local `cheetah` candidate OTA on `voltage-build` without uploading.

**Architecture:** `Denson9874-Device-Central` gets a small cockpit-reviewed PR updating standing policy docs (zero feature removals, no verdict/keybox chasing) and pinning `zip_android16-6.12` to `6.12.81-android16-2026-06-BakaSU-AnyKernel3.zip`. The 3 local feature branches on `voltage-build:~/expressiveos2` (`frameworks/base`, `packages/apps/Evolver`, `packages/apps/Settings`) are fetched into `/Users/densond/Developer/eos-cockpit/forks/` for off-server backup and VS Code review, merged with `origin/expressiveos-2.0` (`3b64825`), audited via `check-boot-safety.py` + `xmllint` + `cockpit-review.sh` (`claude-opus-5-5-high`), synced back to `voltage-build:~/expressiveos2` without `repo sync -d` clobbering them, and compiled into a verified local `cheetah` full + incremental-from-`20261210` OTA.

**Tech Stack:** Bash (`eos-make.sh`, `eos-verify.sh`, `eos-pack.sh`, `eos-ota.sh`), Python 3 (`cockpit_review.py`, `check-boot-safety.py`, `eos-image-audit.py`, `brand-check.py`), Android 17.2 AOSP (`CP4A.261205.010`), Git / Repo, Google AI Ultra `agy --model claude-opus-5-5-high`.

**Spec:** `docs/superpowers/specs/2026-12-15-sprint1-sync-audit-cheetah-ota-design.md`

## Global Constraints

- **Zero Feature Removals:** Do not delete Tricky Store, Play Integrity Fix, `Payments readiness`, `bionic`, `system_core`, spoofing UI, or `EOS_KSU=wild` BakaSU + Stock choice.
- **Protect Unpushed Local Work on `voltage-build`:** Never run `repo sync -d` across `frameworks/base`, `packages/apps/Evolver`, or `packages/apps/Settings` on `voltage-build:~/expressiveos2` — back up all 3 branches (`d94213ed809b`, `c6b370f6bc`, `7daa3893a63`) to `/Users/densond/Developer/eos-cockpit/forks/` first.
- **Keep Local Feature Branches Local:** Do not merge `feat/eos2-rr-adaptation-20261212` or `feat/eos2-whats-new-tour-20261213` into `ExpressiveOS` `expressiveos-2.0` (keep them as local test branches for Daryl's `cheetah` build).
- **No Unapproved Side Effects:** Do not pass `--upload` or `--testers` to `eos-pack.sh` / `eos-ota.sh`, do not modify `denson9874/expressiveos_ota`, and do not flash any phone without Daryl's explicit go.
- **Mandatory Timeouts:** Wrap every test, SSH, Git network, or `agy` review command in `perl -e 'alarm N; exec @ARGV' -- ...`.

## Review Focus

1. **`ksu.conf` vs `pins/wild-kernel.conf` drift:** Updating `zip_android16-6.12` in `ksu/ksu.conf` without matching `pins/wild-kernel.conf` and `release-notes/2.0.md` leaves inconsistent kernel metadata — pinned by a new unit test in Task 1 asserting exact KMI/SHA-256/`uname` parity across `ksu/ksu.conf` and `pins/wild-kernel.conf`.
2. **`repo sync -d` wiping local unpushed commits on `voltage-build`:** `eos-images.sh` or `repo sync -d` detaches repos to `manifest/default.xml` SHAs — Task 2 backs up all 3 local branches to Mac git tags first, syncs non-local repos separately, and Task 4 verifies the exact merged commit SHAs remain at `HEAD` in `frameworks/base`, `packages/apps/Evolver`, and `packages/apps/Settings` before and after building.
3. **`BlurUtils.kt` (`frameworks_base#47`) vs Liquid Glass (`Wave 2`) interaction:** Matt's `#47` flips `blurEnabledByDefault` from `false` to `true` when `ro.custom.blur.enable` is unset — Task 3 explicitly audits `BlurUtils.kt` + Liquid Glass blur ownership for double-blur or null surface crashes.
4. **Multi-day resource / listener / sensor leaks in local branches:** Daryl saw crashes after 1–2 days on the local build — Task 3 audits `LiquidGlass` tilt `SensorEventListener` registration, `ExpressivePieController` window/token lifecycle, `WhatsNewTourCoordinator` user-switch/unlock observers, and `AutoAODService` (`#48`) wakelock/broadcast lifecycle via `Claude Opus 5.5 (High)`.
5. **`eos-make.sh` / `eos-pack.sh` refusing dirty or unpinned source trees on Official builds:** `eos-verify.sh` / `eos-pack.sh` record `sources.txt` against `manifest` — Task 4 checks how `eos-make.sh`, `eos-verify.sh`, and `eos-pack.sh` handle local commits ahead of `manifest` so we use the exact supported kit workflow without corrupting release state.

---

### Task 1: Update `Denson9874-Device-Central` Standing Policy & Pin Pixel 11 WildKernel `6.12.81`

**Files:**
- Delete: `docs/superpowers/specs/2026-12-15-sprint1-stock-kernel-integrity-retirement-design.md`
- Modify: `AGENTS.md`, `CLAUDE.md`, `.github/copilot-instructions.md`, `.agents/rules/release-and-consent.md` (+ mirror `AGENTS.md` and `.agents/rules/release-and-consent.md` to `/Users/densond/Developer/ExpressiveOS/`)
- Modify: `expressiveos-cheetah/ksu/ksu.conf`
- Modify: `expressiveos-cheetah/pins/wild-kernel.conf`
- Modify: `expressiveos-cheetah/release-notes/2.0.md`
- Create: `expressiveos-cheetah/sources/tests/test_wild_kernel_pins.py`
- Modify: `.github/workflows/kit-tests.yml`

**Interfaces:**
- Produces: Merged `Denson9874-Device-Central` `main` commit with `zip_android16-6.12=6.12.81-android16-2026-06-BakaSU-AnyKernel3.zip`, `zip_android16-6.12_sha256=9f7538796d0a83b19532ea8b39fb7a5bce4d3ac71ef333d8de1e0a657de1cd2c`, `uname_android16-6.12=6.12.81-android16-Wild`, and updated policy rules.

- [ ] **Step 1: Write the failing kernel-pin parity & CP4A `6.12.81` regression test**

Create `expressiveos-cheetah/sources/tests/test_wild_kernel_pins.py` asserting:
- `ksu/ksu.conf` and `pins/wild-kernel.conf` define identical `version`, `release_url`, `src_url`, `bakasu_version_code`, and `zip_*` / `zip_*_sha256` / `uname_*` values for both `android14-6.1` and `android16-6.12`.
- `zip_android14-6.1 == "6.1.162-android14-2026-03-BakaSU-AnyKernel3.zip"` (`1487c313ee5ae451f97eff0b832340193279377e4539ce686cf7713e455672b3`, `6.1.162-android14-Wild`).
- `zip_android16-6.12 == "6.12.81-android16-2026-06-BakaSU-AnyKernel3.zip"` (`9f7538796d0a83b19532ea8b39fb7a5bce4d3ac71ef333d8de1e0a657de1cd2c`, `6.12.81-android16-Wild`).
- `release-notes/2.0.md` contains zero references to `6.12.92`.

- [ ] **Step 2: Run the new test to verify RED failure**

Run: `perl -e 'alarm 30; exec @ARGV' -- python3 -B expressiveos-cheetah/sources/tests/test_wild_kernel_pins.py -v`
Expected: FAIL (`6.12.92-android16-2026-09-BakaSU-AnyKernel3.zip != 6.12.81-android16-2026-06-BakaSU-AnyKernel3.zip`).

- [ ] **Step 3: Update kernel pins, release notes, policy docs, and `kit-tests.yml`**

- `git rm docs/superpowers/specs/2026-12-15-sprint1-stock-kernel-integrity-retirement-design.md`.
- Update `ksu/ksu.conf`, `pins/wild-kernel.conf`, and `@kodiak`/`@grizzly`/`@cubs`/`@yogi` lines in `release-notes/2.0.md` from `6.12.92` (`2026-09`) to `6.12.81` (`2026-06`, SHA-256 `9f7538796d0a83b19532ea8b39fb7a5bce4d3ac71ef333d8de1e0a657de1cd2c`, `6.12.81-android16-Wild`).
- Update `AGENTS.md`, `CLAUDE.md`, `.github/copilot-instructions.md`, and `.agents/rules/release-and-consent.md` (and mirror `AGENTS.md` + `.agents/rules/release-and-consent.md` to `/Users/densond/Developer/ExpressiveOS/`) so the integrity/root bullet reads: keep existing built-in integrity/spoofing/BakaSU features as-is (do not remove features users rely on, and do not spend engineering effort chasing verdicts, tuning attestation/PIF bypasses, or sourcing keyboxes; focus 100% on stability, clean code, and 0 crashes).
- Add `test_wild_kernel_pins.py` to `.github/workflows/kit-tests.yml`.

- [ ] **Step 4: Run all Python unit test suites and `update-aosp.py lint`**

Run: `perl -e 'alarm 90; exec @ARGV' -- bash -c 'for t in .agents/scripts/test_hooks.py expressiveos-cheetah/sources/tests/test_eos_cockpit.py expressiveos-cheetah/sources/tests/test_cockpit_review.py expressiveos-cheetah/sources/tests/test_wild_kernel_pins.py expressiveos-cheetah/sources/tests/test_eos_org_organize.py expressiveos-cheetah/sources/tests/test_eos_integrity.py expressiveos-cheetah/sources/tests/test_check_boot_safety.py expressiveos-cheetah/tools/tests/test_eos_progress.py expressiveos-cheetah/tools/tests/test_brand_check.py expressiveos-cheetah/tools/tests/test_firmware_tools.py expressiveos-cheetah/launcher/tools/tests/dex-refs-test.py; do python3 -B "$t"; done && python3 -B expressiveos-cheetah/sources/update-aosp.py lint --manifest /Users/densond/Developer/eos-cockpit/forks/manifest/default.xml'`
Expected: All 11 test suites `OK` and `MANIFEST_LINT=OK`.

- [ ] **Step 5: Commit, run `cockpit-review.sh` (`Claude Opus 5.5 (High)`), open Draft PR, verify CI, and merge**

Run:
1. `git add` & `git commit` on `eos/sprint1-stability-and-policy-cleanup`.
2. `perl -e 'alarm 400; exec @ARGV' -- expressiveos-cheetah/tools/cockpit-review.sh --repo /Users/densond/Developer/eos-cockpit/device-central --base origin/main` -> require `SCORECARD_VERDICT=GO`.
3. Push branch, open Draft PR (`gh pr create --draft`), wait for `ExpressiveOS 2.0 Kit & Flasher CI` `SUCCESS`, ready PR, and `gh pr merge --squash --match-head-commit <40-hex-SHA>`.

---

### Task 2: Back Up `voltage-build` Local Feature Branches to Mac Cockpit & Merge Matt's `manifest` `3b64825` Updates

**Files:**
- Mount: `/Users/densond/Developer/eos-cockpit/forks/packages_apps_Settings`
- Update branches in `/Users/densond/Developer/eos-cockpit/forks/{manifest,frameworks_base,packages_apps_Evolver,packages_apps_Settings,vendor_expressiveos}`

**Interfaces:**
- Consumes: `voltage-build:~/expressiveos2` local commits `d94213ed809b` (`frameworks/base`), `c6b370f6bc` (`packages/apps/Evolver`), `7daa3893a63` (`packages/apps/Settings`), and GitHub `origin/expressiveos-2.0` (`manifest` `3b64825`).
- Produces:
  - Off-server backup tags `backup/local-20261215` in all 3 local repos under `/Users/densond/Developer/eos-cockpit/forks/`.
  - Local merged branches `local/sprint1-cheetah-test` in `frameworks_base` (`d94213ed809b` + `b24bca289c66`), `packages_apps_Evolver` (`c6b370f6bc`), and `packages_apps_Settings` (`7daa3893a63` + `2a99e046c71f`).

- [ ] **Step 1: Clean shallow-checkout artifacts in Mac `forks/frameworks_base` & mount `ExpressiveOS/packages_apps_Settings`**

- Verify the 5 modified/deleted testdata files in `/Users/densond/Developer/eos-cockpit/forks/frameworks_base` have zero custom commits (`git log -n 1`), restore clean checkout of `origin/expressiveos-2.0`, and fast-forward `forks/{manifest,packages_apps_Evolver,vendor_expressiveos}` to `origin/expressiveos-2.0`.
- Run `perl -e 'alarm 180; exec @ARGV' -- /Users/densond/Developer/eos-cockpit/device-central/expressiveos-cheetah/tools/eos-cockpit.sh mount ExpressiveOS/packages_apps_Settings`.

- [ ] **Step 2: Fetch all 3 local feature branches from `voltage-build:~/expressiveos2` into Mac `eos-cockpit/forks/` & tag backups**

Fetch over SSH (`build@157.180.50.152:~/expressiveos2/<path>`):
- `frameworks_base`: fetch `feat/eos2-rr-adaptation-20261212` (`d94213ed809b`), create immutable tag `backup/local-20261215-d94213ed809b`.
- `packages_apps_Evolver`: fetch `feat/eos2-rr-adaptation-20261212` (`c6b370f6bc`), create immutable tag `backup/local-20261215-c6b370f6bc`.
- `packages_apps_Settings`: fetch `feat/eos2-whats-new-tour-20261213` (`7daa3893a63`), create immutable tag `backup/local-20261215-7daa3893a63`.
Verify `git rev-parse` matches all 3 exact 12-hex SHAs.

- [ ] **Step 3: Merge `origin/expressiveos-2.0` (`manifest` `3b64825` pins) into `local/sprint1-cheetah-test` across all 3 repos**

- `frameworks_base`: `git checkout -B local/sprint1-cheetah-test backup/local-20261215-d94213ed809b && git merge --no-edit origin/expressiveos-2.0` (incorporating Matt's `#47` `BlurUtils.kt` and `#48` `AutoAODService.java`).
- `packages_apps_Settings`: `git checkout -B local/sprint1-cheetah-test backup/local-20261215-7daa3893a63 && git merge --no-edit origin/expressiveos-2.0` (incorporating Matt's `#25` `AODSchedule`).
- `packages_apps_Evolver`: `git checkout -B local/sprint1-cheetah-test backup/local-20261215-c6b370f6bc` (verify `git merge-base --is-ancestor origin/expressiveos-2.0 HEAD` exits `0`).

---

### Task 3: Deterministic Boot-Safety & Two-Model (`Claude Opus 5.5 (High)`) Crash/Leak Audit

**Files:**
- Audit targets: `frameworks_base` (`20261210` `c513d65be001`..`local/sprint1-cheetah-test`), `packages_apps_Evolver` (`20261210` `25def283b19b`..`local/sprint1-cheetah-test`), `packages_apps_Settings` (`20261210` `56f2ef662ba4`..`local/sprint1-cheetah-test`)

**Interfaces:**
- Consumes: `local/sprint1-cheetah-test` branches from Task 2.
- Produces: Clean `VERDICT: GO` scorecards (`.reference/reports/latest-scorecard.{json,md}`) for all 3 repos (plus TDD commits on `local/sprint1-cheetah-test` fixing any `NO-GO` crash, NPE, sensor/window leak, or `BlurUtils`/Liquid Glass conflict found).

- [ ] **Step 1: Run deterministic `check-boot-safety.py` and `xmllint --noout` across all changed files in the 3 repos**

Run `check-boot-safety.py` on all `.java`/`.kt` files and `xmllint --noout` on all `.xml` files modified between `20261210` and `local/sprint1-cheetah-test` in `frameworks_base`, `packages_apps_Evolver`, and `packages_apps_Settings`.
Expected: `BOOT_SAFETY_CHECK=OK` (`0` violations) and `0` XML errors across all 3 repos.

- [ ] **Step 2: Run independent `Claude Opus 5.5 (High)` adversarial audit (`cockpit-review.sh`) on `packages_apps_Settings` and `packages_apps_Evolver`**

Run:
- `perl -e 'alarm 400; exec @ARGV' -- expressiveos-cheetah/tools/cockpit-review.sh --repo /Users/densond/Developer/eos-cockpit/forks/packages_apps_Settings --base 56f2ef662ba4d830540071b9ae3a8711d40b6cc2`
- `perl -e 'alarm 400; exec @ARGV' -- expressiveos-cheetah/tools/cockpit-review.sh --repo /Users/densond/Developer/eos-cockpit/forks/packages_apps_Evolver --base 25def283b19b4a0347ff4c7cc2ff68b60ca6e591`
If either returns `VERDICT: NO-GO`, write a failing test reproducing the defect, fix minimally on `local/sprint1-cheetah-test`, and re-run until `SCORECARD_VERDICT=GO`.

- [ ] **Step 3: Run independent `Claude Opus 5.5 (High)` adversarial crash/leak audit on `frameworks_base` (Matt's `#47`–`#48` + local Pie/Glass/QS Studio/WhatsNewTour)**

Run `cockpit-review.sh` against `--base origin/expressiveos-2.0` (local 21 commits + merge resolution with `#47`/`#48`) and against `c513d65be001..origin/expressiveos-2.0` (post-`20261210` merged commits `#40`–`#48`). Specifically verify:
- `BlurUtils.kt` (`blurEnabledByDefault = true`) + Liquid Glass blur controller ownership.
- `LiquidGlass` sensor/listener registration & idle unregistering across multi-day uptime.
- `ExpressivePieController` window/token cleanup on configuration/user/keyguard changes.
- `WhatsNewTourCoordinator` & `AutoAODService` (`#48`) wakelock/broadcast safety.
If `VERDICT: NO-GO`, fix via TDD on `local/sprint1-cheetah-test` and re-run until `SCORECARD_VERDICT=GO`.

---

### Task 4: Sync `voltage-build` & Build Verified Local `cheetah` Candidate OTA (No Upload)

**Files:**
- Remote sync & build on `voltage-build` (`~/expressiveos2`, `~/expressiveos2-kit`, `~/expressiveos-cheetah`)

**Interfaces:**
- Consumes: Merged `Denson9874-Device-Central` `main` (Task 1) and `GO`-audited `local/sprint1-cheetah-test` branches (Task 3).
- Produces: Verified local `ExpressiveOS-17.0-<YYYYMMDD>-cheetah-2.0-Official` fastboot zip, full OTA zip, and incremental-from-`20261210` OTA zip on `voltage-build` (and copied locally to Mac if needed for Daryl's inspection), with `VERIFY=OK`, `IMAGE_AUDIT=OK`, `BRAND_CHECK=OK`, and payload-truth gates **G1/G2/G3** verified.

- [ ] **Step 1: Sync `voltage-build` kit, `WildKernels` `6.12.81` cache, `manifest` `3b64825`, and audited `local/sprint1-cheetah-test` branches safely**

- Fast-forward `~/expressiveos2-kit` (and `~/expressiveos-cheetah` if present) on `voltage-build` to `Denson9874-Device-Central` `origin/main` and run `ksu/fetch-ksu.sh` to cache & SHA-256 verify `6.12.81-android16-2026-06-BakaSU-AnyKernel3.zip`.
- Update `~/expressiveos2/.repo/manifests` to `origin/expressiveos-2.0` (`3b64825`), sync all **non-local** projects cleanly, push the 3 `GO`-audited `local/sprint1-cheetah-test` heads from Mac to `voltage-build:~/expressiveos2/{frameworks/base,packages/apps/Evolver,packages/apps/Settings}`, and verify exact 40-hex `HEAD` parity across all 3 repos.

- [ ] **Step 2: Inspect kit local-branch handling & run `cheetah` build + `eos-verify.sh` on `voltage-build`**

- Check `eos-images.sh` / `eos-make.sh` / `eos-verify.sh` / `eos-pack.sh` for any manifest-pin strictness when 3 repos carry local test commits; use a temporary local manifest override commit (reverted after local build) if `eos-verify.sh`/`eos-pack.sh` enforce `HEAD == manifest revision` so zero kit checks are bypassed.
- Run `EOS_DEVICE=cheetah` build (`eos-images.sh` / `eos-make.sh`), followed by `eos-verify.sh` asserting `VERIFY=OK`, `IMAGE_AUDIT=OK`, `BRAND_CHECK=OK`, `KSU_CHECK=OK`, and `LAUNCHER_CHECK=OK`.

- [ ] **Step 3: Pack local candidate `cheetah` full + incremental-from-`20261210` OTA (NO `--upload`) and verify G1/G2/G3**

- Run local `eos-pack.sh` (no `--upload`, no `--testers`) and local `eos-ota.sh` incremental against `20261210` target-files (no `--upload`, no `expressiveos_ota` touch).
- Verify **G1** (extract payload & confirm Matt's `AODSchedule` + `BlurUtils` + local `WhatsNewTourCoordinator` / `LiquidGlass` / `ExpressivePieController` classes exist in payload DEX), **G2** (`avbtool verify_image` exit `0`), and **G3** (exact byte size & SHA-256 recorded).
- Report the Plain-English Scorecard, audit findings, and local `cheetah` OTA path/SHA-256 to Daryl, and wait for his explicit go before any phone push/flash.
