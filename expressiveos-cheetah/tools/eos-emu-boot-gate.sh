#!/usr/bin/env bash
# Headless arm64 Android Emulator runtime boot gate for ExpressiveOS 2.0.
#
# Boots an ExpressiveOS arm64 emulator image directory (built from eos_emu_arm64:
# system.img, vendor.img, ramdisk.img, kernel-ranchu, VerifiedBootParams.textproto,
# encryptionkey.img, advancedFeatures.ini, build.prop) under Apple Silicon HVF
# (or Linux KVM), captures full kernel + logcat from t=0s, and enforces:
#   1. sys.boot_completed=1 within EOS_EMU_TIMEOUT (default 180s)
#   2. No mid-boot reboot / rescue-reboot (boot_id immutable & live logcat alive)
#   3. system_server started exactly once (ss_starts == 1)
#   4. 0 FATAL/native/am_crash events in system_server, SystemUI, Launcher, or Phone
#   5. 0 RescueParty / PackageWatchdog / Watchdog triggers (both user and userdebug)
#   6. com.android.systemui and (by default) dev.launcher.expressive.l3 alive
#
# Usage:
#   eos-emu-boot-gate.sh <sysimg-dir> [log-dir]
#
# Terminal status line: EMU_BOOT_GATE=OK or EMU_BOOT_GATE=FAIL.
set -euo pipefail

RESULT="FAIL"
WORK_AVD=""
EMU_PID=""
LOGCAT_PID=""
ADB_BIN=""
SERIAL=""

cleanup() {
    set +e
    if [[ -n "$LOGCAT_PID" ]]; then
        kill "$LOGCAT_PID" 2>/dev/null || true
        wait "$LOGCAT_PID" 2>/dev/null || true
    fi
    if [[ -n "$EMU_PID" ]]; then
        if [[ -n "$ADB_BIN" && -n "$SERIAL" ]]; then
            "$ADB_BIN" -s "$SERIAL" emu kill >/dev/null 2>&1 || true
        fi
        kill -TERM "$EMU_PID" 2>/dev/null || true
        local i=0
        while kill -0 "$EMU_PID" 2>/dev/null && (( i < 10 )); do
            sleep 0.5
            i=$((i + 1))
        done
        if kill -0 "$EMU_PID" 2>/dev/null; then
            kill -KILL "$EMU_PID" 2>/dev/null || true
        fi
        wait "$EMU_PID" 2>/dev/null || true
    fi
    if [[ -n "$WORK_AVD" && -d "$WORK_AVD" ]]; then
        rm -rf "$WORK_AVD"
    fi
    echo "EMU_BOOT_GATE=$RESULT"
}
trap cleanup EXIT

fail() {
    echo "FAIL: $*" >&2
    exit 1
}

if [[ $# -lt 1 || $# -gt 2 ]]; then
    echo "usage: $0 <sysimg-dir> [log-dir]" >&2
    exit 2
fi

[[ -d "$1" ]] || fail "sysimg-dir not found: $1"
SYSIMG_DIR=$(cd "$1" && pwd)
LOG_DIR=${2:-"/tmp/eos-emu-boot-$(date +%Y%m%d-%H%M%S)"}
TIMEOUT_SEC=${EOS_EMU_TIMEOUT:-180}
SETTLE_SEC=${EOS_EMU_SETTLE_SEC:-8}
POLL_SEC=${EOS_EMU_POLL_SEC:-2}
REQUIRE_LAUNCHER=${EOS_EMU_REQUIRE_LAUNCHER:-1}
LAUNCHER_PKG=${EOS_EMU_LAUNCHER_PKG:-}
EMU_ACCEL=${EOS_EMU_ACCEL:-}
EMU_CORES=${EOS_EMU_CORES:-4}
SDK_ROOT=${ANDROID_HOME:-${ANDROID_SDK_ROOT:-"$HOME/Library/Android/sdk"}}
EMULATOR_BIN=${EOS_EMULATOR_BIN:-"$SDK_ROOT/emulator/emulator"}
ADB_BIN=${EOS_ADB_BIN:-$(command -v adb || echo "$SDK_ROOT/platform-tools/adb")}

[[ -x "$EMULATOR_BIN" ]] || fail "emulator binary not found at $EMULATOR_BIN"
[[ -x "$ADB_BIN" ]] || fail "adb binary not found at $ADB_BIN"

for req in system.img vendor.img ramdisk.img kernel-ranchu; do
    [[ -f "$SYSIMG_DIR/$req" ]] || fail "missing $SYSIMG_DIR/$req"
done

# Pick a guaranteed-free emulator port (never adopt a stale running emulator)
port_in_use() {
    local s="emulator-$1"
    local st
    st=$("$ADB_BIN" -s "$s" get-state 2>/dev/null || true)
    [[ "$st" == "device" || "$st" == "offline" || "$st" == "unauthorized" ]]
}

if [[ -n "${EOS_EMU_PORT:-}" ]]; then
    PORT="$EOS_EMU_PORT"
    if port_in_use "$PORT"; then
        fail "emulator-$PORT is already present in adb; refusing to adopt stale instance"
    fi
else
    PORT=""
    for cand in 5584 5586 5588 5590 5592 5594 5596 5598 5600 5602; do
        if ! port_in_use "$cand"; then
            PORT="$cand"
            break
        fi
    done
    [[ -n "$PORT" ]] || fail "no free emulator port found in 5584..5602"
fi
SERIAL="emulator-$PORT"

mkdir -p "$LOG_DIR"
WORK_AVD=$(mktemp -d "${TMPDIR:-/tmp}/eos-emu-avd.XXXXXX")

# Prepare ephemeral AVD pointing at SYSIMG_DIR (read-only system/vendor, clean userdata)
AVD_HOME="$WORK_AVD/avd"
AVD_DIR="$AVD_HOME/eos_gate.avd"
mkdir -p "$AVD_DIR"
cat > "$AVD_HOME/eos_gate.ini" <<EOF
avd.ini.encoding=UTF-8
path=$AVD_DIR
path.rel=avd/eos_gate.avd
target=android-37
EOF
cat > "$AVD_DIR/config.ini" <<EOF
AvdId=eos_gate
PlayStore.enabled=false
abi.type=arm64-v8a
avd.ini.encoding=UTF-8
disk.dataPartition.size=4096M
fastboot.forceColdBoot=yes
hw.arc=false
hw.cpu.arch=arm64
hw.cpu.ncore=$EMU_CORES
hw.gpu.enabled=yes
hw.gpu.mode=swiftshader_indirect
hw.lcd.density=420
hw.lcd.height=2400
hw.lcd.width=1080
hw.ramSize=4096
image.sysdir.1=$SYSIMG_DIR/
tag.display=ExpressiveOS Gate
tag.id=default
EOF

echo "== Launching $SERIAL from $SYSIMG_DIR (timeout ${TIMEOUT_SEC}s, logs in $LOG_DIR)"
EMU_ARGS=(
    -avd eos_gate
    -port "$PORT"
    -no-window
    -no-audio
    -no-snapshot
    -wipe-data
    -gpu swiftshader_indirect
    -show-kernel
    -verbose
    -sysdir "$SYSIMG_DIR"
    -kernel "$SYSIMG_DIR/kernel-ranchu"
    -ramdisk "$SYSIMG_DIR/ramdisk.img"
    -system "$SYSIMG_DIR/system.img"
    -vendor "$SYSIMG_DIR/vendor.img"
)
[[ -z "$EMU_ACCEL" ]] || EMU_ARGS+=(-accel "$EMU_ACCEL")
ANDROID_AVD_HOME="$AVD_HOME" "$EMULATOR_BIN" "${EMU_ARGS[@]}" \
    > "$LOG_DIR/kernel-emulator.log" 2>&1 &
EMU_PID=$!

DEADLINE=$(( $(date +%s) + TIMEOUT_SEC ))

# Wait for ADB transport
while true; do
    if ! kill -0 "$EMU_PID" 2>/dev/null; then
        tail -n 40 "$LOG_DIR/kernel-emulator.log" >&2 || true
        fail "emulator exited prematurely before ADB came online"
    fi
    state=$("$ADB_BIN" -s "$SERIAL" get-state 2>/dev/null || true)
    if [[ "$state" == "device" ]]; then
        echo "== ADB online on $SERIAL at $(date -u '+%H:%M:%S') UTC"
        break
    fi
    if (( $(date +%s) >= DEADLINE )); then
        tail -n 40 "$LOG_DIR/kernel-emulator.log" >&2 || true
        fail "timed out waiting for ADB on $SERIAL"
    fi
    sleep "$POLL_SEC"
done

INITIAL_BOOT_ID=$("$ADB_BIN" -s "$SERIAL" shell cat /proc/sys/kernel/random/boot_id 2>/dev/null | tr -d '\r' || true)
[[ -n "$INITIAL_BOOT_ID" ]] || fail "could not read /proc/sys/kernel/random/boot_id on $SERIAL"

# Immediately attach full live logcat capture from the earliest possible moment
"$ADB_BIN" -s "$SERIAL" logcat -v threadtime -b all > "$LOG_DIR/logcat-full.log" 2>&1 &
LOGCAT_PID=$!

# Poll for sys.boot_completed=1 while verifying no reboot or logcat drop
BOOTED=0
while (( $(date +%s) < DEADLINE )); do
    if ! kill -0 "$EMU_PID" 2>/dev/null; then
        fail "emulator died during boot"
    fi
    if ! kill -0 "$LOGCAT_PID" 2>/dev/null; then
        fail "live logcat stream exited prematurely during boot (adbd/kernel restart)"
    fi
    cur_boot_id=$("$ADB_BIN" -s "$SERIAL" shell cat /proc/sys/kernel/random/boot_id 2>/dev/null | tr -d '\r' || true)
    if [[ -n "$cur_boot_id" && "$cur_boot_id" != "$INITIAL_BOOT_ID" ]]; then
        fail "device rebooted mid-boot (boot_id changed $INITIAL_BOOT_ID -> $cur_boot_id)"
    fi
    bc=$("$ADB_BIN" -s "$SERIAL" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r' || true)
    if [[ "$bc" == "1" ]]; then
        BOOTED=1
        echo "== sys.boot_completed=1 reached at $(date -u '+%H:%M:%S') UTC"
        break
    fi
    sleep "$POLL_SEC"
done

# Snapshot crash buffer and running critical processes before evaluation
"$ADB_BIN" -s "$SERIAL" logcat -d -b crash > "$LOG_DIR/logcat-crash.log" 2>&1 || true
"$ADB_BIN" -s "$SERIAL" shell ps -A -o PID,NAME > "$LOG_DIR/ps.txt" 2>&1 || true
"$ADB_BIN" -s "$SERIAL" shell dumpsys activity processes > "$LOG_DIR/ams-processes.txt" 2>&1 || true

FATAL_CRASH_RE='\*\*\* FATAL EXCEPTION IN SYSTEM PROCESS|>>> (system_server|com\.android\.systemui|dev\.launcher\.expressive\.l3|com\.google\.android\.apps\.nexuslauncher|com\.android\.phone) <<<|Process: (system_server|com\.android\.systemui|dev\.launcher\.expressive\.l3|com\.google\.android\.apps\.nexuslauncher|com\.android\.phone)\b|am_process_crashed_too_much|am_crash: \[[0-9]+,[0-9]+,(system_server|com\.android\.systemui|dev\.launcher\.expressive\.l3|com\.google\.android\.apps\.nexuslauncher|com\.android\.phone),'
RESCUE_WATCHDOG_RE='RescueParty:.*(Executing|Attempting|Starting|reboot|Resetting|Factory reset triggered|Checking available remediations.*failedPackage:)|PackageWatchdog:.*Found package failure|WATCHDOG KILLING SYSTEM PROCESS|SystemServer.*(BOOT FAILURE|FATAL)|Failure starting system services'

if (( BOOTED != 1 )); then
    echo "=== LAST 60 CRASH / FATAL LINES ===" >&2
    grep -E "$FATAL_CRASH_RE|$RESCUE_WATCHDOG_RE|FATAL EXCEPTION|AndroidRuntime|SystemServer|PermissionPolicy|IllegalStateException" \
        "$LOG_DIR/logcat-full.log" 2>/dev/null | tail -n 60 >&2 || true
    fail "sys.boot_completed never reached 1 within ${TIMEOUT_SEC}s (see $LOG_DIR)"
fi

# Give SystemUI & Launcher time post-boot to settle before final crash & stability checks
if (( SETTLE_SEC > 0 )); then
    sleep "$SETTLE_SEC"
fi
if ! kill -0 "$LOGCAT_PID" 2>/dev/null; then
    fail "live logcat stream died during post-boot settle window"
fi
post_boot_id=$("$ADB_BIN" -s "$SERIAL" shell cat /proc/sys/kernel/random/boot_id 2>/dev/null | tr -d '\r' || true)
if [[ -n "$post_boot_id" && "$post_boot_id" != "$INITIAL_BOOT_ID" ]]; then
    fail "device rebooted during post-boot settle window ($INITIAL_BOOT_ID -> $post_boot_id)"
fi

"$ADB_BIN" -s "$SERIAL" logcat -d -b crash > "$LOG_DIR/logcat-crash.log" 2>&1 || true
"$ADB_BIN" -s "$SERIAL" shell ps -A -o PID,NAME > "$LOG_DIR/ps.txt" 2>&1 || true

# Gate assertions across BOTH live full logcat AND crash buffer
for lf in "$LOG_DIR/logcat-full.log" "$LOG_DIR/logcat-crash.log"; do
    [[ -f "$lf" ]] || continue
    if grep -qE "$FATAL_CRASH_RE" "$lf" 2>/dev/null; then
        grep -E "$FATAL_CRASH_RE" "$lf" | tail -n 30 >&2
        fail "FATAL/native/am_crash detected in critical system process ($(basename "$lf"))"
    fi
    if grep -qE "$RESCUE_WATCHDOG_RE" "$lf" 2>/dev/null; then
        grep -E "$RESCUE_WATCHDOG_RE" "$lf" | tail -n 30 >&2
        fail "RescueParty, PackageWatchdog, Watchdog, or SystemServer failure triggered during boot ($(basename "$lf"))"
    fi
done

grep -q "com.android.systemui" "$LOG_DIR/ps.txt" || fail "com.android.systemui is not running after boot_completed"

# Require system_server to have started EXACTLY once (catches both missing logcat and restarts)
ss_starts=$(grep -c "Entered the Android system server!" "$LOG_DIR/logcat-full.log" 2>/dev/null || true)
if (( ss_starts != 1 )); then
    fail "expected exactly 1 system_server start, observed ${ss_starts}"
fi

if [[ "$REQUIRE_LAUNCHER" == "1" ]]; then
    if [[ -n "$LAUNCHER_PKG" ]]; then
        grep -qF "$LAUNCHER_PKG" "$LOG_DIR/ps.txt" \
            || fail "$LAUNCHER_PKG is not running after boot_completed"
    else
        grep -qE 'dev\.launcher\.expressive\.l3|com\.google\.android\.apps\.nexuslauncher' "$LOG_DIR/ps.txt" \
            || fail "neither dev.launcher.expressive.l3 nor com.google.android.apps.nexuslauncher is running after boot_completed"
    fi
fi

echo "OK: sys.boot_completed=1, boot_id stable, system_server stable (${ss_starts} start), 0 critical crashes, 0 RescueParty/Watchdog events, SystemUI alive ($LOG_DIR)"
RESULT="OK"
