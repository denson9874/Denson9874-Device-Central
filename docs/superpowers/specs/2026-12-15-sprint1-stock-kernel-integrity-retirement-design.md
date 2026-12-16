# Sprint 1: Stock Unrooted Kernel & Play Integrity / RKP Retirement — Design

**Date:** 2026-12-15 (America/New_York)  
**Target Branch / Track:** ExpressiveOS 2.0 (`expressiveos-2.0` / `Denson9874-Device-Central` `main`, Android 17.2 `CP4A.261205.010` / `android-17.0.0_r2`)  
**Workspace:** `/Users/densond/Developer/eos-cockpit/` (`ExpressiveOS-Cockpit.code-workspace`)

> [!IMPORTANT]
> **Plain-English Summary for Daryl:**
> 1. **All 6 Official phones move back to Google's pure stock unrooted kernel (`EOS_KSU=none`).** That aligns the ROM with our *"no root / external solutions only"* rule **and** directly fixes the Pixel 11 black-screen Wi-Fi hardware crashes caused by running WildKernels `6.12.92` on top of Google's `6.12.81` Wi-Fi/PCIe drivers.
> 2. **Tricky Store, Play Integrity Fix, `Payments readiness`, Keystore hooks, `init` `SPOOF_SAFETYNET` / `vbmeta` bootloader-lock spoofing, and `bionic` (`libc`) hiding hooks are completely removed.** Two forked repos (`bionic` and `external/bouncycastle`) return 100% to pure upstream Google AOSP.
> 3. **Normal app compatibility toggles stay:** `Google Photos` backup, `Snapchat`, `App and game spoofing` (Game FPS), `Pixel props`, and `Tensor spoofing` (non-Tensor) remain intact.
> 4. **Dirty-OTA upgrades are safe:** Phones updating from Dec 8–12 EOS 2.0 automatically scrub leftover `persist.sys.pif.*` properties and `/data/system/eos_integrity` once on boot so nothing leaks or clashes with external modules.

---

## 1. Intent and Why

ExpressiveOS 2.0 drifted into shipping built-in WildKernels BakaSU root (`EOS_KSU=wild`), `libc` process-hiding hooks (`bionic/libc/bionic/custom_rom_hide.cpp`), and Java Keystore2/PIF attestation hooks (`TrickyStoreService`, `PlayIntegritySpoofService`, `EosIntegrityService`). That drift created three compounding problems:

1. **Hardware watchdog crashes on Pixel 11 (`yogi`, `kodiak`, `grizzly`, `cubs`):** `ksu/ksu.conf` paired `6.12.92-android16-2026-09-BakaSU` in `boot.img` with Google's CP4A `6.12.81-android16-6` `vendor_kernel_boot.img` (`google_pcie_v2.ko`) and `vendor_dlkm.img` (`bcmdhd4390.ko`), triggering Tensor G6 `0xc016 - Fabric Timeout (CPU:PCIE_TGT to SSWRP_PCIE_LN2(WLAN))` black-screen hardware resets (`bugfix.md:292-300`).
2. **Fragile low-level hooks & constant user churn:** Hooking `libc` (`custom_rom_hide.cpp`), `AndroidKeyStoreSpi`, `AndroidKeyStoreKeyPairGeneratorSpi`, and `ActivityThread` inside app processes previously caused `zygote`, `crash_dump`, and `Updater` bugs, collided with external user modules, and created an unwinnable support treadmill whenever Google rotated checks.
3. **Locked-in Team Policy (Daryl, Matt, and Loïc — 2026-12-14):** ExpressiveOS ships unrooted on stock kernels and **does not support** methods of passing Play Integrity, Tricky Store Keystore hooks, PIF spoofing, keybox management, or RKP exploits. Users seeking root or integrity workarounds must use external solutions. Engineering focus is 100% on **stability, clean code, and 0 crashes on delivery**.

### Evidence Note on `PixelModemService` (`TG 755/2565`) — Retracted Hypothesis
During initial static recon of `device_google_kodiak`, we formed a tentative inference that `sepolicy/system_ext/private/pixel_modem_app.te` might be missing `service_manager find` rules compared to `pixelsystemservice_app.te` and `euiccpixel_app.te`.

**Direct measurement on `voltage-build` disproved that hypothesis:**
- Extracting Google's stock `system_ext.img` (`etc/selinux/system_ext_sepolicy.cil`) and `product.img` (`etc/selinux/product_sepolicy.cil`) from `kodiak-cp4a.261205.008.b2-factory-699c503a.zip` proved stock CP4A has the **exact same 7 `pixel_modem_app` rules** as EOS 2.0 (Google places all `pixel_modem_app` HAL/service grants inside stock `vendor_sepolicy.cil` via `pixel_modem_app_202604`, which `check-sepolicy.sh` already maps).
- Inspecting built `PixelModemService.apk`, `CarrierSettings.apk`, and `grilservice.apk` via `aapt2` and `zipinfo` confirmed `MANAGE_CARRIER_SETTINGS` (`0x12` `signature|privileged`) and `USE_GRIL` (`0x12` `signature|privileged`) are properly granted in `system_ext/etc/permissions/com.google.android.modem.pms.xml`, `com.google.android.modem.pms.lib.jar` is present, all 3 JNI `.so` libraries are stored uncompressed (`bx stor`), and `6.85 MB` of physical `kodiak` Dec 9–12 clean-boot logcats recorded `0` `PixelModemService` crashes.
- Because `cygiel5420`'s single-line report (`TG 755/2565`) includes no device codename, build date, module state, or `logcat`, **we will not ship speculative changes to `device_google_*`**. `TG 755/2565` remains in `Open Triage / Needs Logs` until a crash stack trace is captured or reproduced.

---

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
- Switch all 6 Official devices (`cheetah`, `husky`, `kodiak`, `grizzly`, `cubs`, `yogi`) to `EOS_KSU=none`, shipping Google's pure stock unrooted `boot.img` (`6.12.81-android16-6` on Pixel 11s; `6.1.162` on Pixel 7 Pro / 8 Pro) and stock `init_boot.img`.
- Re-point `bionic` and `external/bouncycastle` in `ExpressiveOS/manifest` (`default.xml`) back to pure upstream AOSP `refs/tags/android-17.0.0_r2` (`remote="aosp"`).
- Completely delete Tricky Store, Play Integrity Fix, `PaymentsReadiness`, `EosIntegrityClient`, `EosIntegrityService`, `KeyBoxManager`, `CertificateHacker`, `CertificateGenerator`, `PlayIntegritySpoofService`, Keystore2 certificate/keygen hooks, `MANAGE_EOS_INTEGRITY`, `system_core` `SPOOF_SAFETYNET` / `vbmeta` bootloader-property spoofing & `/data/system/eos_integrity` creation, `eos_integrity` SELinux policy, `pif_prop`, and kit keybox/integrity scripts (`eos-keybox.py`, `eos-integrity.py`).
- Preserve all non-integrity app compatibility features in `Expressive Studio > Miscellaneous > Spoofing`:
  - `App and game spoofing` (`UserSelectedAppSpoofSettings` / `GamePropsSpoofService`)
  - `Pixel props` (`PixelPropsSettings` / `PixelPropsUtils`)
  - `Tensor spoofing` (`TensorTargetsSettings`, visible on non-Tensor devices only)
  - `Google Photos` (`pi_photos_spoof`) and `Snapchat` (`pi_snapchat_spoof`)
  - `Reset to defaults` (scoped strictly to resetting the non-integrity app/game overrides above)
- Keep `ExpressiveOS/art` (`runtime: Allow modifications to android.os.Build and its inner classes`) so `PixelPropsUtils` and `GamePropsSpoofService` continue functioning.
- Ensure **zero crashes, zero SELinux denials, and zero leaked key material on dirty-OTA upgrades** from Dec 8–12 EOS 2.0 builds onto the next 2.0 OTA.
- Pass independent opposite-model review (`cockpit-review.sh` -> `Claude Opus 5.5 (High)` `VERDICT: GO`) on every component PR, followed by an `EOS_INSTALLCLEAN=1` build, `eos-verify.sh` / `eos-image-audit.py` / `brand-check.py` gates, and off-device `eos_emu_arm64` Android 17 boot verification before any physical phone flash.

### Non-Goals & Anti-Goals
- **Non-Goal:** Modifying EOS `1.3.1` legacy archive repos (`ExpressiveOS-Legacy`). Sprint 1 targets EOS `2.0` (`expressiveos-2.0` and `Denson9874-Device-Central` `main`).
- **Non-Goal:** Deleting `ExpressiveOS/bionic` or `ExpressiveOS/external_bouncycastle` repositories on GitHub (we simply stop referencing those forks in `ExpressiveOS/manifest/default.xml` and active org-sync catalogs; GitHub repos remain archived/untouched for historical reproducibility).
- **Anti-Goal:** Leaving dormant `custom_rom_hide.cpp` `libc` hooks or Keystore2 hooks compiled into the ROM.
- **Anti-Goal:** Breaking dirty-OTA upgrades from Dec 8–12 EOS 2.0 builds (`unlabeled` SELinux `avc: denied`, `SettingsProvider` key exposure, or stale `persist.sys.pif.*` properties).
- **Anti-Goal:** Flashing any phone, merging `expressiveos_ota`, uploading releases/OTAs, or posting announcements without Daryl's explicit approval in his own words.

---

## 3. Approaches Considered

| Approach | Summary | Trade-off / Verdict |
|:---|:---|:---|
| **1. Full Surgical Removal + Return `bionic` & `bouncycastle` to Pure AOSP** | Set `EOS_KSU=none` across all 6 devices; delete Tricky Store / PIF / Keybox UI, framework services, Keystore2 hooks, SELinux types, and kit keybox tools; scrub dirty-OTA state once on boot; re-point `bionic` & `external/bouncycastle` to upstream AOSP `android-17.0.0_r2`. | **Selected by Daryl.** Permanently eliminates invasive `libc` and Keystore hooks, fixes the Pixel 11 `6.12.81` WLAN crash, prevents clashes with external root modules, and drops 2 forks from monthly ASB rebases. |
| **2. Remove Tricky Store / PIF / Keystore Hooks, Keep `bionic` ROM-Hiding** | Delete Java/UI integrity stack and set `EOS_KSU=none`, but keep `ExpressiveOS/bionic` (`custom_rom_hide.cpp`) intercepting `/proc/mounts` and ROM prop/file lookups inside `libc`. | **Rejected.** Keeps fragile `libc` file/stat interception in every app process (a past source of `zygote`, `crash_dump`, and `Updater` regressions that also collides with external root-hiding modules). |
| **3. Disable & Hide UI Only, Leave Framework / `bionic` Dormant** | Set `EOS_KSU=none` and hide the `Integrity` cards in `Evolver` with switches forced off, leaving Java Keystore and `bionic` hooks compiled in. | **Rejected.** Leaves dead hooks in `libc` and Keystore and carries ongoing monthly ASB maintenance on unsupported code. |

---

## 4. Constraints & Dirty-OTA Migration Architecture

Upgrading an existing EOS 2.0 installation (Dec 8–12 builds) in place via Updater leaves three artifacts on `/data` that a naive deletion would trip over:

1. **SELinux `unlabeled` trap on `/data/system/eos_integrity`:**
   - Pre-Sprint-1 `/data/system/eos_integrity` carries xattr `u:object_r:eos_integrity_data_file:s0`. Once `type eos_integrity_data_file` is removed from `vendor_expressiveos/sepolicy/private/file.te`, the kernel treats those inodes as `u:object_r:unlabeled:s0`.
   - In AOSP `system/sepolicy/private/system_server.te:780-782`, `system_server` only has `r_dir_perms` / `r_file_perms` (read-only, **no** `unlink`/`rmdir`) on `unlabeled`, whereas `init` (`init.te:520-521`) has `{ create_dir_perms relabelfrom }` and `{ create_file_perms relabelfrom }` on `unlabeled`.
   - **Design:** Remove `eos_integrity_data_file` and its `file_contexts` entry (so `/data/system/eos_integrity(/.*)?` falls back to AOSP `/data/system(/.*)?` -> `u:object_r:system_data_file:s0`). In `vendor_expressiveos/prebuilt/common/etc/init/init.expressiveos-updater.rc` (`on post-fs-data`), run `restorecon_recursive /data/system/eos_integrity` so `init` relabels any existing files from `unlabeled` to `system_data_file` before `system_server` starts. Then `system_server` recursively deletes `/data/system/eos_integrity` with zero `avc: denied` errors.
2. **Stale `persist.sys.pif.*` properties in `/data/property/persistent_properties`:**
   - Removing `persist.sys.pif. u:object_r:pif_prop:s0` from `vendor_expressiveos/sepolicy/private/property_contexts` causes `persist.sys.pif.*` to match AOSP `persist.sys. u:object_r:system_prop:s0` (`system/sepolicy/private/property_contexts:89`), which `system_server` is permitted to write (`set_prop(system_server, system_prop)` at `system_server.te:848`) and `gmscore_app` cannot read directly.
   - **Design:** During `AxSpoofManager.systemReady()`, a one-time idempotent migration (`scrubLegacyIntegrityStateOnce()`, guarded by `Settings.Global` key `"eos_integrity_retired_v1"`) clears any non-empty `persist.sys.pif.product.{manufacturer,brand,model,device,name}`, `persist.sys.pif.build.{id,type,tags,description,flavor}`, `persist.sys.pif.{security_patch,api_level,x.count}`, and `persist.sys.pif.x.0..31` properties via `SystemProperties.set(prop, "")`.
3. **Legacy `spoof_trickystore_keybox` private-key protection in `SettingsProvider`:**
   - **Builder Call (Security Defense-in-Depth):** Keep the `"spoof_trickystore_keybox"` read-blocklist branch in `SettingsProvider.isSecureSettingAccessible(String)` (restricting reads to `SYSTEM_UID` / `ROOT_UID` via string literal `"spoof_trickystore_keybox"`) **and** have `scrubLegacyIntegrityStateOnce()` delete/clear legacy `Settings.Secure` rows (`spoof_trickystore_keybox`, `spoof_trickystore_target`, `spoof_trickystore_patch`, `spoof_pif_config`, `spoof_trickystore_keybox_source`, `spoof_trickystore_last_fetched`, `spoof_trickystore_last_no_valid`, `spoof_trickystore_last_revocation_status`, `spoof_trickystore_last_revocation_reason`, `spoof_trickystore_last_revocation_check`, `spoof_pif_last_auto_fetch`) and `Settings.System` rows (`spoof_trickystore_enabled`, `spoof_pif_enabled`) across existing users (`UserManager.getUsers()`). Even before or without that scrub completing on a secondary user profile, no app or `adb shell` caller can read a legacy keybox row from `Settings.Secure`.

---

## 5. Repository-by-Repository Design

### 5.1 `denson9874/Denson9874-Device-Central` (Kit, CI, Brand Check & Release Notes)
- **Stock kernel across all 6 phones (`EOS_KSU=none`):**
  - Update `expressiveos-cheetah/devices/{cheetah,husky,kodiak,grizzly,cubs,yogi}.conf`: change `EOS_KSU=wild` to `EOS_KSU=none` and update header comments to reflect stock unrooted `boot.img` & `init_boot.img` (`6.1.162` on `cheetah`/`husky`; `6.12.81-android16-6` on `kodiak`/`grizzly`/`cubs`/`yogi`).
  - **Builder Call:** Keep `lib.sh`'s `EOS_KSU` enum (`"wild none"`) and existing `if [[ $EOS_KSU = wild ]] ... else ... fi` branches in `eos-make.sh`, `eos-verify.sh`, `eos-pack.sh`, `eos-target-files.sh`, and `apply-ksu.sh` untouched (avoiding risky rewrites to tested shell packaging logic), while removing the unused `ksu/` fetch/setup step from `expressiveos-cheetah/README.md`. `expressiveos_flasher` (`flasher_publish.py`) already natively publishes `EOS_KSU=none` builds (`bootStock: null`, `root: null`) with existing unit + E2E coverage.
- **Retire keybox & integrity tooling:**
  - Remove `EOS_KEYBOX_R2_KEY`, `EOS_KEYBOX_URL`, and `EOS_KEYBOX_REPO_URL` from `expressiveos-cheetah/eos.conf`.
  - Delete `expressiveos-cheetah/tools/eos-keybox.py`, `expressiveos-cheetah/tools/eos-integrity.py`, and `expressiveos-cheetah/sources/tests/test_eos_integrity.py`.
  - Remove `test_eos_integrity.py` from `.github/workflows/kit-tests.yml` and from `AGENTS.md` (mirrored to `/Users/densond/Developer/ExpressiveOS/AGENTS.md`).
  - Update `expressiveos-cheetah/tools/brand-check.py` and `expressiveos-cheetah/tools/tests/test_brand_check.py`: remove the `eos.conf` `EOS_KEYBOX_*` requirement and the positive assertions requiring `keybox.kowx712.cc` / `MANUAL_IMPORT_REQUIRED`; replace them with negative regression checks failing `BRAND_CHECK` if `ota-mirror.daryldenson-apps.workers.dev/expressiveos/keybox.xml`, `keybox.kowx712.cc`, `Lorg/expressiveos/settings/fragments/miscellaneous/TrickyStore;`, `Landroid/security/trickystore/TrickyStoreService;`, or `Lcom/android/server/integrity/EosIntegrityService;` appear in scanned APKs or `framework.jar`/`services.jar`.
  - Update `expressiveos-cheetah/sources/eos-org-organize.py` and `test_eos_org_organize.py` (**Builder Call:** keep `bionic` and `external_bouncycastle` in `target_org="ExpressiveOS"` under a retired bucket `bucket="eos-retired"`, `archive=True` rather than transferring them to `ExpressiveOS-Legacy`, so historical Dec 8–15 `expressiveos-2.0` manifest commits referencing `https://github.com/ExpressiveOS/{bionic,external_bouncycastle}` remain permanently syncable).
  - Update `expressiveos-cheetah/README.md`, `expressiveos-cheetah/branding/README.md`, and `expressiveos-cheetah/release-notes/2.0.md` (replacing Wild Kernels / BakaSU bullets and humor line with pure stock Google kernel bullets — `6.1.162` on Pixel 7 Pro / 8 Pro and `6.12.81` on Pixel 11s — with zero Play Integrity, attestation, or Wallet claims).

### 5.2 `ExpressiveOS/packages_apps_Evolver` (Expressive Studio UI)
- **Delete 7 integrity/keybox source files:**
  - `src/org/expressiveos/settings/fragments/miscellaneous/TrickyStore.kt`
  - `src/org/expressiveos/settings/fragments/miscellaneous/TrickyStoreContent.kt`
  - `src/org/expressiveos/settings/fragments/miscellaneous/TrickyStoreAppSettings.kt`
  - `src/org/expressiveos/settings/fragments/miscellaneous/PlayIntegrityFix.kt`
  - `src/org/expressiveos/settings/fragments/miscellaneous/PlayIntegrityFixContent.kt`
  - `src/org/expressiveos/settings/fragments/miscellaneous/PaymentsReadiness.kt`
  - `src/org/expressiveos/settings/fragments/miscellaneous/EosIntegrityClient.kt`
- **Update `Spoofing.kt` and `res/xml/spoofing.xml`:**
  - Remove `spoofing_integrity_category` (`Payments readiness`, `TrickyStore`, `Play Integrity Fix`) from both `SpoofingContent` and `res/xml/spoofing.xml` (so Settings search never indexes removed fragments).
  - Replace `TrickyStore.resetAllSpoofDefaults(context)` with `Spoofing.resetAppCompatDefaults(context)` clearing only non-integrity app compatibility settings (`Settings.Secure.SPOOF_GAMEPROPS_CONFIG`, `per_apps_device_spoof`, `custom_spoof_profiles`, `pi_pp_targets`, `pi_pp_model`, `tensor_spoof_targets`, `pi_photos_spoof`, `pi_snapchat_spoof`).
- **Clean up strings (`res/values/expressiveos_strings.xml` & `res/values-*/expressiveos_strings.xml`):**
  - Update `spoofing_summary` to `"Device identity and app-specific feature overrides"` and `spoofing_reset_defaults_dialog_message` to `"This clears configured app and game spoofing entries and resets app-specific overrides."` across `res/values/` (and drop stale integrity-worded translations of those two keys in `res/values-*/expressiveos_strings.xml` so localized builds fall back cleanly rather than mentioning Play Integrity or TrickyStore). Remove orphaned `tricky_store_*`, `play_integrity_fix_*`, `pif_*`, and `payments_*` string resources.

### 5.3 `ExpressiveOS/frameworks_base` (Keystore2, ActivityThread, SystemServer & SpoofManager)
- **Delete 9 integrity/PIF/TrickyStore files:**
  - `core/java/android/security/trickystore/{AttestationUtils,CertificateGenerator,CertificateHacker,KeyBoxManager,TrickyStoreService}.java`
  - `core/java/android/security/pif/PlayIntegritySpoofService.java`
  - `core/java/android/security/integrity/{IEosIntegrityManager.aidl,KeyboxSummary.aidl,KeyboxSummary.java}`
  - `services/core/java/com/android/server/integrity/EosIntegrityService.java`
- **Restore stock AOSP Keystore2 & process-bind paths:**
  - `keystore/java/android/security/keystore2/AndroidKeyStoreSpi.java`: remove `PlayIntegritySpoofService` & `TrickyStoreService` imports, `shouldBlockCertificateChain()`, `hackCertificateChainIfNeeded()`, `sInHack`, and the attestation-OID `engineGetCertificateChain` detour in `engineGetCertificate()`.
  - `keystore/java/android/security/keystore2/AndroidKeyStoreKeyPairGeneratorSpi.java`: remove `TrickyStoreService` imports, `needGenerate`/`needHack` branches, `buildSoftwareAttestedKey()`, and software keybox fallback in `generateKeyPair()`.
  - `core/java/android/app/ActivityThread.java`: remove the `com.google.android.gms.unstable` / `com.android.vending` `PlayIntegritySpoofService` block in `handleBindApplication()`, keeping `GamePropsSpoofService.getInstance().spoofForPackage(data.appInfo.packageName)`.
  - `services/java/com/android/server/SystemServer.java`: remove `StartEosIntegrityService` and `EosIntegrityService` import.
  - `core/res/AndroidManifest.xml`: remove `android.permission.MANAGE_EOS_INTEGRITY`.
- **Slim `IActivityManager`, `ActivityManagerService`, and `AxSpoofManager`:**
  - Remove `getSpoofPifConfig()`, `getSpoofTrickyStoreTarget()`, `getSpoofTrickyStoreKeyBox()`, and `getSpoofTrickyStorePatch()` from `core/java/android/app/IActivityManager.aidl` and `services/core/java/com/android/server/am/ActivityManagerService.java` (along with `PERMISSION_MANAGE_EOS_INTEGRITY`, `isCallerPifAllowed`, `isCallerTrickyStoreAllowed`, and `getActiveTrickyStoreTargets`), keeping `getSpoofGamePropsConfig()` gated to `SYSTEM_UID`/`ROOT_UID` and packages active in `SPOOF_GAMEPROPS_CONFIG`.
  - Slim `IAxSpoofManager.java` to `systemReady()` + `getGamePropsConfig()`.
  - Rewrite `AxSpoofManager.java` into a small (<200 lines), zero-network `SPOOF_GAMEPROPS_CONFIG` cache observer plus `scrubLegacyIntegrityStateOnce()` (Section 4).
  - Remove `SPOOF_PIF_CONFIG` and `SPOOF_TRICKYSTORE_*` constants from `Settings.java` (keeping `SPOOF_GAMEPROPS_CONFIG`, `PI_PHOTOS_SPOOF`, `PI_SNAPCHAT_SPOOF`, `PI_PP_SPOOF`) and use literal `"spoof_trickystore_keybox"` in `SettingsProvider.isSecureSettingAccessible(String)`.
  - Keep `GamePropsSpoofService.java`, `PixelPropsUtils.java`, and `PixelDeviceRepository.java` (used by `PixelPropsSettings` / `PixelPropsUtils` on non-mainline targets and `Google Photos` / `Snapchat` / launcher helpers).

### 5.4 `ExpressiveOS/system_core` & `ExpressiveOS/vendor_expressiveos` (`init`, SELinux & Dirty-OTA `restorecon`)
- In `ExpressiveOS/system_core` (mount into `/Users/densond/Developer/eos-cockpit/forks/system_core` via `eos-cockpit.sh mount ExpressiveOS/system_core`):
  - Remove `mkdir /data/system/eos_integrity 0700 system system`, `chmod`, `chown`, and `restorecon_recursive` from `rootdir/init.rc` (`on post-fs-data`) so `init` no longer recreates `/data/system/eos_integrity` on every boot (keeping `chmod 0700 /data/adb`).
  - Per Daryl's decision (**Option A**), remove `-DSPOOF_SAFETYNET=1` / `-USPOOF_SAFETYNET` / `-DSPOOF_SAFETYNET=0` from `init/Android.bp` and remove `GetVbmetaSize()`, `SetSafetyNetProps()`, `GenerateFallbackDigest()`, `LoadVbMetaOverrides()`, and `ShouldSkipBootDiagnosticKey()` from `init/property_service.cpp` so `init` reports honest hardware boot properties (`ro.boot.verifiedbootstate`, `ro.boot.flash.locked`, `ro.boot.vbmeta.*`). Keep non-spoofing EOS `system_core` changes (`debuggerd` ExpressiveOS tombstone version header, non-`user` `RomDebugEnabled()` / `LoadDebugProperties()`, `LoadReleaseBuildProperties()` `eos_` lunch-prefix cleanup on `ro.build.flavor`, zygote `256K` `RLIMIT_NOFILE`, Health HAL `bootstat`, and parallel `modprobe`).
- In `ExpressiveOS/vendor_expressiveos`:
  - Remove `eos_integrity_service`, `eos_integrity_data_file`, and `pif_prop` from:
    - `sepolicy/private/service.te` & `sepolicy/private/service_contexts`
    - `sepolicy/private/file.te` & `sepolicy/private/file_contexts`
    - `sepolicy/private/property.te` & `sepolicy/private/property_contexts`
    - `sepolicy/private/system_server.te`, `system_app.te`, `gmscore_app.te`, `shell.te`
  - Add `restorecon_recursive /data/system/eos_integrity` to `prebuilt/common/etc/init/init.expressiveos-updater.rc` under `on post-fs-data` (Section 4.1).

### 5.5 `ExpressiveOS/manifest` (Return `bionic` & `external/bouncycastle` to Upstream AOSP + Pin Bumps)
- In `default.xml`:
  - Change `path="bionic"` from `remote="expressiveos"` to:
    `<project path="bionic" name="platform/bionic" remote="aosp" revision="1e1721d77f0129d8c097bc7a745c65cece499ae1" upstream="refs/tags/android-17.0.0_r2" dest-branch="refs/tags/android-17.0.0_r2" groups="pdk" />`
  - Change `path="external/bouncycastle"` from `remote="expressiveos"` to:
    `<project path="external/bouncycastle" name="platform/external/bouncycastle" remote="aosp" revision="19ac5668df022a3746c20b77c96ace08a5dd4c4d" upstream="refs/tags/android-17.0.0_r2" dest-branch="refs/tags/android-17.0.0_r2" groups="pdk" />`
  - Keep `path="art"` on `remote="expressiveos"` (`f0074530c8629726b10a08b30b61a160c13b7faf`).
  - Bump `frameworks/base`, `packages/apps/Evolver`, `system/core`, and `vendor/expressiveos` to their merged `expressiveos-2.0` commit SHAs once each component PR passes `cockpit-review.sh` (`VERDICT: GO`).

---

## 6. Verification & Merge Order (Left to Builder Within Cockpit Rules)

1. **Component Draft PRs & Two-Model Scorecards (Independent Repos First):**
   - `Denson9874-Device-Central` (kit `EOS_KSU=none`, `brand-check.py` negative integrity checks, doc/workflow cleanup; verified via fast Python suites + `kit-tests.yml` + `cockpit-review.sh` `VERDICT: GO`).
   - `ExpressiveOS/packages_apps_Evolver` (UI & XML cleanup; verified via `xmllint`, `check-boot-safety.py`, host unit tests, and `cockpit-review.sh` `VERDICT: GO`).
   - `ExpressiveOS/frameworks_base` (Keystore2/PIF/TrickyStore/EosIntegrity removal + slim `AxSpoofManager` + dirty-OTA scrub unit tests; verified via `check-boot-safety.py`, `xmllint`, host unit tests, and `cockpit-review.sh` `VERDICT: GO`).
   - `ExpressiveOS/system_core` (remove `init.rc` `/data/system/eos_integrity` creation + remove `SPOOF_SAFETYNET` / `SetSafetyNetProps()` / `LoadVbMetaOverrides()` / `ShouldSkipBootDiagnosticKey()`; verified via `cockpit-review.sh` `VERDICT: GO`).
   - `ExpressiveOS/vendor_expressiveos` (SELinux cleanup + `init.expressiveos-updater.rc` `restorecon_recursive`; verified via `cockpit-review.sh` `VERDICT: GO`).
2. **Manifest Bump PR (`ExpressiveOS/manifest`):**
   - Re-point `bionic` & `external/bouncycastle` to `remote="aosp"` (`android-17.0.0_r2` 40-hex SHAs) and pin the merged SHAs of `frameworks_base`, `packages_apps_Evolver`, `system_core`, and `vendor_expressiveos`; verify with `manifest` pin linter + `update-aosp.py lint` + `cockpit-review.sh` `VERDICT: GO`.
3. **Full Clean Build & Off-Device Boot Gate (`EOS_INSTALLCLEAN=1`):**
   - Build on `voltage-build` with `EOS_INSTALLCLEAN=1` (mandatory because `bionic`, `bouncycastle`, `framework.jar`, `services.jar`, `SettingsGoogle.apk`, SELinux policy, and stock `boot.img` all change).
   - Pass `eos-verify.sh` (`EOS_KSU=none` stock `boot.img` & `init_boot.img` checks, `check-sepolicy.sh`, `brand-check.py` confirming zero keybox/TrickyStore symbols, and `eos-image-audit.py`).
   - Run the off-device `eos_emu_arm64` Android 17 boot gate (`sys.boot_completed=1`, `0` crashes in `logcat -b crash`, `Spoofing` screen opens cleanly with no Integrity cards) before requesting Daryl's explicit approval to test on physical `cheetah` / `kodiak` hardware.
