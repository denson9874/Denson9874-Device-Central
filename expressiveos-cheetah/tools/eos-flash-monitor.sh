#!/usr/bin/env bash
# Safe physical-device reboot & live-logcat boot capture harness for ExpressiveOS.
#
# Never polls sys.boot_completed blindly: waits for an actual reboot (disconnect
# or /proc/sys/kernel/random/boot_id change), attaches live
# `adb logcat -v threadtime -b all` + `logcat -b crash` to disk the millisecond
# ADB enumerates, re-attaches cleanly without leaking processes, and scans ALL
# live + final captures for system_server, SystemUI, Launcher, Phone, and
# RescueParty/Watchdog failures.
#
# Usage:
#   eos-flash-monitor.sh verify-push [--prune-old] <serial> <local-ota.zip> [remote-dir]
#   eos-flash-monitor.sh watch-boot  <serial> <expected-slot> [timeout-sec] [log-dir]
#
# Terminal status line: FLASH_MONITOR=OK or FLASH_MONITOR=FAIL.
set -euo pipefail

RESULT="FAIL"
LOGCAT_PID=""
CRASH_PID=""
ADB_BIN=${EOS_ADB_BIN:-adb}
POLL_SEC=${EOS_FLASH_POLL_SEC:-2}
SETTLE_SEC=${EOS_FLASH_SETTLE_SEC:-5}

stop_capture() {
    if [[ -n "$LOGCAT_PID" ]]; then
        kill "$LOGCAT_PID" 2>/dev/null || true
        wait "$LOGCAT_PID" 2>/dev/null || true
        LOGCAT_PID=""
    fi
    if [[ -n "$CRASH_PID" ]]; then
        kill "$CRASH_PID" 2>/dev/null || true
        wait "$CRASH_PID" 2>/dev/null || true
        CRASH_PID=""
    fi
}

cleanup() {
    set +e
    stop_capture
    echo "FLASH_MONITOR=$RESULT"
}
trap cleanup EXIT

fail() {
    echo "FAIL: $*" >&2
    exit 1
}

sha256_local() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum -- "$1" | awk '{print $1}'
    else
        shasum -a 256 -- "$1" | awk '{print $1}'
    fi
}

normalize_slot() {
    case "$1" in
        a|_a) echo "_a" ;;
        b|_b) echo "_b" ;;
        *) fail "expected-slot must be _a, _b, a, or b (got '$1')" ;;
    esac
}

MODE=${1:-}
shift || true

case "$MODE" in
verify-push)
    PRUNE_OLD=0
    if [[ "${1:-}" == "--prune-old" ]]; then
        PRUNE_OLD=1
        shift
    fi
    [[ $# -ge 2 && $# -le 3 ]] || fail "usage: $0 verify-push [--prune-old] <serial> <local-ota.zip> [remote-dir]"
    SERIAL=$1
    LOCAL_ZIP=$2
    REMOTE_DIR=${3:-/sdcard/Download}
    [[ -f "$LOCAL_ZIP" ]] || fail "local zip not found: $LOCAL_ZIP"
    BASE=$(basename -- "$LOCAL_ZIP")
    LOCAL_SHA=$(sha256_local "$LOCAL_ZIP")
    echo "== Local SHA-256: $LOCAL_SHA ($BASE)"
    if (( PRUNE_OLD == 1 )); then
        "$ADB_BIN" -s "$SERIAL" shell "rm -f '$REMOTE_DIR'/ExpressiveOS-*.zip" || true
    fi
    "$ADB_BIN" -s "$SERIAL" push "$LOCAL_ZIP" "$REMOTE_DIR/$BASE" || fail "adb push failed"
    REMOTE_SHA=$("$ADB_BIN" -s "$SERIAL" shell "sha256sum '$REMOTE_DIR/$BASE'" | tr -d '\r' | awk '{print $1}')
    [[ "$LOCAL_SHA" == "$REMOTE_SHA" ]] || fail "SHA-256 mismatch after push (local=$LOCAL_SHA remote=$REMOTE_SHA)"
    echo "OK: pushed and SHA-256 verified $REMOTE_DIR/$BASE ($REMOTE_SHA)"
    RESULT="OK"
    ;;

watch-boot)
    [[ $# -ge 2 && $# -le 4 ]] || fail "usage: $0 watch-boot <serial> <expected-slot> [timeout-sec] [log-dir]"
    SERIAL=$1
    WANT_SLOT=$(normalize_slot "$2")
    TIMEOUT_SEC=${3:-210}
    LOG_DIR=${4:-"/tmp/eos-boot-capture-$(date +%Y%m%d-%H%M%S)"}
    mkdir -p "$LOG_DIR"
    echo "== Watching boot of $SERIAL (expected slot=$WANT_SLOT, timeout=${TIMEOUT_SEC}s, logs=$LOG_DIR)"

    DEADLINE=$(( $(date +%s) + TIMEOUT_SEC ))

    # 1. Record pre-reboot boot_id if device is currently online so we NEVER latch the old boot
    PRE_BOOT_ID=""
    pre_st=$("$ADB_BIN" -s "$SERIAL" get-state 2>/dev/null || true)
    if [[ "$pre_st" == "device" ]]; then
        PRE_BOOT_ID=$("$ADB_BIN" -s "$SERIAL" shell cat /proc/sys/kernel/random/boot_id 2>/dev/null | tr -d '\r' || true)
        echo "== Pre-reboot device online (boot_id=${PRE_BOOT_ID:-unknown}); waiting for disconnect or new boot_id"
    fi

    # 2. Wait for new boot ADB online (require disconnect or boot_id change if pre-reboot was online)
    SAW_DISCONNECT=0
    NEW_BOOT_ID=""
    while true; do
        st=$("$ADB_BIN" -s "$SERIAL" get-state 2>/dev/null || true)
        if [[ "$st" != "device" ]]; then
            SAW_DISCONNECT=1
        else
            cur_id=$("$ADB_BIN" -s "$SERIAL" shell cat /proc/sys/kernel/random/boot_id 2>/dev/null | tr -d '\r' || true)
            if [[ -z "$PRE_BOOT_ID" ]] || (( SAW_DISCONNECT == 1 )) || [[ -n "$cur_id" && "$cur_id" != "$PRE_BOOT_ID" ]]; then
                NEW_BOOT_ID="$cur_id"
                echo "== ADB ONLINE (new boot, boot_id=${NEW_BOOT_ID:-unknown}) at $(TZ=America/New_York date)"
                break
            fi
        fi
        if (( $(date +%s) >= DEADLINE )); then
            fail "timed out waiting for new boot ADB on $SERIAL (see $LOG_DIR)"
        fi
        sleep 1
    done

    # 3. IMMEDIATELY start continuous live logcat + crash buffer streaming to disk
    "$ADB_BIN" -s "$SERIAL" logcat -v threadtime -b all > "$LOG_DIR/logcat-live-0.log" 2>&1 &
    LOGCAT_PID=$!
    "$ADB_BIN" -s "$SERIAL" logcat -v threadtime -b crash > "$LOG_DIR/logcat-crash-0.log" 2>&1 &
    CRASH_PID=$!

    # 4. Monitor boot progress, slot suffix, boot_id changes, and clean re-attach
    BOOTED=0
    GOT_SLOT=""
    REATTACH=0
    REBOOTED_MID_BOOT=0
    while (( $(date +%s) < DEADLINE )); do
        st=$("$ADB_BIN" -s "$SERIAL" get-state 2>/dev/null || true)
        if [[ "$st" == "device" ]]; then
            cur_id=$("$ADB_BIN" -s "$SERIAL" shell cat /proc/sys/kernel/random/boot_id 2>/dev/null | tr -d '\r' || true)
            if [[ -n "$NEW_BOOT_ID" && -n "$cur_id" && "$cur_id" != "$NEW_BOOT_ID" ]]; then
                REBOOTED_MID_BOOT=1
                echo "== WARNING: boot_id changed mid-boot ($NEW_BOOT_ID -> $cur_id)" >&2
            fi
            if ! kill -0 "$LOGCAT_PID" 2>/dev/null || ! kill -0 "$CRASH_PID" 2>/dev/null; then
                stop_capture
                REATTACH=$((REATTACH + 1))
                echo "== ADB re-attached (capture #$REATTACH) at $(TZ=America/New_York date)"
                "$ADB_BIN" -s "$SERIAL" logcat -v threadtime -b all > "$LOG_DIR/logcat-live-${REATTACH}.log" 2>&1 &
                LOGCAT_PID=$!
                "$ADB_BIN" -s "$SERIAL" logcat -v threadtime -b crash > "$LOG_DIR/logcat-crash-${REATTACH}.log" 2>&1 &
                CRASH_PID=$!
            fi
            GOT_SLOT=$("$ADB_BIN" -s "$SERIAL" shell getprop ro.boot.slot_suffix 2>/dev/null | tr -d '\r' || true)
            bc=$("$ADB_BIN" -s "$SERIAL" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r' || true)
            if [[ "$bc" == "1" ]]; then
                BOOTED=1
                echo "== sys.boot_completed=1 on slot '$GOT_SLOT' at $(TZ=America/New_York date)"
                break
            fi
        fi
        sleep "$POLL_SEC"
    done

    # 5. Brief settle window post-boot_completed so early SystemUI/Launcher crashes surface
    if (( BOOTED == 1 && SETTLE_SEC > 0 )); then
        sleep "$SETTLE_SEC"
        post_id=$("$ADB_BIN" -s "$SERIAL" shell cat /proc/sys/kernel/random/boot_id 2>/dev/null | tr -d '\r' || true)
        if [[ -n "$NEW_BOOT_ID" && -n "$post_id" && "$post_id" != "$NEW_BOOT_ID" ]]; then
            REBOOTED_MID_BOOT=1
        fi
    fi

    # 6. Always capture post-boot / rollback forensics
    "$ADB_BIN" -s "$SERIAL" logcat -d -b crash > "$LOG_DIR/logcat-crash-final.log" 2>&1 || true
    "$ADB_BIN" -s "$SERIAL" shell "getprop ro.boot.slot_suffix; getprop ro.build.display.id; getprop ro.build.fingerprint" \
        > "$LOG_DIR/device-props.txt" 2>&1 || true

    if (( BOOTED != 1 )); then
        fail "device did not reach sys.boot_completed=1 within ${TIMEOUT_SEC}s (logs in $LOG_DIR)"
    fi

    if [[ "$GOT_SLOT" != "$WANT_SLOT" ]]; then
        echo "FAIL: slot rollback detected! expected '$WANT_SLOT', booted on '$GOT_SLOT' (live logs captured in $LOG_DIR)" >&2
        "$ADB_BIN" -s "$SERIAL" shell "su -c 'cat /sys/fs/pstore/console-ramoops-0'" > "$LOG_DIR/console-ramoops-0.log" 2>&1 || true
        "$ADB_BIN" -s "$SERIAL" shell "su -c 'cat /data/system/package-watchdog.xml'" > "$LOG_DIR/package-watchdog.xml" 2>&1 || true
        exit 1
    fi

    if (( REBOOTED_MID_BOOT == 1 )); then
        fail "device rebooted mid-boot before completing startup on slot $GOT_SLOT (see $LOG_DIR)"
    fi

    FATAL_CRASH_RE='\*\*\* FATAL EXCEPTION IN SYSTEM PROCESS|>>> (system_server|com\.android\.systemui|dev\.launcher\.expressive\.l3|com\.android\.phone) <<<|Process: (system_server|com\.android\.systemui|dev\.launcher\.expressive\.l3|com\.android\.phone)\b|am_process_crashed_too_much|am_crash: \[[0-9]+,[0-9]+,(system_server|com\.android\.systemui|dev\.launcher\.expressive\.l3|com\.android\.phone),'
    RESCUE_WATCHDOG_RE='RescueParty:.*(Executing|Attempting|Starting|reboot|Resetting|Factory reset triggered|Checking available remediations.*failedPackage:)|PackageWatchdog:.*Found package failure|WATCHDOG KILLING SYSTEM PROCESS|SystemServer.*(BOOT FAILURE|FATAL)|Failure starting system services'

    for lf in "$LOG_DIR"/logcat-*.log; do
        [[ -f "$lf" ]] || continue
        if grep -qE "$FATAL_CRASH_RE" "$lf" 2>/dev/null; then
            grep -E "$FATAL_CRASH_RE" "$lf" | tail -n 30 >&2
            fail "FATAL/native/am_crash detected in critical process on slot $GOT_SLOT ($(basename "$lf"))"
        fi
        if grep -qE "$RESCUE_WATCHDOG_RE" "$lf" 2>/dev/null; then
            grep -E "$RESCUE_WATCHDOG_RE" "$lf" | tail -n 30 >&2
            fail "RescueParty/Watchdog/SystemServer failure detected on slot $GOT_SLOT ($(basename "$lf"))"
        fi
    done

    echo "OK: booted cleanly on slot $GOT_SLOT with live logcat archived in $LOG_DIR"
    RESULT="OK"
    ;;

*)
    fail "usage: $0 verify-push [--prune-old] <serial> <zip> [remote-dir] | watch-boot <serial> <expected-slot> [timeout] [log-dir]"
    ;;
esac
