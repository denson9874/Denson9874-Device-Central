---
name: android-perf-verification
description: Executes Gradle and Soong build validation, static security scans, APK v1/v2/v3 signature verification, 120Hz Perfetto and gfxinfo frame-pacing profiling, memory leak checks, battery and wakelock audits, and Jenkins or GitHub Actions CI validation for ExpressiveLauncher and ExpressiveOS. Use before finalizing any code batch, bug fix, performance optimization, or release candidate.
---

# Android Build, Performance, Leak & CI Verification Gate

## 1. Zero-Assumption Verification Rule
Never mark a bug fix, refactor, or polish task complete by visual code inspection alone. Every change batch must pass **Gate 1 (Build + Static + Signature)** locally, and **Gates 2–4 (120Hz Frame Pacing + Memory + Battery)** whenever an ADB device or emulator is reachable.

---

## 2. Gate 1: Compilation, Tests, Static Analysis & APK Signing

### `ExpressiveLauncher` Build & Test Suite
~~~bash
perl -e 'alarm 300; exec @ARGV' -- ./gradlew testDebugUnitTest
perl -e 'alarm 300; exec @ARGV' -- ./gradlew lintLawnWithQuickstepExpressiveQa
perl -e 'alarm 300; exec @ARGV' -- ./gradlew assembleLawnWithQuickstepExpressiveQa
~~~
*(Also run the matching `Release` variant task when verifying release candidates or ProGuard/R8 rules.)*

### Mandatory APK v1/v2/v3 Signature Verification
Verify every produced APK (both `ExpressiveLauncher` and `expressiveFeed`) with `apksigner`:
~~~bash
APKSIGNER="$(find "${ANDROID_HOME:-$HOME/Library/Android/sdk}/build-tools" -name apksigner | sort -V | tail -n1)"
perl -e 'alarm 30; exec @ARGV' -- "$APKSIGNER" verify --verbose --print-certs path/to/output.apk
~~~
**Pass Criteria**: Output MUST explicitly confirm all three schemes:
- `Verified using v1 scheme (JAR signing): true`
- `Verified using v2 scheme (APK Signature Scheme v2): true`
- `Verified using v3 scheme (APK Signature Scheme v3): true`

### `ExpressiveOS` Targeted Soong / Policy Checks
When inside the Android platform build environment:
~~~bash
source build/envsetup.sh
# Validate affected modules, VINTF compatibility, and SELinux neverallows
m SystemUI Settings check-vintf-all sepolicy_tests
~~~

### Static Bug & Security Scan
~~~bash
# Run semgrep if installed (wrapped in Rule 5 timeout)
command -v semgrep >/dev/null 2>&1 && perl -e 'alarm 120; exec @ARGV' -- semgrep scan --config auto --error

# Check for blocking main-thread coroutines or StrictMode violations
rg -n "runBlocking\s*\(" src/ quickstep/ lawnchair/
~~~

---

## 3. Gate 2: 120Hz Frame-Pacing & Main-Thread Jank Audit (8.33ms Budget)

### `gfxinfo` Frame Stats Benchmark (ADB Connected)
1. Reset frame counters:
   ~~~bash
   perl -e 'alarm 20; exec @ARGV' -- adb shell dumpsys gfxinfo dev.launcher.expressive.l3 reset </dev/null
   ~~~
2. Execute the **5 Canonical Motion Flows** (via `adb shell input` or interactive test run):
   - App-to-Home swipe-up gesture with icon morph
   - Recents overview enter, horizontal scrub, and split-screen menu open
   - App Drawer fling top-to-bottom and bottom-to-top
   - Search bar tap + rapid query typing + dismiss
   - Left-most `expressiveFeed` / Discover swipe open and close
3. Collect and inspect stats:
   ~~~bash
   mkdir -p .reference/reports
   perl -e 'alarm 20; exec @ARGV' -- adb shell dumpsys gfxinfo dev.launcher.expressive.l3 framestats </dev/null > .reference/reports/gfxinfo_latest.txt
   # Inspect summary lines with native read_file, or:
   rg "Total frames|Janky frames|50th|90th|95th|99th|Number Missed Vsync|Number High input latency|Number Slow UI thread" .reference/reports/gfxinfo_latest.txt
   ~~~
4. **Pass Criteria (Warm Cache on Pixel 120Hz Display)**:
   - **95th percentile frame time**: under `8.33ms` (`16.6ms` max on 60Hz).
   - **Frozen frames (over 700ms)**: `0`.
   - **Main-Thread Rule**: Zero synchronous SQLite queries, file I/O, `BitmapFactory.decode*`, or uncached `PackageManager` loops on the UI thread.

### Perfetto Deep Trace (When Diagnosing Jank Spikes)
~~~bash
mkdir -p .reference/reports
perl -e 'alarm 30; exec @ARGV' -- adb shell perfetto -o /data/misc/perfetto-traces/expressive_trace.perfetto-trace -t 10s \
  sched freq idle am wm gfx view binder_driver hal dalvik input </dev/null
perl -e 'alarm 30; exec @ARGV' -- adb pull /data/misc/perfetto-traces/expressive_trace.perfetto-trace .reference/reports/
~~~

---

## 4. Gate 3: Memory Leak & Reference Retention Audit

1. Trigger 5 consecutive configuration/lifecycle cycles (rotate portrait/landscape, toggle dark/light mode, open/close Launcher Settings, bind/unbind Recents):
   ~~~bash
   for state in 1 0 1 0 1 0; do
     perl -e 'alarm 15; exec @ARGV' -- adb shell settings put system user_rotation "$state" </dev/null
     sleep 1
   done
   perl -e 'alarm 15; exec @ARGV' -- adb shell settings put system user_rotation 0 </dev/null
   ~~~
2. Force garbage collection and inspect `meminfo`:
   ~~~bash
   mkdir -p .reference/reports
   perl -e 'alarm 15; exec @ARGV' -- adb shell am send-trim-memory dev.launcher.expressive.l3 RUNNING_CRITICAL </dev/null
   sleep 2
   perl -e 'alarm 20; exec @ARGV' -- adb shell dumpsys meminfo dev.launcher.expressive.l3 </dev/null > .reference/reports/meminfo_latest.txt
   # Inspect with native read_file, or:
   rg "TOTAL PSS|Activities|Views:|ViewRootImpl:|AppContexts:" .reference/reports/meminfo_latest.txt
   ~~~
3. **Pass Criteria**:
   - `Activities` count stays bounded (`1` when only Home is active; `0` leaked `SettingsActivity` instances after back-out).
   - Zero `IntentReceiverLeaked` or `ServiceConnectionLeaked` entries in `perl -e 'alarm 20; exec @ARGV' -- adb logcat -d </dev/null | grep -i leaked`.

---

## 5. Gate 4: Idle Battery, Wakelock & Alarm Hygiene

~~~bash
perl -e 'alarm 20; exec @ARGV' -- adb shell dumpsys alarm </dev/null | grep -A 12 "dev.launcher.expressive.l3"
perl -e 'alarm 20; exec @ARGV' -- adb shell dumpsys jobscheduler </dev/null | grep -A 15 "dev.launcher.expressive.l3"
perl -e 'alarm 20; exec @ARGV' -- adb shell dumpsys power </dev/null | grep -i "wake locks" -A 20 | grep "expressive"
~~~
**Pass Criteria**: Zero stuck `PARTIAL_WAKE_LOCK` entries while screen is off or workspace is idle; weather/OTA background checks use bounded `WorkManager` / `JobScheduler` intervals with network constraints.

---

## 6. Gate 5: CI/CD Pipeline Validation (`Jenkinsfile.*` & GitHub Actions)

Whenever build configs, signing blocks, version codes, or CI scripts change:
1. Inspect `ci/Jenkinsfile.build` / `ci/Jenkinsfile.publish` (`ExpressiveLauncher`) and `.github/workflows/kit-tests.yml` / `.github/workflows/kodiak-build.yml` (`ExpressiveOS`).
2. Verify cron schedules match their target engine (5-field POSIX cron vs Jenkins `H` syntax—never 6 space-separated fields in standard cron).
3. Confirm secrets, keystores, Telegram bot tokens, Cloudflare R2 credentials, and GitHub deploy keys are read strictly from CI credential bindings/environment variables with zero plaintext leaks in logs (`set +x` around sensitive shell blocks).
