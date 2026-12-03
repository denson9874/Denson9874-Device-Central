---
trigger: model_decision
description: Apply when planning or executing ROM builds on voltage-build, OTA/R2/SourceForge releases, flashing phones, server cleanup, Pixel Drops, or drafting XDA/Telegram posts.
---

# Release Pipeline, Server Scheduling & Consent Rules
- **Explicit go required for each irreversible action:** phone flash, `expressiveos-pack release` / `testers`, `eos-ota.sh --upload`, `expressiveos_ota` feed merge, `cf deploy`, `server-cleanup`, `eos-keys-move.sh move`, and every XDA or Telegram post.
- **First-run clean-boot gate (mandatory before flashing or multi-device builds):**
  1. Never merge an unbooted multi-repo AOSP rebase to `expressiveos-2.0` before off-device boot verification passes.
  2. Run `eos-image-audit.py all` (`mtime-check`, `blob-parity` incl. GMS `packages/` APKs, namespace-aware `elf-closure`, `privapp-check`, 0644-staged `init-rc-check`) inside `eos-verify.sh` on real assembled `out/` with `IMAGE_AUDIT=OK`.
  3. Boot the ROM off-device via `eos-emu-boot-gate.sh` (`EMU_BOOT_GATE=OK`: `sys.boot_completed=1`, stable `boot_id`, `ss_starts=1`, 0 critical/RescueParty/Watchdog crashes, `SystemUI` + `ExpressiveLauncher` alive) before touching physical hardware.
  4. Obtain independent external adversarial validation (`claude-opus-5-5-high`, `VERDICT: GO`) before committing to `manifest` or cutting any PR.
  5. Always push and monitor physical test boots via `eos-flash-monitor.sh verify-push` + `watch-boot` (live `adb logcat -b all` from `t=0s` after `boot_id` change; never blind `sys.boot_completed` polling).
- **Runner coordination:** List queued `kodiak-build.yml` runs before dispatching (a new dispatch cancels a waiting run). A dispatch runs the ref's own scripts (`tree_ref` does not change workflow scripts).
- **6-phone release build order:** Build `cheetah` first (7 Pro hardware test), then dispatch `devices=kodiak,grizzly,yogi,cubs,husky` as soon as `cheetah`'s candidate OTA finishes (cuts SystemUI/Settings rebuilds from 4 to 2).
- **Hardware testing scope:** Test physically only on phones Daryl owns (`cheetah`, `kodiak`, and `husky` when requested). State plainly which devices were hardware-tested vs verify-only (`grizzly`, `cubs`, `yogi`).
- **Pre-release ADB checks (every check must be able to fail):** `adb logcat -b crash -d` empty, zero new `SecurityException` / association denials, `dumpsys activity allowed-associations` clean for `com.google.android.as.oss`, `pm path com.google.android.iwlan` non-empty, Updater candidate incremental install + What's new notes verified, `fastboot getvar is-userspace` = `yes` + recovery menu check, screenshot diff against baseline. Log any unexplained denial/crash as `UNEXPLAINED: <line>` — never dismiss as stock noise.
- **Pixel Drops:** Never overwrite `vendor_gms` config XMLs from stock (`nowplaying.xml` fixes). List device-gated features (on-device Gemini) as unavailable; never work around them.
