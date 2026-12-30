#!/usr/bin/env bash
# Stage on-demand per-device prerequisites before prepare.sh / eos-images.sh:
#   - Ensures the pinned factory firmware for <device> (firmware/<device>.conf) is cached
#     under ${EOS_FIRMWARE_ROOT:-$HOME/android-dt/firmware} by invoking tools/fetch-firmware.sh
#     only when absent or behind the pinned build ID.
# Idempotent and fast (<1s) when the device is already staged.
#
#   eos-device-stage.sh [--check] <device> [top]
#
# Ends with STAGE=OK or STAGE=FAIL.
set -euo pipefail
done=0
trap '[[ $done = 1 ]] || echo "STAGE=FAIL"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

check=0
if [[ "${1:-}" = --check ]]; then
    check=1
    shift
fi
[[ $# -ge 1 && $# -le 2 ]] || fail "usage: eos-device-stage.sh [--check] <device> [top]"
dev=$1
top_arg=${2:-}
[[ $dev =~ ^[a-z0-9]+$ ]] || fail "invalid device name '$dev'"

here=$(cd "$(dirname -- "$(readlink -f -- "$0")")" && pwd)
kit=$(cd "$here/.." && pwd)
[[ -f "$kit/devices/$dev.conf" ]] || fail "unknown device '$dev' (no devices/$dev.conf)"

# Read EOS_FIRMWARE_MODE from devices/<dev>.conf without mutating caller env
fw_mode=$(EOS_DEVICE=$dev bash -c 'source "$1/lib.sh" >/dev/null && printf "%s" "${EOS_FIRMWARE_MODE:-cache}"' _ "$kit") \
    || fail "cannot read EOS_FIRMWARE_MODE for $dev"
fwroot=${EOS_FIRMWARE_ROOT:-$HOME/android-dt/firmware}
conf="$kit/firmware/$dev.conf"

if [[ $fw_mode = blobs ]]; then
    echo "OK: $dev uses vendor-repo blobs (EOS_FIRMWARE_MODE=blobs); no external firmware to stage"
    done=1
    echo "STAGE=OK $dev (blobs)"
    exit 0
fi

if [[ ! -f "$conf" ]]; then
    echo "note: no firmware/$dev.conf; skipping on-demand firmware fetch for $dev"
    done=1
    echo "STAGE=OK $dev (unpinned)"
    exit 0
fi

url=$(sed -n 's/^url=//p' "$conf" | head -1)
want_build=$(sed -E -n "s#^.*/$dev-([a-z0-9]{4}\.[0-9]{6}\.[0-9]{3}(\.[a-z0-9]+)?)-factory-[0-9a-f]{8}\.zip\$#\1#p" <<<"$url")
[[ -n "$want_build" ]] || fail "firmware/$dev.conf has unparseable url=$url"

need_fetch=0
case $fw_mode in
cache)
    dir="$fwroot/$dev"
    have_build=$(cat "$dir/CURRENT" 2>/dev/null || true)
    if [[ "$have_build" != "$want_build" ]] \
        || ! ls "$dir"/bootloader-"$dev"-*.img "$dir"/radio-"$dev"-*.img "$dir"/image-"$dev"-*.zip >/dev/null 2>&1; then
        need_fetch=1
    fi
    ;;
images)
    if [[ ! -s "$fwroot/image-$dev-$want_build.zip" ]]; then
        need_fetch=1
    fi
    ;;
*)
    fail "unsupported EOS_FIRMWARE_MODE='$fw_mode' for $dev"
    ;;
esac

if (( need_fetch == 0 )); then
    echo "OK: $dev firmware $want_build already staged ($fw_mode)"
    done=1
    echo "STAGE=OK $dev (cached $want_build)"
    exit 0
fi

if (( check )); then
    echo "MISSING: $dev firmware $want_build not staged ($fw_mode)"
    done=1
    echo "STAGE=OK $dev (needs-fetch $want_build)"
    exit 0
fi

echo "== staging firmware $want_build for $dev ($fw_mode)"
EOS_FIRMWARE_ROOT="$fwroot" bash "$here/fetch-firmware.sh" "$dev" || fail "fetch-firmware.sh $dev failed"
done=1
echo "STAGE=OK $dev (fetched $want_build${top_arg:+ for $top_arg})"
