#!/usr/bin/env bash
# Evict per-device build output, derived images, cached firmware, and uploaded release zips
# on the build server so steady-state disk usage stays O(1) as ExpressiveOS scales to 15-20+
# Pixels.
#
#   eos-device-evict.sh [--dry-run] [--include-firmware] [--include-releases]
#                       [--force-releases] [--top <dir>] <device|emu64a|all>...
#
# Environment:
#   EOS_KEEP_WARM_DEVICES   Space- or comma-separated codenames to skip (default: "" — 0 warm)
#   EOS_TOP                 AOSP tree root (default: $HOME/expressiveos2 if present, else $HOME/expressiveos)
#   EOS_FIRMWARE_ROOT       Firmware cache root (default: $HOME/android-dt/firmware)
#   EOS_RELEASES_DIR        Releases root (default: $HOME/releases)
#   EOS_RCLONE              Path to rclone binary (default: $HOME/bin/rclone)
#
# Safety invariants (never deleted):
#   - Shared AOSP caches: out/soong/.intermediates, out/host, out/target/common, ~/.ccache
#   - ExpressiveOS state metadata: out/eos/, out/eos-<dev>/
#   - Local-only Pixel 11 vendor git repos: vendor/google/{yogi,kodiak,grizzly,cubs}
#   - Release metadata: *.sha256, *.uploaded, *.device-ok, target-files/LATEST, changelogs/,
#     ota/feed/, *-announcement.md, *-changelog.txt, *-manifest.xml, *-sources.txt
#   - Any release zip without both a .uploaded marker and matching R2 target-files size
#     (unless --force-releases is explicitly passed)
#
# Ends with EVICT=DRY_RUN, EVICT=OK, or EVICT=FAIL.
set -euo pipefail
done=0
trap '[[ $done = 1 ]] || echo "EVICT=FAIL"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

here=$(cd "$(dirname -- "$(readlink -f -- "$0")")" && pwd)
kit=$(cd "$here/.." && pwd)

usage="usage: eos-device-evict.sh [--dry-run] [--include-firmware] [--include-releases] [--force-releases] [--top <dir>] <device|emu64a|all>..."
dry=0 inc_fw=0 inc_rel=0 force_rel=0 top_opt=''
targets=()

while [[ $# -gt 0 ]]; do
    case $1 in
        --dry-run) dry=1; shift ;;
        --include-firmware) inc_fw=1; shift ;;
        --include-releases) inc_rel=1; shift ;;
        --force-releases) force_rel=1; shift ;;
        --top) [[ $# -ge 2 ]] || fail "$usage"; top_opt=$2; shift 2 ;;
        -h|--help) echo "$usage"; done=1; exit 0 ;;
        -*) fail "unknown option '$1' ($usage)" ;;
        *) targets+=("$1"); shift ;;
    esac
done
(( ${#targets[@]} > 0 )) || fail "$usage"

home=$(cd ~ && pwd -P)
if [[ -n "$top_opt" ]]; then
    top=$top_opt
elif [[ -n "${EOS_TOP:-}" ]]; then
    top=$EOS_TOP
elif [[ -d "$home/expressiveos2" ]]; then
    top="$home/expressiveos2"
else
    top="$home/expressiveos"
fi
top=$(realpath -m -- "$top")
fwroot=$(realpath -m -- "${EOS_FIRMWARE_ROOT:-$home/android-dt/firmware}")
reldir=$(realpath -m -- "${EOS_RELEASES_DIR:-$home/releases}")
rclone_bin=${EOS_RCLONE:-$home/bin/rclone}
lock_file=${EOS_LOCK:-$home/.expressiveos.lock}
tree_lock=${EOS_TREE_LOCK:-$home/.expressiveos-tree.lock}

# Discover all supported devices dynamically from devices/*.conf
all_devices=()
for cf in "$kit"/devices/*.conf; do
    [[ -f "$cf" ]] || continue
    d=$(basename "$cf" .conf)
    [[ $d =~ ^[a-z0-9]+$ ]] && all_devices+=("$d")
done

is_known_device() {
    local want=$1 d
    [[ $want = emu64a ]] && return 0
    for d in "${all_devices[@]}"; do
        [[ $d = "$want" ]] && return 0
    done
    return 1
}

# Expand targets ("all" -> all devices + emu64a), deduplicate preserving order
expanded=()
seen=" "
for t in "${targets[@]}"; do
    if [[ $t = all ]]; then
        for d in "${all_devices[@]}" emu64a; do
            [[ $seen == *" $d "* ]] && continue
            seen+="$d "
            expanded+=("$d")
        done
    else
        is_known_device "$t" || fail "unknown device '$t' (expected one of: ${all_devices[*]} emu64a all)"
        [[ $seen == *" $t "* ]] && continue
        seen+="$t "
        expanded+=("$t")
    fi
done

# Warm device pin list (default empty = 0 devices kept warm)
warm_raw=${EOS_KEEP_WARM_DEVICES:-}
warm_norm=" ${warm_raw//,/ } "
is_warm() { [[ $warm_norm == *" $1 "* ]]; }

# Safety locks & active-build guard when actually deleting
build_running() { pgrep -u "$(id -u)" -f 'soong_ui|bin/ninja|prebuilts/siso/[a-z0-9_-]+/siso|flasher_publish\.py|eos-release\.sh|eos-ota\.sh|eos-pack\.sh' >/dev/null 2>&1; }
eos_session() {
    command -v tmux >/dev/null 2>&1 || return 1
    local s
    for s in eos-build eos-pack; do
        tmux has-session -t "=$s" 2>/dev/null && return 0
    done
    return 1
}

if (( dry == 0 )); then
    exec 8>"$lock_file"
    flock -n 8 || fail "cannot acquire $lock_file (an ExpressiveOS build, setup, or pack is running)"
    exec 9>"$tree_lock"
    flock -n 9 || fail "cannot acquire $tree_lock (another tree operation is running)"
    if [[ "${EOS_EVICT_SKIP_PROC_CHECK:-0}" != 1 ]]; then
        ! build_running || fail "refusing to evict while soong_ui/ninja/siso is running"
        ! eos_session || fail "refusing to evict while tmux session eos-build or eos-pack is open"
    fi
fi

# Path allowlist & protected-path check
allowed_path() {
    local p=$1
    [[ "$p" = "$top/out"/* ]] && return 0
    [[ "$p" = "$top/vendor/google"/* ]] && return 0
    [[ "$p" = "$fwroot"/* ]] && return 0
    [[ "$p" = "$reldir"/* ]] && return 0
    return 1
}

is_protected_path() {
    local p=$1
    # Never delete shared out dirs or ExpressiveOS metadata
    case "$p" in
        "$top/out/host"|"$top/out/host"/*) return 0 ;;
        "$top/out/target/common"|"$top/out/target/common"/*) return 0 ;;
        "$top/out/soong/.intermediates"|"$top/out/soong/.intermediates"/*) return 0 ;;
        "$top/out/eos"|"$top/out/eos"/*|"$top/out/eos-"*|"$top/out/eos-"*/*) return 0 ;;
    esac
    # In vendor/google, ONLY derived *-kernel-images and *-images may ever be evicted
    if [[ "$p" = "$top/vendor/google"/* ]]; then
        local base=${p#"$top/vendor/google/"}
        [[ "$base" = *-kernel-images || "$base" = *-images ]] || return 0
    fi
    return 1
}

size_of() {
    [[ $# -gt 0 ]] || { echo 0; return 0; }
    { du -s -B1 -- "$@" 2>/dev/null || du -sk -- "$@" 2>/dev/null | awk '{print $1 * 1024}'; } \
        | awk '{s += $1} END {print s + 0}'
}

human() {
    if command -v numfmt >/dev/null 2>&1; then
        numfmt --to=iec --suffix=B "${1:-0}"
    else
        awk -v b="${1:-0}" 'BEGIN {
            if (b >= 1073741824) printf "%.1fGiB\n", b/1073741824;
            else if (b >= 1048576) printf "%.1fMiB\n", b/1048576;
            else if (b >= 1024) printf "%.1fKiB\n", b/1024;
            else printf "%dB\n", b;
        }'
    fi
}

# Verify a device's LATEST release is safely uploaded on R2 before evicting local release zips
release_verified_on_r2() {
    local dev=$1 dest=$2
    local latest_file="$dest/target-files/LATEST"
    [[ -f "$latest_file" ]] || { echo "  note: $dev: no $latest_file (skipping release zips)"; return 1; }
    local rtf
    rtf=$(head -n 1 -- "$latest_file" 2>/dev/null || true)
    [[ "$rtf" =~ ^ExpressiveOS-[A-Za-z0-9._-]+-target_files\.zip$ ]] \
        || { echo "  note: $dev: invalid LATEST '$rtf' (skipping release zips)"; return 1; }
    local base=${rtf%-target_files.zip}
    local uploaded_marker="$dest/$base-fastboot.zip.uploaded"
    [[ -f "$uploaded_marker" ]] || { echo "  note: $dev: $base not marked .uploaded (skipping release zips)"; return 1; }

    if (( force_rel )); then
        return 0
    fi

    local tf_path="$dest/target-files/$rtf"
    local r2_remote r2_prefix
    read -r r2_remote r2_prefix < <(EOS_DEVICE=$dev bash -c 'source "$1/lib.sh" >/dev/null && printf "%s %s\n" "${EOS_R2_REMOTE:-}" "${EOS_R2_PREFIX:-}"' _ "$kit") \
        || { echo "  note: $dev: cannot read R2 config (skipping release zips)"; return 1; }
    [[ -n "$r2_remote" && -n "$r2_prefix" ]] \
        || { echo "  note: $dev: EOS_R2_REMOTE/PREFIX unset (skipping release zips)"; return 1; }
    [[ -x "$rclone_bin" ]] || { echo "  note: $dev: no $rclone_bin to verify R2 (skipping release zips)"; return 1; }

    local r2_tf="$r2_remote/${r2_prefix}target-files/"
    local listing
    listing=$(timeout 60 "$rclone_bin" lsf --files-only --format sp --separator '|' "$r2_tf" 2>/dev/null) \
        || { echo "  note: $dev: cannot list $r2_tf (skipping release zips)"; return 1; }

    if [[ -f "$tf_path" ]]; then
        local want_size
        want_size=$(stat -c %s -- "$tf_path" 2>/dev/null || stat -f %z -- "$tf_path")
        if ! grep -qxF -- "${want_size}|${rtf}" <<<"$listing"; then
            echo "  note: $dev: $rtf (${want_size}B) not matched in $r2_tf (skipping release zips)"
            return 1
        fi
    else
        if ! grep -qF -- "|${rtf}" <<<"$listing"; then
            echo "  note: $dev: $rtf not found in $r2_tf (skipping release zips)"
            return 1
        fi
    fi

    # Also verify flasher.json on R2 lists this release's fastboot zip so we never evict
    # before flasher_publish.py has finished uploading it.
    local r2_flasher="$r2_remote/${r2_prefix}flasher.json"
    local flasher_json
    flasher_json=$(timeout 60 "$rclone_bin" cat "$r2_flasher" 2>/dev/null) \
        || { echo "  note: $dev: cannot read $r2_flasher (skipping release zips)"; return 1; }
    if ! grep -qF -- "${base}-fastboot.zip" <<<"$flasher_json"; then
        echo "  note: $dev: ${base}-fastboot.zip not listed in $r2_flasher (skipping release zips)"
        return 1
    fi
    return 0
}

total_bytes=0
evicted_count=0

for dev in "${expanded[@]}"; do
    if is_warm "$dev"; then
        echo "== $dev: skipped (pinned in EOS_KEEP_WARM_DEVICES)"
        continue
    fi

    paths=()
    # 1. Product build output + per-product Kati/Soong files
    [[ -e "$top/out/target/product/$dev" ]] && paths+=("$top/out/target/product/$dev")
    [[ -e "$top/out/ksu-$dev" ]] && paths+=("$top/out/ksu-$dev")

    prods=("eos_$dev")
    [[ $dev = emu64a ]] && prods=("eos_emu64a" "aosp_cf_arm64_phone" "sdk_phone64_arm64")
    for P in "${prods[@]}"; do
        for f in "$top/out/build-$P"*.ninja "$top/out/combined-$P.ninja" \
                 "$top/out/env-$P"*.sh "$top/out/.kati_stamp-$P"* "$top/out/ninja-$P"*.sh \
                 "$top/out/soong/Android-$P.mk" "$top/out/soong/build.$P."* \
                 "$top/out/soong/build_uuid-$P.txt" "$top/out/soong/dexpreopt-$P.config" \
                 "$top/out/soong/installs-$P.mk" "$top/out/soong/kati_packaging-$P" \
                 "$top/out/soong/late-$P.mk" "$top/out/soong/make_vars-$P.mk" \
                 "$top/out/soong/module-info-$P.json" "$top/out/soong/raw-$P" \
                 "$top/out/soong/soong.environment.used.$P.build" \
                 "$top/out/soong/soong.$P.extra.variables" "$top/out/soong/soong.$P.variables"; do
            [[ -e "$f" ]] && paths+=("$f")
        done
    done

    # 2. Derived vendor kernel/factory images (never touches local-only vendor/google/<dev> git repos)
    if [[ $dev != emu64a ]]; then
        [[ -e "$top/vendor/google/$dev-kernel-images" ]] && paths+=("$top/vendor/google/$dev-kernel-images")
        [[ -e "$top/vendor/google/$dev-images" ]] && paths+=("$top/vendor/google/$dev-images")
    fi

    # 3. Cached factory firmware (--include-firmware)
    if (( inc_fw )) && [[ $dev != emu64a ]]; then
        [[ -e "$fwroot/$dev" ]] && paths+=("$fwroot/$dev")
        for f in "$fwroot/image-$dev-"*.zip "$fwroot/$dev-"*-bootloader-radio; do
            [[ -e "$f" ]] && paths+=("$f")
        done
    fi

    # 4. Uploaded release zips (--include-releases, R2-verified)
    if (( inc_rel )) && [[ $dev != emu64a ]]; then
        dest="$reldir/expressiveos-$dev"
        if [[ -d "$dest" ]] && release_verified_on_r2 "$dev" "$dest"; then
            for f in "$dest"/*.zip "$dest"/*.img \
                     "$dest/check"/*.zip "$dest/check"/*.img "$dest/check"/*.pack-ok \
                     "$dest/ota"/*.zip \
                     "$dest/target-files"/*.zip; do
                [[ -f "$f" ]] && paths+=("$f")
            done
        fi
    fi

    # Validate every candidate path against allowlist + protected-path guard
    safe_paths=()
    for p in "${paths[@]}"; do
        rp=$(realpath -m -- "$p")
        allowed_path "$rp" || fail "refusing path outside allowed roots: $rp"
        if is_protected_path "$rp"; then
            fail "refusing to delete protected path: $rp"
        fi
        safe_paths+=("$rp")
    done

    if (( ${#safe_paths[@]} == 0 )); then
        echo "== $dev: nothing to evict"
        continue
    fi

    dev_bytes=$(size_of "${safe_paths[@]}")
    total_bytes=$((total_bytes + dev_bytes))
    evicted_count=$((evicted_count + 1))

    if (( dry )); then
        echo "== $dev: would reclaim $(human "$dev_bytes") (${#safe_paths[@]} items)"
        for p in "${safe_paths[@]}"; do
            echo "  [dry-run] $p"
        done
    else
        echo "== $dev: evicting $(human "$dev_bytes") (${#safe_paths[@]} items)"
        rm -rf -- "${safe_paths[@]}"
    fi
done

if (( dry )); then
    echo "TOTAL_RECLAIMABLE=$(human "$total_bytes") ($evicted_count target(s))"
    done=1
    echo "EVICT=DRY_RUN"
else
    echo "TOTAL_FREED=$(human "$total_bytes") ($evicted_count target(s))"
    done=1
    echo "EVICT=OK"
fi
