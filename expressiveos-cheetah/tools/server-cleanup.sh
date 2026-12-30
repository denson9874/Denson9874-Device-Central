#!/usr/bin/env bash
# Dynamic, policy-driven build-server disk cleanup wrapper over eos-device-evict.sh.
# Replaces legacy hardcoded release-date cleanup rounds with dynamic device discovery
# from devices/*.conf (plus emu64a), R2-verified release-zip eviction, and strict
# safety locks.
#
#   server-cleanup.sh list [device|emu64a|all...]    # dry-run: show reclaimable space
#   server-cleanup.sh delete <device|emu64a|all...>  # evict out/, derived images, firmware,
#                                                    # and R2-verified release zips
#
# Environment:
#   EOS_KEEP_WARM_DEVICES   Optional devices to skip (default: "" — 0 kept warm)
#   EOS_TOP                 AOSP tree root (default: ~/expressiveos2 if present, else ~/expressiveos)
#
# Ends with CLEANUP=LISTED, CLEANUP=OK, or CLEANUP=FAIL.
set -euo pipefail
done=0
trap '[[ $done = 1 ]] || echo "CLEANUP=FAIL"' EXIT
fail() { echo "ERROR: $*" >&2; exit 1; }

here=$(cd "$(dirname -- "$(readlink -f -- "$0")")" && pwd)
mode=${1:-}
[[ "$mode" = list || "$mode" = delete ]] || fail "usage: server-cleanup.sh list [device|emu64a|all...] | delete <device|emu64a|all...>"
shift

if [[ "$mode" = list ]]; then
    targets=("$@")
    (( ${#targets[@]} > 0 )) || targets=(all)
    bash "$here/eos-device-evict.sh" --dry-run --include-firmware --include-releases "${targets[@]}"
    done=1
    echo "CLEANUP=LISTED"
else
    (( $# >= 1 )) || fail "delete requires at least one target (e.g. 'delete all' or 'delete yogi emu64a')"
    bash "$here/eos-device-evict.sh" --include-firmware --include-releases "$@"
    done=1
    echo "CLEANUP=OK"
fi
