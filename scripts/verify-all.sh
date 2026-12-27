#!/usr/bin/env bash
# Unified zero-cost shift-left verification gate for Denson9874-Device-Central.
# Runs fastest-fail deterministic gates locally before opening a Draft PR.
# macOS Bash 3.2 and Ubuntu Linux compatible.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd -P)"
REPORT_DIR="${REPO_ROOT}/.reference/reports"
LOG_FILE="${REPORT_DIR}/verify-latest.log"
RUN_MLX=0
SCAN_MODE="dir"

usage() {
  cat <<'EOF'
Usage: scripts/verify-all.sh [--mlx] [--git-history]
  --mlx          Also run local M1 Pro MLX PR scorecard (cockpit-review.sh)
  --git-history  Scan full git history with betterleaks instead of working tree
  -h, --help     Show help
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --mlx) RUN_MLX=1; shift ;;
    --git-history) SCAN_MODE="git"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
mkdir -p "$REPORT_DIR"

run_gate() {
  local label="$1"
  shift
  echo "=== [GATE] ${label} ==="
  "$@"
}

{
  echo "ExpressiveOS Device Central Shift-Left Verification"
  echo "Timestamp (ET): $(TZ=America/New_York date)"
  echo "Repo: ${REPO_ROOT}"

  # Gate 1: Secrets (Betterleaks v2)
  if command -v betterleaks >/dev/null 2>&1; then
    if [ "$SCAN_MODE" = "git" ]; then
      run_gate "Betterleaks v2 (git)" perl -e 'alarm 120; exec @ARGV' -- \
        betterleaks git --config "${REPO_ROOT}/.betterleaks.toml" --no-color "$REPO_ROOT"
    else
      run_gate "Betterleaks v2 (filesystem)" perl -e 'alarm 60; exec @ARGV' -- \
        betterleaks fs --config "${REPO_ROOT}/.betterleaks.toml" --no-color "$REPO_ROOT"
    fi
  else
    echo "[warn] betterleaks not installed; install via: brew install betterleaks"
  fi

  # Gate 2: Custom SAST + Dependency Advisories (Opengrep + OSV-Scanner)
  if command -v opengrep >/dev/null 2>&1; then
    run_gate "Opengrep ExpressiveOS security rules" perl -e 'alarm 90; exec @ARGV' -- \
      opengrep scan --config "${REPO_ROOT}/.opengrep/expressive-security.yaml" --error "$REPO_ROOT"
  else
    echo "[warn] opengrep not installed"
  fi

  if command -v osv-scanner >/dev/null 2>&1; then
    echo "=== [GATE] OSV-Scanner v2 dependency audit ==="
    # Non-zero exit 1 means advisories found; exit 128 means no lockfiles discovered.
    set +e
    perl -e 'alarm 120; exec @ARGV' -- osv-scanner scan source -r "$REPO_ROOT"
    OSV_RC=$?
    set -e
    if [ "$OSV_RC" -ne 0 ] && [ "$OSV_RC" -ne 128 ]; then
      echo "[warn] osv-scanner reported advisories (rc=${OSV_RC}); inspect log above"
    fi
  else
    echo "[warn] osv-scanner not installed; install via: brew install osv-scanner"
  fi

  # Gate 3: Shell syntax, ShellCheck on modified/new QA scripts, and fast Python unit suites
  run_gate "Shell syntax (bash -n)" bash -c "
    set -euo pipefail
    bash -n '${REPO_ROOT}/scripts/verify-all.sh' '${REPO_ROOT}/tools/audit_eos_tree.sh' \
      '${REPO_ROOT}/tools/pr_reviewer/eos-pr-review' '${REPO_ROOT}/tools/pr_reviewer/install-launchd.sh' \
      '${REPO_ROOT}/tools/pr_reviewer/setup-mlx-reviewer.sh'
  "
  if command -v shellcheck >/dev/null 2>&1; then
    run_gate "ShellCheck (QA scripts)" perl -e 'alarm 60; exec @ARGV' -- \
      shellcheck -S warning \
        "${REPO_ROOT}/scripts/verify-all.sh" \
        "${REPO_ROOT}/tools/audit_eos_tree.sh" \
        "${REPO_ROOT}/tools/pr_reviewer/eos-pr-review" \
        "${REPO_ROOT}/tools/pr_reviewer/install-launchd.sh" \
        "${REPO_ROOT}/tools/pr_reviewer/setup-mlx-reviewer.sh"
  fi

  run_gate "Fast Python unit test suites" bash -c "
    set -euo pipefail
    cd '${REPO_ROOT}'
    for t in \
      .agents/scripts/test_hooks.py \
      .agents/skills/expressive-os-platform-audit/scripts/test_check_boot_safety.py \
      tools/pr_reviewer/tests/test_eos_pr_review.py \
      expressiveos-cheetah/sources/tests/test_cockpit_review.py \
      expressiveos-cheetah/sources/tests/test_wild_kernel_pins.py \
      expressiveos-cheetah/tools/tests/test_brand_check.py \
      expressiveos-cheetah/tools/tests/test_eos_progress.py \
      expressiveos-cheetah/tools/tests/test_firmware_tools.py; do
      if [ -f \"\$t\" ]; then
        echo \"--- \$t ---\"
        perl -e 'alarm 60; exec @ARGV' -- python3 -B \"\$t\"
      fi
    done
  "

  # Gate 4 (Optional): Local M1 Pro MLX independent PR scorecard ($0 credits)
  if [ "$RUN_MLX" -eq 1 ]; then
    run_gate "Local MLX PR Scorecard (cockpit-review.sh)" perl -e 'alarm 300; exec @ARGV' -- \
      "${REPO_ROOT}/expressiveos-cheetah/tools/cockpit-review.sh" --repo "$REPO_ROOT"
  fi

  echo "VERIFY_ALL=OK"
} 2>&1 | tee "$LOG_FILE"
