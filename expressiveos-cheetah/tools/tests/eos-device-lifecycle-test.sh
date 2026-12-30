#!/usr/bin/env bash
# Unit tests for eos-device-stage.sh, eos-device-evict.sh, and server-cleanup.sh.
# Runs fully offline against a fake $HOME, fake AOSP $top, and fake rclone.
set -euo pipefail
here=$(cd "$(dirname -- "$(readlink -f -- "$0")")" && pwd)
tools=$(cd "$here/.." && pwd)

pass=0 fail_n=0
ok()   { echo "ok   $1"; pass=$((pass + 1)); }
bad()  { echo "FAIL $1"; fail_n=$((fail_n + 1)); }
check() { if "$@"; then ok "$DESC"; else bad "$DESC"; fi; }

T=$(mktemp -d)
trap 'rm -rf -- "$T"' EXIT

FAKE_HOME="$T/home"
TOP="$FAKE_HOME/expressiveos2"
FW="$FAKE_HOME/android-dt/firmware"
REL="$FAKE_HOME/releases"
RCLONE="$FAKE_HOME/bin/rclone"
mkdir -p "$FAKE_HOME/bin" "$FAKE_HOME/.ccache" \
         "$TOP/out/target/product/akita" \
         "$TOP/out/target/product/yogi" \
         "$TOP/out/target/product/emu64a" \
         "$TOP/out/target/common" \
         "$TOP/out/host/linux-x86" \
         "$TOP/out/soong/.intermediates" \
         "$TOP/out/soong/raw-eos_akita" \
         "$TOP/out/soong/raw-eos_yogi" \
         "$TOP/out/soong/raw-eos_emu64a" \
         "$TOP/out/eos-akita" \
         "$TOP/out/eos-yogi" \
         "$TOP/out/ksu-akita" \
         "$TOP/vendor/google/akita-kernel-images" \
         "$TOP/vendor/google/yogi-images" \
         "$TOP/vendor/google/yogi" \
         "$FW/akita" \
         "$FW/yogi-cp4a.261205.008.b2-bootloader-radio" \
         "$REL/expressiveos-akita/target-files" \
         "$REL/expressiveos-akita/ota/feed/builds/v2" \
         "$REL/expressiveos-akita/check" \
         "$REL/expressiveos-yogi/target-files" \
         "$REL/expressiveos-yogi/ota"

# Populate dummy artifacts
dd if=/dev/zero of="$TOP/out/target/product/akita/system.img" bs=1024 count=32 2>/dev/null
dd if=/dev/zero of="$TOP/out/target/product/yogi/system.img" bs=1024 count=32 2>/dev/null
dd if=/dev/zero of="$TOP/out/target/product/emu64a/system.img" bs=1024 count=32 2>/dev/null
touch "$TOP/out/target/common/keep" "$TOP/out/host/linux-x86/keep" \
      "$TOP/out/soong/.intermediates/keep" "$FAKE_HOME/.ccache/keep" \
      "$TOP/out/eos-akita/build.ok" "$TOP/out/eos-yogi/build.ok" \
      "$TOP/vendor/google/yogi/Android.bp" \
      "$TOP/vendor/google/akita-kernel-images/boot.img" \
      "$TOP/vendor/google/yogi-images/Android.mk" \
      "$TOP/out/build-eos_akita.ninja" "$TOP/out/build-eos_yogi.ninja" \
      "$TOP/out/build-eos_emu64a.ninja"

# Firmware cache
printf 'cp4a.261205.008.b2\n' > "$FW/akita/CURRENT"
touch "$FW/akita/bootloader-akita-1.img" "$FW/akita/radio-akita-1.img" "$FW/akita/image-akita-cp4a.261205.008.b2.zip"
dd if=/dev/zero of="$FW/image-yogi-cp4a.261205.008.b2.zip" bs=1024 count=16 2>/dev/null

# akita: uploaded release with matching R2 size
AKITA_BASE="ExpressiveOS-17.0-20261230-akita-2.0.3-Official"
printf '%s-target_files.zip\n' "$AKITA_BASE" > "$REL/expressiveos-akita/target-files/LATEST"
printf '1234567890' > "$REL/expressiveos-akita/target-files/$AKITA_BASE-target_files.zip"
touch "$REL/expressiveos-akita/target-files/$AKITA_BASE-target_files.zip.sha256" \
      "$REL/expressiveos-akita/$AKITA_BASE-fastboot.zip" \
      "$REL/expressiveos-akita/$AKITA_BASE-fastboot.zip.sha256" \
      "$REL/expressiveos-akita/$AKITA_BASE-fastboot.zip.uploaded" \
      "$REL/expressiveos-akita/check/$AKITA_BASE-fastboot.zip" \
      "$REL/expressiveos-akita/check/$AKITA_BASE-fastboot.zip.device-ok" \
      "$REL/expressiveos-akita/ota/$AKITA_BASE.zip" \
      "$REL/expressiveos-akita/ota/$AKITA_BASE.zip.sha256" \
      "$REL/expressiveos-akita/ota/feed/builds/v2/akita.json"

# yogi: NOT marked .uploaded -> release zips MUST NOT be deleted
YOGI_BASE="ExpressiveOS-17.0-20261229-yogi-2.0.3-Official"
printf '%s-target_files.zip\n' "$YOGI_BASE" > "$REL/expressiveos-yogi/target-files/LATEST"
printf '1234567890' > "$REL/expressiveos-yogi/target-files/$YOGI_BASE-target_files.zip"
touch "$REL/expressiveos-yogi/$YOGI_BASE-fastboot.zip"

# husky: marked .uploaded AND target-files on R2, but NOT yet in flasher.json -> release zips MUST stay!
HUSKY_BASE="ExpressiveOS-17.0-20261230-husky-2.0.3-Official"
mkdir -p "$REL/expressiveos-husky/target-files"
printf '%s-target_files.zip\n' "$HUSKY_BASE" > "$REL/expressiveos-husky/target-files/LATEST"
printf '1234567890' > "$REL/expressiveos-husky/target-files/$HUSKY_BASE-target_files.zip"
touch "$REL/expressiveos-husky/$HUSKY_BASE-fastboot.zip" \
      "$REL/expressiveos-husky/$HUSKY_BASE-fastboot.zip.uploaded"

# Fake rclone returning exact 10-byte size for akita & husky target-files, and flasher.json entries
cat > "$RCLONE" <<EOF
#!/usr/bin/env bash
if [[ "\$1" = lsf ]]; then
    echo "10|${AKITA_BASE}-target_files.zip"
    echo "10|${HUSKY_BASE}-target_files.zip"
    exit 0
fi
if [[ "\$1" = cat && "\$2" == *"/akita/flasher.json" ]]; then
    echo '{"releases":[{"zip":{"file":"${AKITA_BASE}-fastboot.zip"}}]}'
    exit 0
fi
if [[ "\$1" = cat && "\$2" == *"/husky/flasher.json" ]]; then
    echo '{"releases":[]}'
    exit 0
fi
exit 1
EOF
chmod +x "$RCLONE"

run_env=(env HOME="$FAKE_HOME" EOS_TOP="$TOP" EOS_FIRMWARE_ROOT="$FW" EOS_RELEASES_DIR="$REL"
         EOS_RCLONE="$RCLONE" EOS_EVICT_SKIP_PROC_CHECK=1)

# 1. eos-device-stage.sh --check on cached akita
out=$("${run_env[@]}" bash "$tools/eos-device-stage.sh" --check akita "$TOP" 2>&1)
DESC="eos-device-stage.sh detects cached akita firmware"
check grep -qx 'STAGE=OK akita (cached cp4a.261205.008.b2)' <<<"$(tail -n 1 <<<"$out")"

# 2. --dry-run deletes nothing
out=$("${run_env[@]}" bash "$tools/eos-device-evict.sh" --dry-run --include-firmware --include-releases all 2>&1)
DESC="evict --dry-run ends with EVICT=DRY_RUN"
check grep -qx 'EVICT=DRY_RUN' <<<"$(tail -n 1 <<<"$out")"
DESC="evict --dry-run preserves akita out/"
check test -f "$TOP/out/target/product/akita/system.img"
DESC="evict --dry-run preserves emu64a out/"
check test -f "$TOP/out/target/product/emu64a/system.img"

# 3. EOS_KEEP_WARM_DEVICES skips pinned device
out=$("${run_env[@]}" EOS_KEEP_WARM_DEVICES="yogi" bash "$tools/eos-device-evict.sh" --include-firmware --include-releases yogi akita emu64a 2>&1)
DESC="evict real run ends with EVICT=OK"
check grep -qx 'EVICT=OK' <<<"$(tail -n 1 <<<"$out")"
DESC="EOS_KEEP_WARM_DEVICES=yogi keeps yogi out/"
check test -f "$TOP/out/target/product/yogi/system.img"
DESC="akita out/ evicted"
check test ! -e "$TOP/out/target/product/akita"
DESC="emu64a out/ evicted"
check test ! -e "$TOP/out/target/product/emu64a"
DESC="akita derived kernel-images evicted"
check test ! -e "$TOP/vendor/google/akita-kernel-images"
DESC="akita cached firmware evicted"
check test ! -e "$FW/akita"
DESC="akita uploaded release zips evicted"
check test ! -e "$REL/expressiveos-akita/$AKITA_BASE-fastboot.zip"
DESC="akita target-files zip evicted after R2 size verification"
check test ! -e "$REL/expressiveos-akita/target-files/$AKITA_BASE-target_files.zip"
DESC="akita metadata preserved (LATEST, .sha256, .uploaded, .device-ok, ota/feed)"
check bash -c 'test -f "$1/target-files/LATEST" && test -f "$1/$2-fastboot.zip.sha256" && test -f "$1/$2-fastboot.zip.uploaded" && test -f "$1/check/$2-fastboot.zip.device-ok" && test -f "$1/ota/feed/builds/v2/akita.json"' _ "$REL/expressiveos-akita" "$AKITA_BASE"
DESC="shared out/, out/eos-akita/, and .ccache preserved"
check bash -c 'test -f "$1/out/target/common/keep" && test -f "$1/out/host/linux-x86/keep" && test -f "$1/out/soong/.intermediates/keep" && test -f "$1/out/eos-akita/build.ok" && test -f "$2/.ccache/keep"' _ "$TOP" "$FAKE_HOME"

# 4. Now evict yogi (un-uploaded release): out + yogi-images + firmware go, but local vendor/google/yogi AND un-uploaded release zips MUST stay!
out=$("${run_env[@]}" bash "$tools/eos-device-evict.sh" --include-firmware --include-releases yogi 2>&1)
DESC="yogi out/ evicted"
check test ! -e "$TOP/out/target/product/yogi"
DESC="yogi derived yogi-images evicted"
check test ! -e "$TOP/vendor/google/yogi-images"
DESC="yogi local-only vendor/google/yogi git repo NEVER deleted"
check test -f "$TOP/vendor/google/yogi/Android.bp"
DESC="yogi un-uploaded release zips NEVER deleted"
check bash -c 'test -f "$1/$2-fastboot.zip" && test -f "$1/target-files/$2-target_files.zip"' _ "$REL/expressiveos-yogi" "$YOGI_BASE"

# 5. eos-device-stage.sh --check now sees akita needs-fetch after eviction
out=$("${run_env[@]}" bash "$tools/eos-device-stage.sh" --check akita "$TOP" 2>&1)
DESC="eos-device-stage.sh detects evicted akita needs-fetch"
check grep -qx 'STAGE=OK akita (needs-fetch cp4a.261205.008.b2)' <<<"$(tail -n 1 <<<"$out")"

# 6. husky has .uploaded but flasher.json does NOT list its fastboot zip -> release zips MUST stay!
out=$("${run_env[@]}" bash "$tools/eos-device-evict.sh" --include-releases husky 2>&1)
DESC="husky release zips protected when flasher.json lacks fastboot zip"
check test -f "$REL/expressiveos-husky/$HUSKY_BASE-fastboot.zip"

# 7. server-cleanup.sh list delegates cleanly and ends CLEANUP=LISTED
out=$("${run_env[@]}" bash "$tools/server-cleanup.sh" list akita 2>&1)
DESC="server-cleanup.sh list ends CLEANUP=LISTED"
check grep -qx 'CLEANUP=LISTED' <<<"$(tail -n 1 <<<"$out")"

echo "PASSED $pass FAILED $fail_n"
(( fail_n == 0 ))
