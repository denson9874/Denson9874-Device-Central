# Sprint 1: Sync Matt's Changes + Local Feature Branches, Two-Model Crash Audit & `cheetah` Candidate OTA — Design

**Date:** 2026-12-15 (America/New_York)  
**Target Track:** ExpressiveOS 2.0 (`expressiveos-2.0` + local test branches on `voltage-build`, Android 17.2 `CP4A.261205.010` / `android-17.0.0_r2`)

## 1. Intent and Why
- **Zero Feature Removals (Approved Policy):** Users rely on existing built-in features. Keep Tricky Store, Play Integrity Fix, `Payments readiness`, `bionic`, `system_core`, spoofing UI, and built-in WildKernels BakaSU + Stock kernel choice (`EOS_KSU=wild`) in place **as-is** — do not delete them, and do not spend engineering effort chasing verdicts or sourcing keyboxes. *(Note: users testing external modules should toggle `TrickyStore` and `Play Integrity Fix` OFF in `Expressive Studio → Miscellaneous → Spoofing` so the ROM hooks and external modules do not hook GMS/Keystore simultaneously.)*
- **Fix Known Kernel Crash Without Removing Root:** Pin Pixel 11's WildKernel (`zip_android16-6.12` in `ksu/ksu.conf` & `pins/wild-kernel.conf`) from `6.12.92-android16-2026-09` to `r23`'s `6.12.81-android16-2026-06-BakaSU-AnyKernel3.zip` (`sha256: 9f7538796d0a83b19532ea8b39fb7a5bce4d3ac71ef333d8de1e0a657de1cd2c`, `uname: 6.12.81-android16-Wild`), matching Google's CP4A `6.12.81` Wi-Fi/PCIe modules (`0xc016` black-screen watchdog fix) while keeping `cheetah`/`husky` on `6.1.162`.
- **Sync Matt's Changes + Local Unmerged Feature Branches ("Our Local Stuff"):**
  - `ExpressiveOS/manifest` `origin/expressiveos-2.0` (`3b64825`, `#90`–`#91`) contains Matt's merged changes (`SetupWizard#1`, `vendor_expressiveos#20`, `Evolver#30` power-button torch, `frameworks_base#47` blur default, `frameworks_base#48` + `Settings#25` AOD schedule).
  - `voltage-build:~/expressiveos2` holds three unmerged local feature branches that Daryl was testing locally:
    1. `frameworks/base` (`feat/eos2-rr-adaptation-20261212` at `d94213ed809b`, 21 commits: Pie Controls, Liquid Glass, Expressive QS Studio, `WhatsNewTourCoordinator`).
    2. `packages/apps/Evolver` (`feat/eos2-rr-adaptation-20261212` at `c6b370f6bc`, 15 commits: Pie Controls, Liquid Glass, QS Studio, post-update What's New wizard).
    3. `packages/apps/Settings` (`feat/eos2-whats-new-tour-20261213` at `7daa3893a63`, 2 commits: `WhatsNewTourActivity`).
- **Goal:** Back up those 3 local branches onto the Mac cockpit, merge Matt's `origin/expressiveos-2.0` commits (`3b64825`) into them cleanly (keeping them local — **not** merging unapproved feature branches into `ExpressiveOS` `expressiveos-2.0`), run deterministic boot-safety checks + an independent `Claude Opus 5.5 (High)` crash/leak audit across all post-`20261210` + local commits, fix any real crash/leak defect found, and build a verified local `cheetah` candidate OTA (full + incremental from `20261210`, no upload or feed merge) for investigation.

## 2. Approach & Constraints
- **One Sensible Path:** Back up `voltage-build`'s 3 local branches to `/Users/densond/Developer/eos-cockpit/forks/` **before** syncing `voltage-build` (never run `repo sync -d` on those 3 directories, which would destroy unpushed local commits).
- **Standing Consent Gates:** No R2/SourceForge upload (`--upload`), no `expressiveos_ota` feed merge, no pushing/merging the local feature branches into `ExpressiveOS` `expressiveos-2.0`, and no phone flashing without Daryl's explicit go.
