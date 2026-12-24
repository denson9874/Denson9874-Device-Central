---
name: expressive-os-platform-audit
description: Audits, debugs, and hardens ExpressiveOS Android 17 (API 37) platform repositories, SystemUI, Settings, Pixel device and vendor trees (gs-common, kodiak, grizzly, cubs, yogi), SELinux policies, and Play Integrity subsystems. Use when modifying ROM manifests, Soong or Make build files, privapp-permissions, RRO overlays, telephony/IMS/Wi-Fi HAL configs, sepolicy rules, or built-in TrickyStore and PlayIntegrityFix integrations.
---

# ExpressiveOS Platform, Device Tree & Integrity Audit

## 1. Platform Scope & Core Guardrails
- **Target OS**: `ExpressiveOS 2.0` (Pure AOSP Android 17 / `android-17.0.0_r1` + monthly ASB, API 37, branch `expressiveos-2.0` in `ExpressiveOS/manifest`) for Google Pixel Tensor hardware (`cheetah`/`pantah`/`gs201`, `husky`/`shusky`/`zuma`, and Pixel 11 `kodiak`/`grizzly`/`cubs`/`yogi`).
- **GitHub Organization Layout (Multi-Org Remotes)**:
  - `ExpressiveOS` (`remote="expressiveos"`): Core platform, frameworks, system, custom apps, vendor/GMS/UI, `manifest`, and `blobs` (Git LFS object store).
  - `ExpressiveOS-Devices` (`remote="expressiveos-devices"`): Pixel device trees (`device_google_*`), Pixel HALs/sepolicy (`hardware_google_*`), and Pixel vendor blob repos (`vendor_google_{cheetah,husky}`).
  - `ExpressiveOS-ASB` (`remote="expressiveos-asb"`): Pure upstream AOSP monthly security-patch forks.
  - `ExpressiveOS-Legacy` (archived, read-only): Frozen EOS 1.x-only repositories.
  - Build kit & CI: `denson9874/Denson9874-Device-Central` (`main`), OTA feed: `denson9874/expressiveos_ota` (`main`), Launcher: `denson9874/ExpressiveLauncher`.
- **Zero Security Regressions**: Never set SELinux domains `permissive` in release builds, never disable `privapp-permissions` enforcement (`ro.control_privapp_permissions=enforce` must remain intact), and never spoof global device properties in ways that break Tensor hardware HALs or Pixel-exclusive apps.

---

## 2. Domain-by-Domain Audit Checklist

### Domain A: Native `ExpressiveLauncher` Privileged Integration
1. **Soong / Make Module Definition (`Android.bp` / `Android.mk`)**:
   - Confirm `ExpressiveLauncher` is installed into `system_ext/priv-app` or `product/priv-app` with `privileged: true` and matching partition flag (`system_ext_specific: true` or `product_specific: true`).
   - Confirm `overrides` cleanly replaces stock/upstream launchers (`Launcher3`, `Launcher3QuickStep`, `NexusLauncherRelease`, `DerpLauncher`, `EvoXLauncher`) so two Quickstep `TouchInteractionService` providers never compete on first boot.
2. **Privileged Permission Whitelist Parity (Bootloop Prevention)**:
   - Diff every `privileged` permission requested in `ExpressiveLauncher`'s merged `AndroidManifest.xml` against `etc/permissions/privapp-permissions-expressive.xml`.
   - Any missing privileged permission causes `PrivilegedPermissionGrantPolicy` to throw an immediate `IllegalStateException` bootloop during `SystemServer` startup.
3. **Recents & Default Home Wiring**:
   - Verify framework overlay `config_recentsComponentName` equals `dev.launcher.expressive.l3/com.android.quickstep.TouchInteractionService`.
   - Verify default `ROLE_HOME` (`config_defaultHome` / `default-permissions` XML) resolves to `dev.launcher.expressive.l3` on both clean flash and dirty OTA upgrades.

### Domain B: Pixel Device & Vendor Trees (`gs-common` + Variant Trees)
1. **Vendor Blob & VINTF Consistency**:
   - Audit `BoardConfig.mk`, `device.mk`, `proprietary-files.txt`, and `extract-files` scripts across `device_google_*` and `vendor_google_*` to confirm SHA1 pins, SONAME dependencies (`readelf -d`), VINTF manifests, and Framework Compatibility Matrix (FCM) target levels match the Android 17 QPR vendor base.
2. **Connectivity, Wi-Fi, Thread & Telephony/IMS Stability**:
   - **Wi-Fi & Thread Network APEX**: Verify Wi-Fi firmware symlinks, HAL `.rc` init service definitions, `wpa_supplicant` / `hostapd` overlays, and Thread Network APEX (`com.android.threadnetwork`) HAL availability so Wi-Fi/hotspot never enters crash-restart loops.
   - **SIM Manager, eSIM & IMS**: Audit `EuiccGoogle` permissions/overlays, `CarrierConfig` XML overrides, modem/RIL properties, and IMS service bindings (`VoLTE`, `VoWiFi`, `5G`, `RCS` single-registration).
3. **Memory, LMKD & Power/Thermal Tuning**:
   - Check `lmkd` / Simple LMK properties, zram backing sizes, and `powerhint.json` thermal profiles so aggressive memory pressure never evicts foreground `ExpressiveLauncher`, `SystemUI`, or camera sessions.

### Domain C: SystemUI, Settings & RRO Overlay Cohesion
1. **RRO Overlay Audit**:
   - Scan `product/overlay/`, `system_ext/overlay/`, and `vendor/overlay/` for duplicate target package resources, colliding `android:priority` values, or broken `@*android:` internal resource references after Android 17 QPR merges.
2. **SystemUI & Expressive Settings**:
   - Audit custom Quick Settings tiles, notification shade scrim/blur transitions, AOD/lockscreen clock transitions, cutout/status-bar padding dimens, and custom ExpressiveOS Settings fragments for `Fragment` lifecycle crashes, NPEs on missing hardware features, and dark/light dynamic color contrast.

### Domain D: Strict SELinux (`sepolicy`) Audit
1. **Denial Harvesting (Connected Device / Boot Logs)**:
   ~~~bash
   mkdir -p .reference/reports
   perl -e 'alarm 20; exec @ARGV' -- adb shell "dmesg | grep 'avc: denied'" </dev/null > .reference/reports/selinux_dmesg.txt
   perl -e 'alarm 20; exec @ARGV' -- adb logcat -d -b all </dev/null | grep "avc: denied" > .reference/reports/selinux_logcat.txt
   ~~~
2. **Least-Privilege Policy Authoring**:
   - Group denials by source context (`scontext`), target context (`tcontext`), and class (`tclass`).
   - Prefer established AOSP macros (`binder_call(domainA, domainB)`, `hal_client_domain(domain, hal_foo)`, `r_dir_file(domain, type)`) over raw `allow` rules.
   - Never add `permissive <domain>;` or modify AOSP `neverallow` assertions—fix misplaced file labels (`file_contexts` / `service_contexts`) instead.

### Domain E: Built-in Play Integrity (TrickyStore / Keybox & PIF) Hardening
> **Standing Scope Boundary (`CLAUDE.md`):** Maintain existing ROM code and storage/isolation safety only. Never source keyboxes, tune spoofing for `DEVICE`/`STRONG`, or claim Wallet/Play Integrity/attestation in release notes.
1. **Keybox Import & Storage Safety**:
   - Validate imported keybox XML/PEM syntax and certificate chain structure before writing to persistent storage.
   - Perform atomic writes (`write` to `.tmp` -> `fsync` -> `chmod 0600` -> `chown` -> `rename`) so power loss or malformed imports never corrupt storage or crash `keystore2`.
   - Degrade cleanly to standard AOSP software/hardware keystore paths when no keybox is installed or when a keybox is revoked.
2. **Scoped PlayIntegrityFix (Canary PIF) Isolation**:
   - Scope fingerprint, security patch, and build prop spoofing strictly to the DroidGuard attestation process (`com.google.android.gms.unstable`) rather than globally mutating `ro.product.model` or `ro.build.fingerprint` across the entire OS.
   - Global prop mutation breaks Tensor camera extensions, Pixel Recorder, Call Screen, RCS provisioning, or Google Wallet entitlements.
   - Ensure canary PIF fetch routines validate JSON schema, time out cleanly when offline, and sanitize or supersede stale override configs (`custom.pif.prop`) without crashing GMS.

### Domain F: Pre-Flash Boot-Safety Gate & Virtual A/B Bootloop Triage
1. **Mandatory Pre-Build Static Gate (`scripts/check-boot-safety.py`)**:
   - Run `perl -e 'alarm 30; exec @ARGV' -- python3 -B .agents/skills/expressive-os-platform-audit/scripts/check-boot-safety.py --repo <repo> --base <base-ref>` (or pass explicit modified paths) before every `m eos` build or OTA pack; require `BOOT_SAFETY_CHECK=OK` (`exit 0`; `exit 1` = violation, `exit 2` = invalid path or git ref).
   - After editing the checker itself, verify `perl -e 'alarm 30; exec @ARGV' -- python3 -B .agents/skills/expressive-os-platform-audit/scripts/test_check_boot_safety.py -v`.
   - Enforces three runtime-only crash checks that `kotlinc` / `m eos` do not catch:
     1. **`KOTLIN_INIT_BEFORE_PROPERTY`**: references inside `init {}` (including `applicationScope.launch {}` lambdas and string templates `"${prop}"`) to member `val`/`var` (including `override` and `companion object`) properties declared later in the same class.
     2. **`COMPOSE_SUBCOMPOSE_UNDER_INTRINSIC_SIZE`**: `BoxWithConstraints` / `Lazy*` / `*TabRow` / `HorizontalPager` / `VerticalPager` / `SubcomposeLayout` reachable inside a layout subtree using `Modifier.height(IntrinsicSize.*)` or `Modifier.width(IntrinsicSize.*)`.
     3. **`BARE_HANDLER_NO_LOOPER`**: deprecated no-arg `Handler()` / `new Handler()` / `android.os.Handler()` calls in `SystemUI`/framework code that can run on `Looper`-less background threads.
2. **Virtual A/B Bootloop Forensics (`/metadata/boot_debug/` Runbook)**:
   - Android Virtual A/B mounts `/data` with F2FS `checkpoint=disable` until `sys.boot_completed=1`, atomically rolling back all `/data/adb/ksu/log/`, `/data/system/dropbox/`, and `/data/tombstones/` writes on boot failure. Never infer pre-`post-fs-data` kernel death from missing `/data` logs.
   - Always check fallback-slot rollback telemetry first: `/metadata/bootstat/persist.sys.boot.reason` (`reboot,RescueParty`), `/sys/fs/pstore/console-ramoops-0`, and `/metadata/ota/`.
   - Never reflash on an unverified hypothesis. With explicit user approval, run **one** instrumented capture boot writing to `/metadata/boot_debug/` (mounted `rw,sync`, outside F2FS checkpointing):
     - Gate the `post-fs-data.d` script strictly on the failing slot (`[ "$(getprop ro.boot.slot_suffix)" = "_b" ] || exit 0`).
     - Enforce a free-space floor (`df -k /metadata` >= `4096` KiB) and hard-cap rotated logcat size (`setsid /system/bin/logcat -b crash,events,main,system -v threadtime -f /metadata/boot_debug/crash.log -r 256 -n 1 </dev/null >/dev/null 2>&1 &`).
     - Immediately pull and delete both the `post-fs-data.d` script and `/metadata/boot_debug/` as soon as the device rolls back.
3. **Incremental OTA & Shell Guardrails**:
   - Parse `payload_properties.txt` with `sed -n 's/^FILE_HASH=//p'` (never `awk -F=`, which strips base64 `=` padding and causes `kPayloadHashMismatchError`).
   - Always pass `</dev/null` to `adb shell` calls inside shell heredocs so `adb` does not consume remaining script lines.
   - Before writing inactive A/B partitions with `dd`, call `blockdev --setrw <device>` once per block device.
4. **Release-Sprint AVD Boot Gate (`eos_emu_arm64` -> Apple Silicon Mac -> Payload G1/G2/G3 -> Physical Flash)**:
   - **Step 1 — Build AVD target on `voltage-build`:** `source build/envsetup.sh && lunch eos_emu_arm64-<release>-userdebug && m -j16 droid`. Never try to boot `arm64` images on `voltage-build` (`prebuilts/android-emulator/linux-x86_64/emulator` v37.2.1.0 hard-fails with `FATAL | QEMU2 emulator does not support arm64 CPU architecture`).
   - **Step 2 — Transfer to Apple Silicon Mac (`darwin-aarch64`):**
     - Compress `out/target/product/emu64a/system-qemu.img` with `zstd -T0 -3` and fetch to `~/ExpressiveOS-flash/eos-emu-arm64-<tag>/` via SSH `rsync` (or if SSH port 22 is blocked, request explicit consent for a one-shot temporary R2 presigned URL and immediately run `rclone deletefile` + `rclone lsf` empty verification once SHA-256 matches). Include `VerifiedBootParams.textproto` and `build.prop` (plus `kernel-ranchu`, `ramdisk-qemu.img`, `vendor-qemu.img`, `encryptionkey.img` on initial setup).
     - Verify `shasum -a 256` before and after decompression (`zstd -d -f -o ...`; never shell `>` redirect into `~/ExpressiveOS-flash/`).
   - **Step 3 — Boot & verify off-device:**
     - Run `EOS_ADB_BIN="$HOME/Library/Android/sdk/platform-tools/adb" perl -e 'alarm 420; exec @ARGV' -- expressiveos-cheetah/tools/eos-emu-boot-gate.sh ~/ExpressiveOS-flash/eos-emu-arm64-<tag> /tmp/eos-emu-<tag>-runN`.
     - Require `exit 0` and `EMU_BOOT_GATE=OK` (`sys.boot_completed=1`, stable `boot_id`, `ss_starts=1`, `0` critical/RescueParty/Watchdog crashes, `SystemUIService` + launcher alive).
   - **Step 4 — Build target device OTA & verify payload truth (`G1` / `G2` / `G3`) before flashing:**
     - Run `eos-make.sh`, `eos-verify.sh`, and `eos-image-audit.py all` (`MAKE_EXIT=0`, `IMAGE_AUDIT=OK`, `BRAND_CHECK=OK`).
     - **G2 (AVB chain on payload):** Extract ALL partitions from `payload.bin` with `ota_extractor --payload=... --output_dir=...` (do not pass a partial `--partitions` list that omits `system_dlkm`) and run `avbtool verify_image --image vbmeta.img --follow_chain_partitions` -> require `exit 0`.
     - **G1 (Payload DEX content proof):** Extract `system.img` and `system_ext.img` via `fsck.erofs --extract` (note SAR layout: `services.jar` is at `ext_system/system/framework/services.jar`, while `system_ext` mounts at `ext_system_ext/`) and verify every sprint fix is present in `dexdump -d` bytecode (never rely on loose `out/` timestamps alone).
     - **G3 (Unique Mac OTA filename & parity):** Download to `~/ExpressiveOS-flash/<ota-name>-<sha8>.zip` (never overwrite same-date zips in place) and verify exact byte size (`stat -f %z`) and `shasum -a 256`.
   - **Step 5 — Monitored physical flash (after explicit user consent):**
     - Push & verify on-device SHA-256: `EOS_ADB_BIN="$HOME/Library/Android/sdk/platform-tools/adb" eos-flash-monitor.sh verify-push --prune-old <serial> <local-sha8.zip> /sdcard/Download`.
     - Arm `EOS_ADB_BIN="$HOME/Library/Android/sdk/platform-tools/adb" EOS_FLASH_SETTLE_SEC=15 eos-flash-monitor.sh watch-boot <serial> <expected-slot> 900 /tmp/eos-<device>-boot-<sha8>` **before** starting Local Updater install / reboot so `PRE_BOOT_ID` is captured and live `adb logcat -b all` + `crash` attaches at `t=0s`.
     - Require `FLASH_MONITOR=OK`, `LAUNCHER_CHECK=OK` (`launcher-check.sh device`), `ss_starts=1`, and `0` crash buffer lines.
   - **Explicit AVD coverage boundary (never overclaim):** `eos_emu_arm64` (`userdebug`, goldfish HALs) proves `system_server`, `SystemUI`, `LMOFreeform`, `SceneContainerFlag`, and launcher boot paths. It does **not** prove Pixel vendor HALs (`audioserver`/`parserservice`), `vbmeta`/bootloader updates, KSU/Zygisk modules, or hardware AOD/UDFPS/IMS/Wi-Fi.

---

## 3. Targeted Platform Audit Commands
~~~bash
# Pre-flash boot-safety & Compose crash gate (must exit 0):
#   - standalone local clone (e.g. rom_build/packages_apps_Evolver): --base origin/expressiveos-2.0
#   - repo-managed AOSP tree on voltage-build:                     --base m/expressiveos-2.0
perl -e 'alarm 30; exec @ARGV' -- python3 -B .agents/skills/expressive-os-platform-audit/scripts/check-boot-safety.py \
  --repo <modified-repo> --base origin/expressiveos-2.0

# Locate permissive SELinux domains (must return zero release hits)
rg -n "^\s*permissive\s+" device/ system/sepolicy/ vendor/

# Verify privapp-permissions XML well-formedness
perl -e 'alarm 30; exec @ARGV' -- find device/ vendor/ packages/ frameworks/ -name "*privapp-permissions*.xml" -exec xmllint --noout {} +

# Find RRO overlays targeting Launcher or SystemUI
rg -n 'targetPackage="(com\.android\.systemui|dev\.launcher\.expressive\.l3|com\.android\.launcher3)"' \
  device/ vendor/ packages/ overlays/

# Fast incremental siso build on voltage-build over non-interactive SSH (skips Soong/Kati regen;
# OUT_DIR=out is mandatory for header-abi-dumper --root-dir $OUT_DIR:out; Evolver compiles via SettingsGoogle):
OUT_DIR=out prebuilts/siso/linux-x86/siso --log_dir "$PWD/out" ninja \
  -batch=false -fast_local -local_jobs=32 -d keepdepfile -d keeprsp \
  --config_repo_dir=out/siso_config -f out/combined-eos_cheetah.ninja \
  SystemUI-core SystemUiEosRoboTests SystemUIGoogle SettingsGoogle SettingsRoboTests
~~~
