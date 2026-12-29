#!/usr/bin/env bash
# Check a finished ExpressiveOS build of a phone (EOS_DEVICE, cheetah unless set;
# devices/<device>.conf) offline, before anything is packed or published. eos-images.sh
# runs it as its last step; it can also run alone after a build.
# Stops at the first problem. Prints "VERIFIED <OTA package>" and, last, VERIFY=OK;
# otherwise the last line is VERIFY=FAIL.
# A quick build (EOS_QUICK=1, lib.sh: the images only, m droid) has no OTA package or
# target-files zip: everything below that reads them (the package in 1, its signatures in 3,
# the payload and target-files in 4) is checked on out/'s own images instead, or not at all,
# and it prints "VERIFIED_QUICK <the build's name>" instead.
#
#   eos-verify.sh [top]      # default ~/expressiveos
#   EOS_QUICK=1 eos-verify.sh [top]
#
#   1. the package: one ExpressiveOS-17.x-<date>-<device>-<version>-<type>.zip in out/, the
#      build's own, A/B, for the phone;
#   2. identity: the phone (EOS_MODEL), a user build, every kit patch in its project
#      (kit_patch_dirs), the Updater (EOS_UPDATER_OVERLAY) on ExpressiveOS's feed and
#      never Evolution X's, SCONE (EOS_SCONE_PATCH) and SystemUIGoogle's odex
#      (EOS_SYSUI_ODEX) where the phone ships them;
#   3. keys: eos-keys-check.sh out, and the package's zip and payload signatures verify
#      against the one certificate the build trusts for updates, which is the pinned one;
#      update_engine checks payload signatures again (and refuses older builds, and checks
#      in recovery too, with patches/system_update_engine 0002 and 0003);
#   4. the payload: every partition the build lists plus the firmware (EOS_FIRMWARE); its
#      init_boot carries the same ramdisk as out/ (the build's own), and with EOS_KSU=wild
#      its boot Wild's kernel; its vbmeta (and every partition it chains), boot, init_boot and
#      vbmeta_system are ExpressiveOS's; its patch levels are the build's; the
#      target-files zip kept with it, for incremental OTAs, is its own (eos-target-files.sh);
#   5. EOS_KSU=wild: Wild Kernels (ksu-check.sh manager and images), and the stock boot kept
#      for users who want no root (not Wild's kernel, signed with the tree's key);
#      EOS_KSU=none: out/'s init_boot is the stock one;
#   6. ViPER4Android (v4a-check.sh out, for the HIDL or AIDL driver, or the AIDL driver laid over the stock vendor; with EOS_V4A=0, none of its files shipped), the
#      boot animation (bootanim.conf's zips, the everyday one and the holiday one with its
#      /metadata hint rc, a BootAnimation that reads the hint and its SELinux label, and no
#      other styles), the wallpaper
#      (wallpapers.conf's default on ro.config.wallpaper, the theme from the wallpaper) and
#      Expressive Launcher (launcher-check.sh out: the pinned APK and its overlays, Pixel
#      Launcher and the launcher switch's overlay and sysconfig next to it, and Expressive
#      Launcher the default Home);
#   7. branding: no app, framework string or crash report header names Evolution X
#      (brand-check.py), apart from the few links it lists on purpose;
#   8. firmware (EOS_RADIO_MK) and the fastboot files the pack script reads (super_empty.img
#      from out/, or with EOS_SUPER_EMPTY=factory from the newest factory image zip).
set -euo pipefail
done=0 T='' kit='' top=''
cleanup() {
    local rc=$?
    [[ -z "$T" ]] || rm -rf -- "$T"
    [[ $done = 1 ]] || echo "VERIFY=FAIL"
    exit $rc
}
trap cleanup EXIT
# shellcheck source=../lib.sh
source "$(dirname -- "$(readlink -f -- "$0")")/../lib.sh"
[[ $# -le 1 ]] || fail "usage: eos-verify.sh [top]"
eos_top "${1:-}"
cd "$top"
O=$EOS_PRODUCT_OUT
H=out/host/linux-x86/bin
wild_uname() {   # wild_uname <boot.img>: its kernel's Linux version (6.1.162-android14-Wild)
    local d; d=$(mktemp -d "${TMPDIR:-/tmp}/wild-uname.XXXXXX")
    "$H/unpack_bootimg" --boot_img "$1" --out "$d" > /dev/null || { rm -rf -- "$d"; return 1; }
    local k=$d/kernel
    [[ "$(head -c4 "$k" | od -An -tx1 | tr -d ' ')" != 02214c18 ]] || { lz4 -dc "$k" > "$d/Image"; k=$d/Image; }
    strings "$k" | awk '/^Linux version / && !f { print $3; f = 1 }'
    rm -rf -- "$d"
}
# check_ota_package_signature runs delta_generator from its own folder. A quick build reads no
# package, so it needs only the tools for out/'s images
tools="avbtool ota_extractor check_ota_package_signature delta_generator unpack_bootimg"
[[ $EOS_QUICK != 1 ]] || tools="avbtool unpack_bootimg"
for t in $tools; do
    [[ -x $H/$t ]] || fail "no $H/$t (the build makes it)"
done
# Only a build in this tree changes out/ under the checks
b=$(tree_build); [[ -z "$b" ]] || fail "a build is running in $top: $b"
# The phone's firmware partitions (EOS_FIRMWARE), flashed from radio/ (EOS_RADIO_MK: the
# vendor repo's Android.mk, or the Pixel 11s' vendor/google/<device>-images/Android.mk,
# which lists the stock vendor_kernel_boot the same way)
FIRMWARE=$EOS_FIRMWARE
radio=$(grep -oE 'radio/[a-z0-9_]+\.img,[0-9a-f]{40}' "$EOS_RADIO_MK" || true)
for f in $FIRMWARE; do
    grep -q "^radio/$f\.img," <<<"$radio" || fail "$EOS_RADIO_MK doesn't list radio/$f.img with its sha1"
done
T=$(mktemp -d "${TMPDIR:-/tmp}/eos-verify.XXXXXX")
prop() {   # prop <name>: its value in the first of the build's build.props that sets it
    local f
    for f in "$O"/system/build.prop "$O"/system_ext/etc/build.prop "$O"/product/etc/build.prop "$O"/vendor/build.prop; do
        [[ -f $f ]] && grep -q "^$1=" "$f" && { sed -n "/^${1//./\\.}=/{s/^[^=]*=//p;q}" "$f"; return; }
    done
    true
}
checked() {   # checked <title> <regex> <command>...: run it quietly; its last line must match
    local title=$1 want=$2
    shift 2
    "$@" > "$T/sub.log" 2>&1 || true
    grep -qxE -- "$want" < <(tail -1 "$T/sub.log") || { grep -E '^(FAIL|WARNING|  )' "$T/sub.log" >&2 || tail -5 "$T/sub.log" >&2; fail "$title"; }
    grep -E '^(OK|PASS|UNPINNED|WARNING|note)' "$T/sub.log" || true
}

echo "== package"
ver=$(prop ro.expressiveos.build.version)
eos_modver=$(prop ro.expressiveos.version)
build_has_gms=1
case "$eos_modver" in
    *-Vanilla|*-microG) build_has_gms=0 ;;
esac
[[ "$ver" =~ ^ExpressiveOS-17\.[0-9]+-[0-9]{8}-$EOS_DEVICE-${EOS_VERSION//./\\.}(-Vanilla|-microG)?-$EOS_BUILD_TYPE$ ]] \
    || fail "ro.expressiveos.build.version is '$ver', not ExpressiveOS-17.x-<date>-$EOS_DEVICE-${EOS_VERSION}[-Vanilla|-microG]-$EOS_BUILD_TYPE"
if [[ $EOS_QUICK = 1 ]]; then
    # m droid packages nothing (eos-make.sh removed the last build's): any package or
    # target-files zip in out/ isn't this build's
    others=$(find "$O" -maxdepth 1 -name 'ExpressiveOS-*.zip' -printf '%f ')
    [[ -z "$others" ]] || fail "out/ holds $others, but this is a quick build (EOS_QUICK=1), which makes no package"
    [[ ! -e $(tf_zip) ]] || fail "out/ holds a target-files zip ($(tf_zip)), but this is a quick build (EOS_QUICK=1), which makes none"
    ts=$(prop ro.build.date.utc)
    [[ $ts =~ ^[0-9]+$ ]] || fail "ro.build.date.utc is '$ts', not the build's time"
    echo "OK: $ver, a quick build (EOS_QUICK=1: the images only, no OTA package or target-files), built $(date -ud "@$ts" '+%F %T') UTC"
else
    ota=$O/$ver.zip
    [[ -f $ota ]] || fail "no $ota (a full build, m eos, makes it)"
    others=$(find "$O" -maxdepth 1 -name 'ExpressiveOS-*.zip' ! -name "$ver.zip" -printf '%f ')
    [[ -z "$others" ]] || fail "out/ also holds $others; it must hold only this build's package"
    unzip -p -- "$ota" META-INF/com/android/metadata > "$T/metadata" || fail "$ota has no OTA metadata"
    grep -qx "ota-type=AB" "$T/metadata" || fail "$ota isn't an A/B package"
    grep -qx "pre-device=$EOS_DEVICE" "$T/metadata" || fail "$ota isn't for $EOS_DEVICE"
    ts=$(sed -n 's/^post-timestamp=//p' "$T/metadata")
    [[ -n "$ts" && "$ts" = "$(prop ro.build.date.utc)" ]] || fail "$ota isn't from this build (post-timestamp '$ts', build date $(prop ro.build.date.utc))"
    echo "OK: $ver.zip ($(stat -c %s "$ota") bytes), A/B, $EOS_DEVICE, built $(date -ud "@$ts" '+%F %T') UTC"
fi

echo "== identity"
want_btype=user
if [[ $EOS_QUICK = 1 && "$(prop ro.build.type)" = userdebug ]]; then
    want_btype=userdebug
fi
for kv in "ro.product.product.device=$EOS_DEVICE" "ro.product.product.model=$EOS_MODEL" "ro.product.vendor.device=$EOS_DEVICE" \
          "ro.expressiveos.device=$EOS_DEVICE" "ro.build.type=$want_btype"; do
    [[ "$(prop "${kv%%=*}")" = "${kv#*=}" ]] || fail "${kv%%=*} is '$(prop "${kv%%=*}")', want '${kv#*=}'"
done
lineage_props=$(grep -hE '^ro\.lineage\.' "$O"/system/build.prop "$O"/system_ext/etc/build.prop "$O"/product/etc/build.prop "$O"/vendor/build.prop 2>/dev/null || true)
[[ -z "$lineage_props" ]] || fail "EOS 2.0 pure-AOSP build must not emit any ro.lineage.* prop: $(tr '\n' ' ' <<<"$lineage_props" | cut -c1-300)"
# A tree with a board-info file writes 'require board=<boards>' (pantah: cheetah|panther); the
# Pixel 11 trees have none, and the build writes 'board=<device>'. eos-pack.sh makes either
# 'require board=<device>'
grep -qE '^(require )?board=' "$O/android-info.txt" || fail "no 'require board=' or 'board=' in $O/android-info.txt"
echo "OK: $EOS_DEVICE, $EOS_MODEL, $want_btype build"
n=0
# The shared patches/, ksu/ and viper4android/ ones, then the phone's own devices/<device>/
mapfile -t dirs < <(kit_patch_dirs)
for d in "${dirs[@]}"; do
    [[ -d $d ]] || continue
    # Only those this phone's build applies: Wild's as apply-ksu.sh picks them (cheetah's
    # ksu/patches/, another phone's devices/<device>/ksu-patches/, none with EOS_KSU=none),
    # ViPER4Android's with EOS_V4A=1, aidl or aidl-overlay only (eos-images.sh)
    case $d in
        "$kit"/ksu/patches/*) [[ $EOS_KSU = wild && $EOS_DEVICE = cheetah ]] || continue ;;
        "$kit/devices/$EOS_DEVICE"/ksu-patches/*) [[ $EOS_KSU = wild && $EOS_DEVICE != cheetah ]] || continue ;;
        "$kit"/viper4android/patches/*) [[ $EOS_V4A != 0 ]] || continue ;;
    esac
    p=$(patch_project "$d")
    [[ -d $p ]] || fail "${d#"$kit"/} patches $p, which this tree doesn't have"
    git -C "$p" log --format=%s > "$T/log" || fail "can't read $p's log"
    for f in "$d"/*.patch; do
        s=$(subject_of "$f")
        grep -qxF -- "$s" "$T/log" || fail "$p lacks the kit's '$s' (${f#"$kit"/}): this build isn't the kit's"
        n=$((n + 1))
    done
done
echo "OK: all $n kit patches are in their projects"
ovl=$(find "$O/product/overlay" -name "$EOS_UPDATER_OVERLAY.apk" -print -quit 2>/dev/null || true)
[[ -n "$ovl" ]] || fail "no $EOS_UPDATER_OVERLAY.apk under $O/product/overlay"
python3 -I - "$ovl" "$EOS_UPDATER_OVERLAY" <<'EOF' || fail "the Updater doesn't read ExpressiveOS's feed only"
import sys, zipfile
arsc = zipfile.ZipFile(sys.argv[1]).read('resources.arsc')
def has(s):
    return s.encode() in arsc or s.encode('utf-16-le') in arsc
if not has('https://raw.githubusercontent.com/denson9874/expressiveos_ota/main/builds/v2/{device}.json'):
    sys.exit('FAIL: %s has no denson9874/expressiveos_ota/main feed URL' % sys.argv[2])
if has('evolution_ota'):
    sys.exit('FAIL: %s names evolution_ota' % sys.argv[2])
EOF
echo "OK: the Updater reads denson9874/expressiveos_ota/main"
# Where the phone ships them as stock does: the SCONE module its kit patch names
# (EOS_SCONE_PATCH), and SystemUIGoogle's odex on /system_ext (EOS_SYSUI_ODEX=1)
short() { local b=${1##*/} d=${1#"$kit"/}; printf '%s/%s\n' "${d%/*}" "${b%%-*}"; }   # patches/device_google_pantah/0004
shipped=()
if [[ $build_has_gms = 1 && -n ${EOS_SCONE_PATCH:-} ]]; then
    sp=$(short "$EOS_SCONE_PATCH")
    [[ -f $kit/$EOS_SCONE_PATCH ]] || fail "no $EOS_SCONE_PATCH in the kit (devices/$EOS_DEVICE.conf's EOS_SCONE_PATCH)"
    scone=$(grep -m1 -oE 'SCONE-v[0-9]+' "$kit/$EOS_SCONE_PATCH" || true)
    [[ -n "$scone" ]] || fail "$sp names no SCONE-v<n> module"
    [[ -f $O/product/priv-app/$scone/$scone.apk ]] || fail "$scone isn't installed ($sp)"
    shipped+=("SCONE installed")
fi
if [[ $EOS_SYSUI_ODEX = 1 ]]; then
    sysui_pkg=SystemUIGoogle
    [[ $build_has_gms = 1 ]] || sysui_pkg=SystemUI
    if [[ ! -d $O/system_ext/priv-app/$sysui_pkg/oat/arm64 ]]; then
        # Named after the kit patch that keeps it there (pantah's 0007), the phone's own if it has one
        op="devices/$EOS_DEVICE.conf: EOS_SYSUI_ODEX=1"
        for d in "${dirs[@]}"; do
            for f in "$d"/*-keep-app-odex-on-system-*.patch; do
                if [[ -f $f ]]; then op=$(short "$f"); fi
            done
        done
        fail "$sysui_pkg's odex isn't on /system_ext ($op)"
    fi
    shipped+=("$sysui_pkg odex on /system_ext")
fi
if (( ${#shipped[@]} > 0 )); then
    s=$(printf '%s, ' "${shipped[@]}")
    echo "OK: ${s%, }"
fi

echo "== keys"
checked "the build isn't signed with ExpressiveOS's own keys only" 'KEYS_CHECK=(OK|UNPINNED)' \
    "$kit/tools/eos-keys-check.sh" out "$top"
unzip -q -o -d "$T/otacerts" -- "$O/system/etc/security/otacerts.zip"
certs=("$T"/otacerts/*)
[[ ${#certs[@]} = 1 && -f ${certs[0]} ]] || fail "expected one certificate in otacerts.zip, found ${#certs[@]}"
if [[ $EOS_QUICK = 1 ]]; then
    echo "note: a quick build has no package: its zip and payload signatures aren't checked"
else
    "$H/check_ota_package_signature" "${certs[0]}" "$ota" > "$T/sig.log" 2>&1 || { tail -5 "$T/sig.log" >&2; fail "the package's signature doesn't verify against otacerts.zip"; }
    grep -q "Payload signatures VERIFIED" "$T/sig.log" || fail "the payload signatures aren't verified"
    echo "OK: the package's zip and payload signatures verify against the build's otacerts"
    # Evolution X's update_engine took any payload signature (59fbd47), and so did the host's
    # delta_generator, built from the same payload_verifier.cc, under the check above. So
    # payload-sig.py checks both signatures without update_engine's code, against the pinned
    # certificate, and delta_generator must refuse a key that didn't sign the payload.
    pin=${EOS_OTA_CERT_SHA256:-$(openssl x509 -in "${certs[0]}" -noout -fingerprint -sha256 | sed 's/.*=//; s/://g')}
    r=$(python3 -I "$kit/tools/payload-sig.py" "$ota" "$O/system/etc/security/otacerts.zip" 2>&1 | tail -1) || true
    [[ $r = "PAYLOAD_SIG=OK $pin" ]] || fail "payload.bin isn't signed with ExpressiveOS's OTA key $pin ($r)"
    unzip -p -- "$ota" payload.bin > "$T/payload.bin" || fail "can't extract payload.bin from $ota"
    openssl x509 -in build/make/target/product/security/testkey.x509.pem -noout -pubkey > "$T/aosp.pub.pem" \
        || fail "can't read AOSP's test key (build/make/target/product/security/testkey.x509.pem)"
    if "$H/delta_generator" --in_file="$T/payload.bin" --public_key="$T/aosp.pub.pem" > "$T/dg.log" 2>&1; then
        fail "delta_generator takes AOSP's test key for this payload: the tree's payload_verifier.cc checks no signature (patches/system_update_engine 0001)"
    fi
    rm -f -- "$T/payload.bin"
fi
ue=$O/system/bin/update_engine
[[ -f $ue ]] || fail "no $ue"
! grep -aqF 'Payload signature verification skipped' "$ue" || fail "$ue skips payload signatures"
grep -aqF ' signatures is correct. Expected hash before padding:' "$ue" || fail "$ue has no payload signature check"
grep -aqF ro.ota.allow_downgrade "$ue" || fail "$ue installs older builds (missing ro.ota.allow_downgrade check)"
ues=$O/recovery/root/system/bin/update_engine_sideload
[[ -f $ues ]] || fail "no $ues"
! grep -aqF 'Payload signature verification skipped' "$ues" || fail "$ues skips payload signatures"
grep -aqF 'Public key verification failed, thus update failed.' "$ues" || fail "$ues doesn't check payload signatures in recovery"
grep -aqF ro.ota.allow_downgrade "$ues" || fail "$ues installs older builds in recovery"
ue_checks="payload signatures, no downgrades, and in recovery's sideload too"
if [[ $EOS_QUICK = 1 ]]; then
    echo "OK: update_engine checks $ue_checks"
else
    echo "OK: payload.bin is signed with the pinned OTA key, and update_engine checks $ue_checks"
fi

ramdisk() { "$H/unpack_bootimg" --boot_img "$1" --out "$2" > /dev/null || fail "can't unpack $1"; }
# gs201 and zuma chain boot and system: their patch levels are in boot.img's footer and
# vbmeta_system. The Pixel 11 trees also put both in vbmeta itself (--prop: with --flags 3 the
# bootloader reads no chained image's)
props() { local i; for i in vbmeta vbmeta_system boot; do "$H/avbtool" info_image --image "$1/$i.img"; done |
    grep -oE "com\.android\.build\.(boot|system)\.security_patch -> '[0-9-]+'" | sort -u; }
if [[ $EOS_QUICK = 1 ]]; then
    # No payload: out/'s own images, which the fastboot zip takes, are what the phone gets
    echo "== images (quick: no payload)"
    for i in vbmeta init_boot boot vbmeta_system; do
        [[ -f $O/$i.img ]] || fail "no $O/$i.img"
        checked "out/'s $i isn't signed with ExpressiveOS's key" 'KEYS_CHECK=(OK|UNPINNED)' \
            "$kit/tools/eos-keys-check.sh" vbmeta "$O/$i.img" "$top"
    done
    [[ "$(props "$O" | wc -l)" = 2 ]] || fail "out/'s vbmeta, vbmeta_system and boot lack the boot or system patch level"
    spl=$(props "$O" | sed -n "s/.*system.security_patch -> '\(.*\)'/\1/p")
    bspl=$(props "$O" | sed -n "s/.*boot.security_patch -> '\(.*\)'/\1/p")
    echo "OK: out/'s vbmeta, init_boot, boot and vbmeta_system are ExpressiveOS's; patch levels system $spl, boot $bspl"
    # What eos-target-files.sh checks in a full build: the fastboot zip flashes every dynamic
    # partition (update-super leaves one it doesn't flash empty), from out/'s own misc_info.txt
    # (m droid writes it) and fastboot-info.txt, parsed as eos-pack.sh does
    [[ -f $O/misc_info.txt && -f $O/fastboot-info.txt ]] || fail "no $O/misc_info.txt or fastboot-info.txt"
    dyn=$(sed -n 's/^dynamic_partition_list=//p' "$O/misc_info.txt" | tr ' ' '\n' | sed '/^$/d' | sort -u)
    [[ -n "$dyn" ]] || fail "$O/misc_info.txt has no dynamic_partition_list"
    flashed=$(awk '$1 == "flash" { i = $NF; sub(/\.img$/, "", i); print i }' "$O/fastboot-info.txt" | sort -u)
    for p in $dyn; do
        grep -qxF -- "$p" <<<"$flashed" || fail "$O/fastboot-info.txt doesn't flash the dynamic partition $p"
    done
    echo "OK: fastboot-info.txt flashes every dynamic partition: $(tr '\n' ' ' <<<"$dyn")"
    echo "== target-files: none (a quick build makes no OTA package to keep them for)"
else
    echo "== payload"
    off=$(python3 -I "$kit/tools/payload.py" offset "$ota") || fail "can't find payload.bin in $ota"
    python3 -I "$kit/tools/payload.py" partitions "$ota" > "$T/partitions" || fail "can't read $ota's payload manifest"
    need="boot init_boot vendor_boot vendor_kernel_boot dtbo vbmeta vbmeta_system vbmeta_vendor system system_ext product vendor"
    need+=" $FIRMWARE $(sed 's|^radio/||; s|\.img,.*||' <<<"$radio" | tr '\n' ' ')"
    # eos-make.sh writes the build's AB_OTA_PARTITIONS here
    grep -qx init_boot "$O/ab_partitions.txt" 2>/dev/null || fail "no AB_OTA_PARTITIONS list in $O/ab_partitions.txt (eos-make.sh writes it)"
    need+=" $(tr '\n' ' ' < "$O/ab_partitions.txt")"
    missing=$(for p in $need; do grep -qx "$p" "$T/partitions" || echo "$p"; done | sort -u | tr '\n' ' ')
    [[ -z "$missing" ]] || fail "the payload lacks: $missing"
    echo "OK: $(wc -l < "$T/partitions") partitions, the firmware and everything AB_OTA_PARTITIONS lists included"
    AVB="init_boot boot vbmeta vbmeta_system"
    mkdir -- "$T/x"
    "$H/ota_extractor" -payload "$ota" -payload_offset "$off" -output_dir "$T/x" -partitions "${AVB// /,}" > "$T/x.log" 2>&1 \
        || { tail -3 "$T/x.log" >&2; fail "couldn't extract $AVB from the payload"; }
    ramdisk "$T/x/init_boot.img" "$T/ib-ota"; ramdisk "$O/init_boot.img" "$T/ib-out"
    # out/'s init_boot is the build's own, which the root section checks is stock
    if cmp -s -- "$T/ib-ota/ramdisk" "$T/ib-out/ramdisk"; then
        echo "OK: the payload's init_boot carries out/'s ramdisk"
    else
        # target-files packs the build's own ramdisk again (mkbootfs with its fs_config), so the
        # bytes may differ while every file, mode, owner and device node is the same: compare those
        cpio_same "$T/ib-ota/ramdisk" "$T/ib-out/ramdisk" \
            || fail "the payload's init_boot ramdisk has other files than out/'s (above)"
        echo "OK: the payload's init_boot ramdisk holds out/'s files, packed again"
    fi
    if [[ $EOS_KSU = wild ]]; then
        # The payload's boot carries Wild's kernel, as out/'s does (ksu-check.sh images)
        w=$(sed -n "s/^uname_$EOS_KMI=//p" "$kit/ksu/ksu.conf")
        u=$(wild_uname "$T/x/boot.img") || fail "can't unpack the payload's boot.img"
        [[ -n $w && $u = "$w" ]] || fail "the payload's boot.img's kernel is Linux $u, not Wild's $w"
        echo "OK: the payload's boot carries Wild's kernel (Linux $u)"
    fi
    checked "the payload's vbmeta isn't ExpressiveOS's" 'KEYS_CHECK=(OK|UNPINNED)' \
        "$kit/tools/eos-keys-check.sh" vbmeta "$T/x/vbmeta.img" "$top"
    for i in init_boot boot vbmeta_system; do
        checked "the payload's $i isn't signed with ExpressiveOS's key" 'KEYS_CHECK=(OK|UNPINNED)' \
            "$kit/tools/eos-keys-check.sh" vbmeta "$T/x/$i.img" "$top"
    done
    [[ "$(props "$T/x" | wc -l)" = 2 ]] || fail "the payload's vbmeta, vbmeta_system and boot lack the boot or system patch level"
    [[ "$(props "$T/x")" = "$(props "$O")" ]] || fail "the payload's patch levels differ from out/'s images"
    spl=$(props "$T/x" | sed -n "s/.*system.security_patch -> '\(.*\)'/\1/p")
    bspl=$(props "$T/x" | sed -n "s/.*boot.security_patch -> '\(.*\)'/\1/p")
    echo "OK: patch levels system $spl, boot $bspl"
    echo "== target-files"
    checked "the target-files zip kept with the package isn't its own (eos-target-files.sh)" 'TF_CHECK=OK' \
        "$kit/tools/eos-target-files.sh" "$top/$ota" "$top"
fi

if [[ $EOS_KSU = wild ]]; then
    echo "== Wild Kernels"
    checked "no root manager" 'KSU_CHECK=OK' "$kit/ksu/tools/ksu-check.sh" manager "$top"
    checked "Wild images" 'KSU_CHECK=OK' "$kit/ksu/tools/ksu-check.sh" images "$top/$O" "$top"
    # The stock boot users flash for no root: Google's stock kernel, signed as boot.img
    stock=$EOS_KSU_OUT/boot-stock.img
    [[ -f $stock ]] || fail "no $stock (wild-boot.sh stock keeps the stock boot for users who want no root)"
    "$H/unpack_bootimg" --boot_img "$stock" --out "$T/bs" >/dev/null || fail "can't unpack $stock"
    k=$T/bs/kernel
    [[ "$(head -c4 "$k" | od -An -tx1 | tr -d ' ')" != 02214c18 ]] || { lz4 -dc "$k" > "$T/bs/Image"; k=$T/bs/Image; }
    u=$(strings "$k" | awk '/^Linux version / && !f { print $3; f = 1 }')
    [[ -n $u && $u != *-Wild ]] || fail "$stock isn't a stock kernel (Linux ${u:-?})"
    # verify_image looks for the partition's image by its name, next to the one it checks
    mkdir -- "$T/sv"; cp -- "$stock" "$T/sv/boot.img"
    "$H/avbtool" verify_image --image "$T/sv/boot.img" > "$T/stock.log" 2>&1 || { tail -3 "$T/stock.log" >&2; fail "$stock doesn't verify"; }
    checked "$stock isn't signed with ExpressiveOS's key" 'KEYS_CHECK=(OK|UNPINNED)' "$kit/tools/eos-keys-check.sh" vbmeta "$stock" "$top"
    echo "OK: $stock is the stock kernel (Linux $u), verifies and is signed with the tree's key"
else
    # No root (EOS_KSU=none): the build's own boot and init_boot are the stock ones, and no
    # separate stock image is kept or published
    echo "== init_boot (no root: EOS_KSU=none)"
    ramdisk "$O/init_boot.img" "$T/ib-stock"
    mkdir -- "$T/r"
    # Only the files checked here: the ramdisk's device nodes (dev/console...) need root to make
    (cd "$T/r" && { lz4 -dc "$T/ib-stock/ramdisk" 2>/dev/null || gzip -dc "$T/ib-stock/ramdisk"; } \
        | cpio -id --quiet --no-absolute-filenames init kernelsu.ko) || fail "can't unpack $O/init_boot.img's ramdisk"
    [[ -e $T/r/init && ! -e $T/r/kernelsu.ko ]] || fail "$O/init_boot.img isn't a stock init_boot (no init, or kernelsu.ko in it)"
    echo "OK: $O/init_boot.img has no KernelSU"
    [[ ! -e $O/product/etc/eos/sukisu-manager.apk && ! -e $O/product/etc/init/eos-ksu-firstboot.rc ]] \
        || fail "SukiSU's manager or first-boot setup shipped, but devices/$EOS_DEVICE.conf says EOS_KSU=none"
    echo "OK: no root manager or first-boot setup in product"
fi

echo "== ViPER4Android, boot animation and wallpaper"
if [[ $EOS_V4A != 0 ]]; then
    checked "ViPER4Android" 'V4A_CHECK=OK' "$kit/viper4android/tools/v4a-check.sh" out "$top/$O" "$top/out/host/linux-x86"
else
    # No ViPER4Android for this phone (EOS_V4A=0): none of the files v4a-check.sh out looks
    # for (either driver), nor Evolution X's other ViPER stack
    v4apkg=$(sed -n 's/^V4A_APP_PACKAGE=//p' "$kit/viper4android/v4a.conf")
    [[ -n $v4apkg ]] || fail "viper4android/v4a.conf names no V4A_APP_PACKAGE"
    hits=$(cd "$O" && { find vendor odm system system_ext product \( -name 'libv4a_re*' -o -name 'libv4a_aidl*' -o -name 'libviperaidl*' \
            -o -name "privapp-permissions-$v4apkg.xml" -o -name "hiddenapi-$v4apkg.xml" -o -name init.viper4android.rc \) -print 2>/dev/null
        find system system_ext product vendor -path '*app/ViPER4Android*' -prune -print 2>/dev/null; } | sort -u | paste -sd' ' || true)
    [[ -z "$hits" ]] || fail "ViPER4Android shipped, but devices/$EOS_DEVICE.conf says EOS_V4A=0: $hits"
    echo "OK: no ViPER4Android (EOS_V4A=0): no libv4a_re, libv4a_aidl, ViPER app, its permissions or init script in the images"
fi
# shellcheck source=../bootanimation/bootanim.conf
source "$kit/bootanimation/bootanim.conf"
ba=$O/product/media/bootanimation.zip
[[ -f $ba && "$(sha256sum -- "$ba" | cut -d' ' -f1)" = "$BOOTANIM_ZIP_SHA256" ]] || fail "$ba isn't bootanim.conf's boot animation"
# The holiday zip and the init rc that copies its name and colours to /metadata ship together:
# bootanim starts before /data, so without the rc no boot picks the zip, and the rc alone names
# a zip that isn't there (bootanimation/README.md, "Holiday boot animations")
hz=$O/product/media/bootanimation_holiday.zip sa=$O/product/media/bootanimation_silk_aurora.zip kb=$O/product/media/bootanimation_kinetic_bloom.zip hint=$O/product/etc/init/expressiveos-bootanim-hint.rc
[[ -f $hz || -f $hint ]] || fail "no holiday boot animation ($hz) or its /metadata hint ($hint): bootanimation.mk isn't the kit's"
[[ -f $hint ]] || fail "$hz shipped without its /metadata hint ($hint): no boot would pick it"
[[ -f $hz ]] || fail "$hint shipped without the holiday boot animation it names ($hz)"
[[ -f $sa ]] || fail "no Silk Aurora boot animation ($sa): bootanimation.mk isn't the kit's"
[[ -f $kb ]] || fail "no Kinetic Bloom boot animation ($kb): bootanimation.mk isn't the kit's"
[[ "$(sha256sum -- "$hz" | cut -d' ' -f1)" = "$BOOTANIM_HOLIDAY_ZIP_SHA256" ]] || fail "$hz isn't bootanim.conf's holiday boot animation"
[[ "$(sha256sum -- "$sa" | cut -d' ' -f1)" = "$BOOTANIM_SILK_AURORA_ZIP_SHA256" ]] || fail "$sa isn't bootanim.conf's Silk Aurora boot animation"
[[ "$(sha256sum -- "$kb" | cut -d' ' -f1)" = "$BOOTANIM_KINETIC_BLOOM_ZIP_SHA256" ]] || fail "$kb isn't bootanim.conf's Kinetic Bloom boot animation"
cmp -s -- "$hint" "$kit/bootanimation/expressiveos-bootanim-hint.rc" || fail "$hint isn't the kit's bootanimation/expressiveos-bootanim-hint.rc"
# The hint only works while BootAnimation reads it (frameworks/base; BootAnimation.cpp is built
# into libbootanimation_preapex.so) and vendor/expressiveos/sepolicy labels it for bootanim. A rebase
# that drops either change leaves every Silk Aurora, Kinetic Bloom or holiday boot playing the
# everyday animation, and nothing else would say so
grep -qaF /metadata/bootanim -- "$O"/system/bin/bootanimation "$O"/system/lib64/libbootanimation*.so 2>/dev/null \
    || fail "$O/system/lib64/libbootanimation_preapex.so doesn't read /metadata/bootanim (frameworks/base's cmds/bootanimation): named boots would play the everyday animation"
grep -qF u:object_r:bootanim_metadata_file:s0 "$O/system_ext/etc/selinux/system_ext_file_contexts" 2>/dev/null \
    || fail "$O/system_ext/etc/selinux/system_ext_file_contexts doesn't label /metadata/bootanim bootanim_metadata_file (vendor/expressiveos/sepolicy): bootanim can't read the hint, so named boots would play the everyday animation"
grep -qF '(allow bootanim bootanim_metadata_file (file ' "$O/system_ext/etc/selinux/system_ext_sepolicy.cil" 2>/dev/null \
    || fail "$O/system_ext/etc/selinux/system_ext_sepolicy.cil doesn't let bootanim read bootanim_metadata_file (vendor/expressiveos/sepolicy's bootanim.te): named boots would play the everyday animation"
extra=$(find "$O/product/media" -maxdepth 1 -name 'bootanimation_*.zip' ! -name bootanimation_holiday.zip ! -name bootanimation_silk_aurora.zip ! -name bootanimation_kinetic_bloom.zip -printf '%f ')
[[ -z "$extra" ]] || fail "Other boot animation styles shipped: $extra(TARGET_INCLUDE_BOOT_ANIMATIONS)"
echo "OK: ExpressiveOS's boot animations (default, Silk Aurora, Kinetic Bloom and holiday), with the /metadata hint that BootAnimation reads; no other styles"
# shellcheck source=../wallpapers/wallpapers.conf
source "$kit/wallpapers/wallpapers.conf"
wpd=$O$WALLPAPER_DEFAULT_PATH dvar="WALLPAPER_${WALLPAPER_DEFAULT#expressiveos_}"; dvar="${dvar^^}_SHA256"
[[ -n "${!dvar:-}" && -f $wpd && "$(sha256sum -- "$wpd" | cut -d' ' -f1)" = "${!dvar}" ]] || fail "$wpd isn't wallpapers.conf's $WALLPAPER_DEFAULT"
[[ "$(prop ro.config.wallpaper)" = "$WALLPAPER_DEFAULT_PATH" ]] \
    || fail "ro.config.wallpaper is '$(prop ro.config.wallpaper)', not $WALLPAPER_DEFAULT_PATH (wallpapers/wallpapers.mk)"
# 2.0 ships ExpressiveWallpapers (ACTION_SET_WALLPAPER) alongside PixelWallpapers2026 without overriding it (wallpapers/wallpapers.mk)
[[ -f $O/product/app/ExpressiveWallpapers/ExpressiveWallpapers.apk ]] || fail "no $O/product/app/ExpressiveWallpapers/ExpressiveWallpapers.apk (wallpapers/wallpapers.mk)"
[[ -f $O/product/app/PixelWallpapers2026/PixelWallpapers2026.apk ]] || fail "no $O/product/app/PixelWallpapers2026/PixelWallpapers2026.apk: ExpressiveWallpapers must ship alongside PixelWallpapers2026, not override it"
[[ -x $H/aapt2 ]] || fail "no $H/aapt2 (the build makes it)"
# The feed overlay must target the Updater this build ships: an overlay aimed at another package
# name is installed and ignored, and nothing else would notice
upd=$(find "$O/system_ext/priv-app/Updater" -name Updater.apk -print -quit 2>/dev/null || true)
[[ -n "$upd" ]] || fail "no Updater.apk under $O/system_ext/priv-app/Updater"
updpkg=$("$H/aapt2" dump packagename "$upd" 2>/dev/null) || fail "aapt2 can't read $upd's package name"
ovltgt=$("$H/aapt2" dump xmltree --file AndroidManifest.xml "$ovl" 2>/dev/null | sed -n 's/.*:targetPackage([^)]*)="\([^"]*\)".*/\1/p' | head -1 || true)
[[ -n "$updpkg" && "$ovltgt" = "$updpkg" ]] || fail "$EOS_UPDATER_OVERLAY targets '$ovltgt', but the Updater is '$updpkg'"
echo "OK: $EOS_UPDATER_OVERLAY targets the Updater ($updpkg)"
rros=("$O"/product/overlay/framework-res__*auto_generated_rro_product.apk)
[[ ${#rros[@]} = 1 && -f ${rros[0]} ]] || fail "not one framework-res product auto-RRO in $O/product/overlay: ${rros[*]}"
"$H/aapt2" dump resources "${rros[0]}" > "$T/rro.txt" 2>&1 || fail "aapt2 can't read ${rros[0]}"
# The array's own lines: from its resource line to the next resource
awk '/^ *resource 0x/ { on = /array\/theming_defaults/ } on' "$T/rro.txt" > "$T/td.txt"
[[ -s $T/td.txt ]] || fail "${rros[0]##*/} has no theming_defaults (wallpapers/overlay)"
{ grep -qF '*|EXPRESSIVE|home_wallpaper' "$T/td.txt" && ! grep -qiF '#0049c7' "$T/td.txt"; } \
    || fail "framework-res's theming_defaults isn't *|EXPRESSIVE|home_wallpaper (wallpapers/overlay), so the theme won't follow the wallpaper in M3 Expressive style: $(tr -s ' \n' ' ' < "$T/td.txt" | head -c 300)"
echo "OK: $WALLPAPER_DEFAULT is the first-boot wallpaper and the theme follows the wallpaper (EXPRESSIVE)"

echo "== Expressive Launcher"
checked "Expressive Launcher" 'LAUNCHER_CHECK=OK' "$kit/launcher/tools/launcher-check.sh" out "$top/$O" "$top/out/host/linux-x86"

echo "== one APK per package"
# PackageManager keeps one APK per package name at boot and skips the others. m leaves a
# module it installed by hand, or in a modules= compile check, in the product out even when
# the product overrides it (Settings beside SettingsGoogle). The partition images take only
# the product's own file list, but this script's checks read the product out and the
# target-files zip copies all of it, so it mustn't be there
(cd "$O" && find system system_ext product vendor odm -maxdepth 4 -type f -name '*.apk' \
    \( -path '*/app/*' -o -path '*/priv-app/*' -o -path '*/overlay/*' \) -print 2>/dev/null | sort > "$T/apks.txt") || true
[[ -s $T/apks.txt ]] || fail "no APKs in $O's app, priv-app and overlay folders"
: > "$T/pkgs.txt"
n=0
while IFS= read -r a; do
    if p=$("$H/aapt2" dump packagename "$O/$a" 2>/dev/null) && [[ -n $p ]]; then
        printf '%s %s\n' "$p" "$a" >> "$T/pkgs.txt"
    else
        echo "note: aapt2 can't read $a's package name"
    fi
    n=$((n + 1))
done < "$T/apks.txt"
# Pairs the product itself installs, so m installclean keeps them (seen on 2026-10-30's clean
# cheetah build): Evolution X's Poppins font and clock font overlays share a package, and so
# do the two wallpaper picker overlays. PackageManager keeps one of each, as on every build
# so far. Each passes only with exactly these APKs (LC_ALL=C order)
known_dups=(
    "com.android.theme.font.poppins product/overlay/ClockFontPoppins/ClockFontPoppinsSourceOverlay.apk product/overlay/FontPoppins/FontPoppinsSourceOverlay.apk"
    "com.google.android.wallpaper.picker.overlay product/overlay/WallpaperPicker2Overlay.apk product/overlay/WallpaperPicker2PixelOverlay.apk"
    # yogi (Pixel 11 Pro Fold): vendor/gms's PixelWallpapers2026 and the Fold's own
    # PixelWallpapers2026Foldable from its stock blobs (proprietary-files.txt), as Evolution X ships them
    "com.google.android.apps.wallpaper.pixel product/app/PixelWallpapers2026/PixelWallpapers2026.apk product/app/PixelWallpapers2026Foldable/PixelWallpapers2026Foldable.apk"
)
dups=$(cut -d' ' -f1 "$T/pkgs.txt" | LC_ALL=C sort | uniq -d)
bad=0 k=0
for d in $dups; do
    got="$d $(awk -v d="$d" '$1 == d { print $2 }' "$T/pkgs.txt" | LC_ALL=C sort | tr '\n' ' ')"
    got=${got% }
    if grep -qxF -- "$got" < <(printf '%s\n' "${known_dups[@]}"); then
        echo "note: $d is in ${got#"$d "}: the product installs both (a known pair; PackageManager keeps one)"
        k=$((k + 1))
    else
        echo "FAIL: $d is in ${got#"$d "}" >&2
        bad=1
    fi
done
[[ $bad = 0 ]] || fail "more than one APK for a package (above): an app the product overrides is in $O. Build again with installclean (the runner's expressiveos-build query); a pair the product itself installs goes in known_dups here"
r=$(wc -l < "$T/pkgs.txt")
extra=
[[ $k = 0 ]] || extra=", but for the $k known pairs above"
echo "OK: one APK per package among the $r of $n APKs in app, priv-app and overlay that aapt2 read$extra"

echo "== assembled image audit (mtime, blob parity, ELF closure, privapp-permissions, init rc)"
audit_args=(all "$top/$O" --host-bin "$top/$H")
[[ ! -d "$top/$EOS_VENDOR_DIR" ]] || audit_args+=(--vendor-dir "$top/$EOS_VENDOR_DIR")
if [[ $build_has_gms = 1 ]]; then
    [[ ! -d "$top/${EOS_VENDOR_DIR}-gms" ]] || audit_args+=(--vendor-dir "$top/${EOS_VENDOR_DIR}-gms")
    [[ ! -d "$top/vendor/gms" ]] || audit_args+=(--gms-dir "$top/vendor/gms")
else
    echo "note: non-GMS build ($eos_modver): skipping vendor/gms and ${EOS_VENDOR_DIR}-gms blob-parity roots"
    audit_args+=(--without-gms)
fi
# Only pass --vendor-img for prebuilt stock EROFS vendor images (EOS_FIRMWARE_MODE=images on Pixel 11);
# source-built vendor trees (cheetah/husky) assemble $O/vendor directly and pack sparse ext4 vendor.img.
[[ $EOS_FIRMWARE_MODE != images || ! -f "$O/vendor.img" ]] || audit_args+=(--vendor-img "$top/$O/vendor.img")
[[ ! -f "$kit/tools/elf-closure-allowlist.txt" ]] || audit_args+=(--allowlist-file "$kit/tools/elf-closure-allowlist.txt")
# Wild Kernels r24 prebuilt GKI kernel (e.g. 6.1.162-android14-Wild) pairs with stock
# vendor_dlkm modules on the same GKI major.minor-androidN KMI (minor patch drift allowed).
[[ ${EOS_KSU:-} != wild ]] || audit_args+=(--allow-kmi-patch-drift)
checked "assembled image audit" 'IMAGE_AUDIT=OK' \
    python3 -I "$kit/tools/eos-image-audit.py" "${audit_args[@]}"

echo "== branding"
checked "the build branding check failed (patches/: Settings, Evolver, Updater...)" 'BRAND_CHECK=OK' \
    python3 -I "$kit/tools/brand-check.py" "$top/$O"

echo "== firmware and fastboot files"
if [[ $EOS_FIRMWARE_MODE = images ]]; then
    # extract-images.sh names the factory image it made vendor/google/<device>-images from
    fw=$(cat "${EOS_RADIO_MK%/*}/SOURCE" 2>/dev/null || echo "${EOS_RADIO_MK%/*}")
else
    fw=$(cat "$EOS_VENDOR_DIR/FIRMWARE_SOURCE" 2>/dev/null || echo "the vendor repo's own")
fi
n=0
while IFS=, read -r f want; do
    f=${f#radio/}
    [[ -f $O/$f ]] || fail "the build has no $f"
    [[ "$(sha1sum -- "$O/$f" | cut -d' ' -f1)" = "$want" ]] || fail "out/$f doesn't match $EOS_RADIO_MK"
    n=$((n + 1))
done <<<"$radio"
files="fastboot-info.txt android-info.txt"
[[ $EOS_SUPER_EMPTY != out ]] || files+=" super_empty.img"
# eos-pack.sh adds 'flash vendor_kernel_boot' where the tree's fastboot-info.txt has none
[[ $EOS_FLASH_VKB != 1 ]] || files+=" vendor_kernel_boot.img"
for f in $files; do [[ -f $O/$f ]] || fail "the build has no $f"; done
while read -r cmd rest; do
    [[ $cmd = flash ]] || continue
    img=${rest##* }; [[ $img == *.img ]] || img=$img.img
    [[ -f $O/$img || $img = system_other.img ]] || fail "fastboot-info.txt flashes $img, which the build didn't make"
done < "$O/fastboot-info.txt"
if [[ $EOS_SUPER_EMPTY = out ]]; then
    echo "OK: firmware $fw ($n images); fastboot-info.txt, android-info.txt and super_empty.img present"
else
    # The Pixel 11 trees build no super_empty.img: eos-pack.sh takes the stock one (the same
    # super layout as BoardConfig.mk) from the newest factory image zip, as prepare.sh picks it
    fz=$(newest_factory_image_zip "$EOS_DEVICE") || true
    [[ -n $fz ]] || fail "no ~/android-dt/firmware/image-$EOS_DEVICE-*.zip, whose super_empty.img the fastboot zip takes (EOS_SUPER_EMPTY=factory)"
    unzip -l -- "$fz" super_empty.img > /dev/null 2>&1 || fail "${fz##*/} has no super_empty.img (EOS_SUPER_EMPTY=factory)"
    echo "OK: firmware $fw ($n images); fastboot-info.txt and android-info.txt present, super_empty.img in ${fz##*/}"
fi

done=1
if [[ $EOS_QUICK = 1 ]]; then
    echo "VERIFIED_QUICK $ver"
else
    echo "VERIFIED $top/$ota"
fi
echo "VERIFY=OK"
