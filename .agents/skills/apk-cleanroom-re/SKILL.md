---
name: apk-cleanroom-re
description: Performs clean-room reverse engineering of Android reference APKs, framework JARs, and vendor RRO overlays using jadx, apktool, aapt2, baksmali, and adb. Use when extracting AIDL or Binder IPC contracts, Android 17 DeviceConfig or aconfig flags, Material 3 Expressive spring physics and resource tokens, or privileged permission schemas from NexusLauncherRelease, SystemUIGoogle, SettingsGoogle, or Pixel system images.
---

# Clean-Room Android APK & Framework Reverse Engineering

## 1. Clean-Room & Licensing Guardrails
1. **Behavioral & Contract Extraction Only**: Use decompilation strictly to document **IPC/AIDL method signatures, transaction ordinals, hidden flag names, animation/physics constants, XML resource tokens, permission whitelists, and state-machine invariants**.
2. **Zero Verbatim Copy**: Never paste decompiled proprietary Google Java, Kotlin, or Smali implementations into `ExpressiveLauncher` or `ExpressiveOS` source files. Re-implement every behavior idiomatically from extracted specifications.
3. **Git Isolation**: Store all pulled binaries, decoded resources, and decompiled trees exclusively inside `.reference/` and verify `.reference/` is listed in `.gitignore` before running any extraction command.

---

## 2. Workspace Directory Convention
Maintain a deterministic layout inside `.reference/` so findings remain reproducible across sessions:

~~~text
.reference/
├── raw/          # Pulled APKs, framework JARs, XML permissions, RRO overlays
├── jadx/         # Decompiled Java/Kotlin trees (--deobf enabled)
├── apktool/      # Decoded AndroidManifest.xml, res/values*, smali
└── reports/      # Clean-room parity matrices and extracted specification docs
~~~

---

## 3. Tooling Preflight & Reference Ingestion

### Verify Host CLI Tools
~~~bash
for tool in adb jadx apktool aapt2 rg jq python3; do
  command -v "$tool" >/dev/null 2>&1 && echo "[OK] $tool" || echo "[MISSING] $tool"
done
~~~
If `aapt2`, `apksigner`, or `dexdump` are not on `PATH`, resolve them from `$ANDROID_HOME/build-tools/` (latest installed revision). On macOS, install missing tools via `brew install jadx apktool ripgrep jq`.

### Pull Live Reference Binaries from Connected Pixel Target (Optional when ADB Available)
~~~bash
mkdir -p .reference/raw/{apks,framework,permissions,overlays}

# Locate and pull stock/reference Pixel packages
for pkg in com.google.android.apps.nexuslauncher com.android.systemui com.android.settings com.google.android.apps.wallpaper; do
  apk_path=$(adb shell pm path "$pkg" | head -n1 | cut -d: -f2 | tr -d '\r')
  [ -n "$apk_path" ] && adb pull "$apk_path" ".reference/raw/apks/${pkg}.apk"
done

# Pull framework jars, privileged permission XMLs, and product overlays
adb pull /system/framework/framework.jar .reference/raw/framework/
adb pull /system/framework/services.jar .reference/raw/framework/
adb pull /product/etc/permissions/ .reference/raw/permissions/product/
adb pull /system_ext/etc/permissions/ .reference/raw/permissions/system_ext/
adb pull /product/overlay/ .reference/raw/overlays/product/
~~~

---

## 4. Decompilation & Resource Extraction Commands

### Decompile Code with `jadx`
~~~bash
jadx --deobf --show-bad-code --threads-count 8 \
  -d .reference/jadx/NexusLauncher \
  .reference/raw/apks/com.google.android.apps.nexuslauncher.apk

jadx --deobf --show-bad-code --threads-count 8 \
  -d .reference/jadx/SystemUIGoogle \
  .reference/raw/apks/com.android.systemui.apk
~~~

### Decode Manifests, Resources & Smali with `apktool` + `aapt2`
~~~bash
apktool d -f -o .reference/apktool/NexusLauncher \
  .reference/raw/apks/com.google.android.apps.nexuslauncher.apk

aapt2 dump permissions .reference/raw/apks/com.google.android.apps.nexuslauncher.apk \
  > .reference/reports/nexuslauncher_permissions.txt

aapt2 dump resources .reference/raw/apks/com.google.android.apps.nexuslauncher.apk \
  > .reference/reports/nexuslauncher_resources.txt
~~~

---

## 5. High-Priority Extraction Playbooks

### Playbook A: Quickstep <-> SystemUI AIDL & Binder Contract Verification
Silent mismatches in AIDL method ordering or parcelable fields cause `BadParcelableException`, `TransactionTooLargeException`, or broken Home/Recents gestures on Android 17 QPR updates.
1. Search decompiled `Stub` classes and transaction IDs:
   ~~~bash
   rg -n "FIRST_CALL_TRANSACTION|DESCRIPTOR" \
     .reference/jadx/NexusLauncher .reference/jadx/SystemUIGoogle
   ~~~
2. Inspect and compare exact parameter types and transaction ordinals for:
   - `com.android.systemui.shared.recents.IOverviewProxy`
   - `com.android.systemui.shared.recents.ISystemUiProxy`
   - `com.android.wm.shell.recents.IRecentsAnimationController` & `IRecentsAnimationRunner`
   - `com.android.wm.shell.splitscreen.ISplitScreen`
   - `com.google.android.libraries.launcherclient.ILauncherOverlay` (Discover / `expressiveFeed`)
3. Document any ordinal drift or new callback methods before modifying `.aidl` files in `ExpressiveLauncher` or `ExpressiveOS`.

### Playbook B: Material 3 Expressive Physics, Springs & Visual Tokens
Extract numerical motion and dimension constants rather than guessing animation feel:
1. **Spring Physics**:
   ~~~bash
   rg -n "SpringForce|setStiffness|setDampingRatio|STIFFNESS_|DAMPING_RATIO_" \
     .reference/jadx/NexusLauncher
   ~~~
2. **Interpolators, Blur & Haptics**:
   ~~~bash
   rg -n "PathInterpolator|VibrationEffect|PRIMITIVE_|setBackgroundBlurRadius" \
     .reference/jadx/NexusLauncher
   ~~~
3. **Workspace, Folder, Taskbar & Widget Dimensions**:
   Inspect `.reference/apktool/NexusLauncher/res/values*/dimens.xml` and `xml/device_profiles.xml` (or `grid_display_options.xml`) for cell padding, icon visual bounds, two-pane tablet/foldable breakpoints, and rounded corner enforcement radii.

### Playbook C: Android 17 Feature Flags (`aconfig` & `DeviceConfig`)
Discover gated or experimental behaviors in stock binaries:
~~~bash
rg -n "DeviceConfig\.get|FeatureFlags|Flags\." \
  .reference/jadx/NexusLauncher .reference/jadx/SystemUIGoogle
~~~
Cross-reference live flag states on a connected reference device when available:
~~~bash
adb shell cmd device_config list launcher
adb shell cmd device_config list systemui
~~~

### Playbook D: Privileged Permissions & Role Config Diffing
Compare `.reference/reports/nexuslauncher_permissions.txt` and `.reference/raw/permissions/` against `ExpressiveOS` whitelists to catch newly added privileged permissions, `queries` declarations, or `ROLE_HOME` / `config_recentsComponentName` requirements.

---

## 6. Required Output Format
Write every reverse-engineering analysis to `.reference/reports/<topic>_spec.md` (or a workspace Artifact) containing a clean-room parity table:
- **Subsystem / Contract**
- **Reference Specification** (exact AIDL signature, float constant, dimen, or state rule)
- **Current Expressive Implementation** (file path + line number)
- **Parity / Stability Risk** (`P0`–`P3`)
- **Clean-Room Fix Strategy**
