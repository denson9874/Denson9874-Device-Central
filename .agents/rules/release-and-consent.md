---
trigger: model_decision
description: Apply when planning or executing ROM builds on voltage-build, OTA/R2/SourceForge releases, flashing phones, server cleanup, Pixel Drops, or drafting XDA/Telegram posts.
---

# Release Pipeline, Server Scheduling & Consent Rules
- **Explicit go required for each irreversible action:** phone flash, `expressiveos-pack release` / `testers`, `eos-ota.sh --upload`, `expressiveos_ota` feed merge, `cf deploy`, `server-cleanup`, `eos-keys-move.sh move`, and every XDA or Telegram post.
- **Runner coordination:** List queued `kodiak-build.yml` runs before dispatching (a new dispatch cancels a waiting run). A dispatch runs the ref's own scripts (`tree_ref` does not change workflow scripts).
- **6-phone release build order:** Build `cheetah` first (7 Pro hardware test), then dispatch `devices=kodiak,grizzly,yogi,cubs,husky` as soon as `cheetah`'s candidate OTA finishes (cuts SystemUI/Settings rebuilds from 4 to 2).
- **Hardware testing scope:** Test physically only on phones Daryl owns (`cheetah`, `kodiak`, and `husky` when requested). State plainly which devices were hardware-tested vs verify-only (`grizzly`, `cubs`, `yogi`).
- **Pre-release ADB checks (every check must be able to fail):** `adb logcat -b crash -d` empty, zero new `SecurityException` / association denials, `dumpsys activity allowed-associations` clean for `com.google.android.as.oss`, `pm path com.google.android.iwlan` non-empty, Updater candidate incremental install + What's new notes verified, `fastboot getvar is-userspace` = `yes` + recovery menu check, screenshot diff against baseline. Log any unexplained denial/crash as `UNEXPLAINED: <line>` — never dismiss as stock noise.
- **Pixel Drops:** Never overwrite `vendor_gms` config XMLs from stock (`nowplaying.xml` fixes). List device-gated features (on-device Gemini) as unavailable; never work around them.
